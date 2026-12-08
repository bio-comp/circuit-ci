"""Versioned canonical state content binding (not authenticity)."""

from __future__ import annotations

import hashlib
import json

from .schemas import CircuitState

_DOMAIN = b"circuit-ci:state:v1\n"
_CONTENT_FIELDS = {
    "schema_version",
    "design_intent",
    "constraints",
    "components",
    "netlist_graph",
    "missing_prerequisites",
    "rule_evidence",
}


def canonical_state_bytes(state: CircuitState) -> bytes:
    """Encode the complete validated v1 content projection."""
    snapshot = CircuitState.model_validate(state)
    projection = snapshot.model_dump(mode="python", include=_CONTENT_FIELDS)
    return _DOMAIN + json.dumps(
        projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def state_identity(state: CircuitState) -> str:
    """Return a domain-separated SHA-256 identity of validated content."""
    return "sha256:v1:" + hashlib.sha256(canonical_state_bytes(state)).hexdigest()
