"""Offline engineering preflight for the LAN Lantern USB/Wi-Fi edition.

This is an example-local evaluator of *declared* configuration evidence for one
sanitized build case. It is not a Circuit-CI state schema, a canonical store, a
feasibility engine or a physical acceptance record. Generalization belongs to
Issues #3 and #5; the build case is tracked by Issue #23.

A declaration can only establish that the declared configuration is supported,
contradictory or incomplete. Software checks and physical commissioning are
reported separately and never promote a declaration into measured hardware
performance.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

BoardModel = Literal["FNK0104A", "FNK0104B"]
TouchVariant = Literal["capacitive", "none", "unknown"]
Control = Literal["touch", "boot_button"]
PowerArrangement = Literal["usb_only", "u138_poe"]
PowerSource = Literal["usb_host", "u138_power"]
Verdict = Literal[
    "SUPPORTED_DECLARED_CONFIGURATION",
    "CONTRADICTORY_CONFIGURATION",
    "MISSING_EVIDENCE",
]
SoftwareQualification = Literal["passed", "failed", "incomplete", "not_declared"]
FindingKind = Literal["contradiction", "missing_evidence", "software", "physical"]

FIRMWARE_TARGET = "esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PSRAM=opi"
TOUCH_FOR_MODEL: dict[BoardModel, TouchVariant] = {
    "FNK0104A": "none",
    "FNK0104B": "capacitive",
}
HEX = frozenset("0123456789abcdef")


class _Declaration(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BoardDeclaration(_Declaration):
    board_model: BoardModel | None = None
    pcb_revision: str | None = None
    touch_variant: TouchVariant = "unknown"


class CapabilityDeclaration(_Declaration):
    display: bool | None = None
    page_controls: list[Control] | None = None


class PowerDeclaration(_Declaration):
    selected: PowerArrangement | None = None
    observed: list[PowerSource] | None = None


class U138Declaration(_Declaration):
    power_connected: bool | None = None
    uart_connected: bool | None = None


class FirmwareDeclaration(_Declaration):
    target: str | None = None
    source_commit: str | None = None
    artifact_sha256: str | None = None


class PhysicalCommissioning(_Declaration):
    remaining: list[str] | None = None


class SoftwareChecks(_Declaration):
    host_tests: bool | None = None
    target_compile: bool | None = None
    replay: bool | None = None


class Declaration(_Declaration):
    edition: Literal["usb-wifi-standalone", "wired"] | None = None
    board: BoardDeclaration = Field(default_factory=BoardDeclaration)
    capabilities: CapabilityDeclaration = Field(default_factory=CapabilityDeclaration)
    power: PowerDeclaration = Field(default_factory=PowerDeclaration)
    u138: U138Declaration = Field(default_factory=U138Declaration)
    firmware: FirmwareDeclaration = Field(default_factory=FirmwareDeclaration)
    physical: PhysicalCommissioning = Field(default_factory=PhysicalCommissioning)
    software: SoftwareChecks = Field(default_factory=SoftwareChecks)


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    code: str
    kind: FindingKind
    summary: str
    next_step: str | None = None
    details: list[str] = Field(default_factory=list)


class PreflightReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    verdict: Verdict
    software_qualification: SoftwareQualification
    physical_acceptance: Literal["NOT_ESTABLISHED"] = "NOT_ESTABLISHED"
    findings: list[Finding]
    next_steps: list[str]


def _present(value: str | None) -> bool:
    return value is not None and bool(value.strip())


def _hex(value: str, length: int) -> bool:
    return len(value) == length and set(value) <= HEX


def evaluate(declaration: Declaration) -> PreflightReport:
    """Evaluate one declared standalone configuration.

    Contradictions outrank missing evidence, which outranks support. Physical
    and software declarations are reported but never affect the verdict.
    """
    findings: list[Finding] = []

    def add(
        code: str,
        kind: FindingKind,
        summary: str,
        next_step: str | None = None,
        details: list[str] | None = None,
    ) -> None:
        findings.append(
            Finding(
                code=code,
                kind=kind,
                summary=summary,
                next_step=next_step,
                details=details or [],
            )
        )

    if declaration.edition is None:
        add(
            "edition.missing",
            "missing_evidence",
            "The preflight edition is not declared.",
            "Declare edition usb-wifi-standalone for this preflight.",
        )
    elif declaration.edition != "usb-wifi-standalone":
        add(
            "edition.not-standalone",
            "contradiction",
            f"Declared edition {declaration.edition!r} is not the standalone USB/Wi-Fi edition.",
            "Run the wired commissioning procedure; this preflight does not qualify it.",
        )

    board = declaration.board
    if board.board_model is None:
        add(
            "board.model.missing",
            "missing_evidence",
            "Board model is not recorded.",
            "Record the board letter from both board faces, the package and the bootloader report.",
        )
    if not _present(board.pcb_revision):
        add(
            "board.revision.missing",
            "missing_evidence",
            "Board PCB revision is not recorded.",
            "Record the PCB revision; a drawing revision is not the delivered board revision.",
        )
    if board.touch_variant == "unknown":
        add(
            "board.touch.unverified",
            "missing_evidence",
            "Touch variant is unverified.",
            "Run the manufacturer display and touch demo and record the controller response.",
        )
    elif (
        board.board_model is not None and TOUCH_FOR_MODEL[board.board_model] != board.touch_variant
    ):
        add(
            "board.variant.mismatch",
            "contradiction",
            f"Board {board.board_model} is declared with touch variant "
            f"{board.touch_variant!r}, but Freenove designates "
            f"{TOUCH_FOR_MODEL[board.board_model]!r} for that model.",
            "Inspect both board faces, the package and the touch controller; stop until settled.",
        )

    capabilities = declaration.capabilities
    if capabilities.display is None:
        add(
            "capabilities.display.missing",
            "missing_evidence",
            "Required display capability is not declared.",
            "Declare whether the standalone interface requires the display.",
        )
    elif not capabilities.display:
        add(
            "capabilities.display.unsupported",
            "contradiction",
            "The standalone Lantern interface renders pages, but display capability is "
            "declared unnecessary.",
            "Select the display configuration, or a different firmware and edition.",
        )
    if capabilities.page_controls is None:
        add(
            "capabilities.page-controls.missing",
            "missing_evidence",
            "Required page controls are not declared.",
            "Declare at least one of touch or boot_button.",
        )
    elif not capabilities.page_controls:
        add(
            "capabilities.page-controls.none",
            "contradiction",
            "No page control is declared.",
            "Require touch or the BOOT button.",
        )
    elif "touch" in capabilities.page_controls:
        if board.touch_variant == "none":
            add(
                "capabilities.touch.unsupported",
                "contradiction",
                "Touch is required, but the declared board has no touch variant.",
                "Use BOOT page changes, or select a touch-capable board after inspection.",
            )
        elif board.touch_variant == "unknown":
            add(
                "capabilities.touch.unverified",
                "missing_evidence",
                "Touch is required, but the touch variant is unverified.",
                "Keep BOOT page changes as the fallback until the touch demo succeeds.",
            )

    power = declaration.power
    if power.selected is None:
        add(
            "power.selected.missing",
            "missing_evidence",
            "Selected power arrangement is not declared.",
            "Declare the selected arrangement; this edition requires usb_only.",
        )
    elif power.selected != "usb_only":
        add(
            "power.selected.not-standalone",
            "contradiction",
            f"Selected power arrangement {power.selected!r} is not USB-only.",
            "Use the standalone USB/Wi-Fi edition, or a wired commissioning procedure.",
        )
    if power.observed is None:
        add(
            "power.observed.missing",
            "missing_evidence",
            "The observed power arrangement is not declared.",
            "Record which source actually powers the board.",
        )
    elif not power.observed:
        add(
            "power.observed.empty",
            "missing_evidence",
            "No observed power source is declared.",
            "Record which source actually powers the board.",
        )
    else:
        sources = set(power.observed)
        if len(sources) > 1:
            add(
                "power.observed.multiple",
                "contradiction",
                f"Multiple power sources are declared: {', '.join(sorted(sources))}.",
                "Disconnect all but one source before any PC connection.",
            )
        if "u138_power" in sources:
            add(
                "power.observed.u138-power",
                "contradiction",
                "U138-derived power is declared in a USB-only preflight.",
                "Disconnect the U138 power lead and use one direct USB cable.",
            )
        if "usb_host" not in sources:
            add(
                "power.observed.usb-host-missing",
                "missing_evidence",
                "No host USB power source is declared.",
                "Record the direct USB power connection.",
            )

    u138 = declaration.u138
    if u138.power_connected is None:
        add(
            "u138.power.unverified",
            "missing_evidence",
            "U138 power connection is unverified.",
            "Inspect and record whether the U138 5 V lead is connected.",
        )
    elif u138.power_connected:
        add(
            "u138.power.attached",
            "contradiction",
            "U138 power is connected in a USB-only configuration.",
            "Disconnect the U138-derived USB power lead before connecting a computer.",
        )
    if u138.uart_connected is None:
        add(
            "u138.uart.unverified",
            "missing_evidence",
            "U138 UART connection is unverified.",
            "Inspect and record whether the UART lead is connected.",
        )
    elif u138.uart_connected:
        add(
            "u138.uart.attached",
            "contradiction",
            "U138 UART is connected in a USB-only configuration.",
            "Detach the UART connector before connecting a computer.",
        )

    firmware = declaration.firmware
    target = firmware.target.strip() if firmware.target is not None else ""
    if not target:
        add(
            "firmware.target.missing",
            "missing_evidence",
            "Firmware target is not declared.",
            f"Declare the applicable target: {FIRMWARE_TARGET}.",
        )
    elif target != FIRMWARE_TARGET:
        add(
            "firmware.target.mismatch",
            "contradiction",
            f"Declared firmware target {target!r} is not the applicable S3 display target.",
            f"Use {FIRMWARE_TARGET}.",
        )
    source = firmware.source_commit.strip() if firmware.source_commit is not None else ""
    artifact = firmware.artifact_sha256.strip() if firmware.artifact_sha256 is not None else ""
    if not source:
        add(
            "firmware.provenance.missing",
            "missing_evidence",
            "Firmware source provenance is not declared.",
            "Record the exact source commit that produced the target build.",
        )
    elif not _hex(source, 40):
        add(
            "firmware.provenance.unusable",
            "missing_evidence",
            "Declared source commit is not a 40-character lowercase hexadecimal object ID.",
            "Re-record the exact source commit.",
        )
    if artifact and not _hex(artifact, 64):
        add(
            "firmware.provenance.unusable-artifact",
            "missing_evidence",
            "Declared artifact digest is not a 64-character lowercase SHA-256 value.",
            "Re-record the application artifact digest, or omit it.",
        )

    physical = declaration.physical
    if physical.remaining is None:
        add(
            "physical.commissioning.not-declared",
            "physical",
            "Remaining physical commissioning is not declared.",
            "Record the remaining physical checks; this preflight cannot establish them.",
        )
    elif physical.remaining:
        add(
            "physical.commissioning.outstanding",
            "physical",
            f"{len(physical.remaining)} physical commissioning item(s) remain outstanding.",
            "Complete and record these checks before any handoff claim.",
            details=list(physical.remaining),
        )
    else:
        add(
            "physical.commissioning.none-declared",
            "physical",
            "No remaining physical commissioning is declared; an empty list is not a measurement.",
            "Keep physical acceptance in a separate owner-recorded procedure.",
        )

    software = declaration.software
    results = [software.host_tests, software.target_compile, software.replay]
    qualification: SoftwareQualification
    if all(result is None for result in results):
        qualification = "not_declared"
        add(
            "software.checks.not-declared",
            "software",
            "Software check results are not declared.",
            "Run the host suite, target compile and replay, then record their results.",
        )
    elif any(result is False for result in results):
        qualification = "failed"
        add(
            "software.checks.failed",
            "software",
            "At least one declared software check failed.",
            "Fix the failing software check before claiming software qualification.",
        )
    elif any(result is None for result in results):
        qualification = "incomplete"
        add(
            "software.checks.incomplete",
            "software",
            "Some software check results are not declared.",
            "Record every software check result.",
        )
    else:
        qualification = "passed"
        add(
            "software.checks.passed",
            "software",
            "Declared software checks passed; this is software qualification only, not "
            "hardware acceptance.",
            "Keep physical commissioning and acceptance separate from software results.",
        )

    kinds = {finding.kind for finding in findings}
    verdict: Verdict
    if "contradiction" in kinds:
        verdict = "CONTRADICTORY_CONFIGURATION"
    elif "missing_evidence" in kinds:
        verdict = "MISSING_EVIDENCE"
    else:
        verdict = "SUPPORTED_DECLARED_CONFIGURATION"

    next_steps: list[str] = []
    for finding in findings:
        if finding.next_step is not None and finding.next_step not in next_steps:
            next_steps.append(finding.next_step)

    return PreflightReport(
        verdict=verdict,
        software_qualification=qualification,
        findings=findings,
        next_steps=next_steps,
    )


def load_declaration(path: Path) -> Declaration:
    """Parse and validate one declaration document."""
    return Declaration.model_validate_json(path.read_bytes())


def render_text(report: PreflightReport) -> str:
    """Render a deterministic human-readable report."""
    lines = [
        "LAN Lantern standalone preflight",
        f"verdict: {report.verdict}",
        f"software qualification: {report.software_qualification.replace('_', ' ')}",
        "physical acceptance: NOT ESTABLISHED (declarations are not measurements)",
        "",
    ]
    for finding in report.findings:
        lines.append(f"[{finding.kind.upper()}] {finding.code}: {finding.summary}")
        for detail in finding.details:
            lines.append(f"  - {detail}")
        if finding.next_step is not None:
            lines.append(f"  next: {finding.next_step}")
    if report.next_steps:
        lines.extend(["", "Next engineering steps:"])
        lines.extend(f"- {step}" for step in report.next_steps)
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Run the preflight as an independent offline command."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("declaration", type=Path, help="sanitized declaration JSON")
    parser.add_argument("--json", action="store_true", dest="as_json", help="emit the report model")
    arguments = parser.parse_args(argv)
    try:
        declaration = load_declaration(arguments.declaration)
    except (OSError, ValidationError) as error:
        print(f"invalid declaration: {error}", file=sys.stderr)
        return 2
    report = evaluate(declaration)
    if arguments.as_json:
        print(report.model_dump_json(indent=2))
    else:
        print(render_text(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
