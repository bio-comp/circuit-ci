"""Executable reporter controls; use real child processes, no network."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from examples.build_cases import replay


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("missing_data", 0),
        ("unexpected", 1),
        ("bad_json", 2),
        ("wrong_version", 2),
        ("wrong_content_same_label", 2),
        ("wrong_label_same_content", 2),
        ("wrong_pack", 2),
        ("real_psu", 0),
        ("nonzero", 2),
        ("absent", 2),
    ],
)
def test_replay_reporter_contract(
    mode: str, expected: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reporter = tmp_path / "cci-fixture"
    if mode == "absent":
        monkeypatch.setattr(replay.shutil, "which", lambda _: None)
    else:
        reporter.write_text(
            f"#!{sys.executable}\n"
            "import json, subprocess, sys, tempfile\n"
            "from pathlib import Path\n"
            "from circuit_ci.core.schemas import CircuitState\n"
            "from circuit_ci.core.identity import state_identity\n"
            f"mode = {mode!r}\n"
            "state = json.load(open(sys.argv[1]))\n"
            "assert sys.argv[2:] == ['--pack', 'psu']\n"
            "if mode == 'nonzero': sys.exit(7)\n"
            "if mode == 'bad_json': print('not JSON'); sys.exit(0)\n"
            "if mode in ('wrong_pack', 'real_psu'):\n"
            "    reporter = Path(sys.executable).with_name('cci')\n"
            "    pack = 'opamp' if mode == 'wrong_pack' else 'psu'\n"
            "    sys.exit(subprocess.run([str(reporter), sys.argv[1], '--pack', pack]).returncode)\n"
            "status = 'AUTO_PASS' if mode == 'unexpected' else 'MISSING_DATA'\n"
            "if mode == 'wrong_content_same_label':\n"
            "    state['missing_prerequisites'] = ['different evidence gap']\n"
            "    with tempfile.TemporaryDirectory() as d:\n"
            "        path = Path(d) / 'wrong.json'\n"
            "        path.write_text(json.dumps(state))\n"
            "        reporter = Path(sys.executable).with_name('cci')\n"
            "        sys.exit(subprocess.run([str(reporter), str(path), '--pack', 'psu']).returncode)\n"
            "version = state_identity(CircuitState.model_validate(state))\n"
            "if mode == 'wrong_version': version = 'sha256:v1:' + '0'*64\n"
            "label = 'wrong-label' if mode == 'wrong_label_same_content' else state['version']\n"
            "print(json.dumps(dict(status=status, findings=[], audit=dict("
            "state_version=version, caller_version=label, pack_id='electronics_psu', pack_version='0.0.2'))))\n",
            encoding="utf-8",
        )
        reporter.chmod(0o700)
        monkeypatch.setattr(replay.shutil, "which", lambda _: str(reporter))
    assert replay.main() == expected
