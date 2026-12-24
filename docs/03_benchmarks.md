# Benchmarks — legacy fixtures and proposed evaluation

## What actually runs today

The repository contains **four legacy examples** in
`benchmarks/golden/psu_cases.yaml` and
`benchmarks/golden/opamp_cases.yaml`. Two pytest test functions evaluate
their expected rule identifiers and aggregate statuses. These tests exercise
the *existing software outputs*, not circuit topology correctness, calibrated
measurement results, or agreement with physical hardware.

The four original input states are preserved. Their legacy expected outcomes
were corrected to MISSING_DATA: PSU-01 had assumed full input voltage across
R1, PSU-02 inferred terminal voltage from a target, OP-01 inferred missing
bias return from a name, and OP-02 inferred absent decoupling from an incomplete
component list. Expected findings are now checked exactly and in order.
The new `tests/test_rule_safety.py` suite independently exercises explicit
conditional clean/overstress/unknown cases, precedence, malformed values,
and deterministic findings, including the 12 V ideal divider counterexample
and a generated rating-order property test. The v1 identity regressions
add independent fixed byte/hash vectors, equivalent input controls and
malformed/direct-state rejection. The opt-in v2 tests add independent
fixed byte/hash vectors for the four R1/R2 pairs (100/1000, 1000/1000,
1000/100, 200/2000 ohms), graph-incompatibility controls, atomic plans,
defensive paired-report snapshots, report substitution controls, and
real installed-command parser/output preservation tests, including direct
capacitor overstress with absent supply evidence, out-of-range YAML Unicode
escapes and missing discriminators on malformed typed edits. These exercise
the bounded synthetic PSU profile, not a general circuit solver or
physical acceptance. See the
[rule evidence contract](01_architecture.md) for sources and limitations.

The rating-message controls in `tests/test_rating_reports.py` compare
displayed quantities with independent voltage-drop calculations. They
cover equality and adjacent ratings, powers beyond the finite float
range, caller decimal settings, both installed aliases and paired output.
The synthetic ratings test software boundaries only.

The bounded-envelope controls in `tests/test_divider_envelope.py` compare
exact maxima, margins, limiting combinations and provenance with independent
nodal arithmetic. They include the nominal-pass/interior-overload
counterexample, an executed endpoint-only known-bad control, the 920 ohm nominal
control, missing and unsupported evidence, stale bindings and Hypothesis-generated
positive intervals. Evidence qualification is tested separately: unspecified
applicability or contradictory legacy tolerance withholds the affected extrema
and bounded overload, a missing rating retains the qualified maximum and
limiting combination while withholding only its limit and margin, a consistent
R2 legacy tolerance never qualifies the interval, and unrelated missing
evidence preserves an established range-only HARD finding. Extreme 1e308/5e-324 inputs run in an isolated
subprocess with a 640-digit integer-string limit and a hostile decimal context,
then verify exact values and report round-trip. They remain synthetic software
controls, not extrema measurements or physical acceptance.

### Offline sourcing-evidence controls

`tests/test_sourcing.py` and `tests/test_sourcing_inventory.py` exercise the
offline sourcing contract with invented synthetic data and frozen historical
reference declarations; no supplier API, catalog refresh, credential or
purchase is involved. The synthetic positive fixture asserts ten independent
passing axes and independently computed 700-cent extended / 1300-cent landed
totals for 4 units at 175 cents plus 500, 80 and 20 cents. A frozen historical
TE Connectivity 2309407-1 / LCSC C592559 snapshot checks exact identity while
unverified packaging, snapshot-only coverage and a changed applied stock filter
withhold qualification; a separate frozen empty search preserves incomplete
diagnostics without inferring zero stock. The historical TE drawing
`ENG_CD_2309407_5.pdf` revision 5 is a frozen declaration with its pinned public
source locator and sheets 1–3 specification; alternate-MPN, wrong-orientation,
incomplete-specification and absent-document records are deliberately modified
controls. Report semantic controls rederive the complete result list and reject
tampered axis, quantity, cost, disposition and binding fields. Mutation
controls cover identity, variant, document, specification, coverage,
freshness, lifecycle, quantity, delivery and cost axes, including known
mismatch surviving missing evidence, a required physical revision that this
schema cannot establish, delivery before evaluation, and cost requiring a
matching region. Hypothesis properties check candidate permutation, monotonic
quantity failures, stock resolution and integer cost arithmetic. Executed
known-bad controls implement prefix matching, first-result selection,
download-success-as-document-success, receipt-age freshness,
empty-result-as-zero-stock, shared-inventory double counting and
unknown-charges-as-zero, and demonstrate disagreement with the independent
expected results. Inventory controls assert conservation, shared-unit
allocation, exact-revision reuse, list-only ingress and rejection of duplicate
or padded identities. These are offline software controls, not current supplier
availability, physical fit or procurement qualification.

