"""Regression tests: _run_async_in_sync_context must honor its timeout bound.

S6-4: the helper ran the coroutine in a one-worker ThreadPoolExecutor whose
``with`` block exit joined the worker (shutdown(wait=True)). When the result
timeout fired, the TimeoutError propagated only after the orphaned
``asyncio.run`` finished, so the bound decided whether to raise but not how
long the call takes. The worker is now a daemon thread with wait_for cancel.
"""

from __future__ import annotations

import asyncio
import time

from cvp_mcp.grpc import config


def test_timeout_returns_without_joining_orphan(monkeypatch):
    """A slow coroutine must not hold the caller past the bound."""
    monkeypatch.setattr(config, "RPC_TIMEOUT", 0.2)  # bound = 0.8s

    async def slow():
        await asyncio.sleep(2.0)
        return "late"

    async def run():
        t0 = time.monotonic()
        try:
            config._run_async_in_sync_context(slow())
        except TimeoutError as exc:
            assert str(exc) == "async_helper_timeout"
            return time.monotonic() - t0
        raise AssertionError("expected TimeoutError")

    # Call from inside a coroutine so asyncio.get_running_loop() sees a loop
    # and the daemon-thread path is the one under test.
    elapsed = asyncio.run(run())
    assert elapsed < 1.5, f"caller blocked {elapsed:.2f}s past the 0.8s bound"


def test_fast_coroutine_still_returns_result(monkeypatch):
    monkeypatch.setattr(config, "RPC_TIMEOUT", 30)

    async def quick():
        await asyncio.sleep(0.01)
        return 42

    async def run():
        return config._run_async_in_sync_context(quick())

    assert asyncio.run(run()) == 42


def test_no_running_loop_uses_plain_asyncio_run():
    async def quick():
        return 7

    assert config._run_async_in_sync_context(quick()) == 7
