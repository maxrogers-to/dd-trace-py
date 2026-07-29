import asyncio
import contextvars
from importlib.util import find_spec
import socket
import sys

import pytest

from ddtrace.contrib.internal.asyncio.patch import patch
from ddtrace.contrib.internal.asyncio.patch import unpatch
from ddtrace.internal import core
from ddtrace.trace import Span


_PATCHED_METHODS = {
    "create_task",
    "call_soon",
    "call_soon_threadsafe",
    "call_later",
    "call_at",
    "add_reader",
    "add_writer",
    "add_signal_handler",
    "run_forever",
}


@pytest.fixture
def uvloop_module():
    return pytest.importorskip("uvloop")


@pytest.fixture
def patched_uvloop(uvloop_module):
    # asyncio may already be patched, in which case patch() would be a no-op and
    # uvloop would not be patched at all.
    unpatch()
    patch()
    yield uvloop_module
    unpatch()


def _captured_context(tracer, active):
    tracer.context_provider.activate(active)
    context = contextvars.copy_context()
    tracer.context_provider.activate(None)
    return context


@pytest.mark.skipif(find_spec("uvloop") is None, reason="uvloop is not installed")
@pytest.mark.subprocess()
def test_uvloop_patched_on_import():
    from ddtrace.contrib.internal.asyncio.patch import patch
    from ddtrace.contrib.internal.asyncio.patch import unpatch

    patch()

    import uvloop

    assert hasattr(uvloop.Loop.call_soon, "__wrapped__")
    unpatch()
    assert not hasattr(uvloop.Loop.call_soon, "__wrapped__")


def test_uvloop_unpatch_restores_inherited_methods(uvloop_module):
    # asyncio may already be patched, in which case uvloop is patched too.
    unpatch()
    original_attributes = {name: uvloop_module.Loop.__dict__.get(name) for name in _PATCHED_METHODS}

    patch()
    try:
        assert _PATCHED_METHODS <= uvloop_module.Loop.__dict__.keys()
    finally:
        unpatch()

    assert {name: uvloop_module.Loop.__dict__.get(name) for name in _PATCHED_METHODS} == original_attributes


def test_uvloop_callback_restores_loop_context_for_late_listener(tracer, patched_uvloop):
    """A listener registered while the loop runs still sees the loop Context restored."""
    loop = patched_uvloop.new_event_loop()
    span = Span("callback")
    caller = Span("caller")
    context = _captured_context(tracer, span)
    activations = []
    observed = []

    def record_activation(provider, context):
        activations.append((provider, context))

    def stop():
        observed.append(len(activations) - 1)
        loop.stop()

    def register_listener():
        core.on("ddtrace.context_provider.activate", record_activation)
        loop.call_soon(stop, context=context)

    try:
        loop.call_soon(register_listener)
        tracer.context_provider.activate(caller)
        loop.run_forever()
    finally:
        core.reset_listeners("ddtrace.context_provider.activate", record_activation)
        loop.close()
        span.finish()
        caller.finish()
        tracer.context_provider.activate(None)

    assert len(observed) == 1
    event_index = observed[0]
    assert activations[event_index : event_index + 2] == [
        (tracer.context_provider, span),
        (tracer.context_provider, caller),
    ]


def test_uvloop_task_events_follow_each_resumption(tracer, patched_uvloop):
    loop = patched_uvloop.new_event_loop()
    first = Span("first")
    second = Span("second")
    caller = Span("caller")
    first_context = _captured_context(tracer, first)
    second_context = _captured_context(tracer, second)
    activations = []
    observed = []

    def record_activation(provider, context):
        activations.append((provider, context))

    async def worker(expected):
        for _ in range(3):
            observed.append((len(activations) - 1, expected))
            await asyncio.sleep(0)

    core.on("ddtrace.context_provider.activate", record_activation)
    try:
        tasks = (
            first_context.run(loop.create_task, worker(first)),
            second_context.run(loop.create_task, worker(second)),
        )
        tracer.context_provider.activate(caller)
        loop.run_until_complete(asyncio.gather(*tasks))
    finally:
        core.reset_listeners("ddtrace.context_provider.activate", record_activation)
        loop.close()
        first.finish()
        second.finish()
        caller.finish()
        tracer.context_provider.activate(None)

    # Each task step publishes its own context, then the context the loop was
    # started in.
    for event_index, expected in observed:
        assert activations[event_index : event_index + 2] == [
            (tracer.context_provider, expected),
            (tracer.context_provider, caller),
        ]


