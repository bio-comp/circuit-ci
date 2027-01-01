"""Reproducible synthetic example: one demand, two alternatives (touch vs BOOT).

Run from the repository root:
  uv run --locked python examples/build_cases/companion/feasibility_example.py
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in {None, ""}:
    _repo = Path(__file__).resolve().parents[3]
    if str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))

from circuit_ci.core.sourcing import InventoryUnitV1, PartKeyV1
from examples.build_cases.companion import preflight
from examples.build_cases.companion.feasibility import (
    CandidateBoardV1,
    ClearanceEvidenceV1,
    DisplayRequirementV1,
    LanternFeasibilityRequestV1,
    RevisionEvidenceV1,
    RouteSpecV1,
    evaluate_feasibility,
    render_text,
)


def _decl(control: str) -> preflight.Declaration:
    return preflight.Declaration.model_validate(
        {
            "edition": "usb-wifi-standalone",
            "board": {
                "board_model": "FNK0104B",
                "pcb_revision": "REV-A-SYNTH",
                "touch_variant": "capacitive",
            },
            "capabilities": {"display": True, "page_controls": [control]},
            "power": {"selected": "usb_only", "observed": ["usb_host"]},
            "u138": {"power_connected": False, "uart_connected": False},
            "firmware": {
                "target": "esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PSRAM=opi",
                "source_commit": "0123456789abcdef0123456789abcdef01234567",
            },
            "physical": {
                "remaining": ["first USB boot and recovery", "display and touch response"]
            },
        }
    )


def main() -> None:
    cand = CandidateBoardV1(
        candidate_id="cand-b-rev-a",
        maker="Freenove",
        model="FNK0104B-display",
        part=PartKeyV1(manufacturer="Freenove", mpn="FNK0104B"),
        board_model="FNK0104B",
        touch_variant="capacitive",
        revision_token="REV-A-SYNTH",
    )
    req = LanternFeasibilityRequestV1(
        request_version="v1",
        requirement=DisplayRequirementV1(
            requirement_id="display-demand",
            part=PartKeyV1(manufacturer="Freenove", mpn="FNK0104B"),
            required_revision="REV-A-SYNTH",
            required_qty=1,
            spare_qty=0,
            control_policy="EITHER_CONTROL",
        ),
        candidates=[cand],
        inventory_units=[
            InventoryUnitV1(
                unit_id="unit-synth-1",
                part=PartKeyV1(manufacturer="Freenove", mpn="FNK0104B"),
                revision="REV-A-SYNTH",
                ownership="OWNED",
                condition_verified=True,
                available=True,
                revision_verified=True,
            )
        ],
        routes=[
            RouteSpecV1(
                route_id="touch",
                candidate_id=cand.candidate_id,
                control="touch",
                revision_token=cand.revision_token,
                revision_evidence_id="rev-evidence-synth",
                board_configuration="cfg-synth-enclosure-a",
                declaration=_decl("touch"),
                display_access_evidence_id="ev-display",
                control_access_evidence_id="ev-touch",
            ),
            RouteSpecV1(
                route_id="boot-button",
                candidate_id=cand.candidate_id,
                control="boot_button",
                revision_token=cand.revision_token,
                revision_evidence_id="rev-evidence-synth",
                board_configuration="cfg-synth-enclosure-a",
                declaration=_decl("boot_button"),
                display_access_evidence_id="ev-display",
                control_access_evidence_id="ev-boot",
            ),
        ],
        revision_evidence=[
            RevisionEvidenceV1(
                evidence_id="rev-evidence-synth",
                part=PartKeyV1(manufacturer="Freenove", mpn="FNK0104B"),
                revision="REV-A-SYNTH",
                applies_to_unit_id="unit-synth-1",
                board_configuration="cfg-synth-enclosure-a",
                source="synthetic-manufacturer-record",
            )
        ],
        clearance_evidence=[
            ClearanceEvidenceV1(
                evidence_id="ev-display",
                subject="display_opening",
                board_configuration="cfg-synth-enclosure-a",
                applies_to_unit_id="unit-synth-1",
                reference="synthetic-panel-opening",
                unit="mm",
                required_min_mm=10.0,
                actual_mm=12.0,
                measured=True,
                comparison_rule="actual_mm >= required_min_mm and internal_interference is false",
                internal_interference=False,
            ),
            ClearanceEvidenceV1(
                evidence_id="ev-touch",
                subject="touch_access",
                board_configuration="cfg-synth-enclosure-a",
                applies_to_unit_id="unit-synth-1",
                reference="synthetic-panel-opening",
                unit="mm",
                required_min_mm=10.0,
                actual_mm=12.0,
                measured=True,
                comparison_rule="actual_mm >= required_min_mm and internal_interference is false",
                internal_interference=False,
            ),
            ClearanceEvidenceV1(
                evidence_id="ev-boot",
                subject="boot_button_access",
                board_configuration="cfg-synth-enclosure-a",
                applies_to_unit_id="unit-synth-1",
                reference="synthetic-boot-access",
                unit="mm",
                required_min_mm=6.0,
                actual_mm=8.0,
                measured=True,
                comparison_rule="actual_mm >= required_min_mm and internal_interference is false",
                internal_interference=False,
            ),
        ],
    )
    print(render_text(evaluate_feasibility(req)))


if __name__ == "__main__":
    main()
