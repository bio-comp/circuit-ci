# Embedded build examples

Run commands from the repository root. These are source prototypes and synthetic
host tests for a network companion and a portable DDR4 SPD reader. All interfaces,
power, indication accuracy and enclosure behavior still need bench verification.

| Path under `examples/build_cases/` | Purpose |
| --- | --- |
| `companion/firmware/Lantern/` | ESP32-S3, local interface display, optional M5Stack U138 and Wi-Fi fallback |
| `spd/reader/` | Read-only identification of a supported DDR4 SO-DIMM via a dedicated SPD bus |
| `check-hosts.sh` | Synthetic C++17 production USB/UART, SPD transaction/GPIO, CRC and decoder tests |
| `replay.py` | Reproduce the legacy Circuit-CI reporter's treatment of 19 declared evidence gaps |
| `companion/preflight.py` | Declared-evidence preflight for the standalone USB/Wi-Fi edition (Issue #23) |
| `companion/feasibility.py` | Declared-scope feasibility check: one display demand, alternative control routes, existing allocator/preflight composition (Issues #5/#23) |

## Test the examples

```bash
bash examples/build_cases/check-hosts.sh
uv sync --locked
uv run --locked python examples/build_cases/replay.py
```

The first command needs Python 3, Bash, Node.js and a C++17 compiler. Set `CXX` to change
the compiler executable. The second workflow uses the repository lockfile.
On historical main `bb15beaaadab615c026784e2f67c9aa01ca53755` the replay exited 1:
all 19 inputs with declared prerequisites returned `AUTO_PASS`. Issue #2 corrected
this behavior. Current main reports `MISSING_DATA` for all 19; reporter process
exit 0 establishes execution, not electrical approval. The replay exits 0 only
for expected verdicts bound to the independently derived v1 state identity
caller label, and expected `electronics_psu` pack identifier; 1 for unexpected
verdicts; and 2 for unusable reporter execution/output (including a different
input with the same label or a genuine report from another pack). Pack version
is report metadata, not an exact replay acceptance requirement; the local gate
qualifies the exact source and installed runtime. Issue #12 owns any future
process-level verdict contract.
Host tests and replay are maintained CI and pre-push checks.

## Run the standalone engineering preflight

`companion/preflight.py` evaluates a sanitized declaration of the LAN Lantern
USB/Wi-Fi edition and reports `SUPPORTED_DECLARED_CONFIGURATION`,
`CONTRADICTORY_CONFIGURATION` or `MISSING_EVIDENCE`. It covers the declared
board model, revision and touch variant, required display and page controls,
the selected USB-only power arrangement, U138 power/UART disconnection,
firmware target and source provenance. A contradiction outranks unrelated
missing evidence. Freenove's model-level touch designation is evaluated
independently of the declared physical touch variant.

```bash
uv run --locked python examples/build_cases/companion/preflight.py \
  examples/build_cases/companion/preflight_cases/supported_standalone.json
uv run --locked python examples/build_cases/companion/preflight.py \
  examples/build_cases/companion/preflight_cases/contradiction_plus_missing.json --json
```

Declaration ingress is intentionally strict: duplicate JSON object keys
(including escaped spellings that decode to the same key), invalid UTF-8,
truncated JSON, `NaN`/`Infinity`, isolated Unicode surrogates, excessively deep
nesting and non-Boolean values for Boolean evidence are rejected rather than
coerced. Valid escaped surrogate pairs and ordinary supplementary-plane text are
preserved. The first engineering action in every report is the
power/connection prerequisite, and every action that could lead to a USB
connection repeats the deenergize and verify-both-U138-leads-detached
prerequisite. Until USB-only power and the detachment of both U138 leads are
declared and consistent, powered display, bootloader and touch checks are
deferred; unpowered inspection and offline software checks remain available. If
only the observed USB power source is unrecorded, the report points to the
documented single-USB-cable bring-up.

Report output keeps declared detail text inside its own detail by escaping line
breaks, control characters and Unicode line separators for single physical
lines. Normal report delivery writes strict UTF-8 bytes to CLI stdout even when
`PYTHONIOENCODING` would force ASCII; output delivery failure is reported on
stderr and is not treated as success.

Remaining physical commissioning is reported separately. The report always
records `physical_acceptance: NOT_ESTABLISHED`, so a supported declaration or
successful software check is never hardware acceptance. `software_qualification`
summarizes declared software check results, not independently verified
qualification. Firmware source-commit and artifact-digest checks establish
syntactic completeness only; they do not prove that a commit or artifact
exists, that the artifact came from that commit, or that firmware was installed.
Fixtures are synthetic. This example-local evaluator is not a new Circuit-CI
state schema or feasibility engine; generalization belongs to Issues #3 and #5.

## Check declared-scope feasibility (Issue #5 / #23)

`companion/feasibility.py` is an example-local typed evaluator for one sanitized
LAN Lantern question: can the same declared display unit support a visible
display and a usable local page-change control in the proposed enclosure, in
standalone USB/Wi-Fi mode? It compares mutually exclusive control routes
(touch or a short BOOT-button press after startup) for one display demand and
one inventory batch.

The evaluator composes existing contracts: it invokes `preflight.evaluate(...)`
for each route's declaration, and `resolve_inventory_gaps(...)` with
`execution_mode="OFFLINE"`, no client, and no intents for the display batch. It
binds candidate/route/revision tokens, allocated unit IDs, and typed enclosure
access evidence (subject + board configuration + physical unit). Shared
power/U138/edition facts must be coherent across alternatives. It does not
invent supplier offers, stock, wiring, energization, live procurement
qualification, or physical acceptance.

```bash
uv run --locked python examples/build_cases/companion/feasibility_example.py
uv run --locked python examples/build_cases/companion/feasibility.py request.json --json
```

Outputs report per-route technical support, inventory/role suitability, sourcing
disposition, access checks, software evidence, and remaining physical
verification. The overall result is narrow and conditional:
`physical_acceptance` is always `NOT_ESTABLISHED` and
`live_procurement_qualified` is always `False`.

Reporter process exit semantics:

| Operation | Exit |
| --- | --- |
| Delivered valid configuration report | 0 |
| Delivered valid contradictory report | 0 |
| Delivered valid missing-evidence report | 0 |
| Invalid declaration or unreadable input | 2 |

## Compile the network companion

[Build and onboarding](companion/firmware/BUILD.md) includes an isolated sketchbook,
the vendor commit and exact archive versions, board options, and the USB setup
procedure. The sketch targets Freenove FNK0104A/B (2.8-inch ILI9341) with the
Espressif core 3.2.0. Optional U138 firmware is queried over UART. Remove both
the U138 power and UART leads before connecting a computer. The device can run
the status and animation pages without network credentials. It does not request
Proxmox data. The USB setup page only sends credentials to the selected serial
device; its on-device settings are not encrypted by this example.

## Model an optional Proxmox guest card

Run `node examples/build_cases/companion/tests/proxmox/check.mjs` for 12 synthetic
cases. The model counts visible QEMU and LXC guests, categorizes unknown statuses
and distinguishes an empty visible set from access, transport, service, schema
or freshness errors. The 60-second freshness window is a display policy. An
empty visible set cannot establish how many guests a cluster has. Transport
trust, HTTP status and data age are supplied by the fixture. This model performs
no API request or certificate validation and is separate from the firmware's
three current pages.

## Compile the SPD reader

The sketch targets Seeed XIAO ESP32-C5 and an SSD1306 128×64 OLED at address
0x3c. Use Arduino CLI 1.3.1, Espressif core 3.3.5 and U8g2 2.35.30 in an
isolated sketchbook, with the Espressif package index configured.

```bash
arduino-cli core install esp32:esp32@3.3.5
arduino-cli lib install U8g2@2.35.30
arduino-cli compile --warnings all --fqbn esp32:esp32:XIAO_ESP32C5 examples/build_cases/spd/reader
```

Inspect `reader.ino` for the two separate buses and button assignment. The example
requires one module on a qualified carrier. Connector orientation, VDDSPD under
load, return paths, pull-ups, level translation, ESD and power-off insertion need
separate qualification before connecting a DIMM. Running the host test needs none
of this hardware.

The reader's supported decode subset is DDR4 SPD 1.1, symmetric, monolithic,
64-bit unbuffered SO-DIMMs with one or two ranks and x8 or x16 chips. It reads
two 512-byte images, checks for short reads, aliasing and disagreement, and
checks the CRCs covering the base and module-specific fields. It never sends a
nonvolatile data write or write-protection command. Page selection and address
pointer transactions use I²C write direction on the wire. Manufacturer IDs and
module serial data on the second page do not have those CRCs. Declared timing
and capacity are metadata; there is no memory-cell read/write test.

## Target compile observations and provenance

These observations identify particular builds, not a promise of bit-identical
rebuilds. The R1 final source compilation was performed at
`1133b91ec327db1e73fbb0d95336ef98e8d217cb` (tree
`65b568b5f8193175872116e0c239162c69c04867`), with isolated macOS ARM64
environments, the official Espressif board manager index, Arduino CLI 1.6.0
(S3) and 1.3.1 (C5), the pinned Freenove archives/profile in BUILD.md, and
U8g2 2.35.30 from the Arduino library index. Both used `--warnings all`.
The R1 final application artifacts were:

| Target | Program bytes | Global bytes | SHA-256 of application binary |
| --- | ---: | ---: | --- |
| S3, core 3.2.0 | 971594 | 47476 | `d86a4d44d75c5de5ff4a82829a6ee954a928be29b8871e948ee6f254047250e5` |
| C5, core 3.3.5 | 316290 | 18324 | `7f85af1e2350fd4cab0987c4fff5b9ffac8217f3cc7f2f1467399fef076a0a10` |

The earlier C5 hash
`24746ea4fb97724b69c6551a1a8fc9270e306bbf3b4889075d6204485cd62cf5`
was an intermediate R1 compile observation, not the final-source artifact.
Its exact full source commit was not established (the first compilation was
during local editing). Older unbound build observations remain in Git history
and are not candidate qualification evidence.

### R2 source compilation (December 1, 2026)

Source commit `447e117233523fbb484b449db4dd71a16b2dc61b`, tree
`435cfb29075737cbc7571ec6d65b862b8b3cc088`, was clean for both fresh
builds. The firmware subtree identities were
`dc2d14f5b0625a8e9d33f78249ff1e7c760b368d` (Lantern) and
`4e58e1f262320d264c4e56244dbfdcf58a4708ac` (SPD reader).
The SPD reader tree is identical to the R1 final source tree; it was
nevertheless recompiled. The subsequent documentation-only commit adds
these observations without changing either firmware subtree.

| Target | Toolchain | Program bytes | Global bytes | Application SHA-256 |
| --- | --- | ---: | ---: | --- |
| S3 | CLI 1.6.0, ESP32 core 3.2.0, Freenove TFT_eSPI 2.5.43 / Setups 1.3 | 971806 | 47476 | `ea07772518c9d2f055134528b0a48462e0bc818da2695b4dcc9a1db22c9f9003` |
| C5 | CLI 1.3.1, ESP32 core 3.3.5, U8g2 2.35.30 | 316290 | 18324 | `32dc9f236d0a43197d6e3db7a39c1c8028d43716c8bf95b188b5c9cf8eb13dd4` |

The installed isolated R1 package and library trees were reused; each
build used a new output directory and `--clean --warnings all`.
Use the isolated config files and the matching CLI versions described
above; run from the checkout root:

```bash
arduino-cli --config-file "$S3_CONFIG" compile --clean --warnings all \
  --fqbn esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PSRAM=opi \
  --build-path "$S3_OUT" examples/build_cases/companion/firmware/Lantern
arduino-cli --config-file "$C5_CONFIG" compile --clean --warnings all \
  --fqbn esp32:esp32:XIAO_ESP32C5 \
  --build-path "$C5_OUT" examples/build_cases/spd/reader
```

Both commands exited zero. S3 emitted 64 warning lines (including the
vendor library's missing SPI touch chip select, indentation and
initializer warnings); C5 emitted 38 warning lines (initializer,
literal-suffix and unused-code warnings). These are compiler
observations, not warning-free builds. Distinct C5 artifact hashes
despite identical firmware inputs do not establish bit reproducibility.
No device was flashed or energized.

The host suite includes the Arduino core's single-argument `bit` macro
during SPD header compilation. Target compiles and host tests do not establish
physical commissioning, and neither target has been flashed in these checks.

## SPD protocol evidence and limits

The edge oracle asserts independent expected wire sequences for both complete
images, both dummy-byte ACK variants, repeated START, page identity, read-only
pointer/read addresses, ACK ownership and terminal NACK. It rejects missing
send, reversed bit order, inverted master ACK, missing repeated START,
wrong bank address and missing STOP mutations. Synthetic line faults do not
establish electrical safety or physical timing compliance.

Primary transport references: [Microchip DS20005271C](https://ww1.microchip.com/downloads/aemDocuments/documents/MPD/ProductDocuments/DataSheets/34AA04-4Kbit-I2C-Serial-EEPROM-with-Software-Write-Protect-Data-Sheet-DS20005271.pdf)
sections 5.1, 5.2, 8.2 and 8.3; [ST M34E04 DocID023348 Rev 7](https://www.st.com/resource/en/datasheet/m34e04.pdf)
table 2 and sections 3.8.3–3.8.4. Microchip explicitly describes NACKed
dummy bytes; ACK tolerance is an exercised compatibility case, not a claim
that every EE1004 implementation acknowledges them. The JEDEC-authored DDR4 SPD Release 3 revision 1.1 text was partially
consulted via a third-party mirror; publisher-authenticated normative text
was not independently retrieved. Three additional positive capacity, rank,
width and timing fixtures and seven rejected subset/timing fixtures use
independent CPython CRC calculation. The layout subset and synthetic fixtures are
not complete JEDEC qualification or proof of any installed EEPROM model.
DRAM UNTESTED.
