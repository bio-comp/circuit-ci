# CLI — current reporter behavior and limits

The implemented command is the single root-level Typer invocation, available
as both `cci` and `circuitci`. A named `lint` subcommand is **not** currently
implemented:

```bash
uv run --locked cci docs/example_state_psu.yaml --pack psu
uv run --locked circuitci docs/example_state_psu.yaml --pack opamp
uv run --locked cci docs/example_state_psu.yaml --pack psu --out result.json
```

The CLI parses YAML or JSON into `CircuitState`, executes the selected *experimental*
PSU or op-amp rule pack, and writes `LinterResult` JSON to stdout unless
`--out` is provided. When `--out` is used, stdout reports the output path.
Unrecognized rule-pack names and invalid/missing inputs are CLI errors.

### YAML input contract

The input is a single UTF-8 document. Files ending in `.json` (case-insensitive)
use strict JSON parsing; all other paths use the existing safe YAML parser.
There is no fallback from invalid JSON to YAML. JSON duplicate keys, non-finite
constants and decimal range errors are input errors. YAML input follows the
existing safe resolver; quote opaque strings that would otherwise resolve as
non-string scalars. Mapping keys must resolve to
strings under PyYAML's safe resolver (quote keys such as numeric-looking
component IDs or YAML 1.1 boolean-like words). Keys must be unique within
each mapping, at every depth, even when repeated values are identical.
Ordinary anchors and aliases are permitted subject to the state schema;
each referenced mapping is checked before safe construction. Merge keys
(`<<` with the YAML merge tag), non-string or complex keys, and special
collection tags such as `!!omap`, `!!pairs` and `!!set` are rejected.
A quoted literal string key `"<<"` is not a merge instruction.

Ambiguous mappings, YAML syntax errors, invalid UTF-8, and malformed
scalar values that fail lexical validation or safe construction are input
errors (exit 2, diagnostic on stderr, no verdict JSON).

Scalars resolved or explicitly tagged as YAML null must contain exactly
`~`, `null`, `Null`, `NULL`, or empty scalar content. Malformed explicit
nulls (for example `!!null -1`) fail lexical validation before construction;
valid nulls remain subject to the schema's nullable-field contract. Ordinary
quoted strings are not reinterpreted as null.

Numeric scalars resolved or explicitly tagged as YAML integers or floats
must satisfy the following syntax before conversion. The existing YAML 1.1
resolver is unchanged; explicit numeric tags additionally support the
documented forms below.

- Integers: a single optional leading sign; decimal integers without
  leading zeroes (except zero itself), leading-zero octal, `0b` binary,
  `0x` hexadecimal, or base-60 with a positive leading integer group
  and subsequent one- or two-digit groups from 0 through 59.
- Floats: a single optional leading sign and a decimal mantissa with at
  least one digit, with optional decimal point and exponent (optional
  exponent sign). For base-60 floats, the leading group is a nonnegative
  decimal integer, subsequent groups are integers from 0 through 59
  written with one or two digits, and only the final group may have a
  decimal fraction. Explicit float tags may omit the decimal point, e.g.
  `!!float 15` or `!!float 0:15`.
- Preserve YAML digit-group underscore separators in the leading integer
  and fractional runs and the binary/octal/hexadecimal runs, but require
  actual digits for a numeric mantissa or base-prefixed integer. Internal
  signs, out-of-range base-60 groups, embedded whitespace and exponents
  inside base-60 notation are invalid.
- Interpret base-60 floats as an exact base-60 integer part plus the final
  base-10 fraction, then round once to binary64. Decimal and base-60
  nonzero values that round to zero and finite syntax that overflows to
  infinity are rejected; legitimate signed zero remains valid and
  normalizes to zero.
  Representable subnormals and ordinary finite binary64 rounding remain
  supported. Non-finite quantities cannot pass state validation.

This numeric contract retains valid supported YAML forms without relying
on the permissiveness of the upstream scalar constructor. No output file
is created or overwritten on input validation failure; an existing file is unchanged and must not be mistaken for a result
of the failed invocation. Both parsers feed the same strict v1 schema.
Omitting `schema_version` uses the bounded v1 legacy migration; unknown
outer or nested fields (including a misspelled `missing_prerequisites`) and
invalid structured values cause a nonzero input-validation failure without a
verdict. Schema errors retain the existing nonzero failure behavior;
this does not introduce a new process-status policy.

The required caller label `version` is preserved in `audit.caller_version`.
`audit.state_version` is now the derived `sha256:v1:<hex>` content identity,
not that label. Old reports with only a caller label are not v1-bound.
See the [canonical projection](01_architecture.md#state-ingress-and-content-identity-v1)
for numeric, timestamp, mapping and sequence semantics.


**Critical process-exit limitation:** The current implementation can emit
`{"status": "HARD_FAIL", ...}` while the process exits **0**. This makes
`cci` a *JSON reporter*, not a safe shell/CI policy gate: `set -e` and
a passing command exit status do not mean the design passed. Consumers must
parse and evaluate the JSON verdict themselves. The illustrative YAML above
returns MISSING_DATA because it supplies no scoped rule evidence. See the
[rule evidence contract](01_architecture.md); statuses are not design-qualified. The future reporter-vs-gate semantics
and fail-closed exit contract belong to
[issue #12](https://github.com/bio-comp/circuit-ci/issues/12);
the current documentation does not change CLI exit-code behavior.

Planned, not implemented: `cci lint`, `cci verify`, and `cci report`.
Applying `ProposedChange`, running SPICE, and creating a measurement plan
are also **not** supported by the current CLI.
