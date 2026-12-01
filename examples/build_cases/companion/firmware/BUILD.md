# LAN Lantern firmware

The target is the Freenove 2.8-inch ILI9341 A/B profile. Verify the board and run the Freenove display demo first. For the capacitive version, run its touch demo too. Unplug all U138 power and UART leads before connecting the PC. Use a USB data cable directly to the display. The screen works without a U138; it reports the absence of modem replies. A tap, a short BOOT press after startup, or USB command "next" turns the page.

## Compile

Use Arduino CLI 1.6.0, Espressif Arduino core 3.2.0 (the version used in Freenove’s tutorial), vendor-fork TFT_eSPI 2.5.43 and Freenove TFT_eSPI_Setups 1.3 at vendor commit 90004f874ed567b3c09d534d021172cb716e61a1. Use a project-specific sketchbook so the display profile does not override other sketches. From the directory containing this firmware directory, in Bash:

```sh
mkdir -p .lantern-build/sketchbook/libraries
build_root="$PWD/.lantern-build"
arduino-cli config init --dest-file "$build_root/arduino.yaml"
arduino-cli config set directories.user "$build_root/sketchbook" --config-file "$build_root/arduino.yaml"
arduino-cli config set directories.data "$build_root/packages" --config-file "$build_root/arduino.yaml"
arduino-cli config set board_manager.additional_urls https://espressif.github.io/arduino-esp32/package_esp32_index.json --config-file "$build_root/arduino.yaml"
cli=(arduino-cli --config-file "$build_root/arduino.yaml")
"${cli[@]}" core update-index
"${cli[@]}" core install esp32:esp32@3.2.0
git clone --filter=blob:none --no-checkout https://github.com/Freenove/Freenove_ESP32_S3_Display.git "$build_root/vendor"
pin=90004f874ed567b3c09d534d021172cb716e61a1
for lib in TFT_eSPI_v2.5.43 TFT_eSPI_Setups_v1.3; do
  git -C "$build_root/vendor" show "$pin:Libraries/FNK0104AB/$lib.zip" > "$build_root/$lib.zip"
  unzip -q "$build_root/$lib.zip" -d "$build_root/sketchbook/libraries"
done
board='esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PSRAM=opi'
"${cli[@]}" compile --fqbn "$board" --build-path "$build_root/out" firmware/Lantern
"${cli[@]}" board list
```

Select the serial device that appeared when this display was plugged in. On macOS it will often start with /dev/cu.usbmodem; on Linux, /dev/ttyACM. If needed hold BOOT, press and release RESET, then release BOOT. Use the port on your own screen in place of PORT below. This overwrites the board's current sketch. The manufacturer's Board Test / recovery demo is available in its repository. Uploading and panel behavior require the physical unit; see the candidate build observations in the build-cases README.

```sh
"${cli[@]}" upload -p PORT --fqbn "$board" --input-dir "$build_root/out" firmware/Lantern
```

## Use

- With no network or credentials, use the three pages for modem status, interface detail and night-watch animation. The sample strip has one cell every 2.5 s; green means an address was reported, amber means a complete modem report with no address, red means missing/unusable evidence. This animation does not depict network traffic.
- Factory configuration is wired UART at 9600 8N1. Only AT+CIPETH? is used by default. On a wired unit, intentionally hold BOOT for at least two seconds **after the unit has started**, then release to toggle a periodic echo to the currently reported gateway. Enable only on a permitted network. Active probing is OFF at every boot, regardless of the saved preference. A fresh long press in wired mode with a successful preference write and exact readback grants authorization for this session only. A second long press revokes it immediately, even if the disable write or readback fails. The stored preference is only a record, never boot authorization. Page two distinguishes session-off from an unconfirmed preference operation; the next long press attempts a new explicit enable, not an automatic retry of a failed disable. Erase, a transport selection and credential/storage faults also revoke current authorization. A probe already transmitted cannot be recalled; its late result is suppressed after revocation. Read the result on page two. No confirmed echo can mean filtering, unsupported command, timeout or lost link.
- For Wi-Fi, disconnect both U138 power and data, connect the board to a computer over USB, close the Arduino serial monitor, and serve the setup page locally: `python3 -m http.server 8080 --bind 127.0.0.1 --directory firmware`. Open http://127.0.0.1:8080/setup.html in a Chromium desktop browser. Enter your own 2.4 GHz WPA personal SSID/passphrase, select Save Wi-Fi and choose the board serial port. Credentials travel over this local USB connection. The board stores a single versioned SSID/passphrase/selection blob in local Preferences, verifies the readback, and uses nonpersistent SDK Wi-Fi configuration during ordinary provisioning. Flash encryption was not enabled or validated; assume someone holding it can extract them. A wrong password yields offline. Repeat setup to fix it.
- Choose **Use Ethernet** to switch back with saved Wi-Fi retained; **Erase saved Wi-Fi** confirms only when application Preferences clear, SDK Wi-Fi restore and radio stop all report success. It is logical erasure, not a forensic flash wipe. Unplug USB before reconnecting the powered UART loom. USB setup and hardware controls also work when the touch overlay is absent. Close the local web server after setup.

