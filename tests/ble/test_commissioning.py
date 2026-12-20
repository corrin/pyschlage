"""Local commissioning invariants that require no simulated lock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from unittest.mock import AsyncMock, Mock

import pytest

from pyschlage.ble import Pairing, commission, commissioning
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
