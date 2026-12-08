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
scalar values that fail safe construction are input errors (exit 2,
diagnostic on stderr, no verdict JSON). Supported explicitly tagged scalars
retain PyYAML's safe conversion semantics, with decimal float underflow
rejected. No output file is created or overwritten on input validation
failure; an existing file is unchanged and must not be mistaken for a result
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
