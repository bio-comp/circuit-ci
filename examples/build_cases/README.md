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
for expected verdicts, 1 for unexpected verdicts, and 2 for unusable reporter
execution/output. Issue #12 owns any future process-level verdict contract.
Host tests and replay are maintained CI and pre-push checks.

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

## Historical target compile observations (before R1 correction)

| Target with the versions above | Program bytes | Reported global bytes | SHA-256 of observed application binary |
| --- | ---: | ---: | --- |
| Freenove ESP32-S3 | 969322 | 47268 | `ecab23d08ca74cced6057381ab9efbc15763536d74ce05b3dfd5db76d6d6a08a` |
| XIAO ESP32-C5 | 316242 | 18324 | `cab34fa223506ea738608944fc362e0a4028d03650a4a5b21269aefbbe0b2d75` |

Both target compilers exited zero. The C5 HAL emitted initializer warnings.
These identify observed build artifacts only. Neither sketch has been flashed
or physically measured in this qualification. The host suite includes the
Arduino core's single-argument `bit` macro during the SPD header compilation
to catch regressions that are invisible with an ordinary desktop C++ include.

## R1 correction: target build observations

Isolated macOS ARM64 environments with official Espressif board manager index,
Arduino CLI 1.6.0 (S3) and 1.3.1 (C5). S3 uses the pinned Freenove archive
commit and profile marker described in BUILD.md, C5 uses U8g2 2.35.30 from the
Arduino library index. Both builds use `--warnings all` and an isolated
`--build-path` with the indicated FQBN.

| Target | Program bytes | Global bytes | SHA-256 of application binary |
| --- | ---: | ---: | --- |
| S3, core 3.2.0 | 971594 | 47476 | `d86a4d44d75c5de5ff4a82829a6ee954a928be29b8871e948ee6f254047250e5` |
| C5, core 3.3.5 | 316290 | 18324 | `24746ea4fb97724b69c6551a1a8fc9270e306bbf3b4889075d6204485cd62cf5` |

Both compiles completed. Dependency warnings are retained in the external
build logs. No hardware was flashed or powered. These hashes identify the
observed artifacts, not a guarantee of byte-for-byte reproducible builds.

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
