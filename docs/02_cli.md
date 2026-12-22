# CLI — reporter and explicit engineering gate

The implemented command is the single root-level Typer invocation, available
as both `cci` and `circuitci`. A named `lint` subcommand is **not** currently
implemented:

```bash
uv run --locked cci docs/example_state_psu.yaml --pack psu
uv run --locked circuitci docs/example_state_psu.yaml --pack opamp
uv run --locked cci docs/example_state_psu.yaml --pack psu --out result.json
```

The CLI parses YAML or JSON into the explicitly dispatched versioned state,
executes the selected *experimental* pack, and writes ordinary `LinterResult`
JSON to stdout unless `--out` is provided. When `--out` is used, stdout
reports the output path. V1 supports PSU and op-amp; opt-in v2 supports PSU only.
Unrecognized rule-pack names and invalid/missing inputs are CLI errors.

For a v2 PSU state, use the optional `--plan PATH` on either alias:

```bash
uv run --locked cci docs/example_state_v2_psu.yaml --pack psu --plan docs/example_plan_v1_psu.yaml
uv run --locked circuitci docs/example_state_v2_psu.yaml --pack psu --plan docs/example_plan_v1_psu.yaml --out report.json
```

The [state](example_state_v2_psu.yaml) and [plan](example_plan_v1_psu.yaml)
are synthetic controls; JSON equivalents also work. A valid plan yields a
paired change report with ordered edit records and `before.state`,
`before.result`, `after.state`, and `after.result`. The example changes
R1 from 100 to 1000 ohms and produces AUTO_PASS before, HARD_FAIL after.
A supported rewire invalidates the divider declaration; the after result
can be MISSING_DATA. See the [plan contract](01_architecture.md#atomic-change-plans-and-paired-reports).
Plans on v1 states or the op-amp pack are unsupported; legacy ProposedChange
parameters are never translated. By default, validly evaluated paired reports
exit 0 even with nonpassing findings. The explicit `--gate` option instead
selects the after-state verdict for exit policy; a genuine repair can pass
and an unchanged state follows its resulting engineering verdict.

### V1 op-amp decoupling references

Quote identifiers in YAML when their spelling matters. Component keys and
stored IDs retain their exact spelling; decoupling references use the
existing scoped whitespace trimming. A required reference must resolve
to a nonblank, unique canonical key whose stored ID also matches and whose
kind is capacitor. If a state contains both `"C1"` and `" C1 "`, either
reference spelling is unresolved (regardless of the competing part's kind).
A lone padded component key is also unresolved; canonicalize the key and
stored ID and remove any competing key. A padded reference to an otherwise
unique canonical capacitor remains valid. The op-amp pack (version 0.0.3)
reports OPAMP_DECOUPLING_UNKNOWN and incomplete mandatory coverage for
unresolved references; independent HARD findings still take precedence.
Without `--gate`, this is a successfully reported non-passing verdict (exit 0).
With `--gate`, the same delivered result exits 3; neither mode changes input
validation or electrical rules. The validated-state digest is unchanged.
See the [op-amp rule contract](01_architecture.md#op-amp-pack).

### PSU rating messages

Read the status and structured findings for the decision. The message
keeps the nominal rating digits and may show an exact fraction in watts
when rounding would obscure the comparison. For example, a 12 V source
across an ideal unloaded 100 Ω and 1002 Ω pair can yield
`3600/303601 W > supplied rating 0.01185766845300246 W` for R1.
The fraction is lossless even under a supported non-default CPython
integer-string conversion limit; the reporter does not modify that limit.
It describes the nominal calculation and conveys no measured precision
or physical design approval. See the [calculation contract](01_architecture.md).

### Nominal CLI only

Both installed aliases continue to evaluate the nominal PSU rules. No CLI
argument consumes the bounded operating-envelope request in
`circuit_ci.packs.psu.envelope`, and `tolerance_pct` remains unevaluated: it is
never silently converted into a range. Calling `evaluate_divider_envelope` is a
separate Python library operation. Machine-readable report and `--gate`
integration for range results remains in the #12B slice of
[issue #12](https://github.com/bio-comp/circuit-ci/issues/12).

### Output-file contract

For ordinary and paired reports, `--out PATH` accepts a new report file or
intentionally replaces an existing **distinct regular file**. The parent
directory must already exist. The reporter rejects a destination identifying
the state or plan input, including alternate relative path spellings and
existing hard-link aliases (filesystem device and inode identity). A final
symbolic-link destination is rejected, even if it points to a different
file or is dangling; a symbolic link in a parent-directory path is allowed.
The operand must name a file: a trailing separator or terminal dot or
parent component is a usage error, even if stripping it would name a
regular or absent file. Intermediate dot components and dots in file names
are allowed. The parent path must resolve through the filesystem, following
directory links before parent steps; invalid intermediate components are
not simplified away. Directories and other nonregular destination entries
are rejected.

After successful validation and evaluation, the complete JSON is written
and closed in a uniquely named temporary file in the destination directory.
Both destination checks and staging use the resolved parent directory,
without following the final entry. The destination is checked again and
the temporary file atomically replaces the destination entry using the
filesystem's rename operation. An existing
report's other hard links are not modified. The new entry has the temporary
file's restrictive permissions (on POSIX, normally 0600, subject to the
process umask), ownership and other metadata; the previous inode and its
metadata are not retained. Creation and replacement require the applicable
parent-directory permissions; a read-only destination file alone does not
necessarily prevent directory-entry replacement. No directories are created.

A rejected destination is a usage error (exit 2); an expected filesystem
error during delivery is an execution failure (exit 1). Both produce a
diagnostic on stderr, no stdout and no success receipt. A failed write or
replacement leaves any prior report unchanged, or an absent report absent.
The staging file is removed on failure when filesystem permissions and
availability permit cleanup. The success receipt echoes the supplied operand
only after replacement completes. Consumers must not interpret a retained prior
report as the result of a failed invocation. Input-validation behavior,
stdout-only JSON and reporter exit zero for a successfully delivered
non-passing engineering verdict remain unchanged.

These guarantees apply to ordinary filesystem operation with stable path
bindings and atomic same-directory replacement. They are not a guarantee
against concurrent path/input modification, a hostile filesystem, or
power-loss durability; the caller must keep inputs and paths stable.

### YAML input contract

Each state and plan input is a single UTF-8 document; both use the same lexical path. Files ending in `.json` (case-insensitive)
use strict JSON parsing; all other paths use the existing safe YAML parser.
There is no fallback from invalid JSON to YAML. JSON duplicate keys, non-finite
constants and decimal range errors are input errors. YAML input follows the
existing safe resolver; quote opaque strings that would otherwise resolve as
non-string scalars. Mapping keys must resolve to
strings under PyYAML's safe resolver (quote keys such as numeric-looking
component IDs or YAML 1.1 boolean-like words). Keys must be unique within
each mapping, at every depth, even when repeated values are identical.
Ordinary anchors and aliases are permitted subject to the relevant schema;
each referenced mapping is checked before safe construction. Merge keys
(`<<` with the YAML merge tag), non-string or complex keys, and special
collection tags such as `!!omap`, `!!pairs` and `!!set` are rejected.
A quoted literal string key `"<<"` is not a merge instruction.

Ambiguous mappings, YAML syntax errors, invalid UTF-8, and malformed
scalar values that fail lexical validation or safe construction are input
errors (exit 2, diagnostic on stderr, no verdict JSON).
Double-quoted Unicode escapes above U+10FFFF (for example `"\U00110000"`
or `"\UFFFFFFFF"`) are lexical errors in both state and plan. Valid escapes,
escaped backslashes and single-quoted literal text retain their meaning.
The local loader adapts the specific locked PyYAML scanner errors without
changing the global safe loader or swallowing unrelated internal exceptions.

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
of the failed invocation. Both parsers feed strict state or plan validation.
Omitting `schema_version` uses the bounded v1 legacy migration; v2 must be explicit.
The plan requires explicit `edit_version: v1`. Unknown
outer or nested fields (including a misspelled `missing_prerequisites`) and
invalid structured values cause a nonzero input-validation failure without a
verdict. Installed commands report schema and plan-binding/application errors
on stderr at exit 1 and unsupported pack/state/plan usage at exit 2.
Schema errors retain the existing nonzero failure behavior;
this does not introduce a new process-status policy.

The required caller label `version` is preserved in `audit.caller_version`.
`audit.state_version` is the derived `sha256:v1:<hex>` or `sha256:v2:<hex>`
content identity, not that label. A paired report binds both results separately. Old reports with only a caller label are not v1-bound.
See the [canonical projection](01_architecture.md#state-ingress-and-content-identity-v1)
and [v2 projection](01_architecture.md#typed-connectivity-and-identity-v2)
for numeric, timestamp, mapping and sequence semantics.


### Process-exit modes

Default reporting retains the established successful
report-delivery exit 0 regardless of engineering verdict. Explicit `--gate`
returns exit 0 only for the typed `AUTO_PASS` verdict, and exit 3 for
`HARD_FAIL`, `MISSING_DATA`, `CONFLICT_REQUIRES_REVIEW` or
`MARGINAL_REVIEW`. Missing, unknown, non-enum or unsupported statuses also
fail closed (3). For ordinary reports select `status`; for paired reports
select `after.result.status` even if `before.result.status` was different.
Neither `--gate` nor a pass claims design safety or physical validation.

| Outcome | Default reporter | Explicit `--gate` |
| --- | ---: | ---: |
| Valid, delivered `AUTO_PASS` | 0 | 0 |
| Valid, delivered `HARD_FAIL` | 0 | 3 |
| Valid, delivered `MISSING_DATA` | 0 | 3 |
| Valid, delivered `CONFLICT_REQUIRES_REVIEW` | 0 | 3 |
| Valid, delivered `MARGINAL_REVIEW` | 0 | 3 |
| Schema, version, plan or controlled execution failure | 1 | 1 |
| Usage, lexical input or unsupported combination | 2 | 2 |
| Invalid `--out` destination (usage) | 2 | 2 |
| Report delivery/write/replacement failure | 1 | 1 |

The gate evaluates the typed engineering result, not rounded numbers,
rendered messages, finding order or whether edits changed values. Report
delivery is completed **before** gate exit 3 is returned; a delivery failure
retains its original exit 1/2 and cannot claim a gate result. In stdout mode,
JSON is still emitted to stdout; diagnostics remain on stderr. An absent
stdout stream (for example, descriptor 1 closed before invocation), or an
expected stdout write or flush failure (including a closed pipe), is a
controlled execution failure (exit 1), never a completed reporter or gate
verdict: the report is explicitly flushed before any verdict is claimed, and
intentional redirection to a functioning destination such as the null device
remains supported. Bytes that were already written cannot be retracted;
partial output is invalid and must not be parsed or treated as a fresh
engineering report after failure. A failed stream is redirected to a sink only
after its I/O failure so interpreter-shutdown flushing cannot override exit 1;
when the stderr diagnostic itself cannot be delivered, stderr is settled the
same way. If recovery itself fails, the CLI terminates with exit 1 without
another shutdown flush. A diagnostic is written to stderr when that stream is
available. A failed stdout receipt after atomic file replacement also exits 1;
the committed file remains.
In `--out` mode, the
existing post-write receipt is preserved, even for a delivered
nonpassing gate result. Consumers must check the actual process status of
**this invocation**, not only whether a report path already exists, its
modification time, or its previously computed digest: a delivery failure can
leave a previous AUTO_PASS report intact.

For reliable shell consumption, use a fresh report path per invocation and
capture the command exit directly, before other shell commands overwrite `$?`:

```bash
uv run --locked cci docs/example_state_v2_psu.yaml --pack psu --plan docs/example_plan_v1_psu.yaml --gate --out gate-run-001.json
```

The example intentionally reports an after-state HARD_FAIL (exit 3), so under
`set -e` subsequent commands do not execute. For conditional handling in
Bash, use `if uv run --locked cci ... --gate --out "$run_report"; then ... else
  code=$?; ... fi`; the immediate branch captures the gated process status.
Choose a unique `$run_report` for each run; do not reuse an old report as proof
of fresh acceptance. `--help` is independent of rule evaluation and exits 0.
The illustrative v1 YAML without scoped evidence returns MISSING_DATA.
See the [rule evidence contract](01_architecture.md) and
[issue #12](https://github.com/bio-comp/circuit-ci/issues/12).

Planned, not implemented: `cci lint`, `cci verify`, and `cci report`.
Applying legacy `ProposedChange`, arbitrary edits, running SPICE, and creating a measurement plan
are also **not** supported by the current CLI.
