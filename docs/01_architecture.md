# Circuit-CI architecture: current foundation and proposed pipeline

## Existing modules (experimental, not design-qualified)

1. `circuit_ci/core/schemas.py` provides Pydantic data models for state,
   proposed edits, findings, audit packets, and measurement-plan **records**.
2. `circuit_ci/packs/{psu,opamp}/pack.py` provide deterministic checks
   under explicit, narrow evidence declarations; no schematic inference.
   `circuit_ci/packs/psu/envelope.py` adds a strict bounded operating-envelope
   request for the ideal divider (library API only).
3. `circuit_ci/core/engine.py` preserves all findings and requires
   explicit rule coverage before approval.
4. `circuit_ci/core/changes.py` applies a bounded closed plan atomically to a
   validated v2 PSU state; `verify_change` separately evaluates both snapshots.
5. `circuit_ci/cli/app.py` validates input state and emits JSON at the root
   `cci`/`circuitci` invocation. The default reporter exits 0 after valid
   delivery even for `HARD_FAIL`; explicit `--gate` exits 0 only for typed
   `AUTO_PASS`, or 3 for nonpassing engineering status, evaluating the paired
   after-state only. Delivery/input failures retain their original exits; see
   [CLI policy](02_cli.md#process-exit-modes) and
   [issue #12](https://github.com/bio-comp/circuit-ci/issues/12).

Both rule-pack `lint` functions explicitly reject every non-None `plan` with
`NotImplementedError` before evaluation. The legacy plan is never translated
into executable edits. Only the separate v2 PSU `verify_change` path applies a
closed `ChangePlanV1`, optionally through the root CLI `--plan`.
`staging/spice.py` and `telemetry/events.py` are **placeholders**, not
integration adapters. No physical measurement routing is implemented.

## State ingress and content identity (v1)

The original `CircuitState` schema uses `schema_version: "v1"`. An omitted
version is the sole legacy migration: the same v1 fields, defaults and validation
apply. Explicit null or any other version is invalid for that model. The
version dispatcher also accepts explicit `v2` for the separate PSU profile
below; it never falls back between schemas. Unknown fields at every
structured level, wrong container/scalar types and non-finite quantities are
invalid inputs, not engineering findings. Map keys and sequence entries
retain their declared types. Models validate assignment and revalidate
instances, including nested mutable containers, at the pack boundary.
The explicit unchecked constructor rejects unknown fields before Pydantic
can discard them; its known values, and values from model copies, still
require revalidation. Permissive per-call validation overrides, attribute-based
validation and string-only coercion are unsupported. Direct JSON validation
rejects duplicate keys and non-finite constants before the same strict schema.
A pack evaluates a validated snapshot, not arbitrary bypass-constructed facts.

Units and domains:
- Constraints: `vin_v` and `target_v_out` in V, `target_i_out` in A,
  `target_gain_db` in dB and `min_phase_margin_deg` in degrees may be
  signed; `max_ripple_mv` in mV and `target_fc_hz` in Hz are nonnegative.
- Component ratings are nonnegative magnitudes (V, A, W) and tolerance
  is a nonnegative percentage. Zero rating is structurally valid but not
  applicable evidence for the scoped PSU checks. Numeric resistor values
  are in ohms; a finite nonpositive resistance or input voltage does not
  establish the ideal positive-divider domain. Other component value
  strings are opaque; no implicit engineering unit conversions are made.
- Constraint/rating quantities accept finite numbers or decimal numeric
  strings (including signs, exponent notation, surrounding whitespace and
  underscores between digits); boolean, nonnumeric or
  unit-bearing strings and string overflow/underflow to zero are invalid.
  Numeric component values and decimal numeric resistor strings use the
  same normalization; nonnumeric resistor strings remain opaque, and
  ambiguous text never establishes a positive ohmic value. The scoped
  COUT terminal magnitude remains a strict nonnegative number, not a string.
  Numbers are stored as finite binary64 nominal quantities; normal rounding
  applies, and signed zero is normalized to positive zero. Nonzero decimal or base-60
  numeric text that underflows to zero is rejected; see the
  [YAML input contract](02_cli.md#yaml-input-contract). Numeric objects already rounded
  by an upstream caller cannot recover their lost precision.
- Missing or inapplicable scoped evidence remains a non-pass result, with
  independent HARD findings retained. Malformed input gets no verdict.

The input `version` is a required opaque caller label, not a digest.
`generated_at` defaults to timezone-aware UTC; explicitly supplied ISO
8601 timestamps must be timezone-aware and are normalized to UTC. Naive
timestamps (including historical explicit naive timestamps) are rejected;
omission uses the aware default. Audit timestamps follow the same rule.

**Canonical bytes and identity:** validate the state, materialize all v1
fields including defaults and nulls, and project exactly `schema_version`,
`design_intent`, `constraints`, `components`, `netlist_graph`,
`missing_prerequisites` and `rule_evidence`. This includes component
notes, all scoped declarations and their source strings. Exclude
`version` and `generated_at`; no run timestamp participates.
Missing optional fields and their default-equivalent explicit values
are identical; explicit null is allowed only for nullable fields.
Mapping keys sort lexicographically by Unicode code point at every depth;
list order is preserved, not sorted/deduplicated. Strings retain their
validated UTF-8-encodable code points without Unicode normalization (existing
scoped source and capacitor-identifier whitespace trimming still applies). Emit compact JSON with no
ASCII escaping, no trailing newline and no NaN/Infinity; use the
shortest round-trip Python JSON spelling of normalized binary64 numbers.
Encode UTF-8 and prefix the bytes with ASCII `circuit-ci:state:v1` and
one LF. The identity is `sha256:v1:` followed by the lowercase SHA-256
hex digest of those complete bytes. This is content binding, not trusted
source authenticity, a signature, or authorization.

Reports expose that identity in `audit.state_version`, and preserve
the original label in the new required `audit.caller_version` field.
Old report packets with only a caller-chosen state_version are not
v1-bound reports. Compare the derived identity against the expected
validated input, not merely the caller label.

## Typed connectivity and identity (v2)

Opt in with `schema_version: v2`; `CircuitStateV2` is a separate strict model.
It has the v1 defaults, scalar normalization, label and UTC timestamp
semantics, but replaces the entire `netlist_graph` field with required
`connectivity`. Mixed representations are invalid. Op-amp facts/declarations
and op-amp pack evaluation are not supported in v2.

`connectivity` requires a nonblank `source`, distinct `vin_net` and
`return_net` names referencing declared nets, and a map of net names to
lists of closed terminal records `{part_id, pin}`. IDs are exact nonblank
strings, not normalized labels. Component keys must equal their `part_id`.
Only resistor and capacitor facts with logical string pins `"1"` and
`"2"` are supported. Unknown parts, illegal pins, and repeated endpoints
within or across nets are invalid. Missing assignments are well-formed
but incomplete evidence (`STATE_CONNECTIVITY_INCOMPLETE`). Net names
do not imply wiring or polarity.

The v2 content projection has exactly the v1 content fields except that
`connectivity` (including source, roles and nets) replaces `netlist_graph`.
Validate before projection, materialize defaults and nulls, sort only
each net's terminal list by `(part_id, pin)`, and otherwise preserve v1
ordering, UTF-8 and numeric normalization. Prefix the same compact
sorted JSON with ASCII `circuit-ci:state:v2` and one LF. Hash all those
bytes as `sha256:v2:<lowercase hex>`. Caller `version` and timestamps
remain outside identity. Reordering maps or net endpoints preserves identity;
changed assignments or connectivity source change it. The v1 byte domain
is unchanged. Both pack and identity boundaries revalidate typed instances.

For the v2 PSU profile, divider evaluation additionally requires R1
between supply and tap, R2 between tap and return, three distinct nets,
and exactly the two divider terminals at the tap. Resistor pin orientation
is immaterial. Missing or incompatible topology yields
`PSU_DIVIDER_TOPOLOGY_UNKNOWN` and no computed wattage findings.
COUT must span the fixed supply and return, and its separately sourced
steady DC magnitude must equal the positive `vin_v`; contradictory
or missing rail evidence blocks approval. Independent applicable COUT
overvoltage remains HARD even when the divider cannot be evaluated. If
COUT spans the confirmed fixed rails, an absent or null `vin_v` does not
contradict its separately sourced terminal voltage: retain both
`PSU_CAP_RAIL_EVIDENCE_UNKNOWN` and `PSU_RATING_CAP_VOLTAGE` when that
direct magnitude exceeds a positive supplied rating. Coverage remains
incomplete and HARD takes precedence. Do not infer `vin_v` or evaluate
the divider from COUT evidence. Uncertain wiring, missing direct voltage,
or an explicitly invalid or inconsistent supply cannot establish that
overvoltage finding in this profile.
The graph is caller-supplied evidence, not an imported/verified schematic
or a solver for arbitrary networks.

## Atomic change plans and paired reports

A `ChangePlanV1` requires explicit `edit_version: v1`, full
`base_state_version: sha256:v2:<hex>`, a nonblank `source`, and a
nonempty ordered list of closed action-discriminated edits. State and
edit versions are independent. Only these variants exist:

- `SET_VALUE`: `target_part_id` (R1 or R2), `new_value` (positive finite
  nominal ohms in the supported numeric domain).
- `REWIRE`: `target_part_id` (R1 or R2), `pin` (logical string "1" or
  "2"), `from_net` and `to_net` (exact declared nets). The terminal must
  actually be assigned to the old net.

Every target must be a matching resistor. Repeated writes to one value
or terminal, stale digests, unsupported actions, unknown fields or
unassigned old pins reject the entire plan. A missing action discriminator,
including on a mutated or unchecked typed edit, is an indexed Pydantic
validation error, not an executable default. The transformation validates
the plan and isolated base, checks all targets against that base,
applies the ordered edits to a private snapshot and fully revalidates
the result before either state is evaluated. No intermediate verdict
is returned. SET_VALUE preserves ratings and connectivity. A real
REWIRE replaces the connectivity source with the plan source and clears
the earlier divider declaration, even if later wiring might appear
compatible. Fixed-rail COUT evidence is preserved. A no-op leaves state
content and provenance unchanged.

`circuit_ci.packs.psu.pack.verify_change(state, plan)` returns a typed
`ChangeReport`. Its JSON has `report_version: v1`, normalized `plan`,
ordered `edits` with `CHANGED` or `NO_OP` outcomes and exact
`old_value`/`new_value` or `pin`, `old_net`/`new_net` records,
and `before` and `after` entries containing `state` and full `result`.
Each result has its own digest, caller label, pack ID/version and UTC
audit timestamp. The returned object captures immutable UTF-8 JSON
bytes; typed accessors decode independent defensive copies.
Verify the complete expected edit record, both snapshots and both
findings and audit bindings; a correct hash by itself establishes
neither authenticity nor a correct evaluation.

See the [synthetic v2 state](example_state_v2_psu.yaml) and
[synthetic v1 edit plan](example_plan_v1_psu.yaml): R1 changes from 100 to
1000 ohms, with an unchanged 0.012 W rating. Exact nominal powers are
36/3025 W before and 9/250 W after, so the result transitions from
AUTO_PASS to HARD_FAIL with `PSU_RATING_RESISTOR_WATTAGE` on R1.

## Bounded divider operating envelope (v1 request)

`circuit_ci.packs.psu.envelope` adds a strict, versioned request bound to an
exact v2 state identity. It supports exactly one independently bounded R1, a
fixed R2 and a fixed Vin in the ideal unloaded series topology already required
by the PSU divider rule. It is a **library contract**: the installed CLI
remains nominal and has no argument that consumes it. Machine-report and gate
integration remains in the #12B slice of
[issue #12](https://github.com/bio-comp/circuit-ci/issues/12).

`DividerEnvelopeRequestV1` carries `request_version: v1`, an explicit
`scope: ideal_unloaded_dc_series_r1_r2_resistor_dissipation`, the exact
`base_state_version: sha256:v2:<hex>`, a nonblank request `source`, the three
explicitly identified quantities `vin_v`, `r1_ohms` and `r2_ohms`, and separate
rating evidence for R1 and R2. Each parameter declares an explicit unit (`V` or
`ohm`), a positive finite `nominal`, optional closed `bounds`, a nonblank
`source`, an `applicability`, and a `dependency_role`. Each rating entry
declares unit `W`, a nonblank source, an applicability, and the exact state
field it qualifies (`components.R1.max_power_watts` or
`components.R2.max_power_watts`). Adding `scope` was an intentional
prepublication contract correction; the fixed request identity vector changed
with it, while every integrated v1/v2 state and change-plan vector is unchanged.

Absent bounds are unknown evidence; `lower == upper` is an explicitly declared
zero-width interval. Only R1 may declare `independent` dependence, and only R2
and Vin may declare `fixed`. Shared, correlated or unknown roles withhold
qualification rather than assuming independence. Nonzero-width R2 or Vin
intervals, missing bounds, a loaded or uncertain tap, an `unspecified`
applicability, and a tolerance contradiction prevent a qualified bounded
calculation. The report distinguishes three states:

1. **Electrical model not qualified.** No bounded maximum or limiting
   combination is reported for the affected resistor, and no bounded overload
   finding is derived from inputs the model cannot support.
2. **Model qualified, rating missing or inapplicable.** The mathematical
   maximum and its complete limiting combination are retained and reported,
   but there is no applicable limit, signed margin or definitive comparison for
   that resistor. The missing rating evidence stays visible in
   `unsupported_evidence` and never suppresses an unrelated resistor's
   established result or an independent nominal hard finding.
3. **Model and rating qualified.** The exact maximum, applicable limit, signed
   margin and comparison are complete; a maximum exceeding the limit is HARD,
   and equality is not an overload.

A malformed request, a stale base identity, or fixed/nominal quantities that
disagree with the bound state is rejected without an engineering verdict.

This separates a definitive electrical violation from unavailable applicable
evidence. Missing evidence unrelated to a calculation does not suppress its
established hard finding: with all governing parameters applicable, an R1 range
overload remains HARD when only the R2 rating evidence is absent, and the
converse holds for R2. Independent nominal and COUT hard findings are always
preserved, even with incomplete envelope coverage.

`tolerance_pct` is never converted into bounds. If a stored R1 tolerance
disagrees with explicit bounds about the same nominal, or a fixed R2 carries a
nonzero tolerance, the envelope reports an inconsistency and withholds the
affected range qualification.

Exact arithmetic uses the same interpretation as the nominal rule: stored
binary64 quantities are read through their shortest decimal representation as
exact rationals. Evaluation covers both R1 endpoints and the interior
stationary point `R1 = R2` when it lies strictly inside the interval; R2's
strictly decreasing power is evaluated at the lower R1 bound. Comparisons are
exact with no epsilon, so equality to a limit is not an overload. The report
keeps the ordinary nominal `LinterResult` unchanged and separately labeled.
`declared` echoes the validated request with explicit units, exact interval
endpoints (both null for absent bounds, equal for an explicit point),
applicability, dependency roles and per-quantity sources; a declaration is
never presented as a qualification. `interval_qualified` states whether that
declared R1 interval was accepted as the evaluated electrical model, and
`tolerance_consultations` records each legacy `tolerance_pct` field consulted
with its exact value and disposition without ever converting it into bounds.
R1's tolerance is compared only against explicit bounds; R2's is compared
against the required fixed-value model even when its bounds are absent or
invalid, so a consistent tolerance check never implies a qualified interval.
Per resistor the report adds `rating_qualified`, evaluation completeness, the
bounded maximum, the complete limiting combination (`r1_ohms`, `r2_ohms`,
`vin_v`), the applicable limit, the signed margin (`limit - maximum`, negative
on overload), governing fact paths (calculation provenance for a qualified
maximum, plus rating evidence only when the rating comparison is qualified), and
unsupported evidence paths. Every
exact value uses canonical reduced fraction text. Declared request, parameter,
rating, topology and connectivity sources are reported as declarations, never
as authenticated retrieval.

Exact rational rendering and parsing use `Decimal` integer conversion and
fixed-point formatting, so they depend on neither the interpreter's
integer-string conversion limit nor the caller's decimal context, precision,
rounding, exponent limits or traps. The interpreter limit is never changed.
The primary status aggregates nominal and bounded findings with the
established precedence. `AUTO_PASS` still does not establish design safety or
physical acceptance.

For the synthetic 12 V case with R2 fixed at 1000 ohms and R1 bounded from 900
to 1100 ohms, R1 dissipates 12960/361 mW at 900 ohms, 1760/49 mW at 1100 ohms,
and 36 mW at the interior maximum R1 = 1000 ohms. A 0.03595 W limit therefore
passes nominally and at both endpoints but fails over the interval with a
signed margin of -1/20000 W (-0.05 mW). Endpoint arithmetic alone is not an
extrema proof. The relations follow Scherz and Monk, *Practical Electronics for
Inventors*, fourth edition, §2.12.3, Fig. 2.43, printed pp. 55–57 / PDF pp.
84–86. The independent technical review verified the actual fourth-edition PDF
(SHA-256 `2104120c…`); this implementation session did not have that private
reference available, so it records the reviewed locator and relies on
independent exact arithmetic rather than claiming personal inspection. The
model is the ideal unloaded DC series divider: it does not cover a loaded tap,
temperature, transients, probabilistic tolerance distributions or correlated
parameters, and supplied ratings are not authenticated part specifications.

Canonical request bytes are compact sorted UTF-8 JSON of the complete validated
request, prefixed with `circuit-ci:divider-envelope-request:v1` and one LF.
`envelope_request_identity` is `sha256:envelope-request:v1:` plus the SHA-256
hex digest. Caller labels and timestamps are absent, so equivalent numeric
spellings and omitted/default values share an identity, while material scope,
source, unit, bound, applicability or dependency changes do not.

## Offline sourcing evidence qualification (v1 request)

`circuit_ci.core.sourcing` adds a provider-neutral, library-only evaluator of
one exact component requirement and its candidate sourcing records. It is
**not** a DigiKey, KiCad Happy or PCB-parts adapter: it opens no supplier
client, needs no credential, performs no network or catalog access, parses no
datasheet and purchases nothing. The installed CLI is unchanged. Live supplier
integration remains [issue #7](https://github.com/bio-comp/circuit-ci/issues/7),
trusted acquisition remains [#26](https://github.com/bio-comp/circuit-ci/issues/26),
and general inventory optimization remains
[#17](https://github.com/bio-comp/circuit-ci/issues/17).

`SourcingRequestV1` binds one uncovered `InventoryGapV1` (`uncovered_qty > 0`)
to a complete nominal `ConnectorSpecV1`, one exact `target_supplier` /
`target_sku` / `target_packaging` offer, region, currency, `evaluated_at`,
`required_by` and TTL. `SearchObservationV1` preserves the provider and source
locator, snapshot/direct source kind, requested and applied stock filters,
coverage, warnings (`[]` is an observed absence; `None` is unknown),
diagnostics, outcome and typed `CandidateV1` records. A candidate carries an
optional document record and an optional supply record; supply evidence must
bind exactly to its candidate's part, supplier, SKU and packaging. Every
boundary revalidates typed instances, including bypass-constructed ones;
unknown fields, wrong scalar/container types, booleans or numeric strings as
integers, naive timestamps and padded or empty identifiers are rejected before
a report exists. Structural inconsistency raises `SourcingInputError` or a
validation error and returns no report.

The report's after-validator rederives the complete candidate result list from
its validated request and observation through the same private helper used by
`evaluate_sourcing()`, then compares every supplied field. A tampered axis
status, reason code, identity, quantity, source locator, monetary total,
disposition or physical-fit state is a validation error, never silently
repaired. This is internal semantic consistency, not source authenticity: it
does not verify that caller-supplied evidence is true.

The first supported profile is a connector whose required attributes are
contact count, pitch in micrometres, profile in micrometres, orientation
(`STANDARD_TOP` / `REVERSE_BOTTOM`) and mounting (`SMT` / `THROUGH_HOLE`).
Required attributes compare by exact equality only: the evaluator introduces
no tolerance band, geometric inference or physical fit assertion
(`physical_fit` is always `UNVERIFIED`).

Each candidate receives ten independent axis results, each `PASS`, `FAIL` or
`HOLD` with stable reason codes: identity, orderable variant, document,
specification, search coverage, freshness, lifecycle, quantity, delivery and
landed cost. Precedence is: any `FAIL` → `OFFLINE_FAIL`; otherwise any `HOLD` →
`HOLD`; otherwise all ten pass on a `SYNTHETIC_DIRECT` source →
`FIXTURE_QUALIFIED`. A `CATALOG_SNAPSHOT` can never be fixture-qualified.
`FIXTURE_QUALIFIED` means the bounded offline criteria were exercised; it is
not a supplier qualification. The report always sets
`live_procurement_qualified` to `False` and never emits `BUILD_READY`,
`PROCUREMENT_QUALIFIED` or `AUTO_PASS`.

Notable semantics: MPN, manufacturer, supplier and SKU identity are exact,
never prefix-matched or case-folded. A successful download alone does not pass
document evidence; a wrong subject or `WRONG` verification fails it, while a
missing revision or `UNVERIFIED` content withholds it. A known specification
mismatch survives another unknown attribute. A requested physical revision
cannot be established by this schema: once the other variant fields match, the
variant axis is `HOLD` with `REVISION_EVIDENCE_REQUIRED`, and a document
revision is never substituted for a component revision. Stock and price
freshness are evaluated separately from `data_as_of` and `price_as_of` against
`observed_at`, `evaluated_at` and an inclusive TTL using exact integer
microseconds; refreshing the receipt time does not refresh older data, and a
very large accepted TTL cannot overflow. Quantity checks apply only to an
identity- and variant-matched synthetic-direct record with fresh stock, and
require the proposed order to cover the uncovered quantity, MOQ, order
increment and available stock. Delivery qualifies only dated on-hand evidence
in the exact request region; generic lead time and inbound stock do not.
Delivery earlier than `evaluated_at` is `HOLD` with `DELIVERY_DATE_IN_PAST`,
equality with either `evaluated_at` or `required_by` passes, and a later date
fails with `DELIVERY_TOO_LATE`. Landed cost uses integer minor units, requires
every monetary component and the proposed quantity, evaluates only USD, and
performs no conversion or inference of a missing charge to zero. A known
supplier region must also match the request or cost is `HOLD` with
`REGION_UNKNOWN`/`REGION_MISMATCH` and no totals. A conditional cost may pass
while an independent quantity axis fails, without implying orderability.

`compute_inventory_gaps()` is a deliberately minimal reuse fixture: it
allocates only owned, available, condition- and revision-verified units with a
known revision and exact manufacturer/MPN (and requested revision), in sorted
requirement and unit order, never reusing a unit. Both collection arguments
must be actual lists; mappings, tuples, strings, generators and `None` are
rejected with `SourcingInputError` before any record is read, and revision
identifiers use the same exact nonblank domain as other identifiers. It is not
an optimal allocation policy, does not reserve real inventory and is not the
completed [#17](https://github.com/bio-comp/circuit-ci/issues/17) solution. A
zero gap is rejected by `SourcingRequestV1`.

The acceptance fixtures mix two evidence classes. The positive fixture is
entirely invented synthetic data: an invented 260-contact manufacturer,
supplier and offer. Its arithmetic is independently specified: 4 units × 175
cents = 700 cents extended, plus 500 shipping, 80 tax and 20 other fees = 1300
cents landed. The historical TE/LCSC records are frozen reference declarations
and are never refreshed by the evaluator: the catalog observation keeps
packaging, quote, exact receipt time and delivery unknown, so its
snapshot-only source, changed applied filter and absent quote keep the
candidate on `HOLD`. The TE drawing record declares the historically inspected
`ENG_CD_2309407_5.pdf` revision 5, pinned source locator and sheets 1–3 facts,
including the recommended top footprint on sheet 2; declaring a historical
download and applicable-verification outcome models retained evidence and does
not perform or prove a new retrieval. Alternate-MPN, wrong-orientation,
incomplete-specification and absent-document cases are deliberately modified
controls, not historical facts. An empty filtered result establishes no zero
stock.

The bounded 7A contract remains offline. The direct 7C.1 DigiKey adapter
below is a separate library boundary: the live read-only pilot is 7B, and
7C.2 composes the inventory allocator with that adapter; broader sourcing/feasibility
aggregation remains separate.

## Direct DigiKey Product Information V4 adapter (7C.1)

`circuit_ci.providers.digikey` is a bounded, first-party, library-only adapter
from one uncovered `InventoryGapV1` to a normalized `DigikeyObservationV1`.
It does not modify or feed `circuit_ci.core.sourcing`: the 7A evaluator keeps
its `SearchObservationV1` contract, `SYNTHETIC_DIRECT`/`CATALOG_SNAPSHOT`
source kinds and permanently false `live_procurement_qualified`. Integration
with the full feasibility evaluator remains a later slice.

Supported operations are exactly the two-legged OAuth token request
(`POST https://api.digikey.com/v1/oauth2/token`) and two product reads on the
fixed production origin: `GET /products/v4/search/{productNumber}/pricing` and
`GET /products/v4/search/{productNumber}/productdetails`. Only the US site,
English language and USD currency are supported; a missing or different
returned locale holds the observation. The client uses TLS verification,
ignores environment proxies (`trust_env=False`), never follows redirects,
bounds connect/read/write/pool timeouts at 8/25/8/8 seconds and rejects decoded
bodies over 2 MiB. It rejects malformed identifiers, redirects and any attempt
to use another destination; an identifier is one URL-encoded path segment on
the fixed origin.

Live access requires an explicit Boolean `DigikeyClient(..., live=True)`
opt-in; default construction performs no network access and non-Boolean
authorization values are rejected before the protected operation. Tests inject
`httpx2.MockTransport`, and every observation records its transport mode so a
mock result is never labeled authenticated production evidence.
`DigikeySettings` reads only `CCI_DIGIKEY_*` variables and does not load
`.env` files; its client ID, client secret and account ID are all secret values
with hidden validation inputs, and invalid configuration is reported as a
fixed, sanitized error. `load_keychain_settings()` requires an explicit Boolean
opt-in, consults the macOS Keychain only when opted in, never on import, and is
tested exclusively against synthetic subprocess results. Credentials, tokens and
raw payloads are kept out of representations, diagnostics and public error
messages. Credential text is validated for the intended transport
representation (ASCII where header use requires it, UTF-8 encodability for
secrets) and expected request-construction encoding failures are translated to
sanitized typed errors without retaining sensitive exceptions. Settings are
immutable and each client takes a revalidated, detached credential snapshot
without consulting configuration sources again. Shutdown clears authentication
state and sanitizes supported transport close errors; context-manager cleanup
retains a primary exception and records a safe shutdown-failure note. Bearer tokens are
validated as printable ASCII without whitespace before use, and requests fail
closed with a typed `UNSAFE_WIRE_LOGGING` outcome while `httpx2` INFO or
`httpcore2` DEBUG wire logging is enabled.

One requirement permits two product GETs, one additional retry after a 401
token refresh and two OAuth requests; the maximums are fixed and not
caller-configurable, and a new request budget starts with all counters at zero.
Quota is latched on the client as soon as response status/headers are observed:
a fresh request budget cannot bypass observed exhaustion, a 401 carrying zero
remaining quota does not trigger a refresh, and a 429 latches even when a later
stream-close error occurs. Latching does not undo or bypass the response
decision already received. Only the documented numeric quota fields
(`X-RateLimit-*`, `X-BurstLimit-*`, `Retry-After`) are preserved, bounded to
2,147,483,647; malformed, out-of-range or conflicting values are unknown. HTTP
429 is reported with any valid numeric `Retry-After` preserved, normalized to the same final response quota
evidence, and is never
slept on or retried.

Pricing coverage follows a fixed decision table: an absent product count is
unknown, a count larger than the returned page is limited, and a count smaller
than the page (or a page larger than the fixed limit of 10) is an invalid
response that stops before ProductDetails. No pagination is performed. An
empty result with unknown coverage is not exhaustive absence, and an empty
result never establishes zero stock. A complete empty search with known
matching filters is `NO_MATCH`; missing, blank or unusable identity evidence
that could belong to the requested part yields `HOLD`, not an exhaustive
negative.

Catalog identity is extracted only from validated HTTPS DigiKey product-detail
URLs with supported locale/path structure, no user information, no explicit
port, no raw or percent-encoded ASCII control characters, well-formed percent encoding, and a positive
ASCII-decimal catalog ID. Missing, malformed and contradictory identity stay
distinct. A rejected URL is not retained as a usable product link, while
a valid independently returned details URL can remain partial evidence. Returned distributor SKUs are validated before use. Lifecycle
evidence from both endpoints is preserved separately, and an active status
combined with an explicit discontinued or end-of-life indication (including
padded status text normalized consistently) is a typed conflict held for
review. Cross-endpoint manufacturer/package IDs are compared when both provide
them; explicit ID contradictions conflict even when names match. Price-break
quantities must be unique on both endpoints, while the two endpoints' prices are
not required to agree.

Operational diagnostics record every attempted request exactly once: an initial
401 remains visible after a successful retry, `SUCCESS` is emitted only after
the consumed body validates, and endpoint provenance reflects actual requests
rather than a cached token's earlier OAuth exchange. Typed client failures carry
the actual failed operation, including OAuth-refresh failures; only a details
response can produce the details-specific not-found reason.

The adapter preserves requested and applied filters separately. DigiKey can
omit false-valued applied filters, so an omitted value is recorded as unknown
(`None`), and an unavailable tariff filter is never presented as a qualified
tariff exclusion. A historical SKU that appears in
`OtherNames` is explanatory evidence only; the current orderable SKU must come
from the variation's own DigiKey product number, and an explicitly required
current SKU is never overridden by an alias.

ProductPricing selects a variation only by exact manufacturer name, exact full
MPN, explicitly identified cut-tape packaging (`Cut Tape` or `Cut Tape (CT)`)
and a nonempty current SKU. ProductDetails independently confirms the same
manufacturer, MPN, current SKU, cut-tape package, locale and numeric catalog
item identifier from validated HTTPS DigiKey product URLs. Zero eligible
variations distinguish empty search, mismatch and missing evidence; multiple
eligible variations are ambiguous, and any pricing/details disagreement is a
conflict rather than a fallback.

The observation preserves package-specific quantity, MOQ, maximum distribution
quantity, standard price tiers as exact `Decimal` values, lifecycle text,
manufacturer lead-time metadata and candidate product/datasheet URLs. Missing
quantity, MOQ or price stays unknown rather than defaulting. Normalized
observation monetary JSON round-trips canonical finite Decimal strings (including
exponent forms emitted by valid Decimals) through the closed decoder without
accepting Python-mapping string coercion or weakening wire numeric contracts.
The defensive decimal domain is closed under canonical round-trip. Wire numbers
retain a 128-digit mantissa and absolute lexical exponent bound of 128; normalized
money at both Python and JSON ingress permits at most 128 coefficient digits and
absolute stored and adjusted exponents of 256, without rounding. Integer-form JSON negative zero preserves its monetary sign
without changing integer quantity semantics. Provider-derived normalized integer
quantities, price breaks and quota fields retain the same conservative int32
bounds as the consumed wire fields (not universal supplier API limits); local
demand and catalog identifiers have independent domains. Unsupported
relaxed JSON validation options are rejected.
Observation ingress validates the reachable evidence lifecycle rather than
inferring successful supplier work from endpoint names alone. The ordered
`attempt_history` records each actual attempt's operation, received HTTP
status (including absent headers), and sanitized terminal result. A result
of `OK` means the consumed wire payload validated, not that all later
semantic checks passed. No credentials, raw headers, or response bodies are
stored in this history. The unique `endpoint_provenance` is the first-attempt
projection, and `quota_evidence` pairs positionally with attempts that
received headers. Identical quota observations are retained on real retries.
The replay permits cached-token operation, a new token before details if
the cached token expires, and one product retry after a 401 and intervening
successful OAuth acquisition; it prohibits impossible ordering, later
attempts after terminal failure or observed quota exhaustion, and attempts
beyond the fixed budget. A 429 outcome and its retry interval are bound to the
same terminal response. Endpoint-specific not-found reasons identify that
actual failed operation, including when OAuth refresh follows a details 401.
Local refusals preserve prior evidence without inventing a response status.

Fact availability follows semantic resolution as well as validated payload
stages. No-wire observations retain request identity and hints but cannot
claim supplier facts. Unsupported requested packaging stops before supplier
work (a zero gap remains NOT_NEEDED). The adapter records `pricing_selection`
and `pricing_exact_identity_count` at the completed pricing selection step,
separately from the final normalized outcome. The count describes exact
manufacturer/MPN identities on the consumed page, not the entire supplier
catalog; it is unknown before selection. A selection HOLD with no exact
identities must reflect missing identity evidence, not an evaluated package
variation. Pricing CONFLICT requires a SKU-selection basis (an exact identity
or an explicitly required SKU); a REQUIRED_SKU_MISMATCH requires an explicit
SKU requirement. NO_ELIGIBLE_VARIATION is a fallback, not a companion to a
specific variation-rejection reason. Multiple specific rejections may coexist.
With evaluated pricing selection and a supported pricing locale, COMPLETE
coverage requires neither PRICING_TRUNCATED nor PRICING_COUNT_UNKNOWN,
LIMITED requires only PRICING_TRUNCATED, and UNKNOWN requires only
PRICING_COUNT_UNKNOWN, among these two count limitations. This applies
whether or not a variant was ultimately selected, including failed
continuations. Before selection, semantic failures or unusable pricing locale
may leave coverage unknown without count evidence or despite known truncation;
the two count limitations cannot coexist at any stage. Missing variation data
is distinct from pagination coverage.
DETAILS_LOCALE_UNUSABLE requires an applicable terminal details-locale HOLD
decision, which in turn requires that limitation. Such a refusal precedes
selected variant, catalog and lifecycle evidence, including later product or
datasheet URL evaluation. Locale refusals distinguish known incompatible locale
from missing locale evidence: a complete incompatible details locale cannot
be classified as unknown; a partially missing locale remains unknown, and
completely absent details locale may retain the supported earlier pricing locale
with an explicit details-locale limitation. Selected HOLD observations due to
pricing coverage or filter limitations remain valid. A completed empty,
mismatched, ambiguous or conflicting selection does not require details. A
negative selection becomes HOLD when coverage or filter evidence is insufficient for
an exhaustive conclusion. Only an eligible retained candidate requires a
later details operation; a local quota or budget refusal cannot replace an
already completed pricing conclusion even if the final response exhausts
quota. A failed continuation keeps its candidate and applicable pricing
limitations without claiming details facts or a fabricated HTTP response.

Historical alias state requires an inspected exact-identity population
(recorded by `historical_alias_population_inspected`); no exact product means
no attributed alias evidence. A selected product may be one of several exact
products, while inspection without an eligible selected product requires
one exact identity. Exact-product packaging mismatch can retain genuine alias
evidence; the alias never changes the required current SKU.

A valid details payload may establish independent catalog or lifecycle
evidence before final variant normalization. Cross-endpoint conflicts precede
lifecycle evaluation; each explicit details catalog reason must agree with
its evaluated state, while compound conflicts need not include a separate
reason for every partial fact. Zero matching details SKU variations
(SKU_DISAGREEMENT), multiple matches (DETAILS_SKU_AMBIGUOUS), and one matching
variation with incompatible packaging (DETAILS_PACKAGE_DISAGREEMENT) are
mutually exclusive. Independent manufacturer, MPN and catalog conflicts can
coexist with any one of them. A known catalog mismatch is a terminal conflict:
it cannot be reclassified as a later INVALID_RESPONSE. This does not exclude
a confirmed catalog followed by invalid price tiers, or a MALFORMED catalog
classification retained before a Unicode text-normalization failure.
Lifecycle contradiction stops normalization.
All selected facts, including a selected HOLD, require exact requested
manufacturer/MPN, supported cut-tape packaging and locale, confirmed catalog,
and the pricing-selected details SKU (including any required SKU). Variant
facts are committed together only after potentially failing semantic text
and price normalization succeeds. Completed variant observations admit only
pricing context and applicable informational limitations; earlier semantic
rejection or operational failure reasons are incompatible. Four informational
reasons are bidirectionally bound to the completed variant facts for both
MATCHED and selected HOLD: ZERO_QUANTITY_AVAILABLE for zero quantity,
UNKNOWN_QUANTITY for absent quantity, UNKNOWN_MOQ for absent MOQ, and
UNKNOWN_PRICE for an empty normalized price-tier list. They are required
when their condition holds and rejected when it does not. The same
coverage/filter decision determines MATCHED versus selected HOLD during
construction and ingress. Earlier pricing limitations can remain alongside
the actual later terminal failure; unrelated terminal reasons cannot.

Both Python mapping and JSON ingestion enforce the same attempt and
semantic-decision contract. These pre-integration extensions of the v1
observation add `attempt_history`, `historical_alias_population_inspected`,
`pricing_selection` and `pricing_exact_identity_count`. Older records with
supplier-response evidence but insufficient attempt or completed selection
evidence are rejected rather than guessing historical status, result, order
or exact-identity population; regenerate them from the original authorized
synthetic or supplier evidence. The
projection is a consistency check, not proof of authentic supplier responses:
a caller can still supply a coherent unauthenticated record. Offline and
not-needed records require no attempts. A failed current attempt preserves
its received status if present; no received headers or local refusal never
inherits the previous response status.
It never infers an order increment, a committed delivery date, shipping, tax or
landed cost from MOQ, packaging or generic lead time; those fields are
explicitly unobserved. A datasheet URL is a candidate link, not verified
document content or electrical compatibility. Every observation states
`live_procurement_qualified = false` and `physical_fit = UNVERIFIED`.

Adapter tests are synthetic implementation qualification over
`httpx2.MockTransport`. The 7B production pilot was executed separately by the
technical director; this implementation is not live-qualified and makes no
production request.

## Scoped rule evidence and status semantics

The v1 PSU path reports pack version 0.0.2; the v1 op-amp and v2 PSU paths report version 0.0.3. Evaluation is conditional on validated
caller-supplied facts, not independently verified schematic or measurement
evidence. A nonempty source string identifies the caller's evidence;
Circuit-CI does not authenticate it. The state identity binds these supplied
assertions, not their truth.

Aggregate precedence: `HARD_FAIL` for any HARD finding; otherwise
`MISSING_DATA` for incomplete coverage or MISSING_DATA findings;
then `CONFLICT_REQUIRES_REVIEW` for CONFLICT; then `MARGINAL_REVIEW`
for SOFT; otherwise `AUTO_PASS` only after all mandatory checks complete.
No applicable/evaluated checks, unresolved `missing_prerequisites`, or
untyped `netlist_graph` prevent approval. The placeholder graph is not
interpreted; its presence also blocks topology-dependent calculations and
path declarations because their consistency cannot be established.
Direct COUT terminal-voltage evidence can still establish a conditional
rating violation independently of that graph.

### PSU pack

Both divider power and COUT DC voltage rating are mandatory for this narrow
pack. Unsupported/inapplicable cases remain MISSING_DATA; there is no
generic applicability waiver. An optional `rule_evidence.divider` declaration
requires the literal `ideal_unloaded_series_r1_r2_across_vin` topology and
a nonblank `source`. It asserts an ideal DC source across two series
resistors R1/R2, no other current path or load at the tap, and applicable
nominal resistance/power rating inputs. Names or design intent are not
evidence. For matching resistor facts and finite positive input voltage,
resistances in ohms, and applicable wattage ratings:

- I = Vin / (R1 + R2)
- P1 = I² R1; P2 = I² R2
- Each power is compared separately against its supplied rating; exceeding
  a rating is HARD, missing or zero rating is MISSING_DATA; malformed ratings are rejected at ingress.

For 12 V, 100 ohms and 1000 ohms, P1 is about 0.0119008264 W and
P2 about 0.119008264 W. These are calculations, not measurements.
Resistance numbers or supported numeric strings normalize to finite nominal
floats; the rule requires positive resistance and uses their decimal
representations in rational
arithmetic; tolerance, temperature derating, source/load variation and
transient analysis are not performed.

The series calculation follows Scherz and Monk, *Practical Electronics
for Inventors*, fourth edition, §2.12.3, Fig. 2.43 (pp. 55–56). Across
9 V from N1 to N0 (0 V), R1 = 1 kΩ between N1 and N2 and R2 = 2 kΩ
between N2 and N0, with no other terminal at N2, give a 6 V tap and
3 V and 6 V drops. The shared 3 mA current yields 9 mW and 18 mW
respectively, totaling 27 mW of source power. COUT spans N1 and N0.
A load at N2 changes the division (§2.12.3, Example 3, p. 57);
the unloaded calculation is withheld for that topology. The sizing
guidance in §2.12.1 (p. 51) is a design consideration: equality to a
supplied nominal rating means no strict exceedance, not design headroom.
This check uses the supplied nominal rating and a strict greater-than comparison.

The reporter preserves the decimal digits of the stored nominal ratings
and COUT voltage. Only after establishing a resistor overload does it
round calculated power to nine significant digits, with ties to even
in a private decimal context. If the absolute rounding error reaches
or exceeds the actual excess over the rating, it prints the exact
rational power in watts instead. This keeps the displayed inequality
true even when converting the power to a float would erase the excess.
The exact numerator and denominator are rendered in fixed-point decimal
without changing the caller's decimal context or integer-string conversion
limit, including the integer-only spelling when the denominator is one.

The `rule_evidence.output_cap` declaration supplies a finite nonnegative
steady DC voltage magnitude across COUT terminals (`dc_voltage_v`)
and source; `target_v_out` is not a terminal-voltage observation.
DC working voltage concerns the capacitor terminals (Scherz and Monk,
fourth edition, §3.6.7, pp. 329–330). A matching COUT capacitor and finite
positive applicable DC rating are required. Voltage greater than that rating
is HARD. The former universal 1.25 multiplier is removed: a derating policy requires part/conditions-specific
evidence. Polarity, ripple, transients, capacitance, ESR, lifetime and thermal
constraints are not evaluated.

### Op-amp pack

For each matching op-amp component, `rule_evidence.opamps` is keyed by
component ID. Each declaration requires a source and assessments of **all
required** supply decoupling and DC bias-return paths for that device:

- `decoupling` is `connected`, `absent` or `unknown`. Connected
  additionally requires a nonempty `decoupling_capacitors` list of
  matching capacitor IDs. In v1, a normalized reference must be nonblank
  and identify exactly one component key under the same scoped-evidence
  whitespace trimming. That key and its stored part ID must both exactly
  equal the normalized reference, and the part must be a capacitor.
  Every component kind counts toward ambiguity: e.g., keys `"C1"` and
  `" C1 "` prevent either spelling from establishing decoupling, regardless
  of kind or insertion order. A uniquely padded key is also ineligible;
  make its key and stored ID canonical and remove any competing key before
  supplying the reference. A padded reference to a unique canonical
  capacitor is still accepted. Any unresolved required reference yields
  OPAMP_DECOUPLING_UNKNOWN and incomplete coverage, not partial approval.
  Explicit absence of a required path is CONFLICT,
  not a universal hard rating violation.
- `bias_return` is `present`, `absent` or `unknown`. Explicit
  absence of a required DC return path is HARD. A return need not be a
  resistor named RBIAS. Unknown applicability or path coverage is MISSING_DATA.

A name, capacitor value, or free-text AC-coupling intent cannot establish
connectivity. These scoped assertions are not pin-level graph analysis or
qualification of decoupling values, layout, impedance, or bias performance.
An absent declaration cannot also name connected capacitors.

The version 0.0.3 op-amp pack withholds ambiguous references without
changing v1 canonical bytes or the identity domain. Component keys, IDs,
internal whitespace and case remain unchanged; only scoped evidence
references and sources undergo the existing validation-time trimming.
Equivalent trimmed references to the same ambiguous component set
still have the same content identity and now both withhold the connected
conclusion. Pack version distinguishes the changed evaluation semantics,
not a new state or report schema.

### Engineering basis and remaining contract

- [All About Circuits: series circuits](https://www.allaboutcircuits.com/textbook/direct-current/chpt-5/simple-series-circuits/)
  and [power equations](https://www.allaboutcircuits.com/textbook/direct-current/chpt-5/power-calculations/):
  series current and per-resistor Joule heating.
- [Murata: capacitor terminal voltage rating](https://www.murata.com/en-us/support/faqs/capacitor/ceramiccapacitor/char/0008):
  illustrates the distinction between applied voltage and rating for MLCCs;
  actual part specifications and operating conditions still control.
- [Analog Devices AN-937](https://www.analog.com/en/resources/app-notes/an-937.html)
  and [AN-581](https://www.analog.com/en/resources/app-notes/an-581.html):
  actual DC paths and supply decoupling matter, not labels or universal values.
  [Self-biasing amplifier example](https://www.analog.com/en/resources/design-notes/accoupled-amplifier-requires-no-dc-bias.html)
  demonstrates why a missing named external resistor alone is not a violation.

[Issue #3](https://github.com/bio-comp/circuit-ci/issues/3) owns the broader
pin/net connectivity, provenance, applicability and operating envelopes,
and applied-edit verification contract. The bounded v2 PSU slice adds the
specific typed connectivity and edits above; the bounded envelope request above
adds one R1 interval with fixed R2/Vin as a library API. General applicability,
multi-parameter envelopes, machine-report/gate integration and EDA integration
remain unimplemented.
The scoped declarations above are a limited interface, not a replacement
for that contract. A passed check does not establish physical acceptance.

## Target conceptual pipeline — not runnable today

1. `StateBuilder` would assemble a sourced, connectivity-aware
   `CircuitState` (**no StateBuilder implementation exists**).
2. A future `Proposer` would construct a validated plan (**no automated
   Proposer exists**; legacy `ProposedChange` remains non-executable).
3. A future general verifier would extend the bounded v2 PSU before/after
   verification to broader applicability/coverage and sourced engineering rules.
4. A future decision layer would integrate the present fail-closed rule
   aggregation with qualified simulation and measurement evidence.
5. Optional SPICE execution and measured hardware observations would provide
   distinct simulation/physical evidence when safe and qualified.
6. A measurement planner might emit executable `MeasurementPlan` instructions
   when more evidence is required (**currently only a model/schema**).

Future EDA analysis should integrate a version-qualified KiCad Happy CLI
rather than recreate its general schematic parser. Product sourcing,
observability and physical testing remain separately scoped future work.


## Inventory-to-observation composition (7C.2)

The provider-specific library entry point is
`circuit_ci.providers.digikey.resolve_inventory_gaps(request, client=None)`.
It accepts a closed `DigikeyInventorySourcingRequestV1` with
`request_version="v1"`, `execution_mode="MOCK"` or `"OFFLINE"`, lists of
`InventoryRequirementV1` and `InventoryUnitV1`, and a list of
`DigikeySourcingIntentV1` (requirement ID, requested packaging, optional
required current SKU and optional historical SKU hint). An intent must refer
to a distinct declared requirement; omitting one is explicit. No caller
allocation is accepted. Duplicate requirements, units, or intents, unknown
intent references, malformed nested inputs, mode mismatches, and batches with
more than two positive uncovered cut-tape intents are rejected before any
supplier activity, even without a client.

Allocation is one deterministic batch pass through the existing allocator:
ascending requirement and unit identifiers, exact manufacturer/MPN and required
revision, owned, available, condition- and revision-verified units with known
revision. Allocated unit identifiers give the covered quantity, and the gap
retains uncovered quantity (including spares). This is declared reuse, not a
physical audit or reservation. The report independently recomputes the full
allocation when validated to reject locally balanced but globally overlapping
or incorrectly assigned claims; this is a verification pass, not a second
allocation for dispatch.

The optional injected client must match the batch's non-live execution mode.
The caller owns its lifecycle; the composition never constructs a client,
loads settings or credentials, opens a real supplier connection, parallels,
or adds retries. Covered requirements, missing intent, unsupported packaging,
missing client and authorization-blocked requirements retain explicit
`COVERED`, `MISSING_INTENT`, `UNSUPPORTED_PACKAGING`, `NO_CLIENT` or
`AUTHORIZATION_BLOCKED` reasons without supplier observations. Each remaining
eligible positive gap invokes the existing adapter once, using the same
client. Its quota latch prevents subsequent wire requests, while its
per-gap failure evidence is retained. The final validated attempt's
UNAUTHORIZED or FORBIDDEN result stops all later eligible dispatches in this
invocation, including when an unresolved 401 ends in a local request-budget or
quota refusal. The original outcome and evidence are preserved; a recovered
401 does not block later dispatches. Independent nonterminal failures do not
delete other observations.

The closed `DigikeyInventorySourcingReportV1` retains the validated request,
client availability, complete sorted `lines` (gap plus either exact bound
supplier request and complete observation or explicit not-attempted reason),
and permanently false `live_procurement_qualified` and
`physical_fit="UNVERIFIED"`. Its validator binds all gaps to recomputed
allocation, all requests to intent, all observations to requests and transport
mode, and subsequent lines to preceding shared-client evidence. The
same terminal authorization transition governs both execution and verification.
The report reuses the client's pricing-identifier validation: a locally invalid
MPN requires an unattempted `INVALID_IDENTIFIER` hold, even after quota is
latched; a valid MPN cannot claim that refusal. Each per-requirement request
budget starts fresh, so budget exhaustion requires attempt evidence, whereas a
caller-owned MOCK client can already have latched quota at entry. Initial
quota is unknown; invalid identifiers do not resolve that uncertainty. Any
other valid-identifier path passes the initial quota check unless it explicitly
reports local quota exhaustion. Once unlatched state is established, a later
quota refusal requires an observed latch (HTTP 429 or zero remaining quota,
including on a successful response). Missing quota headers do not latch it.

A cached token is initially possible and may expire at any time; observation
timestamps cannot establish token expiry. Failed OAuth acquisition or exhausted
applicable request budget excludes usable token reuse until reacquisition. An
actual attempted transport failure need not close the client; a local
`TRANSPORT_UNAVAILABLE` refusal before an attempt establishes irreversible
closure, including when a previous stage succeeded. Later valid identifiers
cannot produce wire evidence after closure, but logging refusal still precedes
the closed-client check. A MOCK client cannot claim `LIVE_ACCESS_NOT_ENABLED`.
These are internal consistency constraints, not authenticity or physical truth. A catalog match
does not establish the required physical revision. Repeated observations of
one variant are not independent supplier allocations and are not aggregated.

Use `report.model_dump()` / `DigikeyInventorySourcingReportV1.model_validate()`
for Python (exact Decimal values required); use `report.model_dump_json()` /
`DigikeyInventorySourcingReportV1.model_validate_json()` for JSON. The latter
rejects duplicate keys and fractional number tokens and routes nested
observations through the qualified observation decoder before closed
validation, preserving Decimal coefficient/exponent without binary floating
point. A naive strict envelope around a 7C.1 price-bearing observation does
not provide that JSON decoding boundary. No raw responses or credentials
are retained. The report does not add delivery, cost, tax, shipping, order
increment, stock commitments, CAD or electrical feasibility claims, nor does
it change the 7A evidence vocabulary.

The maintained synthetic LAN Lantern scenario exercises covered, partially
covered (including a spare) and uncovered requirements and ineligible units;
the synthetic SPD Inspector identity case preserves the exact TE MPN and
historical SKU hint without representing actual inventory or prices.
