"""Vermittlung — the bus.

The component of Code Factorio that watches the outside world and works out
what, if anything, it means for the work in flight. The only part of the
system permitted to listen.

Vocabulary is defined in ``CONTEXT.md``. ``ticket`` is ours, ``issue`` is theirs.
"""

from vermittlung.exceptions import (
    AdapterError,
    PermanentEffectError,
    TickLockedError,
    TransientEffectError,
    VermittlungError,
)
from vermittlung.models import (
    Case,
    Classification,
    Effect,
    IncomingObservation,
    Kind,
    Observation,
)
from vermittlung.tick import run_tick

__all__ = [
    "AdapterError",
    "Case",
    "Classification",
    "Effect",
    "IncomingObservation",
    "Kind",
    "Observation",
    "PermanentEffectError",
    "TickLockedError",
    "TransientEffectError",
    "VermittlungError",
    "run_tick",
]

__version__ = "0.1.0"
