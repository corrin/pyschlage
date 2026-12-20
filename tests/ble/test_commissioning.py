"""Local commissioning invariants that require no simulated lock."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from pyschlage.ble import Pairing, commission, commissioning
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
