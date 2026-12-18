from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
from datetime import date
from decimal import Decimal, InvalidOperation
from math import isfinite
from pathlib import Path
from typing import Optional, TextIO

import typer
import yaml
from pydantic import ValidationError
from yaml.constructor import ConstructorError
from yaml.error import Mark
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from yaml.scanner import Scanner, ScannerError

from ..core.changes import ChangePlanError
from ..core.schemas import (
    ChangePlanV1,
    ChangeReport,
    CircuitStateV2,
    LinterResult,
    State,
    StateJsonInputError,
    Status,
    UnsupportedStateVersion,
    load_json_data,
    validate_state,
)
from ..core.schemas import (
    CircuitState as CircuitState,
)
from ..packs.opamp.pack import lint as lint_opamp
from ..packs.psu.pack import lint as lint_psu
from ..packs.psu.pack import verify_change

app = typer.Typer(add_completion=False, help="Circuit-CI (cci): CI/CD for circuits")


def _check_yaml_nodes(root: Node) -> None:
    """Validate composed keys before safe construction can discard declarations."""
    pending = [root]
    seen: set[Node] = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        if isinstance(node, MappingNode):
            if node.tag != "tag:yaml.org,2002:map":
                raise ConstructorError(None, None, "unsupported mapping tag", node.start_mark)
            keys: set[str] = set()
            pairs: list[tuple[Node, Node]] = node.value
            for key, value in pairs:
                if key.tag == "tag:yaml.org,2002:merge":
                    raise ConstructorError(
                        None, None, "YAML merge keys are not supported", key.start_mark
                    )
                if not isinstance(key, ScalarNode) or key.tag != "tag:yaml.org,2002:str":
                    raise ConstructorError(
                        None, None, "mapping keys must be strings", key.start_mark
                    )
                name: str = key.value
                if name in keys:
                    raise ConstructorError(None, None, "duplicate YAML mapping key", key.start_mark)
                keys.add(name)
                pending.append(value)
        elif isinstance(node, SequenceNode):
            if node.tag != "tag:yaml.org,2002:seq":
                raise ConstructorError(None, None, "unsupported sequence tag", node.start_mark)
            items: list[Node] = node.value
            pending.extend(items)


class _StateLoader(yaml.SafeLoader):
    """Local safe-loader constructor registry for CircuitState ingress."""

    def scan_flow_scalar_non_spaces(self, double: bool, start_mark: Mark) -> list[str]:
        # PyYAML 6.0.4 calls chr(code) on a hex escape without a range check.
        # Translate only the observed scanner-origin failures; exceptions from
        # other scanner operations or callers must still propagate.
        try:
            chunks: list[str] = super().scan_flow_scalar_non_spaces(double, start_mark)
        except (ValueError, OverflowError) as error:
            trace = error.__traceback__
            origin = trace.tb_next if trace is not None else None
            expected = (
                type(error) is ValueError and error.args == ("chr() arg not in range(0x110000)",)
            ) or (
                type(error) is OverflowError
                and error.args == ("Python int too large to convert to C int",)
            )
            if (
                not double
                or not expected
                or origin is None
                or origin.tb_next is not None
                or origin.tb_frame.f_code is not Scanner.scan_flow_scalar_non_spaces.__code__
            ):
                raise
            raise ScannerError(
                "while scanning a double-quoted scalar",
                start_mark,
                "Unicode escape is outside the supported code point range",
                self.get_mark(),
            ) from error
        return chunks


def _invalid_scalar(node: ScalarNode) -> ConstructorError:
    return ConstructorError(None, None, f"invalid YAML scalar for {node.tag}", node.start_mark)


# Preserve the YAML 1.1 resolver's numeric forms, with the explicitly
# tagged decimal and base-60 float extensions described in the CLI contract.
# Validate the original scalar before removing separators or applying signs.
_YAML_INT = re.compile(
    r"[+-]?(?:0b_*[01][01_]*|0x_*[0-9a-fA-F][0-9a-fA-F_]*"
    r"|0[0-7_]*|[1-9][0-9_]*(?::[0-5]?[0-9])*)"
)
_YAML_DECIMAL_FLOAT = re.compile(
    r"[+-]?(?:[0-9][0-9_]*(?:\.[0-9_]*)?|\.[0-9][0-9_]*)(?:[eE][+-]?[0-9]+)?"
)
_YAML_BASE60_FLOAT = re.compile(r"[+-]?[0-9][0-9_]*(?::[0-5]?[0-9])+(?:\.[0-9_]*)?")
_YAML_SPECIAL_FLOAT = re.compile(r"(?:[+-]?\.inf|\.nan)", re.IGNORECASE)


def _base60_float(value: str) -> float:
    """Normalize a lexically checked base-60 scalar with one binary64 rounding."""
    text = value.replace("_", "")
    sign = "-" if text.startswith("-") else ""
    integer, _, fraction = text.lstrip("+-").partition(".")
    whole = 0
    for group in integer.split(":"):
        whole = whole * 60 + int(group)
    # The fraction is decimal, not base 60. Keep its digits until the final
    # conversion so the exact nonzero tail cannot vanish during accumulation.
    number = float(f"{sign}{whole}.{fraction}")
    if not isfinite(number):
        raise ValueError("base-60 scalar overflows binary64")
    if number == 0 and (whole != 0 or fraction.strip("0")):
        raise ValueError("nonzero base-60 scalar underflows binary64")
    return number