## Proposed comparative benchmark — not performed

A future study **could** compare an LLM-only design-proposal baseline against
a constrained-edit, source-backed Circuit-CI feasibility/verification
workflow. Neither the LLM-only baseline nor the proposed full Circuit-CI
workflow has been implemented, measured, or compared in this repository.
There are **no empirical performance claims** to report.

Candidate metrics, all **unimplemented** as benchmark computations:

- `schema_valid_rate` — proportion satisfying a defined schema
- `hard_violation_rate` — independently established hard constraints violated
- `bluff_rate` — unsupported success claims despite missing prerequisites
- `staging_pass_rate` — qualified simulation-stage pass rate
- `iterations_to_pass` — count under a defined acceptance policy
- `review_friction` — defined number of conflicts and required measurements

Expanding to 30+ cases is a proposal, not a completed benchmark. Any future
benchmark must establish independently grounded known-good and known-bad
cases, measurement provenance and non-vacuous acceptance criteria.

## Research coverage command

Run the bundled **synthetic** example from the repository root:

```bash
uv run --locked python -m circuit_ci.coverage_gate --policy benchmarks/coverage/policy.json --manifest benchmarks/coverage/manifest.json --receipts benchmarks/coverage/receipts.json
```

A trusted caller supplies a fresh run ID, exact subject and revision, and a
nonempty policy listing every mandatory claim/source pair. The policy owner
assigns stable source identities that identify the document and revision.
Supply observed receipts through a separate, access-controlled channel from the
collector. The agent can supply the manifest. If the agent can author or replay
all three inputs, this command offers no independent evidence of live access.

The live source applicability ledger classifies sources as REQUIRED,
SUPPLEMENTARY or NOT APPLICABLE with task-specific reasons. It is a minimum
source floor, not a whitelist. Its independently selected mandatory positive
claim/source obligations are supplied as the policy; the command does not
derive or assess that policy. The manifest is intentionally a **closed packet
projection** of those pairs: every additional claim/source pair, including a
supplementary source for an existing required claim, is rejected as outside
policy. Keep additional research evidence and the full applicability ledger
available separately for engineering review; do not discard them to make the
packet pass. The collector log may contain unselected receipts. A completed
negative search may satisfy a search obligation in the applicability ledger
but cannot supply evidence for a positive claim in this packet.

For each pair, the checker matches the run, subject, revision, source, receipt
ID, SHA-256 of the preserved UTF-8 body text, and literal passage. Hash the
collector's exact text extraction, including whitespace. Record the actual
source identity after redirects. Preserve the original artifact and extraction
method separately when verification depends on images, PDFs or tables. Partial
reads, blocked requests, negative searches, citations alone and self-reports
leave required coverage incomplete. The checker cannot authenticate authors,
authorize exclusions, infer relevance or verify that a passage supports a claim.
An independent reviewer still evaluates applicability, source-to-claim support,
conflicts and meaning. A literal passage may be present in a negated statement;
additional contradictory captures may coexist with a matching selected receipt.
A matching packet under a narrowed trusted policy does not establish that the
policy adequately covers the wider investigation. The offline command neither
authenticates the retrieval channel nor adjudicates these semantic limitations.

Exit **0** reports `COVERAGE_MET`. Exit **1** reports `COVERAGE_INCOMPLETE`
with per-claim/source reasons. Exit **2** denotes invalid input or usage. Invalid structured evidence reports
machine-readable INVALID_INPUT; argument usage errors follow argparse's
usage/error output.
COVERAGE_MET establishes only coverage and consistency of the submitted packet
under the trusted policy and receipt-channel assumptions. It is not a verdict on
the completeness of the entire research investigation or hardware qualification.
Physical qualification requires its own procedures and measurements.

