"""Versioned canonical state content binding (not authenticity)."""

from __future__ import annotations

import hashlib
import json

from .schemas import CircuitStateV2, State, validate_state

_DOMAIN = b"circuit-ci:state:v1\n"
_DOMAIN_V2 = b"circuit-ci:state:v2\n"
_CONTENT_FIELDS = {
    "schema_version",
    "design_intent",
    "constraints",
    "components",
    "netlist_graph",
    "missing_prerequisites",
    "rule_evidence",
}


_CONTENT_FIELDS_V2 = (_CONTENT_FIELDS - {"netlist_graph"}) | {"connectivity"}


def canonical_state_bytes(state: State) -> bytes:
    """Encode the complete validated version-specific content projection."""
    snapshot = validate_state(state)
    if isinstance(snapshot, CircuitStateV2):
        for terminals in snapshot.connectivity.nets.values():
            terminals.sort(key=lambda terminal: (terminal.part_id, terminal.pin))
        fields, domain = _CONTENT_FIELDS_V2, _DOMAIN_V2
    else:
        fields, domain = _CONTENT_FIELDS, _DOMAIN
    projection = snapshot.model_dump(mode="python", include=fields)
    return domain + json.dumps(
        projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def state_identity(state: State) -> str:
    """Return a domain-separated SHA-256 identity of validated content."""
    encoded = canonical_state_bytes(state)
    prefix = "sha256:v2:" if encoded.startswith(_DOMAIN_V2) else "sha256:v1:"
    return prefix + hashlib.sha256(encoded).hexdigest()
