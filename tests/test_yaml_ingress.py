"""Exercise the actual CLI YAML ingress, including ambiguous safe-YAML constructs."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

import circuit_ci.cli.app as cli_module
from circuit_ci.cli.app import app

PSU = """design_intent: synthetic
version: test
constraints: {vin_v: 12}
components:
  R1: {part_id: R1, kind: resistor, value: 100, max_power_watts: 0.25}
  R2: {part_id: R2, kind: resistor, value: 1000, max_power_watts: 0.25}
  COUT: {part_id: COUT, kind: capacitor, value: 470uF, max_voltage: 16}
rule_evidence:
  divider: {topology: ideal_unloaded_series_r1_r2_across_vin, source: synthetic}
  output_cap:
    source: synthetic
    dc_voltage_v: 15
"""
OPAMP = """design_intent: synthetic
version: test
components:
  U1: {part_id: U1, kind: opamp, value: OPA1656}
  CDEC: {part_id: CDEC, kind: capacitor, value: 100nF}
rule_evidence:
  opamps:
    U1:
      source: synthetic
      decoupling: connected
      decoupling_capacitors: [CDEC]
      bias_return: present
"""
runner = CliRunner()


def fixture(tmp_path: Path, document: str) -> Path:
    path = tmp_path / "state.yaml"
    path.write_text(document, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("pack", "document", "status"),
    [
        ("psu", PSU, "AUTO_PASS"),
        ("psu", PSU.replace("dc_voltage_v: 15", "dc_voltage_v: 17"), "HARD_FAIL"),
        ("opamp", OPAMP, "AUTO_PASS"),
        ("opamp", OPAMP.replace("bias_return: present", "bias_return: absent"), "HARD_FAIL"),
        (
            "psu",
            PSU.replace("source: synthetic}", "source: &s synthetic}").replace(
                "    source: synthetic", "    source: *s"
            ),
            "AUTO_PASS",
        ),
        (
            "opamp",
            OPAMP.replace(
                "  U1: {", "  U2: {part_id: U2, kind: opamp, value: OPA1656}\n  U1: {"
            ).replace("    U1:", "    U1: &evidence")
            + "    U2: *evidence\n",
            "AUTO_PASS",
        ),
        ("psu", PSU.replace("dc_voltage_v: 15", '"dc_voltage_v": 15'), "AUTO_PASS"),
    ],
)
def test_valid_declarations(tmp_path: Path, pack: str, document: str, status: str) -> None:
    result = runner.invoke(app, [str(fixture(tmp_path, document)), "--pack", pack])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == status


AMBIGUOUS = [
    (
        "opamp",
        OPAMP.replace("bias_return: present", "bias_return: absent\n      bias_return: present"),
    ),
    (
        "opamp",
        OPAMP.replace("bias_return: present", "bias_return: present\n      bias_return: absent"),
    ),
    ("psu", PSU.replace("dc_voltage_v: 15", "dc_voltage_v: 17\n    dc_voltage_v: 15")),
    ("psu", PSU.replace("dc_voltage_v: 15", "dc_voltage_v: 15\n    dc_voltage_v: 17")),
    (
        "psu",
        PSU.replace(
            "  output_cap:", "  output_cap: {source: synthetic, dc_voltage_v: 17}\n  output_cap:"
        ),
    ),
    ("psu", PSU.replace("max_voltage: 16", "max_voltage: 14, max_voltage: 16")),
    ("psu", PSU.replace("dc_voltage_v: 15", "dc_voltage_v: 15\n    dc_voltage_v: 15")),
    ("psu", PSU.replace("dc_voltage_v: 15", 'dc_voltage_v: 17\n    "dc_voltage_v": 15')),
    ("psu", PSU.replace("dc_voltage_v: 15", "&key dc_voltage_v: 17\n    *key: 15")),
    ("psu", PSU.replace("dc_voltage_v: 15", "<<: {dc_voltage_v: 17}\n    dc_voltage_v: 15")),
    ("psu", PSU.replace("dc_voltage_v: 15", "<<: [{dc_voltage_v: 17}, {dc_voltage_v: 15}]")),
    ("psu", PSU.replace("dc_voltage_v: 15", "<<: {dc_voltage_v: 15}")),
    ("psu", PSU.replace("dc_voltage_v: 15", "<<: *cap").replace("output_cap:", "output_cap: &cap")),
    ("psu", PSU + "ignored: [{x: 1, x: 2}]\n"),
    ("psu", PSU + "ignored: &a {x: 1, x: 2}\nignored_alias: *a\n"),
    ("psu", PSU + "ignored: {true: x, 1: y}\n"),
    ("psu", PSU + "ignored: !!pairs [{x: 1}, {x: 2}]\n"),
    ("psu", PSU + "ignored: !!omap [{x: 1}, {x: 2}]\n"),
    ("psu", PSU + "ignored: !!set {x: null, x: null}\n"),
    ("psu", PSU + "ignored: !!python/object/apply:builtins.str [unsafe]\n"),
    ("psu", PSU + "---\nversion: second\n"),
    ("psu", PSU.replace("dc_voltage_v: 15", "dc_voltage_v: 17\n    !!str dc_voltage_v: 15")),
    ("psu", PSU + "rule_evidence: {}\n"),
    ("psu", PSU + "ignored: {\n"),
    ("psu", PSU + "ignored: !!python/name:builtins.str ''\n"),
    ("psu", PSU + "ignored: &bad {x: 1, x: 2, self: *bad}\n"),
    ("psu", PSU.replace("  output_cap:", "  output_cap: &cap") + "ignored: {<<: *cap}\n"),
    ("psu", PSU + "ignored:\n  ? [x, y]\n  : z\n"),
]


@pytest.mark.parametrize(("pack", "document"), AMBIGUOUS)
def test_ambiguous_yaml_is_input_error(tmp_path: Path, pack: str, document: str) -> None:
    result = runner.invoke(app, [str(fixture(tmp_path, document)), "--pack", pack])
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "Error" in result.output


@pytest.mark.parametrize(
    "document",
    [
        PSU.replace("dc_voltage_v: 15", 'dc_voltage_v: "15"'),
        PSU.replace("dc_voltage_v: 15", "dc_voltage_v: 15\n    unexpected: 1"),
        PSU.replace("dc_voltage_v: 15", "dc_voltage_v: true"),
        "",
    ],
)
def test_nested_pydantic_validation_preserved(tmp_path: Path, document: str) -> None:
    result = runner.invoke(app, [str(fixture(tmp_path, document))])
    assert result.exit_code != 0
    assert isinstance(result.exception, ValidationError)
    assert result.stdout == ""


@pytest.mark.parametrize("entrypoint", ["cci", "circuitci"])
@pytest.mark.parametrize(("pack", "document"), AMBIGUOUS[:5] + [AMBIGUOUS[9]])
def test_installed_cli_never_publishes_ambiguous_result(
    tmp_path: Path, entrypoint: str, pack: str, document: str
) -> None:
    path = fixture(tmp_path, document)
    output = tmp_path / "result.json"
    executable = Path(sys.executable).with_name(entrypoint)
    args = [str(executable), str(path), "--pack", pack]
    for extra in ([], ["--out", str(output)]):
        result = subprocess.run([*args, *extra], capture_output=True, text=True, check=False)
        assert result.returncode == 2, result.stderr
        assert result.stdout == ""
        assert not output.exists()
    sentinel = b"existing result must survive"
    output.write_bytes(sentinel)
    result = subprocess.run(
        [*args, "--out", str(output)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert output.read_bytes() == sentinel


MALFORMED_SCALARS = [
    b"!!int not_a_number",
    b"!!float not_a_number",
    b"!!bool perhaps",
    b"!!int ''",
    b"!!float ''",
    b"!!timestamp not-a-date",
    b"!!timestamp 2026-02-31",
    b"!!int '+'",
    b"!!int '_'",
    b"!!float '_'",
    b"!!float 1e-999",
    b"1.0e-999",
    b"!!float '+'",
    b"!!int 0b",
    b"!!int 0x",
    b"!!timestamp 2026-01-01T12:00:00+99:00",
    b"2026-02-31",  # implicitly resolved invalid date
    b"!!float " + b":".join([b"1"] * 180),
    b"&invalid !!bool perhaps",  # referenced by an alias below
]
MALFORMED_BYTES = [
    PSU.encode("utf-8")
    + b"ignored: "
    + scalar
    + b"\n"
    + (b"ignored_alias: *invalid\n" if scalar.startswith(b"&invalid") else b"")
    for scalar in MALFORMED_SCALARS
] + [PSU.encode("utf-8") + b"ignored: \xff\n"]


@pytest.mark.parametrize("entrypoint", ["cci", "circuitci"])
@pytest.mark.parametrize("document", MALFORMED_BYTES)
def test_malformed_scalar_or_encoding_is_controlled_cli_error(
    tmp_path: Path, entrypoint: str, document: bytes
) -> None:
    path = tmp_path / "state.yaml"
    path.write_bytes(document)
    output = tmp_path / "result.json"
    executable = Path(sys.executable).with_name(entrypoint)
    args = [str(executable), str(path), "--pack", "psu"]

    def invoke(extra: list[str]) -> None:
        result = subprocess.run([*args, *extra], capture_output=True, check=False)
        assert result.returncode == 2, result.stderr
        assert result.stdout == b""
        assert b"Traceback" not in result.stderr
        expected = b"valid UTF-8" if b"\xff" in document else b"invalid YAML scalar"
        assert expected in result.stderr

    invoke([])
    invoke(["--out", str(output)])
    assert not output.exists()
    sentinel = b"prior result must survive"
    output.write_bytes(sentinel)
    invoke(["--out", str(output)])
    assert output.read_bytes() == sentinel


@pytest.mark.parametrize(
    ("pack", "document", "status"),
    [
        (
            "psu",
            PSU.replace("vin_v: 12", "vin_v: !!int 12").replace(
                "dc_voltage_v: 15", "dc_voltage_v: !!float 15"
            ),
            "AUTO_PASS",
        ),
        (
            "psu",
            PSU.replace("dc_voltage_v: 15", "dc_voltage_v: !!float 17.0"),
            "HARD_FAIL",
        ),
        (
            "opamp",
            OPAMP + "generated_at: !!timestamp 2026-11-26T12:00:00Z\n",
            "AUTO_PASS",
        ),
        (
            "opamp",
            OPAMP.replace("bias_return: present", "bias_return: absent")
            + "generated_at: !!timestamp 2026-11-26T12:00:00+01:00\n",
            "HARD_FAIL",
        ),
        (
            "psu",
            PSU.replace("vin_v: 12", "vin_v: !!int 0xC").replace(
                "dc_voltage_v: 15", "dc_voltage_v: !!float 1.5e1"
            ),
            "AUTO_PASS",
        ),
    ],
)
def test_valid_explicit_scalar_tags(tmp_path: Path, pack: str, document: str, status: str) -> None:
    path = tmp_path / "state.yaml"
    path.write_bytes(document.encode("utf-8"))
    result = runner.invoke(app, [str(path), "--pack", pack])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == status
    if "generated_at:" in document:
        state = cli_module._load_state(path)
        assert state.generated_at.year == 2026
        assert state.generated_at.tzinfo is not None


def test_valid_tagged_bool_still_fails_strict_electrical_validation(tmp_path: Path) -> None:
    path = tmp_path / "state.yaml"
    path.write_bytes(PSU.replace("dc_voltage_v: 15", "dc_voltage_v: !!bool true").encode())
    result = runner.invoke(app, [str(path)])
    assert isinstance(result.exception, ValidationError)
    assert result.exit_code == 1
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("method", "scalar", "error"),
    [
        ("construct_yaml_int", "!!int 12", IndexError("unexpected index error")),
        ("construct_yaml_float", "!!float 15", RuntimeError("unexpected runtime error")),
        ("construct_yaml_bool", "!!bool true", KeyError("unexpected missing key")),
        ("construct_yaml_timestamp", "!!timestamp 2026-11-26", AttributeError("unexpected")),
    ],
)
def test_unexpected_scalar_constructor_failure_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, scalar: str, error: Exception
) -> None:
    path = tmp_path / "state.yaml"
    path.write_bytes((PSU + f"ignored: {scalar}\n").encode())

    def fail(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(yaml.SafeLoader, method, fail)
    result = runner.invoke(app, [str(path)])
    assert result.exception is error
    assert result.exit_code == 1
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("target", "method", "error"),
    [
        (yaml.SafeLoader, "construct_document", ValueError("internal construction bug")),
        (yaml.SafeLoader, "get_single_node", KeyError("internal composition bug")),
        (cli_module, "_check_yaml_nodes", IndexError("internal node check bug")),
        (cli_module.CircuitState, "model_validate", yaml.YAMLError("internal model bug")),
        (cli_module, "lint_psu", ValueError("internal rule bug")),
        # The reporter no longer opens the destination with Path.write_text.
        # Inject the same unexpected ValueError at the actual persistence
        # boundary, after staging, and retain the exact exception oracle.
        (cli_module.os, "replace", ValueError("internal persistence bug")),
    ],
)
def test_unexpected_non_scalar_failure_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: object, method: str, error: Exception
) -> None:
    path = tmp_path / "state.yaml"
    path.write_bytes(PSU.encode())

    def fail(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(target, method, fail)
    result = runner.invoke(app, [str(path), "--out", str(tmp_path / "result.json")])
    assert result.exception is error
    assert result.exit_code == 1
    assert result.stdout == ""
    assert not (tmp_path / "result.json").exists()
    assert path.read_bytes() == PSU.encode()
    assert set(tmp_path.iterdir()) == {path}


@pytest.mark.parametrize("document", [PSU.encode(), MALFORMED_BYTES[0], MALFORMED_BYTES[2]])
def test_loader_is_disposed_after_scalar_construction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: bytes
) -> None:
    path = tmp_path / "state.yaml"
    path.write_bytes(document)
    disposed = []
    original = yaml.SafeLoader.dispose

    def dispose(loader: yaml.SafeLoader) -> None:
        disposed.append(loader)
        original(loader)

    monkeypatch.setattr(yaml.SafeLoader, "dispose", dispose)
    result = runner.invoke(app, [str(path)])
    assert result.exit_code == (0 if document == PSU.encode() else 2)
    assert len(disposed) == 1


def test_scalar_adapters_do_not_change_global_safe_loader() -> None:
    # PyYAML's original registry must remain untouched.
    with pytest.raises(KeyError):
        yaml.safe_load("!!bool perhaps")


def test_valid_alias_to_unknown_field_is_schema_error(tmp_path: Path) -> None:
    document = PSU.replace("  output_cap:", "  output_cap: &cap") + "ignored_alias: *cap\n"
    result = runner.invoke(app, [str(fixture(tmp_path, document))])
    assert isinstance(result.exception, ValidationError)
    assert result.exception.errors()[0]["type"] == "extra_forbidden"
    assert result.stdout == ""


def test_supported_scalar_tags_at_parser_boundary() -> None:
    # The strict state has no boolean/date-only fields. Test the safe parser
    # independently rather than allowing unrecognized fields through the schema.
    from datetime import date

    loader = cli_module._StateLoader(
        "truth: !!bool TRUE\nfalsehood: !!bool off\nday: !!timestamp 2026-11-26\n"
    )
    try:
        node = loader.get_single_node()
        assert node is not None
        cli_module._check_yaml_nodes(node)
        assert loader.construct_document(node) == {
            "truth": True,
            "falsehood": False,
            "day": date(2026, 11, 26),
        }
    finally:
        loader.dispose()


# The old loader loses the nonzero tail before validation; use a literal
# decimal tail, not a float that the test runner has already rounded.
TINY_BASE60 = "0:0." + "0" * 330 + "1"


@pytest.mark.parametrize("entrypoint", ["cci", "circuitci"])
@pytest.mark.parametrize(
    "lexeme",
    [
        "1.0e-331",
        "-1.0e-331",
        TINY_BASE60,
        "-" + TINY_BASE60,
        "!!float " + TINY_BASE60,
        "!!float -" + TINY_BASE60,
        "!!float -0:-15",
        "!!float +1:+2.0",
        "!!float 0:60.0",
        "!!float 1:2e0",
        "!!int -1:-15",
        "!!int 1:60",
        "!!int --15",
        "!!int 0x+f",
        "!!float ' 15 '",
        "!!float _15",
    ],
)
def test_numeric_lexical_or_underflow_error_before_report(
    tmp_path: Path, entrypoint: str, lexeme: str
) -> None:
    path = fixture(tmp_path, PSU.replace("dc_voltage_v: 15", f"dc_voltage_v: {lexeme}"))
    output = tmp_path / "result.json"
    executable = Path(sys.executable).with_name(entrypoint)
    args = [str(executable), str(path), "--pack", "psu"]
    for extra in ([], ["--out", str(output)]):
        result = subprocess.run([*args, *extra], capture_output=True, check=False)
        assert result.returncode == 2, (lexeme, result.stdout, result.stderr)
        assert result.stdout == b""
        assert b"invalid YAML scalar" in result.stderr
        assert not output.exists()
    output.write_bytes(b"previous report")
    result = subprocess.run([*args, "--out", str(output)], capture_output=True, check=False)
    assert result.returncode == 2 and result.stdout == b""
    assert output.read_bytes() == b"previous report"


@pytest.mark.parametrize(
    ("lexeme", "expected", "status"),
    [
        ("0.0", 0.0, "AUTO_PASS"),
        ("-0.0", 0.0, "AUTO_PASS"),
        ("+0:0.0", 0.0, "AUTO_PASS"),
        ("-0:0.0", 0.0, "AUTO_PASS"),
        ("0:15.0", 15.0, "AUTO_PASS"),
        ("+0:15.0", 15.0, "AUTO_PASS"),
        ("!!float 0:15", 15.0, "AUTO_PASS"),
        ("!!float 15", 15.0, "AUTO_PASS"),
        ("!!float 1.5e1", 15.0, "AUTO_PASS"),
        ("!!int 0xf", 15.0, "AUTO_PASS"),
        ("!!int 0b1111", 15.0, "AUTO_PASS"),
        ("!!int 017", 15.0, "AUTO_PASS"),
        ("1:15", 75.0, "HARD_FAIL"),
        ("1:15.5", 75.5, "HARD_FAIL"),
        ("1:2:3.25", 3723.25, "HARD_FAIL"),
        ("2:5.968559233358270700", 125.96855923335828, "HARD_FAIL"),
        ("0:0." + "0" * 323 + "5", 5e-324, "AUTO_PASS"),
        ("!!float +0:15.0_0", 15.0, "AUTO_PASS"),
    ],
)
def test_numeric_yaml_json_equivalent_identity(
    tmp_path: Path, lexeme: str, expected: float, status: str
) -> None:
    path = fixture(tmp_path, PSU.replace("dc_voltage_v: 15", f"dc_voltage_v: {lexeme}"))
    reference = yaml.safe_load(PSU)
    reference["rule_evidence"]["output_cap"]["dc_voltage_v"] = expected
    json_path = tmp_path / "reference.json"
    json_path.write_text(json.dumps(reference), encoding="utf-8")
    executable = Path(sys.executable).with_name("cci")
    reports = []
    for source in (path, json_path):
        result = subprocess.run([str(executable), str(source)], capture_output=True, check=False)
        assert result.returncode == 0, result.stderr
        reports.append(json.loads(result.stdout))
    assert reports[0]["status"] == reports[1]["status"] == status
    assert reports[0]["audit"]["state_version"] == reports[1]["audit"]["state_version"]


@pytest.mark.parametrize(("lexeme", "value"), [("-0:15.5", -15.5), ("-1:15", -75.0)])
def test_negative_base60_is_valid_only_in_signed_domain(
    tmp_path: Path, lexeme: str, value: float
) -> None:
    signed = fixture(tmp_path, PSU.replace("vin_v: 12", f"vin_v: 12, target_gain_db: {lexeme}"))
    reference = yaml.safe_load(PSU)
    reference["constraints"]["target_gain_db"] = value
    json_path = tmp_path / "reference.json"
    json_path.write_text(json.dumps(reference), encoding="utf-8")
    executable = Path(sys.executable).with_name("cci")
    reports = []
    for source in (signed, json_path):
        result = subprocess.run([str(executable), str(source)], capture_output=True, check=False)
        assert result.returncode == 0, result.stderr
        reports.append(json.loads(result.stdout))
    assert reports[0]["status"] == reports[1]["status"] == "AUTO_PASS"
    assert reports[0]["audit"]["state_version"] == reports[1]["audit"]["state_version"]
    magnitude = fixture(tmp_path, PSU.replace("dc_voltage_v: 15", f"dc_voltage_v: {lexeme}"))
    result = subprocess.run([str(executable), str(magnitude)], capture_output=True, check=False)
    assert result.returncode != 0 and result.stdout == b""


# The director's independently identified positive fixture. Its literal ID
# is the oracle for omitted and explicit nullable-field equivalence.
NULL_PSU = """components:
  COUT:
    kind: capacitor
    max_voltage: 16
    part_id: COUT
    value: 470uF
  R1:
    kind: resistor
    max_power_watts: 0.012
    part_id: R1
    value: 100
  R2:
    kind: resistor
    max_power_watts: 0.25
    part_id: R2
    value: 1000