## Two embedded build cases

The examples under `examples/build_cases/` contain separate display and SPD reader
sketches, host-side protocol tests and a replay against the installed `cci` reporter.
Run these from a checkout with the project's locked Python environment. The host tests
require a C++17 compiler, Bash, Node.js and Python 3 and use synthetic inputs.

```bash
bash examples/build_cases/check-hosts.sh
uv run --locked python examples/build_cases/replay.py
```

The display parser requires three distinct IPv4 configuration fields. The sketch
accepts a reading only after the UART modem completes its response. Its U138 source
describes its own interface. Cached addresses do not establish a live route or
visibility into other switch ports. An offline Proxmox guest-card oracle checks permission-filtered synthetic responses
and a 60-second freshness boundary. Its transport result and status are test
inputs. It performs no network I/O and adds no telemetry screen to the device.
The SPD reader exercises page selection, read
pointers, two full reads and two CRCs. Its synthetic 4,096 MiB, 1Rx8 fixture declares
833 ps tCK. Its DRAM array remains untested even when every host assertion passes.

The replay projects nine display requirements and ten SPD requirements onto the legacy
versionless PSU input, which migrates into the strict v1 schema. Each input declares a missing prerequisite. The expected software verdict
for this projection is `MISSING_DATA`. The command prints case ID, input SHA-256,
reporter exit code and status. It independently constructs the expected v1
content identity and checks it, the caller label, and the independently
expected `electronics_psu` pack identifier against each report. A report for
different content reusing the same label, or a report from another pack, is
rejected as unusable. The replay is a behavior regression across revisions,
not a pack-version compatibility policy: the reporter supplies pack version
as metadata, but replay does not require an exact version match. Exact-source and runtime
qualification belong to the maintained local gate. Its own exit
code is 0 for agreement on all cases, 1
for any unexpected verdict, or 2 if the reporter or its output cannot be used.
Main revision `bb15beaaadab615c026784e2f67c9aa01ca53755` returned `AUTO_PASS`
and shell exit 0 on all 19. This was a historical rule defect, corrected by Issue #2.
The current pack requires MISSING_DATA for all 19. The replay retains the
default reporter contract: exit 0 means completed reporting, not electrical
approval. Explicit `--gate` instead returns 3 for these incomplete cases.
Issue #12 owns the reporter/gate contract and separate #12B follow-up. These
projections contain no electrical netlist, power measurement, genuine network
telemetry or captured DIMM data.

The standalone preflight at `examples/build_cases/companion/preflight.py`
evaluates sanitized declarations for the LAN Lantern USB/Wi-Fi edition
(Issue #23) and returns `SUPPORTED_DECLARED_CONFIGURATION`,
`CONTRADICTORY_CONFIGURATION` or `MISSING_EVIDENCE`; a confirmed contradiction
outranks unrelated missing evidence. Ambiguous JSON (duplicate keys, including
escaped-equivalent spellings), invalid UTF-8, nonstandard constants, isolated
Unicode surrogates, excessively deep nesting and non-Boolean Boolean evidence
are rejected with exit 2 instead of coerced; valid surrogate pairs and
supplementary-plane text are preserved. The power/connection prerequisite is
the first engineering action, connection-oriented actions repeat the deenergize
and verify-both-U138-leads requirement, and powered checks are deferred until
USB-only power and detachment of both U138 leads are declared and consistent.
Rendered detail text is escaped onto a single physical line so declared content
cannot create report lines; CLI report delivery writes strict UTF-8 bytes to
stdout and reports delivery failure on stderr rather than returning success.
It always reports `physical_acceptance: NOT_ESTABLISHED`, so successful
software checks cannot be read as measured hardware performance;
`software_qualification` summarizes declared results only. Its declaration
format is example-local, not a new Circuit-CI state schema.

See issues [#23](https://github.com/bio-comp/circuit-ci/issues/23) and
[#6](https://github.com/bio-comp/circuit-ci/issues/6) for engineering acceptance.
Physical build commissioning, native design packs and secure service telemetry remain
separate work.
