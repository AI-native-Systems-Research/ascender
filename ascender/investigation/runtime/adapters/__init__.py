"""Adapter registry: capability name -> Adapter instance.

Shipped adapters register here as they land (R5 spotlights-static,
R6 spotlights-telemetry; issue #209 blis, the before/after run on a
finding's pool twin). The Nous adapter is gone (issue #209, phase 10):
a stored record of capability `nous` can still be read, but get() says
the Nous simulator is gone instead of finding an adapter. gone() tells the
runtime so: it ends such a run as failed once its engine has stopped, and
cancel stops a live one by its recorded process. Tests register
a fake adapter with register(..., replace=True) and restore the previous
entry with unregister(); no environment hook or plugin path exists, so an
installed skill can only run the adapters it ships.
"""
from __future__ import annotations

from .base import Adapter, AdapterContext, LaunchSpec, NativeState, Prepared

__all__ = ["Adapter", "AdapterContext", "LaunchSpec", "NativeState", "Prepared", "AdapterError",
           "register", "unregister", "get", "gone", "names"]

_REGISTRY: dict[str, Adapter] = {}


class AdapterError(LookupError):
    pass


#: Capabilities whose adapter was removed, with what get() says instead.
#: Old studies keep their records of these runs. Nothing can run or
#: collect them again; the runtime still ends or stops one left in flight.
GONE = {"nous": "the Nous simulator is gone (issue #209): this run's record can "
                "still be read, but it can't be run or collected again"}


def register(adapter: Adapter, *, replace: bool = False) -> Adapter | None:
    """Register adapter under adapter.capability. Returns the one it replaced."""
    if not isinstance(adapter, Adapter):
        raise TypeError("not an Adapter")
    if not adapter.capability or not adapter.version:
        raise ValueError("adapter needs capability and version")
    prev = _REGISTRY.get(adapter.capability)
    if prev is not None and not replace:
        raise AdapterError(f"adapter for {adapter.capability!r} already registered")
    _REGISTRY[adapter.capability] = adapter
    return prev


def unregister(capability: str, restore: Adapter | None = None) -> None:
    if restore is None:
        _REGISTRY.pop(capability, None)
    else:
        _REGISTRY[capability] = restore


def get(capability: str) -> Adapter:
    try:
        return _REGISTRY[capability]
    except KeyError:
        if capability in GONE:
            raise AdapterError(GONE[capability]) from None
        raise AdapterError(f"no adapter for capability {capability!r} in this "
                           "runtime version") from None


def gone(capability: str) -> str | None:
    """Why a capability's adapter is gone (GONE), or None when it is not:
    an adapter is registered for it, or it was never one of ours."""
    if capability in _REGISTRY:
        return None
    return GONE.get(capability)


def names() -> list[str]:
    return sorted(_REGISTRY)


from .spotlights_static import SpotlightsStaticAdapter  # noqa: E402  (R5)
register(SpotlightsStaticAdapter())

from .blis import BlisAdapter  # noqa: E402  (issue #209, phase 5)
register(BlisAdapter())
