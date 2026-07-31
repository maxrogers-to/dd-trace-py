import sys
import threading

import anyio
import pytest

import ddtrace
from ddtrace.contrib.internal.anyio.patch import patch
from ddtrace.contrib.internal.anyio.patch import unpatch
from ddtrace.internal import core
from ddtrace.internal.wrapping import is_wrapped
from ddtrace.trace import tracer


_CONTEXT_WATCHER_AVAILABLE = sys.implementation.name == "cpython" and sys.version_info >= (3, 14)


@pytest.fixture
def patched_anyio():
    was_patched = getattr(anyio, "_datadog_patch", False)
    patch()
    yield
    if not was_patched:
        unpatch()


def test_patch_and_unpatch():
    was_patched = getattr(anyio, "_datadog_patch", False)
    if was_patched:
        unpatch()

    try:
        ddtrace.patch(anyio=True)
        assert is_wrapped(anyio.to_thread.run_sync) is not _CONTEXT_WATCHER_AVAILABLE
        unpatch()
        assert not is_wrapped(anyio.to_thread.run_sync)
    finally:
        if was_patched:
            patch()


@pytest.mark.parametrize("raises", [False, True])
def test_context_switch_events_follow_worker_execution(patched_anyio, raises):
    switches = []
    worker_id = None
    worker_switch_index = None

    def record_context_switch():
        switches.append((threading.get_ident(), tracer.context_provider.active()))

    def sync_listener():
        nonlocal worker_id, worker_switch_index
        worker_id = threading.get_ident()
        worker_switch_index = len(switches) - 1
        if raises:
            raise RuntimeError("listener failed")

    async def run_listener():
        with tracer.trace("parent") as parent:
            if raises:
                with pytest.raises(RuntimeError, match="listener failed"):
                    await anyio.to_thread.run_sync(sync_listener)
            else:
                await anyio.to_thread.run_sync(sync_listener)
            return parent

    core.on("python.context.switch", record_context_switch)
    try:
        parent = anyio.run(run_listener)
    finally:
        core.reset_listeners("python.context.switch", record_context_switch)

    assert worker_id is not None
    assert worker_switch_index is not None
    assert switches[worker_switch_index] == (worker_id, parent)
    assert any(ident == worker_id and context is None for ident, context in switches[worker_switch_index + 1 :])
