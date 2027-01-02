# Circuit-CI

**Circuit-CI** is an early experimental software foundation for evidence-driven
electronics feasibility and verification. It preserves the original design:
typed `CircuitState`, rule packs, findings, an audit record, and the `cci` CLI.

**NOT DESIGN-QUALIFIED.** The PSU and op-amp packs now require explicit,
scoped caller-supplied evidence; unsupported or incomplete checks return
`MISSING_DATA`. Confirmed violations within supported declared conditions
take precedence over missing evidence. `AUTO_PASS` means only that all
mandatory checks in the selected experimental pack completed without findings,
not that a circuit is safe or functional. See the
[rule evidence contract](docs/01_architecture.md) and
[rule safety issue #2](https://github.com/bio-comp/circuit-ci/issues/2).
Both packs explicitly reject any non-None legacy `ProposedChange`. The bounded v2 PSU profile supports typed connectivity and atomic R1/R2 value and terminal edits via `verify_change` or `--plan`. See
[contract issue #3](https://github.com/bio-comp/circuit-ci/issues/3).

## Implemented today

- Strict v1 circuit-state ingress, bounded migration of versionless inputs,
  timezone-aware audit timestamps and a deterministic content identity
- Opt-in v2 PSU state, validated pin/net connectivity and a separate content identity
- Closed v1 change plans, explicit edit records and separately bound before/after evaluations
- A strict bounded divider operating-envelope request bound to the v2 state
  identity, with exact rational maxima, limits and signed margins,
  declared-versus-qualified report state and scoped provenance (library API
  only; the CLI remains nominal)
- Offline, provider-neutral sourcing-evidence evaluation (library API only):
  exact part and orderable-variant identity, document and specification
  applicability, preserved search coverage, freshness, lifecycle, quantity,
  dated delivery and integer landed cost, plus deterministic inventory-gap
  allocation. Positive results are conditional fixture qualification only
  (invented synthetic data or frozen historical declarations);
  `live_procurement_qualified` is always false.
- A bounded, library-only DigiKey Product Information V4 adapter for uncovered
  inventory requirements: two-legged OAuth, exact-MPN discovery through
  `ProductPricing`, independent cut-tape SKU confirmation through
  `ProductDetails`, and normalized supplier observations with exact `Decimal`
  price tiers (US/en/USD only).
- Experimental PSU and op-amp rule packs (not physically qualified)
- Typer `cci` and `circuitci` CLI entry points
- Four legacy examples plus deterministic conditional-rule regressions

**Not implemented:** general connectivity-aware analysis, architecture-feasibility
qualification, arbitrary edit application, DigiKey integration into the CLI or
feasibility evaluation, KiCad Happy integration, SPICE execution,
measurement-plan generation/execution, physical measurement, production
telemetry, or source-backed safety approval.

## DigiKey product-information adapter (library only)

`circuit_ci.providers.digikey` resolves one uncovered inventory requirement
against DigiKey Product Information V4 using two-legged OAuth and at most two
product reads: `ProductPricing` for exact-MPN discovery and `ProductDetails`
for independent confirmation of the returned cut-tape SKU. Only US/en/USD
cut-tape evidence is supported. It is deliberately separate from the offline
7A evaluator: `DigikeyObservationV1` is never a `SearchObservationV1`, is never
`SYNTHETIC_DIRECT`, and always states `live_procurement_qualified = false` and
`physical_fit = UNVERIFIED`.

Live access is an explicit Boolean constructor opt-in; ordinary construction
performs no network access, and tests inject `httpx2.MockTransport` and are
labeled `MOCK`. Credentials come from `CCI_DIGIKEY_*` settings (no implicit `.env`) or an
explicitly invoked macOS Keychain loader that is never consulted on import, and
every credential is held as a secret value. Requests are refused while
wire-level HTTP logging is enabled, and observed quota exhaustion is latched
for the client's lifetime (including 429 close-failure cases); only documented
numeric quota fields are preserved and received response status is retained in
normalized failure observations.
Returned applied filters are preserved separately from requested ones: omitted
false-valued filters stay unknown, and an unavailable tariff filter is never
presented as a qualified exclusion. A historical SKU found in `OtherNames` is
explanatory only and never becomes the current orderable SKU. Delivery dates,
shipping, tax and landed cost remain unknown, as do datasheet content and
physical compatibility.

The 7C.2 library-only `resolve_inventory_gaps` composition accepts a
`DigikeyInventorySourcingRequestV1` of declared requirements, physical-unit
records and per-requirement `DigikeySourcingIntentV1`. It allocates with the
existing inventory allocator before any supplier work and retains the complete
batch and sorted gaps in a `DigikeyInventorySourcingReportV1`. It supports
only MOCK and OFFLINE execution with an optional caller-owned client, bounds
eligible positive gaps to two, and stops further dispatch after terminal
authentication/authorization refusal. No client is created, credentials loaded
or supply reserved by the composition. Use the report's own
`model_validate_json()` for lossless nested observation Decimal decoding.
See [the composition contract](docs/01_architecture.md#inventory-to-observation-composition-7c2).
Observations are not pooled supplier stock, current offers, physical revision
evidence or build readiness.

Its tests are synthetic implementation qualification. The separately executed
7B production pilot is not repeated or established here, and this Python
implementation is not live-qualified.

**CLI reporter versus gate:** without `--gate`, both entry points preserve
exit 0 after successfully delivering any valid engineering result, including
`HARD_FAIL`. Opt in with `--gate` for fail-closed shell consumption: only
`AUTO_PASS` returns 0; all other supported verdicts return 3 after successful
report delivery. Paired reports use `after.result.status`, not the before-state.
Usage/input errors retain exit 2 and controlled execution/delivery failures
retain exit 1. Neither mode certifies physical safety. Capture the actual
process exit and use a fresh report path per run; old output can survive failed
delivery. An absent stdout stream, or an expected stdout write/flush failure
(including closed pipes), exits 1; already emitted bytes may be incomplete and
must be discarded by consumers. Intentional redirection to a functioning
destination such as the null device remains supported.
See [the complete CLI exit matrix](docs/02_cli.md#process-exit-modes) and
[issue #12](https://github.com/bio-comp/circuit-ci/issues/12).
The optional `--out` destination must name a distinct file, not a
directory-only spelling or final symbolic link; reports are staged in the
filesystem-resolved parent directory and atomically replaced. Output
failures return nonzero without a success receipt. See the [output-file contract](docs/02_cli.md#output-file-contract).
Invalid or ambiguous YAML is rejected before rule evaluation; no result is
written. Mapping keys must be unique strings and YAML merge keys are
unsupported. See the [CLI YAML input contract](docs/02_cli.md#yaml-input-contract)
for alias handling and rejected constructs. The input `version` is an opaque caller
label; reports now expose a derived `audit.state_version` and separate
`audit.caller_version`. See the [v1 identity contract](docs/01_architecture.md#state-ingress-and-content-identity-v1) and [v2 identity and edit contracts](docs/01_architecture.md#typed-connectivity-and-identity-v2).

The original `staging` and `telemetry` files are placeholders.

## Reproducible development

Use [uv](https://docs.astral.sh/uv/) 0.14.0; Poetry and pip-based project
workflows are not used. The supported runtime compatibility floor remains
Python `>=3.11`; local development defaults to Python `3.14` (`.python-version`).
CI verifies the Python 3.11, 3.13, and 3.14 lanes.

```bash
uv sync --locked
uv run --locked cci --help
uv run --locked circuitci --help
uv run --locked cci docs/example_state_psu.yaml --pack psu
uv run --locked cci docs/example_state_v2_psu.yaml --pack psu --plan docs/example_plan_v1_psu.yaml
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy --explicit-package-bases circuit_ci scripts/check-docs-output.py examples/build_cases/replay.py examples/build_cases/companion/preflight.py examples/build_cases/companion/feasibility.py examples/build_cases/companion/feasibility_example.py
uv run --locked pytest --randomly-seed=42
uv run --locked pytest --randomly-seed=42 --cov=circuit_ci --cov-branch --cov-report=term-missing
bash examples/build_cases/check-hosts.sh
uv run --locked python examples/build_cases/replay.py
uv run --locked zensical build --clean
uv run --locked python scripts/check-docs-output.py
uv build
```

`uv.lock` is committed. The branch-coverage gate is 85% and is enforced in CI
across Python 3.11, 3.13, and 3.14. The inherited two-test baseline covered 74%;
do not lower the gate to conceal failures.

For fast pre-commit and full pre-push checks in a **standalone clone with its
own Git hook directory**, run:

```bash
uv run --locked prek validate-config .pre-commit-config.yaml
uv run --locked python scripts/install-hooks.py
```

This installs **prek** as the single hook manager and a small complete-ref
validator through prek's supported `pre-push.legacy` hook interface. Its
installation refuses linked worktrees (whose hook directory is shared) and
refuses to overwrite any existing unrelated legacy hook. Running `prek
install` **alone is insufficient**: the full pre-push gate fails closed if
the ref-set guard is missing. The guard accepts only a clean current-HEAD
single branch push; tags, deletions, additional refs and non-HEAD sources
are rejected, not silently skipped. For outgoing commits that require checking, prek then runs the full local
Ruff/mypy/pytest/coverage/documentation/packaging gate (strict mypy targets Python 3.14). Prek can skip that full stage when
Git recognizes all commits as already present on the remote; the legacy guard
still independently validates the complete ref set and clean worktree.
Hooks can be bypassed and are not a security boundary; GitHub CI independently
runs the quality gates.

The CI matrix sets `UV_PYTHON` for every uv operation and asserts the
**actual** interpreter rather than trusting the matrix job label.

## Documentation

Build the maintained Zensical site locally with
`uv run --locked zensical build --clean` (output: `site/`).
See [documentation home](docs/index.md) and the
[development and review contract](docs/development.md). The intended public
site is https://bio-comp.github.io/circuit-ci/. The output checker rejects
missing local file targets and a missing or changed published YAML example;
a successful local build is not evidence of public deployment.

## Engineering roadmap

GitHub [SX-001 issues](https://github.com/bio-comp/circuit-ci/issues)
track electrical rule repairs, typed state/proposed changes, explicitly
non-exporting Logfire diagnostics, hardware feasibility, DDR4 SO-DIMM
acceptance, and integrations. Prefer version-qualified KiCad Happy and
existing EDA tools over duplicating their circuit analysis. The statuses
`HARD_FAIL`, `MISSING_DATA`, `CONFLICT_REQUIRES_REVIEW`, and `AUTO_PASS`
are **legacy software outputs**, not stages of engineering qualification.

## Research inputs

For consequential Electronics Lab work, resolve the exact live Drive objects
from the authorized private Project configuration. Read
`PROJECT_CANONICAL_FILES.md` and the registered `SOURCE_INDEX.md` before
selecting sources. Read the registered `electronics_lab_setup.md` when
ownership or capability matters, then the registered build document when relevant.
Use the source index's applicability rules and access routes. The
[offline research coverage command](docs/03_benchmarks.md#research-coverage-command)
checks a closed projection of mandatory claim/source pairs against an
independently supplied policy and collector log. The live applicability ledger
(REQUIRED, SUPPLEMENTARY, NOT APPLICABLE) is a source floor, not a whitelist.
Preserve supplementary evidence outside the closed manifest for engineering
review. COVERAGE_MET establishes packet coverage and consistency under the
trusted policy and receipt-channel assumptions, not authenticated retrieval,
complete research, semantic support, conflict resolution or physical qualification.