def _construct_number(loader: yaml.SafeLoader, node: ScalarNode) -> int | float:
    value: str = node.value
    try:
        if node.tag == "tag:yaml.org,2002:int":
            if _YAML_INT.fullmatch(value) is None:
                raise ValueError("invalid integer syntax")
            return loader.construct_yaml_int(node)
        if _YAML_BASE60_FLOAT.fullmatch(value):
            return _base60_float(value)
        if _YAML_SPECIAL_FLOAT.fullmatch(value):
            # Preserve schema-level rejection of non-finite electrical values.
            return loader.construct_yaml_float(node)
        if _YAML_DECIMAL_FLOAT.fullmatch(value) is None:
            raise ValueError("invalid float syntax")
        number = loader.construct_yaml_float(node)
        if not isfinite(number):
            raise ValueError("decimal scalar overflows binary64")
        if number == 0 and Decimal(value.replace("_", "")) != 0:
            raise ValueError("nonzero decimal scalar underflows binary64")
        return number
    except (ValueError, OverflowError, InvalidOperation) as error:
        raise _invalid_scalar(node) from error


def _construct_bool(loader: yaml.SafeLoader, node: ScalarNode) -> bool:
    # Check the actual PyYAML vocabulary rather than catching arbitrary KeyError.
    value: str = node.value
    if value.lower() not in loader.bool_values:
        raise _invalid_scalar(node)
    return loader.construct_yaml_bool(node)


def _construct_null(loader: yaml.SafeLoader, node: ScalarNode) -> None:
    # PyYAML's null constructor discards the scalar text. Check the YAML 1.1
    # null vocabulary before returning None so malformed evidence is not lost.
    value: str = loader.construct_scalar(node)
    if value not in {"~", "null", "Null", "NULL", ""}:
        raise _invalid_scalar(node)


def _construct_timestamp(loader: yaml.SafeLoader, node: ScalarNode) -> date:
    # The upstream constructor dereferences the match without a None check.
    value: str = node.value
    if loader.timestamp_regexp.match(value) is None:
        raise _invalid_scalar(node)
    try:
        return loader.construct_yaml_timestamp(node)
    except ValueError as error:
        # Invalid calendar fields or timezone offset.
        raise _invalid_scalar(node) from error


_StateLoader.add_constructor("tag:yaml.org,2002:int", _construct_number)
_StateLoader.add_constructor("tag:yaml.org,2002:float", _construct_number)
_StateLoader.add_constructor("tag:yaml.org,2002:bool", _construct_bool)
_StateLoader.add_constructor("tag:yaml.org,2002:null", _construct_null)
_StateLoader.add_constructor("tag:yaml.org,2002:timestamp", _construct_timestamp)


def _load_input(path: Path, param_hint: str) -> object:
    try:
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise typer.BadParameter("input must be valid UTF-8", param_hint=param_hint) from error

    except OSError as error:
        raise typer.BadParameter("input must be a readable file", param_hint=param_hint) from error

    if path.suffix.lower() == ".json":
        try:
            return load_json_data(source)
        except StateJsonInputError as error:
            raise typer.BadParameter(str(error), param_hint=param_hint) from error

    try:
        loader = _StateLoader(source)
        try:
            root = loader.get_single_node()
            data: object = None
            if root is not None:
                _check_yaml_nodes(root)
                data = loader.construct_document(root)
        finally:
            loader.dispose()
    except yaml.YAMLError as error:
        raise typer.BadParameter(str(error), param_hint=param_hint) from error
    return data


def _load_state(path: Path) -> State:
    return validate_state(_load_input(path, "state"))


def _load_plan(path: Path) -> ChangePlanV1:
    return ChangePlanV1.model_validate(_load_input(path, "plan"))


def _check_output_destination(out: Path, inputs: tuple[Path, ...]) -> None:
    """Reject input aliases and nonregular destinations without opening them."""
    try:
        destination = out.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(destination.st_mode):
        raise typer.BadParameter("output must not be a symbolic link", param_hint="--out")
    if not stat.S_ISREG(destination.st_mode):
        raise typer.BadParameter("output must be a regular file", param_hint="--out")
    for source in inputs:
        if os.path.samestat(destination, source.stat()):
            raise typer.BadParameter(
                "output must be distinct from the state and plan inputs", param_hint="--out"
            )