constraints:
  vin_v: 12
design_intent: director independent ideal divider Ω
rule_evidence:
  divider:
    source: director synthetic fixture
    topology: ideal_unloaded_series_r1_r2_across_vin
  output_cap:
    dc_voltage_v: 15
    source: director synthetic fixture
version: director-label
"""
NULL_PSU_ID = "sha256:v1:d0fdb7e7b4f7617bf06245f71146f2fb9f06211c733b7752a5eb22c10f199ba5"


@pytest.mark.parametrize("entrypoint", ["cci", "circuitci"])
@pytest.mark.parametrize(
    "document",
    [
        NULL_PSU.replace(
            "max_power_watts: 0.012", "max_current: !!null -1\n    max_power_watts: 0.012"
        ),
        NULL_PSU.replace("vin_v: 12", "vin_v: 12\n  max_ripple_mv: !!null -1"),
        NULL_PSU.replace("max_power_watts: 0.012", "max_power_watts: !!null 0.001"),
        NULL_PSU.replace("vin_v: 12", "vin_v: 12\n  max_ripple_mv: !!null nonsense"),
        NULL_PSU.replace(
            "max_power_watts: 0.012", "max_current: &n !!null -1\n    max_power_watts: 0.012"
        ).replace("vin_v: 12", "vin_v: 12\n  max_ripple_mv: *n"),
        NULL_PSU.replace("vin_v: 12", "vin_v: 12\n  max_ripple_mv: !!null ' null '"),
    ],
)
def test_malformed_null_never_publishes_report(
    tmp_path: Path, entrypoint: str, document: str
) -> None:
    path = fixture(tmp_path, document)
    output = tmp_path / "result.json"
    executable = Path(sys.executable).with_name(entrypoint)
    args = [str(executable), str(path), "--pack", "psu"]
    for extra in ([], ["--out", str(output)]):
        result = subprocess.run([*args, *extra], capture_output=True, check=False)
        assert result.returncode == 2, (result.stdout, result.stderr)
        assert result.stdout == b""
        assert b"invalid YAML scalar" in result.stderr
        assert b"Traceback" not in result.stderr
        assert not output.exists()
    output.write_bytes(b"previous report")
    result = subprocess.run([*args, "--out", str(output)], capture_output=True, check=False)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == b""
    assert b"invalid YAML scalar" in result.stderr
    assert b"Traceback" not in result.stderr
    assert output.read_bytes() == b"previous report"


@pytest.mark.parametrize("entrypoint", ["cci", "circuitci"])
@pytest.mark.parametrize(
    "lexeme",
    [
        "~",
        "null",
        "Null",
        "NULL",
        "",
        "!!null ~",
        "!!null null",
        "!!null Null",
        "!!null NULL",
        "!!null",
        "!!null ''",
        '!!null "null"',
    ],
)
def test_valid_null_retains_optional_identity(tmp_path: Path, entrypoint: str, lexeme: str) -> None:
    document = NULL_PSU.replace(
        "max_power_watts: 0.012", f"max_current: {lexeme}\n    max_power_watts: 0.012"
    )
    document = document.replace("vin_v: 12", f"vin_v: 12\n  max_ripple_mv: {lexeme}")
    executable = Path(sys.executable).with_name(entrypoint)
    for state in (NULL_PSU, document):
        result = subprocess.run(
            [str(executable), str(fixture(tmp_path, state))], capture_output=True, check=False
        )
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        assert report["status"] == "AUTO_PASS"
        assert report["audit"]["state_version"] == NULL_PSU_ID


@pytest.mark.parametrize("entrypoint", ["cci", "circuitci"])
def test_null_alias_and_json_equivalence(tmp_path: Path, entrypoint: str) -> None:
    document = NULL_PSU.replace(
        "max_power_watts: 0.012", "max_current: &n !!null null\n    max_power_watts: 0.012"
    ).replace("vin_v: 12", "vin_v: 12\n  max_ripple_mv: *n")
    reference = yaml.safe_load(NULL_PSU)
    reference["components"]["R1"]["max_current"] = None
    reference["constraints"]["max_ripple_mv"] = None
    json_path = tmp_path / "reference.json"
    json_path.write_text(json.dumps(reference), encoding="utf-8")
    executable = Path(sys.executable).with_name(entrypoint)
    for path in (fixture(tmp_path, document), json_path):
        result = subprocess.run([str(executable), str(path)], capture_output=True, check=False)
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        assert report["status"] == "AUTO_PASS"
        assert report["audit"]["state_version"] == NULL_PSU_ID


@pytest.mark.parametrize("entrypoint", ["cci", "circuitci"])
def test_null_validation_preserves_schema_and_opaque_string_contract(
    tmp_path: Path, entrypoint: str
) -> None:
    executable = Path(sys.executable).with_name(entrypoint)
    reference = yaml.safe_load(NULL_PSU)
    reference["components"]["R1"]["max_current"] = -1
    json_path = tmp_path / "negative.json"
    json_path.write_text(json.dumps(reference), encoding="utf-8")
    yaml_path = fixture(
        tmp_path,
        NULL_PSU.replace("max_power_watts: 0.012", "max_current: -1\n    max_power_watts: 0.012"),
    )
    for path in (yaml_path, json_path):
        result = subprocess.run([str(executable), str(path)], capture_output=True, check=False)
        assert result.returncode == 1
        assert result.stdout == b""
        assert b"invalid YAML scalar" not in result.stderr
    scoped_null = NULL_PSU.replace("max_power_watts: 0.012", "max_power_watts: !!null null")
    result = subprocess.run(
        [str(executable), str(fixture(tmp_path, scoped_null))], capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "MISSING_DATA"
    # An opaque string that happens to look like null must remain a string.
    quoted = NULL_PSU.replace("value: 470uF", 'value: "null"')
    tagged = NULL_PSU.replace("value: 470uF", "value: !!str null")
    reports = []
    for document in (quoted, tagged):
        path = fixture(tmp_path, document)
        assert cli_module._load_state(path).components["COUT"].value == "null"
        result = subprocess.run([str(executable), str(path)], capture_output=True, check=False)
        assert result.returncode == 0, result.stderr
        reports.append(json.loads(result.stdout))
    assert reports[0]["status"] == reports[1]["status"] == "AUTO_PASS"
    assert reports[0]["audit"]["state_version"] == reports[1]["audit"]["state_version"]
    assert reports[0]["audit"]["state_version"] != NULL_PSU_ID


def test_null_adapter_does_not_modify_global_safe_loader() -> None:
    assert yaml.safe_load("!!null -1") is None


@pytest.mark.parametrize(("lexeme", "expected_exit"), [("!!null null", 0), ("!!null -1", 2)])
def test_null_constructor_cli_boundary(tmp_path: Path, lexeme: str, expected_exit: int) -> None:
    # Exercise the same ingress in process as well as in the installed
    # executable controls, so the branch-inclusive gate measures this path.
    document = NULL_PSU.replace("vin_v: 12", f"vin_v: 12\n  max_ripple_mv: {lexeme}")
    result = runner.invoke(app, [str(fixture(tmp_path, document))])
    assert result.exit_code == expected_exit, result.output
    if expected_exit == 2:
        assert result.stdout == ""
        assert "invalid YAML scalar" in result.stderr
    else:
        report = json.loads(result.stdout)
        assert report["status"] == "AUTO_PASS"
        assert report["audit"]["state_version"] == NULL_PSU_ID


@pytest.mark.parametrize("escape", [r'"\U00110000"', r'"\UFFFFFFFF"'])
def test_r1_scanner_failure_disposes_local_loader(tmp_path, monkeypatch, escape):
    path = tmp_path / "state.yaml"
    path.write_text(PSU.replace("version: test", "version: " + escape), encoding="utf-8")
    disposed = []
    original = yaml.SafeLoader.dispose

    def dispose(loader):
        disposed.append(loader)
        original(loader)

    monkeypatch.setattr(yaml.SafeLoader, "dispose", dispose)
    result = runner.invoke(app, [str(path)])
    assert len(disposed) == 1
    assert result.exit_code == 2
    assert result.stdout == ""
    # Unadapted upstream loader is not changed.
    with pytest.raises((ValueError, OverflowError)):
        yaml.safe_load(escape)


@pytest.mark.parametrize(
    "error",
    [
        ValueError("chr() arg not in range(0x110000)"),
        OverflowError("Python int too large to convert to C int"),
        ValueError("unrelated scanner bug"),
    ],
)
def test_r1_unrelated_scanner_errors_propagate(tmp_path, monkeypatch, error):
    path = tmp_path / "state.yaml"
    path.write_text(PSU.replace("version: test", 'version: "test"'), encoding="utf-8")

    original_prefix = yaml.SafeLoader.prefix
    injected = []

    def fail(loader, length=1):
        value = original_prefix(loader, length)
        # Inject inside scan_flow_scalar_non_spaces, not during initial
        # document setup or at an unrelated scanner entry point.
        if value == "test":
            injected.append(value)
            raise error
        return value

    monkeypatch.setattr(yaml.SafeLoader, "prefix", fail)
    result = runner.invoke(app, [str(path)])
    assert injected == ["test"]
    assert result.exception is error
    assert result.exit_code == 1
    assert result.stdout == ""
