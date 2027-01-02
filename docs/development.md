# Development and review

## Locked development

For shell/CI acceptance, invoke either installed alias with explicit `--gate`
and capture its immediate exit; a delivered `AUTO_PASS` exits 0 and all other
engineering statuses exit 3. The default reporter retains exit 0 on successful
reporting. Keep independent output validation and per-run fresh report paths;
see [CLI exit mapping](02_cli.md#process-exit-modes).

From the repository root, use uv 0.14.0 with the checked-in lockfile. Python
3.11, 3.13, and 3.14 are the CI compatibility matrix; local development defaults
to Python 3.14 (`.python-version`).

```bash
uv lock --check
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy --explicit-package-bases circuit_ci scripts/check-docs-output.py examples/build_cases/replay.py examples/build_cases/companion/preflight.py examples/build_cases/companion/feasibility.py examples/build_cases/companion/feasibility_example.py
uv run --locked pytest --randomly-seed=42 --cov=circuit_ci --cov-branch --cov-report=term-missing
bash examples/build_cases/check-hosts.sh
uv run --locked python examples/build_cases/replay.py
uv run --locked cci --help
uv run --locked circuitci --help
uv run --locked zensical build --clean
uv run --locked python scripts/check-docs-output.py
uv build
```

For the bounded v2 PSU change slice, the focused regression suite is:

```bash
uv run --locked pytest --randomly-seed=42 tests/test_connectivity.py tests/test_changes.py tests/test_change_cli.py tests/test_yaml_ingress.py tests/test_rating_reports.py tests/test_divider_envelope.py
uv run --locked cci docs/example_state_v2_psu.yaml --pack psu --plan docs/example_plan_v1_psu.yaml
```

The envelope controls include the nominal-pass/interior-overload
counterexample with its executed endpoint-only known-bad control, exact and
adjacent limits, evidence qualification, governing-fact attribution for
qualified versus unqualified rating evidence, legacy-tolerance dispositions
independent of declared bounds, per-resistor isolation, fixed canonical
identity vectors, Hypothesis checks against independent nodal arithmetic, and
extreme rationals rendered/reparsed in a subprocess with a 640-digit
integer-string limit and a hostile decimal context.

These checks supplement, not replace, the complete gate. Keep the v1 example
and replay contract unchanged. Compare independently specified canonical bytes,
nominal exact-rational powers and both complete report bindings. Preserve
independent direct capacitor hard findings alongside incomplete coverage,
indexed validation of malformed typed edits, and lexical escape failures
with unchanged output destinations, including negative controls for
unrelated loader exceptions.

The documentation build uses strict internal Markdown link and anchor
validation. The output check verifies local file targets in generated HTML
`href`, `src`, image/source `srcset`, link `imagesrcset`, and video `poster`
attributes, plus the required published YAML example. It does not fetch external
URLs or validate image descriptor conformance, media decoding, CSS URLs,
JavaScript-generated requests, embedded documents, or custom HTML base URLs.
Use normal project-relative links; review other resource mechanisms explicitly.
Generated pages are in `site/`. Preview locally with
`uv run --locked zensical serve`. Neither link validation nor a successful
Python test establishes electrical correctness.

## Hooks and CI

In a standalone clone, install the existing complete-ref guard and prek hooks
using `uv run --locked python scripts/install-hooks.py`. Do not install
shared hooks from a linked worktree. The full pre-push gate includes the
locked documentation build; the staged pre-commit checks remain lightweight.

The independent PR check `documentation` builds the site without deployment
permissions. Main-only Pages publication uses the `github-pages` deployment
environment. Publication and required-check registration must be verified
separately from the build.

## Local matrix qualification

When qualifying multiple interpreter lanes locally, do not let concurrent uv
processes replace the same `.venv`. Use a separate `UV_PROJECT_ENVIRONMENT` per
lane. Within one checkout, full qualification lanes must run serially, even when
using different `UV_PROJECT_ENVIRONMENT` values, because the managed quality
gate also creates checkout-local artifacts. Concurrent qualification requires
separate isolated checkouts or equivalent complete generated-artifact isolation.
For each lane:

```bash
export UV_PYTHON=3.14.10   # or 3.11.13 / 3.13.12
export UV_PROJECT_ENVIRONMENT=.venv-$UV_PYTHON
uv --version
uv sync --locked --python "$UV_PYTHON"
uv run --locked python scripts/assert-python-version.py "${UV_PYTHON%.*}"
uv run --locked python scripts/check-before-push.py
```

Record the effective uv version, interpreter, exact commit/tree, and lane
receipts. Preserve failed-run receipts; do not treat overlapping-environment
failures as flakes.

## Review contract

For every PR, record the documentation paths inspected, any changes or
evidence-based no-change rationale, verification of CLI/schema examples
against code, the local build result, and the observed PR documentation
check result. A changed interface requires a human audit even when the build
passes. Do not merge or close the owning issue without the documentation audit
and applicable verification gates.

## Privacy and evidence

The site uses system fonts and does not configure analytics or external
comments. Do not include private inventory, credentials, or unpublished
measurement data in public documentation. A software regression test, a
simulation, and a physical measurement are distinct evidence levels. Record
revision, conditions, limitations, and provenance before claiming any of them.
