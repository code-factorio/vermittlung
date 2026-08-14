"""Domain errors for the bus."""

from __future__ import annotations


class VermittlungError(Exception):
    """Base error for the bus."""


class AdapterError(VermittlungError):
    """A source adapter failed to poll, receive, or post."""


class TickLockedError(VermittlungError):
    """Another tick holds the advisory lock."""


class PermanentEffectError(VermittlungError):
    """This effect will not succeed on retry; mark it failed and escalate."""


class TransientEffectError(VermittlungError):
    """A flaky target; leave the effect pending for the next tick."""
