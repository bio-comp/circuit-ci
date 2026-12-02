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
            "import json, sys\n"
            f"mode = {mode!r}\n"
            "state = json.load(open(sys.argv[1]))\n"
            "assert sys.argv[2:] == ['--pack', 'psu']\n"
            "if mode == 'nonzero': sys.exit(7)\n"
            "if mode == 'bad_json': print('not JSON'); sys.exit(0)\n"
            "status = 'AUTO_PASS' if mode == 'unexpected' else 'MISSING_DATA'\n"
            "version = 'wrong-input' if mode == 'wrong_version' else state['version']\n"
            "print(json.dumps(dict(status=status, findings=[], audit=dict("
            "state_version=version, pack_id='psu', pack_version='fixture'))))\n",
            encoding="utf-8",
        )
        reporter.chmod(0o700)
        monkeypatch.setattr(replay.shutil, "which", lambda _: str(reporter))
    assert replay.main() == expected
