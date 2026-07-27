from functools import partial
from importlib.metadata import version
from typing import Any
from typing import Callable
from typing import cast

import anyio
import anyio.to_thread

from ddtrace.internal import core
from ddtrace.internal.utils import get_argument_value
from ddtrace.internal.utils import set_argument_value
from ddtrace.internal.wrapping import unwrap
from ddtrace.internal.wrapping import wrap
from ddtrace.trace import tracer


def get_version() -> str:
    return version("anyio")


def _supported_versions() -> dict[str, str]:
    return {"anyio": ">=3.4.0"}


def patch() -> None:
    if getattr(anyio, "_datadog_patch", False):
        return

    anyio._datadog_patch = True
    wrap(anyio.to_thread.run_sync, _wrapped_run_sync)


def unpatch() -> None:
    if not getattr(anyio, "_datadog_patch", False):
        return

    anyio._datadog_patch = False
    unwrap(anyio.to_thread.run_sync, _wrapped_run_sync)


def _run_sync(func: Callable[..., Any], *args: Any) -> Any:
    core.dispatch(
        "ddtrace.context_provider.activate",
        (tracer.context_provider, tracer.context_provider.active()),
    )
    try:
        return func(*args)
    finally:
        core.dispatch("ddtrace.context_provider.activate", (tracer.context_provider, None))


def _wrapped_run_sync(
    wrapped: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> Any:
    if not core.has_listeners("ddtrace.context_provider.activate"):
        return wrapped(*args, **kwargs)

    func = cast(Callable[..., Any], get_argument_value(args, kwargs, 0, "func"))
    args, kwargs = set_argument_value(args, kwargs, 0, "func", partial(_run_sync, func))
    return wrapped(*args, **kwargs)
