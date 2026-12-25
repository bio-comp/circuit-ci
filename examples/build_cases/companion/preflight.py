"""Offline engineering preflight for the LAN Lantern USB/Wi-Fi edition.

This is an example-local evaluator of *declared* configuration evidence for one
sanitized build case. It is not a Circuit-CI state schema, a canonical store, a
feasibility engine or a physical acceptance record. Generalization belongs to
Issues #3 and #5; the build case is tracked by Issue #23.

A declaration can only establish that the declared configuration is supported,
contradictory or incomplete. Software checks and physical commissioning are
reported separately and never promote a declaration into measured hardware
performance. A firmware source commit or artifact digest is checked for
syntactic completeness only; it does not prove that either object exists, that
they are related, or that firmware was installed on a device.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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
PowerMode = Literal["ready", "conditional", "blocked"]

FIRMWARE_TARGET = "esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PSRAM=opi"
USB_PREREQUISITE = (
    "Deenergize the hardware for connection changes. Physically verify that both U138 power "
    "and UART leads are detached. Only then follow the documented standalone single-USB-cable "
    "procedure."
)
TOUCH_FOR_MODEL: dict[BoardModel, TouchVariant] = {
    "FNK0104A": "none",
    "FNK0104B": "capacitive",
}
HEX = frozenset("0123456789abcdef")


class _Declaration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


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


def _power_prerequisite(declaration: Declaration) -> tuple[PowerMode, str]:
    """Classify the declared power/connection prerequisite.

    This reads declarations only. It never proves that the hardware is
    deenergized, detached or electrically safe.
    """
    u138 = declaration.u138
    observed = set(declaration.power.observed or [])
    if declaration.edition != "usb-wifi-standalone":
        return "blocked", "the standalone edition is not declared"
    if declaration.power.selected != "usb_only":
        return "blocked", "USB-only power is not declared"
    if u138.power_connected is not False:
        return "blocked", "U138 power is not declared detached"
    if u138.uart_connected is not False:
        return "blocked", "U138 UART is not declared detached"
    if "u138_power" in observed:
        return "blocked", "U138-derived power is declared as an observed source"
    if not observed:
        return "conditional", "the observed USB power source is not yet recorded"
    if observed != {"usb_host"}:
        return "blocked", "the observed power sources are not exactly host USB"
    return "ready", "USB-only power with both U138 leads declared detached"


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

    mode, prerequisite_reason = _power_prerequisite(declaration)

    def powered(step: str) -> str:
        if mode == "ready":
            return step
        if mode == "conditional":
            return f"After recording USB power evidence: {step}"
        return f"Deferred until the power prerequisite is confirmed: {step}"

    if mode == "blocked":
        add(
            "physical.power-prerequisite.blocked",
            "physical",
            "Power and connection prerequisite is unresolved: "
            f"{prerequisite_reason}. Powered hardware checks are not authorized.",
            USB_PREREQUISITE
            + " Unpowered inspection and offline software checks may continue; powered "
            "display, bootloader and touch checks are deferred.",
            details=[
                "Connection changes and connector inspection require the hardware deenergized.",
                "Unpowered inspection of board markings, packaging and connector identity is "
                "allowed.",
                "Offline compilation and host tests are allowed.",
                "After detachment is physically confirmed, the owner may follow the USB bring-up "
                "procedure in firmware/BUILD.md.",
            ],
        )
    elif mode == "conditional":
        add(
            "physical.power-prerequisite.conditional-usb",
            "physical",
            "Both U138 leads are declared detached, but the observed USB power source is not "
            "recorded.",
            USB_PREREQUISITE
            + " Record the observed USB power source from that bring-up; unpowered inspection "
            "and offline software checks may continue, while powered display, bootloader and "
            "touch checks wait for that evidence.",
            details=[
                "The documented single-USB-cable bring-up is how observed power evidence is "
                "obtained.",
                "Unpowered inspection and offline software checks may continue.",
                "Powered display, bootloader and touch checks wait for recorded power evidence.",
            ],
        )
    else:
        add(
            "physical.power-prerequisite.declared",
            "physical",
            "Declared power and connection prerequisite is consistent: USB-only with both U138 "
            "leads declared detached.",
            "Physically verify both U138 leads are detached before powered commissioning. "
            "Deenergize the hardware for connection changes; a declaration does not prove the "
            "hardware is safe or disconnected.",
            details=[
                "A declaration is not a measurement of detachment or electrical safety.",
                "Remaining commissioning stays separate from the configuration verdict.",
            ],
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
            "Return to the standalone USB-only arrangement for this preflight, or use the "
            "separately maintained wired procedure.",
        )

    board = declaration.board
    if board.board_model is None:
        add(
            "board.model.missing",
            "missing_evidence",
            "Board model is not recorded.",
            "Record the board letter from both board faces and the package. "
            + powered("Read the bootloader report."),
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
            "Inspect the touch controller marking and package unpowered. "
            + powered("Run the manufacturer touch demo and record the response."),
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
            "Inspect both board faces and the package unpowered. "
            + powered("Check the touch controller response.")
            + " Stop until the variant is settled.",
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
        if board.board_model == "FNK0104A":
            add(
                "capabilities.touch.unsupported",
                "contradiction",
                "Touch is required, but Freenove designates FNK0104A as the non-touch model.",
                "Use BOOT page changes, or select a touch-capable board after inspection.",
            )
        elif board.touch_variant == "none":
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
                "Keep BOOT page changes as the fallback. "
                + powered("Run the touch demo and record the response."),
            )

    observed_next = (
        "Deenergize the hardware for connection changes. Physically verify that both U138 power "
        "and UART leads are detached. Only then follow the documented single-USB-cable bring-up "
        "and record the observed source."
        if mode == "conditional"
        else "Record the observed source only after both U138 power and UART leads are confirmed "
        "detached."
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
            "Return to the standalone USB-only arrangement for this preflight, or use the "
            "separately maintained wired procedure.",
        )
    if power.observed is None:
        add(
            "power.observed.missing",
            "missing_evidence",
            "The observed power arrangement is not declared.",
            observed_next,
        )
    elif not power.observed:
        add(
            "power.observed.empty",
            "missing_evidence",
            "No observed power source is declared.",
            observed_next,
        )
    else:
        sources = set(power.observed)
        if len(sources) > 1:
            add(
                "power.observed.multiple",
                "contradiction",
                f"Multiple power sources are declared: {', '.join(sorted(sources))}.",
                "Deenergize the hardware, then disconnect all but one source and physically "
                "verify both U138 power and UART leads are detached before any USB connection.",
            )
        if "u138_power" in sources:
            add(
                "power.observed.u138-power",
                "contradiction",
                "U138-derived power is declared in a USB-only preflight.",
                "Deenergize the hardware, disconnect the U138 power lead, and physically verify "
                "both U138 power and UART leads are detached before any USB connection.",
            )
        if "usb_host" not in sources:
            add(
                "power.observed.usb-host-missing",
                "missing_evidence",
                "No host USB power source is declared.",
                observed_next,
            )

    u138 = declaration.u138
    if u138.power_connected is None:
        add(
            "u138.power.unverified",
            "missing_evidence",
            "U138 power connection is unverified.",
            "Deenergize the hardware; inspect and record whether the U138 5 V lead is connected "
            "unpowered. Do not connect a computer until both U138 power and UART leads are "
            "confirmed detached.",
        )
    elif u138.power_connected:
        add(
            "u138.power.attached",
            "contradiction",
            "U138 power is connected in a USB-only configuration.",
            "Deenergize the hardware, detach the U138 power lead, and physically verify both U138 "
            "power and UART leads are detached before connecting a computer.",
        )
    if u138.uart_connected is None:
        add(
            "u138.uart.unverified",
            "missing_evidence",
            "U138 UART connection is unverified.",
            "Deenergize the hardware; inspect and record whether the UART lead is connected "
            "unpowered. Do not connect a computer until both U138 power and UART leads are "
            "confirmed detached.",
        )
    elif u138.uart_connected:
        add(
            "u138.uart.attached",
            "contradiction",
            "U138 UART is connected in a USB-only configuration.",
            "Deenergize the hardware, detach the UART connector, and physically verify both U138 "
            "power and UART leads are detached before connecting a computer.",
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
            (
                "Complete and record these checks before any handoff claim."
                if mode == "ready"
                else "After the physical power/connection prerequisite is confirmed, complete "
                "and record these checks before any handoff claim."
            ),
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


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build one object while rejecting any duplicate decoded key."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ValueError(f"nonstandard JSON constant: {value}")


def _validate_unicode(value: object) -> None:
    """Reject isolated surrogate code points anywhere in decoded JSON."""
    if isinstance(value, str):
        try:
            value.encode("utf-8", "strict")
        except UnicodeEncodeError as error:
            raise ValueError(
                f"isolated Unicode surrogate in declaration string: {error}"
            ) from error
    elif isinstance(value, dict):
        for key, item in value.items():
            _validate_unicode(key)
            _validate_unicode(item)
    elif isinstance(value, list):
        for item in value:
            _validate_unicode(item)


def load_declaration(path: Path) -> Declaration:
    """Parse one declaration without ambiguous JSON and validate it strictly."""
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"declaration is not valid UTF-8: {error}") from error
    try:
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except json.JSONDecodeError as error:
        raise ValueError(f"declaration is not valid JSON: {error}") from error
    except RecursionError as error:
        raise ValueError("declaration is not valid JSON: nesting is too deep") from error
    try:
        _validate_unicode(payload)
        return Declaration.model_validate(payload)
    except RecursionError as error:
        raise ValueError("declaration validation failed: nesting is too deep") from error


def _display_line(value: str) -> str:
    """Escape control and line-breaking characters for one physical report line."""
    out: list[str] = []
    for char in value:
        code = ord(char)
        if char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
            out.append(f"\\x{code:02x}")
        elif code in (0x2028, 0x2029):
            out.append(f"\\u{code:04x}")
        else:
            out.append(char)
    return "".join(out)


def render_text(report: PreflightReport) -> str:
    """Render a deterministic human-readable report."""
    lines = [
        "LAN Lantern standalone preflight",
        f"verdict: {report.verdict}",
        f"software qualification (declared): {report.software_qualification.replace('_', ' ')}",
        "physical acceptance: NOT ESTABLISHED (declarations are not measurements)",
        "",
    ]
    for finding in report.findings:
        lines.append(f"[{finding.kind.upper()}] {finding.code}: {finding.summary}")
        for detail in finding.details:
            lines.append(f"  - {_display_line(detail)}")
        if finding.next_step is not None:
            lines.append(f"  next: {finding.next_step}")
    if report.next_steps:
        lines.extend(["", "Next engineering steps:"])
        lines.extend(f"- {step}" for step in report.next_steps)
    return "\n".join(lines) + "\n"


def _write_all_bytes(stream: object, data: bytes) -> None:
    written = stream.write(data)  # type: ignore[attr-defined]
    if not isinstance(written, int):
        raise OSError("stdout write did not report bytes written")
    if written != len(data):
        raise OSError(f"incomplete stdout write: wrote {written} of {len(data)} bytes")


def _write_all_text(stream: object, text: str) -> None:
    written = stream.write(text)  # type: ignore[attr-defined]
    if not isinstance(written, int):
        raise OSError("stdout write did not report characters written")
    if written != len(text):
        raise OSError(f"incomplete stdout write: wrote {written} of {len(text)} characters")


def _write_stdout(text: str) -> None:
    data = text.encode("utf-8")
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        _write_all_bytes(buffer, data)
        buffer.flush()
        return
    _write_all_text(sys.stdout, text)
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    """Run the preflight as an independent offline command."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("declaration", type=Path, help="sanitized declaration JSON")
    parser.add_argument("--json", action="store_true", dest="as_json", help="emit the report model")
    arguments = parser.parse_args(argv)
    try:
        declaration = load_declaration(arguments.declaration)
    except (OSError, ValueError) as error:
        print(f"invalid declaration: {error}", file=sys.stderr)
        return 2
    report = evaluate(declaration)
    output = report.model_dump_json(indent=2) + "\n" if arguments.as_json else render_text(report)
    try:
        _write_stdout(output)
    except OSError as error:
        print(f"output delivery failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
