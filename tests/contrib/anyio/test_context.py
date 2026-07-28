import threading

import anyio
import pytest

import ddtrace
from ddtrace.contrib.internal.anyio.patch import patch
from ddtrace.contrib.internal.anyio.patch import unpatch
from ddtrace.internal import core
from ddtrace.internal.wrapping import is_wrapped
from ddtrace.trace import tracer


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
        assert is_wrapped(anyio.to_thread.run_sync)
        unpatch()
        assert not is_wrapped(anyio.to_thread.run_sync)
    finally:
        if was_patched:
            patch()


@pytest.mark.parametrize("raises", [False, True])
def test_context_activation_events_follow_worker_execution(patched_anyio, raises):
    activations = []
    worker_id = None

    def record_activation(provider, context):
        activations.append((threading.get_ident(), provider, context))

    def sync_listener():
        nonlocal worker_id
        worker_id = threading.get_ident()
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

    core.on("ddtrace.context_provider.activate", record_activation)
    try:
        parent = anyio.run(run_listener)
    finally:
        core.reset_listeners("ddtrace.context_provider.activate", record_activation)

    assert worker_id is not None
    assert [(provider, context) for ident, provider, context in activations if ident == worker_id] == [
        (tracer.context_provider, parent),
        (tracer.context_provider, None),
    ]
