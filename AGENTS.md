# Circuit-CI — Agent Guidance

Applies to `bio-comp/circuit-ci` (Python package `circuit_ci`). This tracked root file sets engineering boundaries, not a duplicate backlog, specification, or session log.

## Sources of authority

- **Implementation:** GitHub code, tests, maintained README/docs, Issues, PRs and CI own executable contracts and review history. A planned feature is not a shipped capability.
- **Shared lab:** live Google Drive `electronics_lab_setup.md` owns physical inventory, lifecycle, quantities, storage and shared capability. Registered build-specific `PROJECT.md` files own requirements, design, allocation, commissioning and measured acceptance; the Electronics Projects portfolio README owns portfolio governance.
- **Research:** the live `PROJECT_CANONICAL_FILES.md` resolves authorities and the registered `SOURCE_INDEX.md` owns source selection, minimum consultation and evidence governance. Read applicable live authorities through authorized private access; use exact manufacturer documentation and applicable standards for consequential specifications. Record actual in-task source-body reads, applicability, freshness, provenance and missing mandatory evidence. A policy, citation or agent self-report is not proof of consultation.
- **Privacy and state:** resolve private identities via authorized Project configuration or the owner; never publish private IDs/URLs, personal paths, credentials, network details, private inventory or build records. Use sanitized public fixtures. Discussion, orders and design selection do not establish ownership or qualification; do not create competing canonicals.

## Verification invariants

