"""Shared readiness state for the HTTP health-check endpoint."""

_ready = False


def set_ready(ready: bool) -> None:
    """Update process readiness after startup or during shutdown."""
    global _ready
    _ready = bool(ready)


def is_ready() -> bool:
    """Return whether application startup has completed successfully."""
    return _ready