def test_uvloop_callback_events_follow_captured_context(tracer, patched_uvloop):
    loop = patched_uvloop.new_event_loop()
    read_socket, write_socket = socket.socketpair()
    span = Span("callback")
    caller = Span("caller")
    context = _captured_context(tracer, span)
    activations = []
    observed = []

    def record_activation(provider, context):
        activations.append((provider, context))

    def callback(name):
        observed.append((name, len(activations) - 1))
        if name == "reader":
            loop.remove_reader(read_socket.fileno())
        if len(observed) == 2:
            loop.stop()

    core.on("ddtrace.context_provider.activate", record_activation)
    try:
        loop.call_soon(callback, "soon", context=context)
        context.run(loop.add_reader, read_socket.fileno(), callback, "reader")
        write_socket.send(b"x")
        tracer.context_provider.activate(caller)
        loop.run_forever()
    finally:
        core.reset_listeners("ddtrace.context_provider.activate", record_activation)
        read_socket.close()
        write_socket.close()
        loop.close()
        span.finish()
        caller.finish()
        tracer.context_provider.activate(None)

    assert {name for name, _ in observed} == {"soon", "reader"}
    for _, event_index in observed:
        assert activations[event_index : event_index + 2] == [
            (tracer.context_provider, span),
            (tracer.context_provider, caller),
        ]


def test_uvloop_callback_passed_as_keyword(tracer, patched_uvloop):
    """Callbacks passed by keyword must not break scheduling."""
    loop = patched_uvloop.new_event_loop()
    activations = []
    calls = []

    def record_activation(provider, context):
        activations.append((provider, context))

    def callback():
        calls.append(len(calls))
        if len(calls) == 3:
            loop.stop()

    core.on("ddtrace.context_provider.activate", record_activation)
    try:
        loop.call_soon(callback=callback)
        loop.call_later(0, callback=callback)
        loop.call_at(loop.time(), callback=callback)
        loop.run_forever()
    finally:
        core.reset_listeners("ddtrace.context_provider.activate", record_activation)
        loop.close()
        tracer.context_provider.activate(None)

    assert len(calls) == 3
    assert activations


@pytest.mark.skipif(not hasattr(asyncio, "eager_task_factory"), reason="eager tasks require Python 3.12+")
def test_uvloop_eager_task_events_restore_caller(tracer, patched_uvloop):
    loop = patched_uvloop.new_event_loop()
    span = Span("eager")
    caller = Span("caller")
    context = _captured_context(tracer, span)
    activations = []
    observed = []

    def record_activation(provider, context):
        activations.append((provider, context))

    async def eager(expected):
        assert tracer.context_provider.active() is expected
        observed.append((len(activations) - 1, expected))
        return "done"

    async def create_tasks():
        loop.set_task_factory(getattr(asyncio, "eager_task_factory"))
        tracer.context_provider.activate(caller)
        assert loop.create_task(eager(span), context=context).result() == "done"
        assert loop.create_task(eager(None), context=contextvars.Context()).result() == "done"

    core.on("ddtrace.context_provider.activate", record_activation)
    try:
        loop.run_until_complete(create_tasks())
    finally:
        core.reset_listeners("ddtrace.context_provider.activate", record_activation)
        loop.close()
        span.finish()
        caller.finish()
        tracer.context_provider.activate(None)

    for event_index, expected in observed:
        assert activations[event_index : event_index + 2] == [
            (tracer.context_provider, expected),
            (tracer.context_provider, caller),
        ]


@pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="uvloop runs the task factory inside the given Context before 3.11, which raises unpatched too",
)
def test_uvloop_create_task_from_inside_the_task_context(tracer, patched_uvloop):
    """``create_task`` must work when the caller already runs in the task Context."""
    loop = patched_uvloop.new_event_loop()
    span = Span("task")
    context = _captured_context(tracer, span)
    activations = []
    observed = []

    def record_activation(provider, context):
        activations.append((provider, context))

    async def worker():
        observed.append(tracer.context_provider.active())
        return "done"

    core.on("ddtrace.context_provider.activate", record_activation)
    try:
        loop.set_task_factory(lambda loop, coro, **kwargs: asyncio.Task(coro, loop=loop, **kwargs))
        task = context.run(loop.create_task, worker(), context=context)
        assert loop.run_until_complete(task) == "done"
    finally:
        core.reset_listeners("ddtrace.context_provider.activate", record_activation)
        loop.close()
        span.finish()
        tracer.context_provider.activate(None)

    assert observed == [span]
    assert activations


def test_uvloop_run_restores_caller_context(tracer, patched_uvloop):
    span = Span("runner")
    activations = []

    def record_activation(provider, context):
        activations.append((provider, context))

    async def exercise():
        await asyncio.sleep(0)

    core.on("ddtrace.context_provider.activate", record_activation)
    try:
        tracer.context_provider.activate(span)
        patched_uvloop.run(exercise())
        assert activations[-1] == (tracer.context_provider, span)
    finally:
        core.reset_listeners("ddtrace.context_provider.activate", record_activation)
        span.finish()
        tracer.context_provider.activate(None)
