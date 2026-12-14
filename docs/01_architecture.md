# Circuit-CI architecture: current foundation and proposed pipeline

## Existing modules (experimental, not design-qualified)

1. `circuit_ci/core/schemas.py` provides Pydantic data models for state,
   proposed edits, findings, audit packets, and measurement-plan **records**.
2. `circuit_ci/packs/{psu,opamp}/pack.py` provide deterministic checks
   under explicit, narrow evidence declarations; no schematic inference.
3. `circuit_ci/core/engine.py` preserves all findings and requires
   explicit rule coverage before approval.
4. `circuit_ci/cli/app.py` validates input state and emits JSON at the root
   `cci`/`circuitci` invocation. It currently returns process exit code 0
   for a valid execution even when the JSON verdict is `HARD_FAIL`; see
   [issue #12](https://github.com/bio-comp/circuit-ci/issues/12).

Both rule-pack `lint` functions explicitly reject every non-None `plan` with
`NotImplementedError` before evaluation. No edit is applied.
`staging/spice.py` and `telemetry/events.py` are **placeholders**, not
integration adapters. No physical measurement routing is implemented.

## State ingress and content identity (v1)

The supported state schema uses `schema_version: "v1"`. An omitted version
is the sole legacy migration: the same v1 fields, defaults and validation
apply. Explicit null or any other version is invalid. Unknown fields at every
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

## Scoped rule evidence and status semantics

Both packs are version 0.0.2. Evaluation is conditional on validated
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

The `rule_evidence.output_cap` declaration supplies a finite nonnegative
steady DC voltage magnitude across COUT terminals (`dc_voltage_v`)
and source; `target_v_out` is not a terminal-voltage observation.
A matching COUT capacitor and finite positive applicable DC rating are
required. Voltage greater than that rating is HARD. The former universal
1.25 multiplier is removed: a derating policy requires part/conditions-specific
evidence. Polarity, ripple, transients, capacitance, ESR, lifetime and thermal
constraints are not evaluated.

### Op-amp pack

For each matching op-amp component, `rule_evidence.opamps` is keyed by
component ID. Each declaration requires a source and assessments of **all
required** supply decoupling and DC bias-return paths for that device:

- `decoupling` is `connected`, `absent` or `unknown`. Connected
  additionally requires a nonempty `decoupling_capacitors` list of
  matching capacitor IDs. Explicit absence of a required path is CONFLICT,
  not a universal hard rating violation.
- `bias_return` is `present`, `absent` or `unknown`. Explicit
  absence of a required DC return path is HARD. A return need not be a
  resistor named RBIAS. Unknown applicability or path coverage is MISSING_DATA.

A name, capacitor value, or free-text AC-coupling intent cannot establish
connectivity. These scoped assertions are not pin-level graph analysis or
qualification of decoupling values, layout, impedance, or bias performance.
An absent declaration cannot also name connected capacitors.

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
and applied-edit verification contract. The bounded v1 ingress and content
identity slice does not implement typed connectivity or apply edits.
The scoped declarations above are a limited interface, not a replacement
for that contract. A passed check does not establish physical acceptance.

## Target conceptual pipeline — not runnable today

1. `StateBuilder` would assemble a sourced, connectivity-aware
   `CircuitState` (**no StateBuilder implementation exists**).
2. `Proposer` would produce a typed `ProposedChange` (**no Proposer
   implementation or applying-edit engine exists**).
3. A future verifier would evaluate validated before/after changes and
   explicit applicability/coverage checks against sourced engineering rules.
4. A future decision layer would integrate the present fail-closed rule
   aggregation with qualified simulation and measurement evidence.
5. Optional SPICE execution and measured hardware observations would provide
   distinct simulation/physical evidence when safe and qualified.
6. A measurement planner might emit executable `MeasurementPlan` instructions
   when more evidence is required (**currently only a model/schema**).

Future EDA analysis should integrate a version-qualified KiCad Happy CLI
rather than recreate its general schematic parser. Product sourcing,
observability and physical testing remain separately scoped future work.