def _write_report(out: str, text: str, inputs: tuple[Path, ...]) -> None:
    """Stage a complete report beside its destination before replacing that entry."""
    # Retain directory-only syntax until validation; Path would discard a
    # terminal separator or dot component and could name a different entry.
    parent, name = os.path.split(out)
    if name in {"", ".", ".."}:
        raise typer.BadParameter("output must name a regular file", param_hint="--out")
    temporary: Path | None = None
    try:
        parent = parent or os.curdir
        # Check the raw parent through the filesystem before resolution: an
        # invalid intermediate component must not disappear through "..".
        os.stat(parent)
        # Resolve only the parent, following links before parent steps. tempfile
        # otherwise applies lexical abspath, which can stage in the wrong directory.
        destination = Path(os.path.realpath(parent, strict=True)) / name
        _check_output_destination(destination, inputs)
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=destination.parent, prefix=".cci-", delete=False
            ) as stream:
                temporary = Path(stream.name)
                stream.write(text)
            # Recheck after the complete write; the caller must keep path bindings
            # stable during the invocation. Never open an existing report for writing.
            _check_output_destination(destination, inputs)
            os.replace(temporary, destination)
            temporary = None  # The staged entry has been consumed.
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    except OSError as error:
        typer.echo(f"Cannot write output {out}: {error}", err=True)
        raise typer.Exit(1) from None


def _settle_stream(stream: Optional[TextIO], *, failed: bool) -> bool:
    """Make a stream safe for interpreter shutdown after a delivery failure.

    A stream that just failed is pointed at the null device before its buffer is
    flushed, so the failed bytes are discarded instead of retried during
    shutdown. A healthy stream is only flushed, and a closed stream is skipped by
    shutdown and needs nothing. Returns whether no failing flush remains.
    """
    if stream is None:
        return True
    if not failed:
        try:
            stream.flush()
            return True
        except ValueError:
            return True  # Closed streams are not flushed at shutdown.
        except OSError:
            pass  # Fall through and discard the buffer through a sink.
    try:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), stream.fileno())
        stream.flush()
    except ValueError:
        return True  # Already closed: shutdown skips it.
    except OSError:
        return False
    return True


def _deliver_stdout(text: str) -> None:
    """Deliver a stdout report; absence or an expected I/O failure is fatal."""
    stream = sys.stdout
    reason = "stdout is unavailable"
    if stream is not None:
        try:
            typer.echo(text)
            stream.flush()
            return
        except (OSError, ValueError) as error:
            reason = str(error)
    try:
        typer.echo(f"Cannot deliver stdout report: {reason}", err=True)
        diagnostic_failed = False
    except (OSError, ValueError):
        diagnostic_failed = True  # stderr cannot deliver the diagnostic either.
    # Buffered data on a failed stream may be retried during interpreter
    # shutdown and would override the required exit 1. Settle both streams; if
    # recovery itself fails, terminate without another shutdown flush.
    if not (
        _settle_stream(stream, failed=True) and _settle_stream(sys.stderr, failed=diagnostic_failed)
    ):
        os._exit(1)
    raise typer.Exit(1) from None


def _gate_exit_code(status: object) -> int:
    """Only a typed, supported AUTO_PASS is acceptable to the CLI gate."""
    return 0 if status is Status.AUTO_PASS else 3


@app.command()
def lint(
    state: Path = typer.Argument(
        ..., exists=True, readable=True, dir_okay=False, help="CircuitState YAML or JSON"
    ),
    pack: str = typer.Option("psu", help="Pack: psu | opamp"),
    out: Optional[str] = typer.Option(
        None, metavar="PATH", help="Write JSON result to a distinct file"
    ),
    plan: Optional[Path] = typer.Option(
        None,
        exists=True,
        readable=True,
        dir_okay=False,
        help="Verify an ordered v1 change plan against v2 PSU state",
    ),
    gate: bool = typer.Option(
        False, "--gate", help="Fail closed unless the delivered verdict is AUTO_PASS"
    ),
) -> None:
    """Run deterministic lint checks."""
    st = _load_state(state)
    res: LinterResult | ChangeReport
    if pack not in ("psu", "opamp"):
        raise typer.BadParameter("pack must be one of: psu, opamp")
    if plan is not None:
        if pack != "psu" or not isinstance(st, CircuitStateV2):
            raise typer.BadParameter("plans require v2 state and the PSU pack", param_hint="plan")
        res = verify_change(st, _load_plan(plan))
    elif pack == "psu":
        res = lint_psu(st)
    elif isinstance(st, CircuitStateV2):
        raise typer.BadParameter("v2 state is supported only by the PSU pack", param_hint="state")
    else:
        res = lint_opamp(st)

    payload = json.loads(res.model_dump_json())
    text = json.dumps(payload, indent=2, sort_keys=True)
    if out is not None:
        inputs = (state,) if plan is None else (state, plan)
        _write_report(out, text, inputs)
        _deliver_stdout(f"wrote {out}")
    else:
        _deliver_stdout(text)
    if gate:
        verdict = res.after.result.status if isinstance(res, ChangeReport) else res.status
        raise typer.Exit(code=_gate_exit_code(verdict))


def main() -> None:
    try:
        app()
    except ValidationError:
        typer.echo("Invalid state or plan: schema validation failed", err=True)
        raise SystemExit(1) from None
    except (UnsupportedStateVersion, ChangePlanError) as error:
        typer.echo(f"Invalid state or plan: {error}", err=True)
        raise SystemExit(1) from None
