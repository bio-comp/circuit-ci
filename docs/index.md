# Circuit-CI

**Experimental software — not design-qualified.** Circuit-CI aims to support
evidence-driven electronics engineering. Current rule-pack results cannot
establish electrical safety or functional correctness.

## What is available

The current foundation provides strict versioned circuit-state ingress, derived
state content identity and result models,
experimental PSU and op-amp rule packs, the `cci` and `circuitci` JSON
reporters, four legacy golden examples and scoped rule regression tests. The opt-in
v2 PSU profile supports typed connectivity and bounded R1/R2 edits with separate before/after verdicts. The bounded operating-envelope library API evaluates one declared R1 interval against fixed R2 and Vin without changing the nominal CLI. The development environment uses
uv, Ruff, mypy, pytest with branch coverage, and prek.

Start with the [CLI reference](02_cli.md) and the
[illustrative YAML input](example_state_psu.yaml). Do not energize or build
a circuit based on this example; it returns MISSING_DATA. The default reporter returns 0 for a delivered `HARD_FAIL`, whereas explicit
`--gate` returns 3. Paired gates select the after-state and retain the existing
output-delivery precedence; see [the CLI policy](02_cli.md#process-exit-modes)
and [issue #12](https://github.com/bio-comp/circuit-ci/issues/12).
The [v2 state](example_state_v2_psu.yaml) and [value-change plan](example_plan_v1_psu.yaml)
are synthetic software controls: AUTO_PASS before the edit and HARD_FAIL after it.

## What is not available

General connectivity-aware design decisions, applied legacy `ProposedChange` verification,
executable SPICE staging, measurement-plan execution, WaveForms verification,
DigiKey and KiCad Happy adapters, architecture-feasibility/build-readiness
assessment, and physical electrical safety qualification are not implemented
or qualified.

Read the [thesis](00_thesis.md), [architecture](01_architecture.md), and
[benchmark limitations](03_benchmarks.md) for the distinction between current
behavior and intended capabilities. See [development and review](development.md)
for the software verification contract.

The [GitHub issue tracker](https://github.com/bio-comp/circuit-ci/issues)
is authoritative for implementation scope and open defects.