## Reproduce offline checks

From the directory containing firmware and tests:

```sh
bash ../check-hosts.sh
```

These exercise the production USB and UART handlers with synthetic I/O, as well as the independent browser harness. They do not exercise ESP32 NVS or radio hardware. Physically verify byte framing, timeout/recovery, upload method, rendering, touch, and cold boots on the delivered board. The source uses the upstream TFT interface; Freenove files and its artwork are not redistributed here.

## USB protocol and recovery

The browser sends a single LF-terminated frame `@<32 lowercase hexadecimal request ID> wifi <SSID hex> <passphrase hex>`, or uses the same prefix with `wired`, `forget`, or `cancel`. Hex represents the actual bytes; it does not encrypt them. A fresh @ discards an incomplete frame; no mutation happens until a complete valid LF-terminated frame is processed. An incomplete frame expires after 60 seconds; an expired suffix cannot commit. The device replies with the ID and an operation-specific result or ERR, without credential contents. A browser timeout/disconnect is **unconfirmed**, not a confirmed rollback. Retry with a fresh ID or explicitly erase only after the USB connection has been released. After the port is opened, the application waits up to five seconds for the write and matching response, then up to three seconds for stream cancellation/abort and port release (subject to browser scheduling). The device chooser is user-controlled; these are transaction/cleanup deadlines, not deadlines for the chooser or opening the port. A timeout is not cancellation. If cleanup is still pending or close failed, the action reports unresolved USB release and keeps all setup controls disabled; no new transaction may overlap. If close later succeeds, controls become available and the operation remains unconfirmed unless its response was received before the transaction deadline. If release cannot be confirmed, unplug USB with PoE still disconnected, close the tab, reconnect and reopen setup; no rollback or erasure is implied. See the [WHATWG Streams abort contract](https://streams.spec.whatwg.org/#writable-stream-abort) and [Web Serial close contract](https://wicg.github.io/serial/#close-method), which require handling in-flight I/O and releasing stream locks. Use an LF-terminated bare `forget` only in an idle terminal session; framed erase is the recovery operation. Old interactive wifi/SSID/key prompts are intentionally no longer supported. Legacy individual credential keys are ignored at boot and removed on confirmed erase. Use the new setup page and firmware together. This is local ordered serial framing, not authentication or protection from a hostile attached host.

A failed credential/settings storage operation does not confirm the requested change; the firmware suppresses its verified status and active probe. A failed probe-preference operation specifically revokes active probe authorization and marks the preference unconfirmed; it does not imply failure of otherwise valid local-interface telemetry. After a commit/readback failure, old or new complete stored settings may survive reboot. Do not infer confirmed erasure or physical flash sanitization. Logical SDK erase calls the 3.2.0 STA begin without connecting, then eraseAP (esp_wifi_restore), and stops the radio. A failed erase must be retried; no success is reported.

## Modem synchronization

The M5Stack U138 documentation links ESP-AT source but does not identify the installed firmware of the actual unit. Espressif ESP-AT's documented ready notification and terminal OK/ERROR do not carry a request correlation ID. Use a coordinated host/modem cold boot with an observed ready notification as the assumed start of a new command epoch. If ready is missed, the wired display remains unverified. Only one UART query may be outstanding; timeouts, unknown/malformed/cross-command replies, overflow, or unexpected acknowledgments quarantine the UART epoch. The display does not send another command or accept late data as fresh after ambiguity. A ready string during quarantine does not recover the epoch; power-cycle both devices and observe ready again. Switching from standalone Wi-Fi to wired also requires a new synchronized epoch. Link notices invalidate existing observations and suppress any in-flight result. Ordinary Wi-Fi association remains independent. There is no quiet-period-based resynchronization and no network-wide inference. Actual firmware boot/echo/URC behavior, coordinated power sequencing and live link changes require separate physical qualification.

Primary references: [M5Stack U138](https://docs.m5stack.com/en/unit/Unit_PoESP32), [ESP-AT v2.2 Ethernet commands](https://docs.espressif.com/projects/esp-at/en/release-v2.2.0.0_esp32/AT_Command_Set/Ethernet_AT_Commands.html), [Arduino ESP32 3.2.0 Preferences implementation](https://github.com/espressif/arduino-esp32/blob/3.2.0/libraries/Preferences/src/Preferences.cpp), [STA implementation](https://github.com/espressif/arduino-esp32/blob/3.2.0/libraries/WiFi/src/STA.cpp), [WiFiGeneric implementation](https://github.com/espressif/arduino-esp32/blob/3.2.0/libraries/WiFi/src/WiFiGeneric.cpp). The generic AT reference is protocol context, not proof of exact U138 firmware.
