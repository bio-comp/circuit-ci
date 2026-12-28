"""Bounded DigiKey Product Information V4 adapter (library only).

The adapter resolves one uncovered inventory requirement to exact supplier
observations. It is not wired into the CLI or the offline 7A evaluator, and its
observations never establish procurement qualification, physical fit or
delivered cost.
"""

from .adapter import resolve_gap
from .client import DigikeyClient
from .models import DigikeyGapRequestV1, DigikeyObservationV1, DigikeySettings

__all__ = [
    "DigikeyClient",
    "DigikeyGapRequestV1",
    "DigikeyObservationV1",
    "DigikeySettings",
    "resolve_gap",
]
