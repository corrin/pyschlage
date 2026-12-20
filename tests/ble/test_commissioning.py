"""Local commissioning invariants that require no simulated lock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
import struct
from unittest.mock import AsyncMock, Mock, call, patch

import cbor2
from Crypto.PublicKey import ECC
import pytest

from pyschlage.ble import (
    AuthMode,
    Pairing,
    Session,
    commission,
    commissioning,
    crypto,
    framing,
    uweave,
)
from pyschlage.ble.session import RecordChannel
from pyschlage.exceptions import BleSessionError


@pytest.mark.parametrize("code", [None, "", "12345", "１２３４５６", "1234567"])
async def test_invalid_code_before_connect(code: str | None) -> None:
    connect = Mock()
    with pytest.raises(ValueError, match="six-digit"):
        await commission(connect, AsyncMock(), programming_code=code)
    connect.assert_not_called()


@pytest.mark.parametrize(
    "saved", [Pairing("pairing"), Pairing("claiming"), Pairing("ready")]
)
async def test_never_repeat_ownership_change(saved: Pairing) -> None:
    connect = Mock()
    save = AsyncMock()
    with pytest.raises(BleSessionError, match="only a paired checkpoint"):
        await commission(connect, save, saved=saved)
    connect.assert_not_called()
    save.assert_not_awaited()


async def test_never_repair_with_saved_credentials() -> None:
    connect = Mock()
    with pytest.raises(ValueError, match="cannot pair again"):
        await commission(
            connect, AsyncMock(), saved=Pairing("paired"), programming_code="123456"
        )
    connect.assert_not_called()


async def test_cancellation_waits_for_checkpoint() -> None:
    started = asyncio.Event()
    completed = asyncio.Event()

    async def save() -> Pairing:
        started.set()
        await asyncio.sleep(0)
        completed.set()
        return Pairing("pairing")

    task = asyncio.create_task(commissioning._finish(save()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert completed.is_set()


async def test_checkpoint_result_and_storage_failure() -> None:
    checkpoint = Pairing("pairing")

    async def saved() -> Pairing:
        return checkpoint

    async def failed() -> Pairing:
        raise OSError("checkpoint not persisted")

    assert await commissioning._finish(saved()) is checkpoint
    with pytest.raises(OSError, match="not persisted"):
        await commissioning._finish(failed())


@pytest.mark.parametrize("resume", [False, True])
async def test_transport_loss_before_checkpoint(resume: bool) -> None:
    """Exercise the real start or resume path with no incoming records."""
    channel = AsyncMock(spec=RecordChannel)
    channel.read.side_effect = TimeoutError
    save = AsyncMock()
    closed = False

    @asynccontextmanager
    async def connect() -> AsyncIterator[RecordChannel]:
        nonlocal closed
        try:
            yield channel
        finally:
            closed = True

    with pytest.raises(TimeoutError):
        if resume:
            await commission(connect, save, saved=Pairing("paired", sat="00", cat="00"))
        else:
            await commission(connect, save, programming_code="000001")
    assert closed
    channel.write_connection_request.assert_awaited_once()
    channel.write.assert_not_awaited()
    save.assert_not_awaited()


async def test_corrupt_saved_credentials_stop_before_handshake() -> None:
    channel = AsyncMock(spec=RecordChannel)
    save = AsyncMock()
    with pytest.raises(ValueError):
        await commission(
            lambda: nullcontext(channel), save, saved=Pairing("paired", sat="invalid")
        )
    channel.write_connection_request.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.parametrize("peer", [bytes(56), bytes([255]) * 56])
def test_invalid_peer_point_is_rejected(peer: bytes) -> None:
    with pytest.raises(BleSessionError, match="invalid pairing point"):
        commissioning._confirmation(peer, "123456", 1)


@pytest.mark.parametrize(
    "identifier", [-(1 << 31), -1, 0, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF]
)
def test_challenge_preserves_identifier(identifier: int) -> None:
    peer = bytes(56)
    assert commissioning._validate_challenge(identifier, peer) == (identifier, peer)


@pytest.mark.parametrize(
    "identifier", [-(1 << 31) - 1, 1 << 32, True, False, None, 1.0, "1"]
)
def test_invalid_challenge_identifier(identifier: object) -> None:
    with pytest.raises(BleSessionError, match="invalid pairing challenge"):
        commissioning._validate_challenge(identifier, bytes(56))


@pytest.mark.parametrize("peer", [None, "x" * 56, bytes(55), bytes(57)])
def test_invalid_challenge_peer(peer: object) -> None:
    with pytest.raises(BleSessionError, match="invalid pairing challenge"):
        commissioning._validate_challenge(-1, peer)


def test_confirmation_preserves_signed_id() -> None:
    # Reuse a public curve point as local input to the outbound builder.
    params, key = commissioning._confirmation(commissioning._M, "000001", -1)
    assert params[0] == -1
    assert len(params[1]) == 56
    assert len(params[2]) > crypto.MAC_LEN
    assert len(key) == crypto.SESSION_KEY_LEN


def test_invalid_derived_point() -> None:
    with (
        patch.object(ECC.EccPoint, "is_point_at_infinity", side_effect=[False, True]),
        pytest.raises(BleSessionError, match="invalid pairing point"),
    ):
        commissioning._confirmation(commissioning._M, "000001", 1)


async def test_request_checks_result_and_id() -> None:
    channel = AsyncMock(spec=RecordChannel)
    with patch.object(uweave, "decode_response", return_value={}) as decode:
        assert await commissioning._request(channel, 2, 1, {}) == {}
        decode.assert_called_once_with(channel.read.return_value, request_id=1)
        channel.write.assert_awaited_once_with(uweave.encode_request(2, 1, {}))
        decode.return_value = None
        with pytest.raises(BleSessionError, match="unexpected pairing response"):
            await commissioning._request(channel, 2, 1, {})


async def test_pairing_refuses_invalid_header() -> None:
    channel = AsyncMock(spec=RecordChannel)
    channel.read.return_value = b""
    save = AsyncMock()
    with pytest.raises(BleSessionError, match="connection response"):
        await commissioning._pair(channel, "000001", save)
    channel.write.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.parametrize("fail", [False, True])
async def test_pairing_checkpoint_precedes_confirm(fail: bool) -> None:
    channel = AsyncMock(spec=RecordChannel)
    channel.read.return_value = struct.pack(">HH", 1, framing.PACKET_SIZE)
    save = AsyncMock(side_effect=OSError if fail else None)

    async def confirm(*args: object) -> None:
        save.assert_awaited_once_with(Pairing("pairing"))
        raise TimeoutError

    with (
        patch.object(commissioning, "_request", return_value={0: -1, 1: bytes(56)}),
        patch.object(commissioning, "_confirmation", return_value=({}, b"")) as build,
        patch.object(commissioning, "_confirm", side_effect=confirm) as send,
        pytest.raises(OSError if fail else TimeoutError),
    ):
        await commissioning._pair(channel, "000001", save)
    build.assert_called_once_with(bytes(56), "000001", -1)
    assert send.await_count == (0 if fail else 1)


@pytest.mark.parametrize(
    "tokens",
    [
        None,
        [],
        {},
        {0: b"", 1: b""},
        {0: cbor2.dumps(crypto.Macaroon([], b"").encode()), 1: b""},
    ],
)
async def test_invalid_credentials_never_saved(tokens: object) -> None:
    save = AsyncMock()
    payload = b"" if tokens is None else bytes(crypto.MAC_LEN + 1)
    with (
        patch.object(commissioning, "_request", return_value={0: payload}),
        patch.object(commissioning.AES, "new") as cipher,
        pytest.raises(BleSessionError, match="pairing credentials"),
    ):
        cipher.return_value.decrypt_and_verify.return_value = cbor2.dumps(tokens)
        await commissioning._confirm(AsyncMock(), {}, b"", save)
    save.assert_not_awaited()


async def test_confirm_persists_distinct_token_roles() -> None:
    cat, sat = [
        cbor2.dumps(crypto.Macaroon([], bytes([i]) * crypto.TAG_LEN).encode())
        for i in (1, 2)
    ]
    save = AsyncMock()
    with (
        patch.object(
            commissioning, "_request", return_value={0: bytes(crypto.MAC_LEN + 1)}
        ),
        patch.object(commissioning.AES, "new") as cipher,
    ):
        cipher.return_value.decrypt_and_verify.return_value = cbor2.dumps(
            {0: cat, 1: sat}
        )
        result = await commissioning._confirm(AsyncMock(), {}, b"", save)
    assert result == Pairing("paired", sat.hex(), cat.hex())
    save.assert_awaited_once_with(result)


@pytest.mark.parametrize(
    "token,confirmation", [(b"", {}), (bytes(513), {}), (b"x", None)]
)
async def test_claim_requires_token_and_confirmation(
    token: bytes, confirmation: object
) -> None:
    session = AsyncMock(spec=Session)
    session.call.side_effect = [{0: token}, confirmation]
    save = AsyncMock()
    with pytest.raises(BleSessionError, match="missing ownership"):
        await commissioning._claim(session, Pairing("paired"), save)
    save.assert_not_awaited()
    assert session.call.await_count == (2 if confirmation is None else 1)


@pytest.mark.parametrize("fail", [False, True])
async def test_resume_claim_save_order(fail: bool) -> None:
    paired = Pairing("paired", "00", "01")
    save = AsyncMock(side_effect=OSError if fail else None)
    with patch.object(commissioning, "Session", autospec=True) as factory:
        session = factory.return_value
        session.attach_mock(save, "save")
        session.call.side_effect = [{0: b"x"}, {}]
        connect = Mock(return_value=nullcontext(AsyncMock(spec=RecordChannel)))
        expected = [
            call.open(paired.sat, paired.cat, auth_mode=AuthMode.PAIRING),
            call.save(Pairing("claiming", paired.sat, paired.cat)),
        ]
        if fail:
            with pytest.raises(OSError):
                await commission(connect, save, saved=paired)
        else:
            result = await commission(connect, save, saved=paired)
            assert result == Pairing("ready", paired.sat, paired.cat)
            expected.extend(
                [
                    call.call(uweave.encode_request(24, 4), request_id=4),
                    call.call(uweave.encode_request(25, 5, {0: b"x"}), request_id=5),
                    call.save(result),
                ]
            )
        assert session.mock_calls == expected
