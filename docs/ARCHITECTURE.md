# HealthyPi 6 system architecture

How the three processors divide the work, how a sample gets from an electrode to
a host, and the contracts between the parts. Read this before changing anything
that crosses a core or a layer boundary.

The M7 application's internal layering is documented next to the code, in
[`../../app_m7/ARCHITECTURE.md`](../app_m7/ARCHITECTURE.md).

---

## 1. The three processors

| Processor | Role | Owns |
|---|---|---|
| **STM32H757 Cortex-M7** @ 400 MHz | Application core | Sensors, the sample bus, storage, USB, the display, expansion modules |
| **STM32H757 Cortex-M4** @ 200 MHz | Algorithm core | Nothing. It is a calculator: raw signal in, vitals out |
| **ESP32-C6** (RISC-V) | Network co-processor | Wi-Fi and BLE, reached over UART4 |

The M4 owning no hardware is deliberate. It has no sensor drivers, no bus and no
storage, so an algorithm fault cannot stall acquisition — the M7 simply stops
receiving vitals and keeps streaming and recording. The same property lets the M4
be updated independently of the M7.

The ESP32-C6 firmware is **not in this repository**. It is a separate,
dual-target project shared with HealthyPi 5:
[`protocentral/healthybridge-esp32`](https://github.com/protocentral/healthybridge-esp32).
`scripts/build.sh esp32` and `scripts/flash.sh esp32` delegate to it
(see [§7](#7-the-esp32-c6-link)).

## 2. Data flow

The sample bus is the spine. Producers publish to it and never learn who
consumes.

```
  ADS1294R (ECG/resp)  ─┐
                        ├─► core/acquisition.c ─► ┌─────────────┐
  AFE4400  (PPG)       ─┘   DATA_READY-triggered, │ sample bus  │
                            converts to canonical │ (per-       │
                            units, batches 16     │  consumer   │
                            samples per frame     │  rings)     │
                                                  └──────┬──────┘
  Cortex-M4 ◄── raw ECG/PPG ── platform/ipc.c ───────────┤
            ──► HR/HRV/SpO2 ──────────────────────────►  │
                                                         │
        ┌────────────────┬───────────────┬───────────────┴──────────┐
        ▼                ▼               ▼                          ▼
   stream service   recording       connectivity                   UI
   → USB CDC0       → SD card       → ESP32 UART4              live preview
     (.HP6)           (.HP6)
```

**Rates.** ECG 500 Hz, PPG 250 Hz. The PPG rate *is* the AFE4400 pulse-repetition
frequency, set by `CONFIG_AFE4400_PRF_HZ` — the driver programs
`PRPCOUNT = 4000000/PRF - 1` from that same symbol and `HPI_PPG_RATE_HZ` derives
from it, so the hardware rate and the advertised rate cannot drift apart.
Acquisition batches 16 samples per frame (~31 frames/s ECG, ~16 frames/s PPG).
Only the M4 feed is decimated, 2:1 to 125 Hz; the bus, the stream and the
recording all carry full-rate PPG.

**Back-pressure.** Each consumer owns its own lock-free ring and drops on full,
incrementing a per-consumer dropped counter. A slow consumer degrades itself and
nothing else — it can never stall acquisition.

## 3. Canonical sample formats

One set of payload structs is used on the bus, in the `.HP6` live stream, and in
the recorded file, byte for byte. A host therefore needs exactly one parser, and
a recording and a live capture are the same bytes. They are defined in
[`../../app_m7/src/core/sample_formats.h`](../app_m7/src/core/sample_formats.h):

| Struct | Contents |
|---|---|
| `hp6_ecg_sample` | `resp`, `lead_i`, `lead_ii`, `v1` (µV, int32), `lead_off` bitmap |
| `hp6_ppg_sample` | `red`, `ir` (raw counts, int32), `lead_off` |
| `hp6_vitals` | `hr_bpm`, `spo2_x10`, `rr_bpm`, `temp_c_x100`, `hrv_sdnn_ms`, `hrv_rmssd_ms`, `hrv_lf_hf_x10` |
| `hp6_eeg_sample` | `ch[8]` (µV, int32), `lead_off` |

`rr_bpm` is thoracic impedance on the M7 (0 while RA/LA/LL are off or the
detector has not locked). `temp_c_x100` is the external AS6221 (0 if unplugged).

The `.HP6` container itself (magic `HPI6`, version `0x0300`) is described in
[`HOST_INTERFACE.md`](HOST_INTERFACE.md).

## 4. M7 ↔ M4 IPC

OpenAMP/RPMSG over a static-vring node in **SRAM4** (64 KB at `0x38000000`,
non-cached), endpoint `hpi_ipc`. The M7 is HOST, the M4 is REMOTE.

Every message is a 4-byte header plus payload, capped at the 512-byte RPMSG
buffer — which is why sensor data is batched rather than sent per sample:

```c
struct hpi_ipc_msg {
    uint8_t  type;
    uint8_t  reserved;
    uint16_t length;
    uint8_t  data[];
} __packed;
```

| Type | Direction | Payload |
|---|---|---|
| `0x05` `VERSION` | M4 → M7 | M4 firmware version string |
| `0x10` `PPG_RAW` | M7 → M4 | Raw PPG batch |
| `0x11` `PPG_VITALS` | M4 → M7 | SpO2 + HR |
| `0x20` `ECG_RAW` | M7 → M4 | Raw ECG batch |
| `0x21` `ECG_VITALS` | M4 → M7 | HR + HRV + QRS |

The contract lives in
[`../../app_m7/src/platform/m4_ipc_protocol.h`](../app_m7/src/platform/m4_ipc_protocol.h),
mirrored by the M4's `app_m4/src/ipc_module.h`. **The two must be kept in sync** —
nothing enforces it at build time.

Two constraints that are easy to break:

- **Boot order.** The M7 boots first and initialises IPC as HOST; the M4 waits
  ~7 s before calling `hpi_ipc_m4_init()` as REMOTE. The M4's bind is one-shot, so
  a delay that lets the M7 finish first is required. If the M4 never binds, the M7
  logs a bind timeout and acquisition continues without vitals.
- **Callbacks must not block.** IPC callbacks run in RPMSG context: queue the work
  (`k_msgq_put` + `k_work_submit`) and return.

## 5. What the M4 computes

QRS detection, heart rate and HRV from ECG; SpO2 from PPG; and EEG band power —
all in C with CMSIS-DSP. The M4 runs no TFLite or other ML; inference belongs to
the HealthyLink NPU module.

## 6. Host interface

One USB cable, two CDC functions:

| Port | Carries |
|---|---|
| **CDC0** | The `.HP6` live stream |
| **CDC1** | MCUmgr SMP — the control interface, and what HealthyPi Studio uses |

A mass-storage LUN over the SD card appears only while Transfer Mode is armed.
Full details, including the group-64 command set, are in
[`HOST_INTERFACE.md`](HOST_INTERFACE.md).

## 7. The ESP32-C6 link

The network co-processor hangs off **UART4**: 2 Mbaud, 8N1, with **hardware
RTS/CTS**. Pins on v5 are TX `PA0`, RX `PI9`, RTS `PA15`, CTS `PB0`.

The baud is an exact divisor at both ends — STM32 PCLK1 100 MHz / 50 and
ESP32-C6 PLL_F80M 80 MHz / 40 — so there is no baud error to chase. It runs the
link at roughly 9.5% utilisation, and that margin is what absorbs a co-processor
stall before CTS back-pressure reaches the transmitter.

The wire contract is transport-independent and lives in
`drivers/misc/healthybridge_esp32/healthybridge_esp32_protocol.h` as `HPI_HB_*`.
`&spi2` is routed to the co-processor on v5 but is `disabled` and unused.

### Data path

Connectivity is an ordinary bus consumer, with the same isolation as every other
service: its own ring, drop-on-full, so a slow or absent co-processor can never
back-pressure acquisition.

```
sample bus ── ECG/PPG/VITALS ──► connectivity service (thread)
                                   │  map hp6_* -> HealthyBridge frames
                                   ▼
                         HealthyBridge UART driver (UART4, RTS/CTS)
                                   ▼
                            ESP32-C6  ──► Wi-Fi TCP / BLE GATT
```

The service reaches the wire through a vtable (`healthybridge_esp32_link.h`), so
it never knew which physical layer was underneath — which is why swapping SPI for
UART touched no service code.

| canonical (`hp6_*`) | HealthyBridge frame |
|---|---|
| `hp6_ecg_sample` resp/lead_i/lead_ii/v1 | `hpi_ecg_sample_multi` ch0/ch1/ch2/ch3 |
| `hp6_ppg_sample` red/ir | `hpi_ppg_sample` red/ir |
| `hp6_vitals` (all 16 bytes) | vitals payload `0x40` — the same record, verbatim |

The vitals frame carries the canonical `hp6_vitals` record unchanged — HR,
SpO₂ ×10, RR, temperature ×100, SDNN, RMSSD, LF/HF ×10 and the `HP6_VIT_*`
flags — with no scaling, clamping or timestamp, so the co-processor can tell an
ECG heart rate from a PPG pulse rate (`HR_FROM_PPG`) and show lead-off, weak-PPG
and motion. This layout is HealthyBridge **1.1.0**: the C6 rejects the 12-byte
payload older M7 images sent, and an older C6 cannot read this one, so the M7
and the C6 must be updated together.

The C6 reports its firmware version over the link (control command `0x31`
GET_VERSION). The connectivity service asks once the link comes up, caches the
answer and drops it whenever the C6 is powered down, faults or restarts; group-64
`device_info` / `fw_versions` report it as `espfw`, which is empty while the C6
is held in reset, before it has answered, or when its firmware predates 1.1.0.

### Control

`CONFIG_HPI_CONNECTIVITY=y` in `app_m7/prj.conf`, so connectivity is part of a
normal `scripts/build.sh m7` build. With the co-processor absent the driver
reports "not ready" and the service stays idle. Build with
`CONFIG_HPI_CONNECTIVITY=n` to compile it out — the `wifi_*` commands then return
`ENOTSUP`.

| id | command | dir | action |
|---|---|---|---|
| `0x0070` | `wifi_status` | read | `{state, rssi, ssid, ip}` from the ESP32 |
| `0x0071` | `wifi_scan` | read | `ENOTSUP` — the SoftAP portal lists networks; `wifi_set` takes a known one |
| `0x0072` | `wifi_set` | write | `{ssid, pw}` → stored on the C6, joined if Wi-Fi is on (unlock-gated) |
| `0x0073` | `wifi_forget` | write | erase the stored credentials, Wi-Fi off (unlock-gated) |
| `0x0074` | `wifi_softap` | write | bring the provisioning access point up or down |
| `0x0075` | `conn_enable` | write | `{radios}` — power the C6 and start radios (bit0 WiFi, bit1 BLE) |
| `0x0076` | `conn_disable` | write | radios down, C6 back into reset |
| `0x0077` | `conn_status` | read | `{link, radios, state, rssi, ssid, ip, ble_adv, ble_conn}` |

A C6 restart the M7 did not cause — a panic, its watchdog, the restart after a
firmware update — is detected from the C6's frame sequence number running
backwards. The connectivity service then drops the cached version **and
re-sends the radio state that was requested**: the C6 comes up with both radios
off on every boot, so without that a unit streaming over Wi-Fi went silent until
someone toggled the radio.

When the link is up and the M7 has sent nothing for 5 s it sends one real
`GET_STATUS` (a **keepalive**; the 2 s status poll is otherwise answered from a
cache of the C6's own push and never reaches the wire). A freshly updated C6
image keeps its slot only after it hears from the host, so the link must never
be silent for long.

### Radios are off at boot

**The device boots with the co-processor in reset and neither radio running, and
nothing restores a previous "on" — every boot starts quiet.** This is a power
decision. The C6 used to bring both radios up on its own ~220 ms into M7
bring-up: NimBLE advertising, plus either an STA connect or — on any unit with no
stored credentials, which includes every factory-fresh one — a *sticky* SoftAP
captive portal that never timed out. That lands concurrently with SDRAM, the
backlight, sensor init and USB enumeration, and a unit running on USB alone
browns out and resets. The BQ24074's input ceiling is strapped by EN1/EN2 and the
part has no register interface, so firmware cannot ask for more current; drawing
less is the only lever.

It is enforced on both sides, because neither alone is sufficient:

- **M7** holds the C6's EN line (PA11) low from `PRE_KERNEL_1`
  (`CONFIG_HEALTHYBRIDGE_ESP32_HOLD_RESET_AT_BOOT`, default y). Costs microamps
  rather than the tens of milliamps a booted-but-idle C6 draws.
- **ESP32-C6** initialises both stacks but starts neither radio
  (`CONFIG_HB_RADIOS_OFF_AT_BOOT`, default y on the HP6 profile). `esp_wifi_init()`
  runs; `esp_wifi_start()` — which powers the PHY and runs calibration, the actual
  spike — does not. This is what covers the windows the M7 cannot: MCUboot
  disables the HealthyBridge node, so nothing drives PA11 during the bootloader,
  and a device sitting in MCUboot **serial recovery** would otherwise run the C6
  unmanaged indefinitely.

Turning it on is always explicit, from three places: the Connectivity screen
(**More → Link**), group-64 `0x0075`, and `hpi wifi|ble|link` on the dev shell.
`conn_enable` with `radios = 0` powers the C6 without starting a radio — needed
because a C6 held in reset cannot be flashed over its own USB port.

### Firmware

The ESP32-C6 firmware is **not in this repository**. It lives in
[`protocentral/healthybridge-esp32`](https://github.com/protocentral/healthybridge-esp32),
a dual-target project shared with HealthyPi 5. `scripts/build.sh esp32` builds
it (`hp6.sh`); `scripts/flash.sh esp32` flashes that build over the C6's own USB
port with its `flash_hp6.sh` — bench and factory. The C6 uses an A/B OTA
partition layout, so the mode is explicit: `--full` erases the whole chip and
writes the merged image — the first flash of every unit, the only way onto the
A/B table, and it erases the Wi-Fi credentials stored on the C6 — while
`--app-only` rewrites the app and keeps them. Because the M7 holds the C6 in
reset from boot, its USB port only enumerates after `healthypi conn enable
--radios none` (or `hpi link on` on the dev shell).

In the field the C6 is updated **through the M7**, over this link: group-64
`espfw_*` (`0x00A6`–`0x00AA`) hands the image to
`services/esp32_update_service.c`, which relays it in HealthyBridge frames
`0x80`/`0x81` into the C6's inactive OTA slot. See
[§9](#9-firmware-update-and-recovery). **This path has not yet run on
hardware.**

**The baud must match at both ends** — M7 `&uart4 current-speed` and the
co-processor's `CONFIG_HB_UART_BAUD_HP6`. A mismatch does not fail gracefully; it
produces framing errors that read like bad wiring.

## 8. Expansion

The HealthyLink port takes plugin modules — an 8-channel EEG front end
(ADS1299) and an NPU compute module (STM32N657). Modules register through an
iterable section, an arbiter claims the interface pins they need, and a
supervisor can power down and quarantine a faulting module without disturbing
onboard acquisition. See [`HEALTHYLINK.md`](HEALTHYLINK.md).

Only the **host** half of each module lives here — the provider, the driver and
the slot overlays. The NPU module runs its own firmware on its own silicon, and
that firmware is a separate repository,
[`Protocentral/healthylink-compute-fw`](https://github.com/Protocentral/healthylink-compute-fw)
(it vendors STMicroelectronics NPU runtime under a proprietary licence that
cannot be redistributed inside an MIT repository). The SPI contract between the
two halves is [`HEALTHYLINK.md` §12](HEALTHYLINK.md#12-npu-compute-module).

## 9. Firmware update and recovery

How a unit gets new firmware, and how it is rescued when that goes wrong.
The single document for *how a HealthyPi 6 gets new firmware, and how it gets
rescued when that goes wrong*. Everyone touching a shipped unit — release
engineer, factory operator, support, or a user with a USB cable — should be able
to work from this page alone.

The bundle wire format is in
[the bundle format](#10-the-release-bundle).
This page is the operational view.

---

### What is updateable

A HealthyPi 6 is three processors, each updated by its own mechanism because
their hardware genuinely differs.

| Processor | Role | How it is updated | Verified by |
|---|---|---|---|
| **STM32H757 M7** | application | MCUboot image 0, stock MCUmgr **img group** over USB CDC1 | **MCUboot**, ECDSA-P256, before boot |
| **STM32H757 M4** | algorithm core | group-64 `0x00A0-0x00A4` → QSPI staging → M7 writes bank 2 | **the M7 app**: SHA-256 + ECDSA-P256 + vector-table sanity |
| **ESP32-C6** | network coprocessor | group-64 `0x00A6-0x00AA` → the M7 relays each chunk over the HealthyBridge UART into the C6's **inactive** OTA slot (nothing staged on the M7); the C6 switches slots on COMMIT and keeps the new image only after its link self-test. **Not yet run on hardware.** Bench/factory: `esptool` over its own USB port (`scripts/flash.sh esp32 --full` / `--app-only`) | **the M7 app**: ECDSA-P256 over the image's SHA-256 (same key and verifier as the M4), checked before anything is sent, plus the relayed bytes' SHA-256 before COMMIT; then **the C6**: SHA-256 of its flash, `esp_ota_end()` validation, project name, bootloader rollback |

The M7 image, the M4 image, the C6 image and the release manifest are signed
with **one** ECDSA-P256 release key — see [Keys](#keys).

> **Downgrade protection covers the M7's normal update path only.** MCUboot
> enforces `MCUBOOT_DOWNGRADE_PREVENTION` when it installs from the secondary
> slot, and refuses an older M7 there (`E: Insufficient version in secondary
> slot`). **Serial recovery is not that path:** it writes the primary slot
> directly, so MCUboot never compares versions, and an older *validly signed* M7
> installs through recovery. That is how a deliberate downgrade is done, and
> it means the version check is a guard against accidents, not a security
> boundary. Entering recovery (`0x00A5`) is not behind the unlock gate. The
> signature check is unaffected: recovery accepts only images signed with the
> release key. The M4 path
> verifies *authenticity* — SHA-256, ECDSA-P256 and a vector-table check — but
> nothing compares versions, so an **older M4 image installs happily**. The asymmetry is a consequence of the M4 having
> no bootloader and no image header to carry a version, not a decision anyone
> took. It is recorded rather than fixed because the threat it would address —
> an attacker who can already reach group-64 over USB choosing to install an
> older *validly signed* M4 algorithm image — is not one the v1 posture defends
> against (the device ships unlocked; see [`DEVICE_LOCK.md`](DEVICE_LOCK.md)). If that changes,
> the fix is a monotonic counter in the M4 metadata checked by
> `m4_update_service.c`, not an MCUboot slot.

> **Why the M4 is not an MCUboot image.** Its reset vector comes from the
> `BOOT_CM4_ADD0` option byte, which encodes `address >> 16` — 64 KB
> granularity. Bank 2 erases in 128 KB sectors. Between them, any MCUboot header
> would have to be a whole multiple of 64 KB, but `image_header.ih_hdr_size` is
> `uint16_t` and caps at 65535. One byte short, with no slot base that fixes it.
> This was attempted and abandoned; it is not an oversight. Full derivation in
> the M4 update service.

### The one thing that decides whether a unit is updateable at all

**A unit must ship with the signed build.** The development build
(`scripts/build.sh m7` → direct flash, no bootloader) has no MCUboot, no img
group, no M4-update path and no recovery entry. A board flashed that way can
only ever be updated over SWD, with the case open.

There is no runtime way to tell the difference from the outside, so it is
enforced at build time instead:

```bash
tools/ci/check_prod_surface.sh --release build/release/m7s
```

fails unless the image carries `BOOTLOADER_MCUBOOT`, `MCUMGR_GRP_IMG`,
`IMG_MANAGER`, `HPI_M4_UPDATE`, `HPI_ESP32_UPDATE`, `HPI_RECOVERY_MODE` and
`RETENTION_BOOT_MODE`,
the bootloader carries serial recovery + signing + downgrade prevention, and the
USB VID is no longer the Zephyr development pair. `scripts/release.sh` runs it
and refuses to produce a bundle if it fails.

`release.sh` also gates on hardware. Given a unit's control port, it runs the
group-64 acceptance suite against that unit before it builds anything:

```bash
scripts/release.sh --port <CDC1-port>          # or HP6_RELEASE_PORT=<CDC1-port>
```

This is `healthypi test run --json`, read-only cases only. Any FAIL refuses the
bundle, and so does a suite that cannot run (wrong port, no reply) or one that
passes nothing. SKIPs, such as a case that needs an SD card or an unlocked
device, are listed and do not fail the gate. The report is kept as
`build/release/hw-gate.json`. The gate tests the unit as it is and does not
flash it, so put the candidate build on the unit first. `release.sh` prints the
M7 version the unit reports and warns if it is not the version being released.
Without a port `release.sh` refuses to run. `--no-hw-gate` builds anyway, with a
warning that the bundle was not hardware-gated. That is for rehearsing the
pipeline, not for a bundle that will be published.

### Normal update — what a user does

One file, one command, all three processors:

```bash
healthypi fw update --port <CDC1-port> --bundle hpi6-firmware-1.0.0.zip
```

The tool reads the device's current versions (group-64 `hpi/fw_versions`, and
`espfw_status` for the C6), skips what is already current, and applies the rest
in the order **M4 → M7 → reset → ESP32-C6**:

1. the **M4** upload and commit, then the **M7** upload — both on the M7
   firmware currently running;
2. the reset that installs them (two when the M7 changed: the second pairs the
   cores — see *Recovery-mode details* below), and the reconnect;
3. the **ESP32-C6**, last, on the M7 firmware the bundle has just installed.

The C6 is last because it is the one processor that must not be reset after its
update: the M7 holds the C6 in reset across every M7 reset, and a C6 reset
before its new image has reported VALID rolls the image back. Last also means a
single run updates a unit whose old M7 predates the C6 commands — the M7 is
updated first, and the C6 step runs on the new one.

`--dry-run` prints the plan without writing anything (and does not power the
C6). `--force` reapplies images whose version already matches, and is also what
installs an **older** C6 image: the C6 has no downgrade protection of its own,
so the tool refuses one unless forced. `--only m4|m7|esp32c6` restricts the run
to one processor.

**The C6's running version is only known while it is powered**, and every boot
holds it in reset. When the version cannot be read, `fw update` powers the C6
with **no radio** (`conn_enable` with `radios = 0` — the state `healthypi conn
enable --radios none` gives), reads the version the M7 then caches, and puts the
C6 back into reset afterwards unless it is mid-verification. With `--force` it
skips that and lets the update session power it.

Exit status: `0` done or nothing to do · `1` applied, but the device does not
report what the bundle carries · `2` refused or failed (the message says what is
running) · `5` the C6's new image failed its self-test and it **rolled back** to
its old one · `6` the C6 outcome was **not confirmed** within 45 s — the C6 is
left powered; check `healthypi fw esp32c6-status` until `busy: no` before
resetting · `7` the C6's firmware **predates the update path** and needs one
flash over its own USB port (case open; [healthybridge-esp32: Flashing a
HealthyPi 6](https://github.com/Protocentral/healthybridge-esp32#flashing-a-healthypi-6)).

**Ports:** CDC1 is the control/MCUmgr port; CDC0 is the `.HP6` sample stream and
is never used for updates. The tool stops streaming before uploading — a live
stream and a firmware upload competing for the same USB bandwidth is the usual
cause of a slow update.

#### What happens on the device

1. **M4:** the image is streamed into the QSPI staging region, the M7 checks its
   digest, then its signature, then that its first two vectors look like an M4
   image, and only then erases and rewrites bank 2. A reset follows; the M4
   rebinds IPC ~7-10 s later.
2. **M7:** the image is streamed into the QSPI secondary slot (`slot1`), the
   device reboots, MCUboot verifies the signature and version, then
   **overwrite-installs** it into internal flash and boots it. Roughly 40 s to
   upload at ~17 KB/s, plus ~5 s to install.
3. **ESP32-C6:** the M7 checks the image's signature over its announced
   SHA-256 *before* anything moves, then relays it chunk by chunk over the
   HealthyBridge UART into the C6's inactive OTA slot, hashing each chunk the C6
   acknowledges. Only when every byte has been relayed and the hash matches the
   signed digest does the C6 get COMMIT; it re-hashes its flash, validates the
   image and switches slots. It restarts into the new image **pending
   verification** and keeps it only after it hears from the M7 within 60 s —
   the M7's once-a-second status polls do that — otherwise the bootloader rolls
   it back. **Any reset of the M7 or the C6 in that window rolls it back**, so
   the device refuses `os reset`, `enter_recovery` and `conn_disable` while an
   update is in flight or pending (group-64 274; `os reset` with `force`
   overrides). Wire contract and polling rules:
   [MCUMGR_COMMANDS.md §5.12](MCUMGR_COMMANDS.md#512-network-co-processor-esp32-c6-firmware-update).
   **Not yet run on hardware.**

> **Order for a three-processor update: the C6 last.** The device side needs
> the M7 to keep running, undisturbed, from the C6's COMMIT until the new image
> reports VALID — so the M7/M4 reset has to come *before* the C6 update, not
> after it. `healthypi fw update` does exactly that (it used to apply ESP32-C6 →
> M4 → M7, from before the C6 was updated through the M7). While
> `espfw_status.busy` is true the tool sends no `os reset`, `enter_recovery` or
> `conn_disable` — and neither do `healthypi device reset`, `fw enter-recovery`
> or `conn disable`, which check first and explain rather than surface a raw
> 274.
>
> **The host side has not run on hardware either.** It follows
> [MCUMGR_COMMANDS.md §5.12](MCUMGR_COMMANDS.md#512-network-co-processor-esp32-c6-firmware-update)
> step for step and is tested offline against a fake device; no C6 has been
> updated by it.

**Bank 2 and slot0 are never touched until the whole image has arrived and
verified.** An interrupted or corrupt upload leaves the running firmware alone.
This was demonstrated rather than assumed: three consecutive commit failures
during bring-up left bank 2 untouched and the M4 running throughout.

### Recovery — when an update goes wrong

MCUboot runs in **overwrite-only** mode (the secondary slot is on a different
flash device than the primary, so swap-with-revert is not possible). There is
therefore **no automatic revert**. Recovery is a ladder; use the first rung that
applies.

| Rung | Situation | What to do | Case open? |
|---|---|---|---|
| **1. Serial recovery, auto** | slot0 is empty or corrupt — MCUboot finds no bootable image | Plug in USB. The device enumerates as **“HealthyPi 6 Recovery”**, a single CDC port speaking the MCUmgr img group. `healthypi fw recover --port <port> --bundle …` | no |
| **2. Serial recovery, requested** | device boots but needs reflashing | `healthypi fw enter-recovery --port <CDC1>` (group-64 `0x00A5`), or a 5 s hold of the user button → **Power menu → Recovery mode**. Sets a retained flag in backup SRAM and reboots into rung 1's state | no |
| **3. System bootloader** | MCUboot itself is damaged | hold **BOOT0** high at power-on, flash over the ST-ROM USB DFU | yes |
| **4. SWD** | anything else | `scripts/flash.sh signed` / `scripts/flash.sh factory` with an ST-Link | yes |

**The gap, stated plainly:** an image that is validly signed, installs, boots,
and *then* hangs before it can service a recovery request is not covered by
rungs 1 or 2 — MCUboot sees a bootable image and jumps to it. That case needs
rung 3 or 4. Closing it would mean a `BOOT_SERIAL_WAIT_FOR_DFU` window on every
boot (extra delay + a second USB enumeration each time), which was judged the
worse trade. Mitigation is on the release side: the acceptance run in §8 exists
so a hanging image never reaches a bundle.

#### Recovery-mode details

- The recovery port is **one** CDC ACM, not the two-port composite the
  application enumerates. A host tool must re-scan; the app's CDC1 port name
  does not come back.
- **Same USB VID/PID as the application** (`0x1209:0xFF91`). pid.codes allocates
  one PID per entry, and nothing needs them to differ: a human reads the product
  string, and a tool that must be certain asks the protocol — the application
  answers group 64, the bootloader does not. `healthypi fw recover` probes
  exactly that and reports a wrong port before writing anything, which is more
  robust than matching descriptors and does not consume a second allocation.
  It also probes group 65 and refuses a HealthyLink Compute module on its own
  USB cable, which would otherwise accept the same image upload.
- The retained flag lives in **backup SRAM** (VBAT-backed, D3 domain) with a
  `"HP6B"` prefix and a checksum, so an uninitialised area on a first power-on
  cannot read as “enter recovery”. Both MCUboot and the application take its
  address from one shared devicetree file
  (`boards/protocentral/healthypi6_v5/healthypi6_v5_bootmode.dtsi`) — they must
  agree byte-for-byte, so it is declared exactly once.
- MCUboot clears the flag once it has acted on it; recovery is not sticky.
- **Recovery skips the downgrade check.** It writes slot0 directly rather than
  installing from the secondary slot, so any M7 image signed with the release
  key is accepted, older ones included. `healthypi fw update` refuses an older
  M7 and names this route for a deliberate downgrade.
- **`fw recover` writes the M7 only.** In recovery nothing but MCUboot is running,
  so the group-64 M4 path does not exist — a recovered unit keeps whatever M4
  image it had. That is usually right (the M4 is rarely the reason you are in
  recovery), but it means **recovery does not restore a bundle in full**: follow it
  with a normal `healthypi fw update --port <CDC1> --bundle …` against the
  recovered application to bring the M4 into line. The tool says so on completion.
- **Installing a new M7 image needs two resets, and the updater does the second
  one for you** — whether or not the M4 is updated too. MCUboot copies the image
  from the secondary slot before the M7 application starts, which delays the M7
  past the M4's single RPMSG bind attempt, so the first boot after an M7 install
  comes up with **no vitals**
  (`W: M4 IPC bind timeout`). A second reset boots the cores together and they
  pair normally. There is no live re-bind to fall back on: RPMSG static vrings
  cannot bind against an already-running host (`app_m7/src/platform/ipc.c`). If
  you ever apply an update by hand, reset twice and check `hpi/fw_versions`
  reports a non-empty `m4`.

### Release bundles

A release is a single zip, `hpi6-firmware-<version>.zip`, containing `manifest.json`, a
signature over it, and one image per processor. Handing out three loose `.bin`
files plus an ordering rule is how a device ends up with an M7 that no longer
understands its M4.

```bash
scripts/release.sh --port <CDC1>         # hw gate + build prod + package + verify
healthypi fw info --bundle build/release/hpi6-firmware-1.0.0.zip
```

An official release is made by `.github/workflows/release.yml` on a `vX.Y.Z`
tag. It runs the same build, with the C6 taken from the
healthybridge-esp32 `hp6-v*` tag in `tools/ci/healthybridge-release.ref`, and produces
a **draft** release: the bundle plus the factory images (`mcuboot.hex`,
`app_m7.signed.hex`, `m4.hex`). `release.sh` stays the local path for bench
and own-key builds. The hardware gate it runs is done by hand on the draft
before it is published. Running the workflow manually is a dry run: it signs
with a throwaway key and publishes nothing.

The manifest carries, per processor: version, sha256, size, transport, optional
`min_version`, and (for the M4 and the ESP32-C6) the device-verifiable
signature. `scripts/release.sh` **requires** the C6 app image — built in
[healthybridge-esp32](https://github.com/Protocentral/healthybridge-esp32) with
`./hp6.sh build`, checked for target, HP6 profile, OTA receiver and staleness —
unless given `--no-esp32`, which says loudly that the bundle cannot update the
C6. Format detail: [the bundle format](#10-the-release-bundle).

### Transports

| Transport | Role | Notes |
|---|---|---|
| **USB CDC1 (SMP)** | updates | works before WiFi is provisioned, needs no infrastructure, best throughput |
| **BLE** | not used for updates | SMP-over-BLE is far too slow for ~1 MB images on typical phones; BLE stays a data-only GATT surface |
| **SWD** | factory / recovery | |

### Keys

One ECDSA-P256 keypair signs everything: the M7 image (enforced by MCUboot), the
M4 and ESP32-C6 images (both enforced by the M7 application, through one
verifier, `services/fw_release_sig.c`, whose compiled-in copy of the public half
is generated from the same PEM at build time), and the release manifest
(checked by host tools).

- **Dev key** `keys/hp6_dev_ec256.pem` — generated locally on first signed build,
  never committed. A device flashed with one dev key will refuse an image signed
  with another; that is the mechanism working, not a fault.
- **Release key**: used only by the release workflow's signing job, which gets
  it from a GitHub Actions environment secret gated by approval and by `v*`
  tags. The build job embeds only the public key and leaves the M7 unsigned.
  The master copies are offline. It never reaches the repo, a repository
  secret or a developer machine. Detail: [`../keys/README.md`](../keys/README.md).
- Losing the release key means shipped units can no longer receive updates over
  any non-SWD path. Custody procedure: [`../keys/README.md`](../keys/README.md).

### Acceptance run before any release

Run on a `healthypi6_v5` board with an ST-Link attached:

```bash
source ~/zephyrproject/.venv/bin/activate
scripts/flash.sh signed                              # MCUboot + signed app
healthypi device info --port <CDC1>                  # group-64 reachable
scripts/release.sh --port <CDC1>                     # suite on the unit, then bundle;
                                                     # must refuse on a dev VID

# full update cycle from the bundle
healthypi fw update --port <CDC1> --bundle build/release/hpi6-firmware-<ver>.zip

# negatives — each must be REFUSED, and leave the running firmware intact
#  a) image signed with a different key      -> MCUboot keeps the old image
#  b) lower version than installed           -> downgrade prevention
#  c) M4 upload with a corrupted digest      -> bank 2 untouched (verify over SWD)
#  d) M7 image uploaded as the M4 image      -> "not an M4 image" (vector check)
#  e) C6 image signed with a different key   -> 268 at begin, C6 never powered
#     (healthypi test run --destructive --group fw covers this one)

# ESP32-C6 (none of this has run yet)
#  f) C6-only:  healthypi fw update --bundle … --only esp32c6 --force
#  g) pull the cable mid-transfer, and again between commit and VALID: the C6
#     must keep its old image in the first case; in the second, check
#     `healthypi fw esp32c6-status` once reconnected
#  h) a unit whose C6 predates the update path -> exit 7, the USB-flash text

# recovery — both entries
#  1) erase slot0 over SWD  -> device must appear as "HealthyPi 6 Recovery"
#     and accept a full image via  healthypi fw recover --port <port> --bundle …
#  2) healthypi fw enter-recovery --port <CDC1> -> same, from a healthy device
```

> `flash_write()` returning 0 does **not** prove a bank-2 write. Verify over SWD:
> `STM32_Programmer_CLI -c port=SWD mode=UR -u 0x08100000 <len> /tmp/rb.bin` and
> compare digests. This is what actually established that `flash0 + 0x100000`
> resolves to bank 2.

## 10. The release bundle

The firmware bundle — what a release actually is.
The wire/on-disk format for a HealthyPi 6 firmware release. Produced by
`scripts/release.sh`, consumed by `healthypi fw update` and (later)
by HealthyPi Studio's "check for updates".


---

### Why a bundle exists

A HealthyPi 6 is three independently-updateable processors whose firmware
versions have to move together — the M7↔M4 IPC contract in particular is a
matched pair (`app_m7/src/platform/m4_ipc_protocol.h` mirrors
`app_m4/src/ipc_module.h`). Shipping three loose `.bin` files plus a written
ordering rule is how a unit ends up with an M7 that no longer understands its M4,
which presents as "the vitals stopped working" rather than "the update was
applied wrong".

One file also gives the update tool something to reason about: which images are
actually newer than what is installed, what order to apply them in, and whether
the whole set is intact before the first byte of flash is written.

### Container

A plain **zip**, so it can be inspected with `unzip -l` by anyone debugging a
release without this repo checked out.

```
hpi6-firmware-2.0.1.zip
├── manifest.json     what is inside, per processor
├── manifest.sig      ECDSA-P256 over sha256(manifest.json), raw r||s (64 B)
├── m7.bin            MCUboot-signed M7 image
├── m4.bin            raw M4 image (no container of its own)
└── esp32c6.bin       ESP32-C6 app image (not the merged flash image)
```

File names inside the archive come from the manifest's `file` field; the names
above are what `scripts/release.sh` writes. The hardware-gate report
(`hw-gate.json`, [§9](#9-firmware-update-and-recovery)) sits next to the bundle
in `build/release/`. It is not part of the bundle and is not signed.

### `manifest.json`

```json
{
  "format": 1,
  "product": "healthypi6",
  "release": "2.0.1-dev",
  "hw_rev": ["v5"],
  "created": "2026-07-25T10:12:33+05:30",
  "images": {
    "m7": {
      "file": "m7.bin",
      "version": "2.0.1-dev",
      "sha256": "…",
      "size": 663264,
      "transport": "mcumgr-img"
    },
    "m4": {
      "file": "m4.bin",
      "version": "1.0.0-dev",
      "sha256": "…",
      "size": 159952,
      "transport": "hpi-g64",
      "sig": "…128 hex chars…"
    },
    "esp32c6": {
      "file": "esp32c6.bin",
      "version": "1.1.0",
      "sha256": "…",
      "size": 1446336,
      "transport": "hpi-g64-esp",
      "sig": "…128 hex chars…"
    }
  }
}
```

| Field | Meaning |
|---|---|
| `format` | bumped on any breaking change; a tool refuses a format it does not know |
| `release` | the release's name, conventionally the M7 version |
| `hw_rev` | board revisions this bundle is valid for |
| `created` | the release commit's timestamp, not the clock — a release build is reproducible |
| `images.<proc>.transport` | `mcumgr-img` (stock SMP img group) · `hpi-g64` (group-64 0x00A0-0x00A4) · `hpi-g64-esp` (group-64 0x00A6-0x00AA, relayed by the M7 into the C6's inactive OTA slot) |
| `images.<proc>.min_version` | optional: refuse to apply over anything older |
| `images.m4.sig`, `images.esp32c6.sig` | ECDSA-P256 over that image's SHA-256, raw r||s, hex. **Required** for `hpi-g64-esp` |
| `images.esp32c6.version` | read from the image's own ESP-IDF app descriptor — the string the C6 reports once it runs it |

**The C6 entry changed in November 2026.** Before, it was `"transport":
"esp-ota-http"`, unsigned, and no tool ever applied it (the C6 had no update
path). That change is versioned the way this format versions an image's update
path — by its `transport` — not by `format`, which stays `1`: a tool that does
not know a transport skips that one image and says so (Compatibility rules,
below), which is the right behaviour in both directions. So:

- an **old bundle** (`esp-ota-http`) still verifies and its M4/M7 still apply;
  `fw update` reports its C6 entry as unusable and skips it — never a partial
  C6 update — and `--only esp32c6` refuses it outright;
- a **new bundle** read by an older `healthypi` is likewise fine: that tool
  skipped the C6 unconditionally;
- a bundle with **no C6 entry** (`release.sh --no-esp32`) updates the M4/M7 and
  leaves the C6 alone, and says so.

`sort_keys=True` and two-space indent when written, so the byte stream that gets
signed is deterministic for a given content.

### Signatures — one key, four jobs

This is the part worth being precise about, because "is it signed?" has four
different answers depending on what you are protecting against.

| Signature | Covers | Enforced by | Protects against |
|---|---|---|---|
| MCUboot header on `m7.bin` | the M7 image | **the bootloader**, before it boots | a forged M7 image, at the only point that can actually stop it |
| `images.m4.sig` in the manifest | the M4 image's digest | **the M7 application**, at group-64 commit | a forged M4 image — the M4 has no bootloader of its own |
| `images.esp32c6.sig` in the manifest | the C6 image's digest | **the M7 application**, at `espfw_begin`, before a byte reaches the C6; the relayed bytes are hashed against that digest before COMMIT | a forged C6 image — the C6 checks no signature itself |
| `manifest.sig` | the manifest, hence every digest in it | **the host tool** (`--pubkey`) | a tampered *bundle*, before anything is written |

All of them use the **same** ECDSA-P256 key. There is deliberately not a key per
processor: one key to hold, one to rotate, one to lose. The public half reaches
the M7 application through `tools/build/gen_m4_pubkey.py`, which extracts it from
the same PEM the MCUboot signing uses at build time — so the two cannot drift.

Each verifier also trusts a **backup** release key, held separately, which signs
nothing unless the primary is lost or revoked. MCUboot gets it through a key
table this project generates (a small MCUboot patch, `zephyr/patches.yml`, lets
the build supply the table), and the M7 application through the same generator,
so the bootloader and the application trust the same pair. A release bootloader
without the backup is refused by `check_prod_surface.sh --release`, because a
bootloader cannot gain a key in the field. Details: `keys/README.md`.

Note what the manifest signature is **not**: it is a host-side convenience, not a
device-enforced control. A host that skips `--pubkey` still gets digest checking
(cheap, catches the ordinary truncated-download failure), and the device still
enforces its own signatures regardless of what the host did. With a key, the
host also checks each image signature the device will check (M4, C6) against
that key, so a bundle the device would refuse is refused before the transfer.

#### Raw r||s, not DER

Device-side verification uses `psa_verify_hash()`, which takes a raw 64-byte
r||s pair. Signing tools produce DER by default, so `healthypi.fw.keys.sign_digest_raw()`
converts once on the host. The alternative — an ASN.1 parser inside the firmware
update path — buys nothing.

### Applying a bundle

Order is fixed at `m4 → m7 → (reset) → esp32c6`
(`healthypi.fw.bundle.APPLY_ORDER`). The M4 and the M7 share one reset (two
when the M7 changed); the C6 goes **last** because a reset after its commit, and
before its new image reports VALID, rolls it back — and because then it is
always updated by the M7 firmware the bundle just installed. See
[§9](#normal-update--what-a-user-does).

```bash
healthypi fw update --port <CDC1> --bundle hpi6-firmware-1.0.0.zip
healthypi fw info --bundle hpi6-firmware-1.0.0.zip                  # no device
```

The tool reads `hpi/fw_versions` first and skips processors already at the
bundle's version (`--force` overrides). Version comparison ignores `-dev`-style
suffixes on purpose: treating `2.0.1-dev` as older than `2.0.1` would make the
updater reflash on every run during development, which trains people to ignore
it.

### Compatibility rules

- A tool **must** refuse a `format` it does not recognise rather than
  best-effort a partial read — a bundle it half-understands is worse than none.
- Unknown keys inside an image entry are ignored, so additive fields are safe.
- Adding a processor is additive; a tool that does not know the name skips it and
  says so.
- `hw_rev` is advisory (the device reports its revision as `br` in
  `hpi/device_info`); enforcing it is the natural place to stop a v5 image
  reaching a future v6.

### Not in scope for v1

- **Delta/patch images.** Full images only. At ~650 KB over a 17 KB/s link the
  saving does not pay for the failure modes.
- **Encryption.** The images are open-source firmware; signing establishes
  authenticity, which is the property that matters here.
- **A remote manifest / auto-update server.** One would serve exactly this manifest shape with a URL per image, so the
  format does not change — only where the bytes come from.

## 11. Where to go next

| Topic | Document |
|---|---|
| Talking to the device from a host | [`HOST_INTERFACE.md`](HOST_INTERFACE.md) |
| The M7 layering and the one rule | [`../../app_m7/ARCHITECTURE.md`](../app_m7/ARCHITECTURE.md) |
| Access control | [`DEVICE_LOCK.md`](DEVICE_LOCK.md) |