- Pydantic state/edit/result models exist; experimental scoped PSU/op-amp rules evaluate declared caller evidence, not independently verified connectivity or measurements. Strict v1 state ingress and opt-in v2 PSU connectivity have distinct derived content identities; `audit.caller_version` is only a label. Both packs explicitly reject any non-None `ProposedChange`. A closed v1 change plan for v2 PSU states supports only atomic R1/R2 SET_VALUE and REWIRE, with separately evaluated before/after reports. A real rewire invalidates divider evidence. General connectivity, edit types and verification remain incomplete under [#3](https://github.com/bio-comp/circuit-ci/issues/3). See the [v1 contract](docs/01_architecture.md#state-ingress-and-content-identity-v1) and [v2 contract](docs/01_architecture.md#typed-connectivity-and-identity-v2).
- Preserve [#2](https://github.com/bio-comp/circuit-ci/issues/2): HARD_FAIL takes precedence; incomplete coverage or MISSING_DATA precedes conflict and marginal review; absent applicable/evaluated checks, unresolved prerequisites or an untyped graph block approval. Reject ambiguous YAML (including duplicate keys and merge instructions), malformed numeric lexemes and nonzero-to-zero numeric underflow before evaluation. Replay checks the independently expected state identity, caller label and PSU pack identifier; a correct state hash alone does not identify the evaluation. See [architecture](docs/01_architecture.md) and [CLI](docs/02_cli.md).
- AUTO_PASS means all mandatory checks in the selected experimental pack completed without findings under supplied conditions, not design safety or function. By default, a successful CLI process exit (even for HARD_FAIL) means report delivery, not engineering acceptance. Explicit `--gate` returns 0 only for typed AUTO_PASS, 3 for other engineering statuses, and evaluates paired after-state only; delivery and input errors take precedence. [#12](https://github.com/bio-comp/circuit-ci/issues/12) owns this contract.
- [#22](https://github.com/bio-comp/circuit-ci/issues/22) implements offline mandatory positive-claim policy/manifest/collector-receipt consistency validation. COVERAGE_MET is conditional on independent trusted inputs; it cannot establish authenticated live retrieval, semantic support, research completeness, conflict resolution or hardware acceptance. Preserve additional evidence outside the closed packet. Trusted retrieval/receipt production belongs to [#26](https://github.com/bio-comp/circuit-ci/issues/26); broader research validity and governance belong to [#15](https://github.com/bio-comp/circuit-ci/issues/15). See [README](README.md) and [coverage documentation](docs/03_benchmarks.md#research-coverage-command).
- Record exact inputs, versions, evidence and reproducible results. Test material rules with positive and discriminating negative/missing-evidence controls. Never weaken checks or goldens to manufacture a pass.

## Feasibility before hardware implementation

For a proposed physical device or consequential hardware change:

1. **Requirements first:** functions, conditions, performance, safety, size, portability, budget and falsifiable acceptance criteria.
2. **Qualified reuse first:** check usable OWNED inventory by exact part/quantity/condition and role; don't count ordered, reserved, incompatible or unverified stock. Bench instruments are not automatically part of the finished product.
3. **Exact compatibility:** maker/MPN/revision, power/logic levels, pinout, exposed peripherals, memory/PHY, SDK/driver/firmware maturity, debug and recovery. An MCU feature does not qualify an arbitrary board.
4. **Constructibility:** complete obtainable BOM and mating parts; fabrication, assembly/rework, interconnects, enclosure fit/access, power, ESD, thermal limits and test equipment.
5. **Alternatives and cost:** compare viable reuse-first, lowest incremental cash and lifecycle/staged options; include delivered cost, time, rework risk, kit opportunity cost and upgrade value.
6. **Acceptance plan:** instruments, limits, expected results, known-good/known-bad controls and physical measurements. Missing essential evidence blocks the affected build-readiness claim.

Keep feasibility axes separate. Owning contracts: [#5](https://github.com/bio-comp/circuit-ci/issues/5), build cases [#6](https://github.com/bio-comp/circuit-ci/issues/6) and [#23](https://github.com/bio-comp/circuit-ci/issues/23), sourcing/constructibility [#7](https://github.com/bio-comp/circuit-ci/issues/7), [#16](https://github.com/bio-comp/circuit-ci/issues/16) and [#17](https://github.com/bio-comp/circuit-ci/issues/17).

## Evidence after implementation

- Software tests/pack checks and synthetic host/reporter replay establish only exercised software properties; CAD/ERC/DRC checks specific modeled structural rules; simulation covers stated models and conditions.
- Sourcing/fit checks establish time-scoped procurement and geometry evidence; assembly inspection covers observed workmanship; bench measurements concern the actual hardware revision under documented conditions and uncertainty.
- Never promote one evidence level into another. Preserve provenance, limitations, conflicts, negative controls and remaining tests. Physical acceptance requires the registered build's actual inspection and measurements; it is not a prerequisite for closure of bounded software-only work. Do not close full build-case acceptance on software results alone.

## Repository workflow

- **Issue first:** use existing Issue acceptance; isolate changes; preserve dirty worktrees and unrelated files. Plans belong in Issues, evidence in PRs, not scratchpad directories.
- **Python/quality:** follow current Python Engineering SDLC and the repository's locked environment/configuration. Preserve applicable Pydantic v2, strict typing, reproducible pytest/Hypothesis controls and existing contracts. Do not introduce unrelated dependencies, migrations or unqualified integrations.
- **Before push:** require lock freshness, locked synchronization and full exact-outgoing-HEAD pre-push qualification, installed prek and complete-ref guard in a standalone clone, Ruff lint/format, strict mypy including maintained replay, nonvacuous seeded pytest with the established branch-coverage gate, embedded C++/JavaScript host controls, real reporter replay, both CLI entry points, clean Zensical build/output validation and package build. Verify supported Python versions and retain independent CI. Use [development docs](docs/development.md), `pyproject.toml`, `.pre-commit-config.yaml`, `scripts/check-before-push.py`, `scripts/install-hooks.py`, `.github/workflows/ci.yml` and [build examples](examples/build_cases/README.md) for maintained commands and scope. Report blockers; do not bypass or narrow gates.
- **Review and authorization:** audit maintained docs for code consistency and obtain independent review; never use the Codex PR reviewer. Repository instructions, skills and passing checks do not grant external-action authorization. Publication, integration, issue closure and destructive actions require explicit authorization; protect unrelated work and history. Verify provenance and license against tracked files and accepted Issue history (including [#1](https://github.com/bio-comp/circuit-ci/issues/1)).

Keep this tracked guidance consistent with accepted code and current engineering standards through reviewed repository changes.
