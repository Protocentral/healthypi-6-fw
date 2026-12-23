# Changelog

All notable changes to the HealthyPi 6 firmware are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Versions here are the **firmware** version reported by the device
(`app_m7/VERSION`, `app_m4/VERSION`) and carried in the release bundle.

## [Unreleased]

### Host tools
- **`healthypi compute`** manages a HealthyLink Compute (NPU) module over the
  module's own USB cable: install and activate models, update its firmware, test
  the data link, and make `.hlm` model packages. It replaces the module's separate
  `hlc` tool. Install it with `pip install "protocentral-healthypi[compute]"`. It
  has not yet been run against a real module.
- **Fixed: `healthypi fw recover` could write a HealthyPi 6 image to a Compute
  module.** It took any device that refused a HealthyPi 6 command for the
  bootloader, and port detection took any device that answered an echo. Both now
  identify the device first. MCUboot recovery works as before.
- `smpgroup` 0.2 describes list and float fields, and groups kept in a single
  source file. A reply field called `version` no longer loses its value.

## [1.1.4] — 2026-12-21

The Wi-Fi dashboard now shows complete, clean waveforms. ESP32-C6 only: the
bundle carries HealthyBridge **1.2.1** (was 1.2.0). The M7 and M4 code is
unchanged from 1.1.3; both cores are rebuilt at 1.1.4 so the release keeps one
version.

**Update** from 1.0.x or 1.1.x with
`healthypi fw update --port <CDC1> --bundle <1.1.4 bundle>`.

### Validation
- On a v5 unit with the 1.2.1 C6 image: the dashboard ECG shows clean QRS and
  P/T waves with no dense band, and the PPG pulses have no step-backs
  (tester confirmation, 21 Dec).

### Fixed
- **Wi-Fi dashboard waveforms lost and repeated samples.** The page sized
  both waveforms from the ECG sample count, but ECG runs at 500 S/s and PPG
  at 250 S/s. Each update re-sent about 17 PPG samples the page already had,
  drawn as small step-backs on the PPG trace, and dropped about 23 % of the
  ECG. Each waveform is now streamed from its own position, so every sample
  arrives once and in order (healthybridge-esp32 #9).
- **A dense band over the dashboard ECG.** The dashboard plotted raw Lead II,
  which carries a sample-to-sample alternation at 250 Hz. The device display
  already averages pairs of samples to cancel it; the dashboard now does the
  same (500 → 250 points/s). The alternation is still in the raw signal, in
  recordings and the USB stream, and its source is not yet traced.

## [1.1.3] — 2026-12-02

Waveforms start clean when you return to Home or Live, and event marking is
switched off for now. M7 only. The M4 is rebuilt at 1.1.3 so both cores keep
one version; its code is unchanged from 1.1.0. The ESP32-C6 image is
unchanged.

**Update** from 1.0.x or 1.1.x with
`healthypi fw update --port <CDC1> --bundle <1.1.3 bundle>`.

### Validation
- On a v5 unit: returning to Home and Live clears the old trace and the new
  one sweeps in from the start (tester confirmation, 2 Dec).

### Changed
- **Event marking is switched off** until it has been reviewed with legal and
  the research users. The Rec screen no longer has a MARK EVENT button or its
  note keyboard, and a short press of the hardware button while recording now
  toggles display sleep, as it does when not recording. Pause and resume are
  still recorded, and recordings that already contain marks still show them.
  The feature is kept behind `CONFIG_HPI_EVENT_MARKER` (off).

### Fixed
- **Waveforms dropped out after returning to Home or Live.** Those screens
  get no samples while another screen is shown. On return, the old trace
  stayed up with new data joined onto it, and the waveform's baseline filter
  was still set from before, so new samples were pinned to the edge of the
  plot for a few seconds. The traces are now cleared and the filter restarted
  when the screen is shown again, and when Live is resumed after a pause.

## [1.1.2] — 2026-12-01

Status-LED patterns, a REC badge on every screen, a working °F setting,
every screen reachable while recording, and fixes from tester feedback,
including a display freeze on "back" from Browse Recordings. M7 only. The M4 is rebuilt at 1.1.2 so both cores keep one
version; its code is unchanged from 1.1.0. The ESP32-C6 image is unchanged.

**Update** from 1.0.x or 1.1.x with
`healthypi fw update --port <CDC1> --bundle <1.1.2 bundle>`.

### Validation
- On a v5 unit: °F on Home and Trends, the green recording flash and the REC
  badge, and back from Browse Recordings to Rec.
- The Browse freeze was reproduced and fixed on the bench with a filled
  recordings list; LVGL heap peak measured at 274 KB of 1 MiB.
- The first 1.1.2 candidate on a v5 unit: update from 1.1.1 over USB, a
  58-minute recording without a freeze, Browse open/close/delete and back,
  °F and the LED setting kept across a power cycle, Wi-Fi, and recording,
  streaming and Transfer Mode from the command line. Navigation during a
  recording was not possible on that candidate (the nav lock above).

### Added
- **Status-LED patterns while the display sleeps (M7).** Short, low-duty
  flashes say what the device is doing with the screen off:
  - **green** (measurement): 1 flash every 5 s idle, 2 every 2 s recording,
    3 every 2 s recording with a limb electrode off, a long flash every 3 s
    paused;
  - **blue** (link): 2 flashes every 2 s streaming (USB, or a BLE central),
    1 every 5 s with Wi-Fi connected or BLE advertising, fast while
    connecting, solid in Transfer Mode;
  - **cyan** (green and blue together; the board has one multicolour LED):
    3 flashes every 5 s when something needs attention
    (a recording stopped by an error, battery at 10 % or below off USB, a
    silent co-processor, a failed subsystem); fast alternating during a
    firmware update.

  While the display is awake only the green recording flashes run, so a
  running recording is visible from any screen; everything else waits for the
  display to sleep. A 0.5 s lamp test runs at power-on. **Settings → Status
  LEDs** picks NORMAL, REC ONLY (only the recording patterns, for overnight
  use) or OFF.
- **A REC badge in every screen's status bar** while a recording runs (grey
  dot while paused). Only the Rec tab used to show it.
- **°F.** Settings → Temperature unit now works and is saved. It changes what
  Home and Trends show; recordings, the live stream and HealthyBridge stay
  in °C.

### Changed
- **Every screen stays reachable during a recording.** The Rec screen used
  to hide the nav bar and block swiping until the recording stopped. The
  recording runs at a higher priority than the display, on its own buffer, so
  moving between screens cannot cost samples. Browse Recordings is the one
  exception: it reads the SD card the recording is writing to, so while a
  recording runs (or is paused) it shows "Stop the recording to browse" and
  lists again once the recording stops.

### Fixed
- **The blue LED was always on (v5).** It is wired active-low but was
  declared active-high, so the LED driver's "off" at boot lit it.
- **The display froze on "back" from Browse Recordings.** The UI ran out of
  LVGL memory: with a list of recordings loaded, the Rec screen could not get
  the 54 KB drawing buffer it needs, and LVGL retried every frame forever, so
  the screen stopped updating and ignored taps. The LVGL heap (in SDRAM) is
  now 1 MiB instead of 240 KB; the measured peak was 274 KB.
- **Browse Recordings keeps the nav bar.** It hid it, so the back arrow was
  the only way out.
- **Back arrows return to where you came from.** They went to a fixed screen,
  so HRV opened from a Home chip went back to Trends.
- **The Recordings refresh button pushed the status icons to the middle of
  the bar.** It sits at the right edge now.
- **Alert limits read "2 ACTIVE"** but nothing acts on them. The entry reads
  NOT ACTIVE and the screen says so.
- **The README said the temperature probe is never read.** It has been read
  since 1.0.0 and is shown on Home and Trends.

## [1.1.1] — 2026-11-28

The self-test now checks the BMI323 IMU. M7 only. The M4 is rebuilt at 1.1.1
so both cores keep one version; its code is unchanged from 1.1.0. The
ESP32-C6 image is unchanged.

**Update** from 1.0.x or 1.1.0 with
`healthypi fw update --port <CDC1> --bundle <1.1.1 bundle>`.

**Self-test suite version 2.** A factory step that pins suite version 1 must
be updated for units on 1.1.1.

### Validation
- On a v5 unit the self-test reports suite version 2 with `imu` passing.
- A failing IMU is covered by host tests only.

### Fixed
- **The self-test did not check the BMI323 IMU (M7).** A unit with a missing
  or dead IMU passed. The group-64 self-test (`0x0080`) now reports `imu`. It
  passes only when the BMI323 answered with its chip ID at boot **and** has
  returned an accelerometer reading in the last second. The check counts in
  `pass`/`fail` (7 checks, was 6), and the suite version is now **2**. Host
  tools before this change ignore the new key; `healthypi test run` names it
  when it fails and accepts firmware that does not report it.

## [1.1.0] — 2026-11-28

An on-device UI restyle for the backlit TFT, with a new light theme as the
default. All changes are on the M7. The M4 is rebuilt at 1.1.0 so both cores
keep one version; its code is unchanged from 1.0.2. The ESP32-C6 image is
unchanged.

**Update** from 1.0.x with
`healthypi fw update --port <CDC1> --bundle <1.1.0 bundle>`.

### Validation
- The light theme, the black plot areas and the per-electrode trace dimming
  were checked on a v5 unit.
- Build-verified only, still to check on a unit: switching themes in both
  directions (and the restart being refused while recording), the dark theme
  overall, and the larger text in the Live controls row, the Trends tabs and
  the navigation bar.

### Added
- **Settings → Theme: Light or Dark (M7).** Stored in the config service
  (`disp_theme`); the choice applies after a restart, which RESTART TO APPLY
  performs. The restart is refused while a recording is active. A unit with
  no stored choice boots **light**. Units that saved Dark keep it.
- **The full ProtoCentral logo on the splash screen**, replacing the
  "PROTOCENTRAL ELECTRONICS" text, and a light splash for the light theme.

### Changed
- **Colours suited to the TFT (M7).** The dark grey palette looked like
  washed-out black on this backlit panel. The light theme is a soft
  blue-grey page; the dark theme is now navy rather than grey. Every colour
  is a named token in one file, `app_m7/src/ui/theme/hpi_m3_theme.c`.
- **Buttons look like buttons on every screen (M7).** One shared button
  component (CTA, filled, tonal, secondary, danger) with consistent pressed,
  selected and disabled states replaces per-screen styling; previously only
  the Rec screen's buttons looked pressable. Settings and Rec share one
  segmented control.
- **Waveforms are easier to read (M7).** Live and Home plot on black with
  bright traces: ECG green, PPG blue, respiration yellow. The Home ECG strip
  is taller.
- **Larger text throughout (M7)**, about 2 px in every type role.
- **A trace dims only when one of its own electrodes is off (M7).** The ECG
  trace (Lead II) dims for RA or LL, respiration for RA, LA or LL. V1 off no
  longer dims anything. The lead-off warnings still name every electrode
  that is off. The respiration-rate detector uses the same electrode set.
- **"UNCAL" is removed from the SpO2 labels** on the device and in
  `healthypi`'s Wi-Fi stream monitor.

### Fixed
- **The Home ECG strip was drawn at 60 % opacity with every lead on (M7).**

## [1.0.2] — 2026-11-24

Respiration rate and Record-screen fixes, all on the M7. The M4 is rebuilt
at 1.0.2 so both cores keep one version; its code is unchanged from 1.0.1.
The ESP32-C6 image is unchanged.

**Update** from 1.0.0 or 1.0.1 with
`healthypi fw update --port <CDC1> --bundle <1.0.2 bundle>`.

### Validation
- **Respiration rate**: a v5 unit on a patient simulator now reports the rate
  on the bench. On the host, replaying a 90 s simulator capture at 20 /min
  reads 20 ± 1 in every second after lock (at 11 s). With no breathing it
  reports no rate at 1× and 2× the measured noise.
- **Record screen and touch input**: build-verified only. Still to check on a
  unit: Browse Recordings with 35+ files, START with no card, and pulling the
  card mid-recording.

### Fixed
- **Respiration rate stayed at 0 for ~5 minutes after power-up, and again
  after every limb-lead reconnect (M7).** The detector's high-pass filter
  started from 0, so the thoracic-impedance channel's DC level (~50 mV on v5)
  entered it as a step; the adaptive threshold (a quarter of a slowly
  decaying envelope) then sat thousands of µV above any breath. The filter is
  now seeded with the first sample. Host regression
  `app_m7/tests/host/test_resp_rate.py` runs in CI.
- **Respiration rate was never reported at bench signal levels (M7).** A
  patient simulator at 20 breaths/min gives a ~20 µV p-p breath, which the
  detector's filters leave at ~±8 µV. Three things hid it:
  - the amplitude floor (`CONFIG_HPI_RESP_MIN_AMP_UV`) was 100 µV, 12× that
    breath. It is now **4 µV**, set from that capture;
  - the Q15 multiply truncated instead of rounding, which built a 7–20 µV
    offset into the filtered signal: as large as the breath itself, and enough
    to report a false rate from noise alone once the floor was lowered;
  - the filters ran in whole µV, a few steps across an 8 µV wave. They now run
    in 1/16 µV.

  The capture is replayed in CI (`app_m7/tests/host/data/sim_resp_20bpm.txt.gz`):
  20 /min within ±1 in every second after lock, at 11 s.
- **Touch input dropped while Browse Recordings listed the card (M7).** With
  ~35 or more recordings, the log filled with `input: Event dropped, queue
  full, not blocking in syswq`. A dropped touch-release can leave the
  touchscreen reading as pressed and stop the UI responding. Zephyr's input
  thread ran at the lowest priority, and the STM32 SD driver busy-waits after
  every block, so the listing kept the CPU. The input thread now runs at
  priority 6 (`CONFIG_INPUT_THREAD_PRIORITY`).
- **Record-screen errors were hard to see (M7).**
  - A failed START ("SD card not ready", …) printed its message below BROWSE
    RECORDINGS, off the bottom of the screen. It now appears above START and
    the screen scrolls to it.
  - A recording stopped by a pulled card showed only "error -19" in a red
    line at the bottom of the screen. It is now a banner under the status bar
    that names the cause (card removed, full, or write failed); tap to
    dismiss.

### Known limitations
- **Respiration at the edges of the 6–40 /min range.** The detector's band
  (high-pass ~0.08 Hz, low-pass ~0.45 Hz) attenuates very slow and fast
  breathing; at the simulator's ~20 µV, 6 /min and 40 /min do not read
  correctly and 30 /min is unsteady. A larger real breath (typically
  0.5–2 Ω on an adult) has more margin; the band needs a real capture to
  retune.

## [1.0.1] — 2026-11-24

A vitals release. In 1.0.0 the ECG heart rate and HRV were never reported on
v5, and SpO₂ was blank or wrong; the causes are below. Both cores move to
1.0.1; the ESP32-C6 image is unchanged.

**Update** from 1.0.0 with `healthypi fw update --port <CDC1> --bundle <1.0.1 bundle>`.
MCUboot accepts 1.0.1 over 1.0.0.

### Validation
- **ECG heart rate / HRV**: validated on the host, **not yet on hardware with
  electrodes**. The new QRS detector passes 19 synthetic cases (40–180 BPM,
  the v5 250 Hz alternation, mains, wander, small and tall waves, amplitude
  steps, flat line) with beats timed to < 1 ms. Replaying a 30 s capture from
  a failing 1.0.0 unit gives 80 BPM on leads I, II and V1, where 1.0.0
  accepted 0 of 115 intervals. The M7 vitals arbiter host tests pass.
  Whether the ADS1294R CONFIG1 change removes the 250 Hz alternation at the
  source is still to be confirmed on a unit; the detector rejects it either way.
- **PPG / SpO₂**: validated on a v5 unit with a finger in: PPG pulse rate
  71–72 BPM, R 0.66–0.68 steady across rounds, SpO₂ 94–95 % (uncalibrated).

### Fixed
- **ECG heart rate and HRV were never reported on v5 (ADS1294R + M4).** Two
  faults, either enough on its own:
  - The ADS1294R was configured with CONFIG1 = `0x56`, the ADS1299's pattern:
    low-power mode, and bit 4 set where the datasheet requires 0. The part
    delivered 500 samples/s with a constant offset on every other sample
    (~100–200 µV), a 250 Hz component hidden by the decimated display. It is
    now `0xC6`: high-resolution mode, 500 SPS.
  - The M4 QRS detector filtered each 16-sample batch in isolation. Its
    batch-edge clamping turned the 250 Hz offset into a spike in every batch,
    which it learnt as heartbeats; every interval (256 ms) was then rejected,
    so no rate ever came out. It is replaced by a streaming Pan-Tompkins
    detector: state carried across batches, a 5–15 Hz band-pass (which also
    nulls 250 Hz), learnt thresholds with searchback, a T-wave test,
    relearning, and a floor so a flat line reports no rate. Beats are timed
    to 2 ms with sub-millisecond jitter, for HRV.
  Host regression `app_m4/tests/hrv/test_qrs.py` runs in CI.
- **SpO₂ showed "--" with a clean PPG, and would have read wrong when it did
  show (M4 + M7).** Four faults:
  - The M4 added 2²¹ to every PPG sample (to make it "unsigned") and kept the
    offset in the DC terms of R = (AC_red/DC_red)/(AC_ir/DC_ir). R collapsed
    to about AC_red/AC_ir and left the valid range unless both channels sat
    at the same DC. Perfusion index read ~10× low for the same reason.
  - The R → SpO₂ table (Maxim's curve) was indexed with R×100 − 50 instead
    of R×100: R 1.0, about 80 % SpO₂, read 99 %, and a healthy R below 0.5
    read "--".
  - Red and IR were swapped at the source (`red` carried LED1, which is IR),
    inverting R, in the bus, the `.HP6` stream and recordings too. **Data from
    1.0.0 has the two PPG fields swapped.**
  - **The AFE4400 timing put the wrong phases in the result registers.** A
    custom compressed pattern converted each phase during its own sampling
    window, so red and IR pulsed in anti-phase (impossible for a real pulse)
    and R swung between 2.5 and 10 at one placement. It is now TI's standard
    four-phase timing, as on HealthyPi 5. The LED currents, set asymmetric to
    chase R, are 3.9 mA each (HealthyPi 5's); 15.6 mA clipped the IR channel
    with a finger in.
  - PPG values carried ambient light and the receiver offset, which deflated
    R and made it drift. Each PPG sample is now its LED phase minus that
    LED's ambient phase, on the bus, in the `.HP6` stream and in recordings.
    The M4's "saturated" limit moved from 1M to 1.9M counts to match.
  Host regression `app_m4/tests/hrv/test_spo2.py` runs in CI. Bench, v5 with
  a finger in, timings alternated at one placement: red and IR in step
  (r = +1.00), R 0.66–0.68 in both rounds, PPG pulse rate 71–72 BPM, SpO₂
  94–95 % (uncalibrated).

### Changed
- **SpO₂ is labelled uncalibrated** on the device screens (`SPO2 UNCAL`), in
  the `.HP6` format documentation and in the CLI. It comes from Maxim's
  generic R-to-SpO₂ curve, which has not been calibrated on this AFE and probe
  against a reference oximeter; near R ≈ 0.1–0.35 the curve reads 97–100 %
  for any value. Do not use it as a clinical measurement.

### Known limitations
- **SpO₂ is uncalibrated** and labelled so. Maxim's generic R-to-SpO₂ curve
  has not been calibrated on this AFE and probe against a reference oximeter.
  Do not use it as a clinical measurement.
- **The PPG pulse rate halves above about 80 BPM** (the peak finder requires
  0.75 s between peaks, a dicrotic-notch guard). SpO₂ is unaffected, and with
  ECG leads on the displayed heart rate comes from the ECG.
- **Below about 50 BPM** a 2 s PPG window can hold a single beat, and the PPG
  reading drops out for that window.
- **ECG on hardware**: see Validation above.
- **1.0.0 data**: in streams and recordings made by 1.0.0 the PPG `red` and
  `ir` fields are swapped, and both are raw LED samples (no ambient
  subtraction). See `docs/HP6_DATA_FORMAT.md`.
- The 1.0.0 limitations on HRV ectopic filtering, slow heart rates and SD card
  hot-insert still apply.

## [1.0.0] — 2026-11-22

The first public release. Nothing had shipped before it, so both cores start at
1.0.0 regardless of the internal numbering used during development.

> **Note on MCUboot downgrade prevention.** Development units running a 2.0.x
> image cannot be updated *into* 1.0.0 over OTA — MCUboot refuses an image whose
> version is lower than what is installed (`E: Insufficient version in secondary
> slot`). Reflash those over SWD with `scripts/flash.sh factory`.

### Acquisition
- ECG and thoracic respiration on the TI ADS1294R, 24-bit at 500 Hz. Leads I, II
  and V1 from a 5-electrode cable; other limb leads derived in software.
- PPG on the TI AFE4400, 22-bit at 250 Hz. The rate has a single source of truth
  in `CONFIG_AFE4400_PRF_HZ`, which programs the AFE *and* derives the rate
  advertised on the wire, so hardware and metadata cannot drift apart.
- ECG lead-off detection for RA, LA and LL: comparators configured, electrode
  mask debounced and published, and an ECG-derived heart rate suppressed while
  any electrode is off. V1 is wired into the mask but never asserts on v5 (see
  Known limitations).
- Temperature (ams AS6221), motion (BMI323), fuel gauge (MAX17048) and a
  TI BQ24074 linear charger.

### Architecture
- Layered publish/subscribe application on the Cortex-M7: a sample bus with
  per-consumer lock-free rings and drop-on-full, so a slow consumer can never
  back-pressure acquisition.
- Cortex-M4 as a calculations-only core over OpenAMP/RPMSG. QRS detection and
  ECG heart rate are live. SpO₂ and a PPG pulse rate are computed and published,
  but the R→SpO₂ curve is inherited and uncalibrated on this hardware. HRV
  (SDNN/RMSSD, LF/HF) is computed by default but not yet validated against a
  reference. EEG band power is a stub: EEG batches are received and counted,
  not analysed.
- HealthyLink expansion framework: provider registry, interface arbiter and a
  supervisor that quarantines a faulting module without disturbing acquisition.

### Host interface
- USB composite device: CDC 0 carries the live `.HP6` sample stream, CDC 1 the
  MCUmgr/SMP control channel, on one cable.
- `.HP6` container (magic `HPI6`, version `0x0200`) — byte-identical between the
  live stream and the SD recording, so one parser reads both.
- MCUmgr group 64 for device info, telemetry, diagnostics, recording, streaming,
  configuration, Wi-Fi and firmware transfer.
- Transfer Mode: the microSD card exposed as USB mass storage, enumerated only
  while armed.
- Wi-Fi and BLE via the ESP32-C6 co-processor over a framed UART link at 2 Mbaud
  with hardware flow control.

### Firmware update and recovery
- MCUboot with ECDSA-P256 verification of the M7 image before boot.
- M4 images staged to QSPI and written to bank 2 by the M7, verified there with
  SHA-256, ECDSA-P256 and a vector-table sanity check.
- One `.hpifw` release bundle covering both cores, applied with
  `healthypi fw update`.
- MCUboot serial recovery over USB CDC, entered automatically when no bootable
  image is present or on request over group 64.
- `scripts/release.sh` as the only supported production path, gated on a
  shippability check.

### Display
- 4" 480×800 touch UI on LVGL with a Material 3 design system.

### Host tooling
- The `healthypi` Python package and CLI: `.HP6` decode/verify/export, the
  group-64 catalog and generated wire classes, the firmware updater and bundle
  format, HealthyLink EEPROM images, and a device acceptance suite.
- `smpgroup`, the generic MCUmgr custom-group machinery, separable and
  Apache-2.0.
- `healthypi/smp/catalog.py` is the single source of truth for the group-64
  surface; CI re-parses the firmware sources and fails on any disagreement.

### Moved out of this repository
- **The HealthyLink Compute (STM32N657 NPU) module firmware** now lives in
  **[`Protocentral/healthylink-compute-fw`](https://github.com/Protocentral/healthylink-compute-fw)**.
  `app_healthylink_compute/`, `boards/protocentral/healthylink_compute/` and
  `scripts/npu/` left this tree on 2026-08-31, and `scripts/build.sh npu` /
  `scripts/flash.sh npu` went with them.

  The reason is licensing. That firmware vendors STMicroelectronics' ATON NPU
  runtime under **ST SLA0104**, whose clause 5 forbids redistribution "in any
  manner that would subject the SOFTWARE PACKAGE to any Open Source Terms" —
  and the agreement names MIT explicitly. This repository declares MIT. The two
  could not coexist, so the code moved rather than the licence.

  **The host half stays here**: `app_m7/src/healthylink/mod_npu.c`,
  `drivers/misc/healthylink/`, `include/healthylink/` and the per-board
  `healthylink-compute.overlay` files. The contract binding the two halves is
  documented in `docs/HEALTHYLINK.md` §12 here and, in full, in
  [`docs/SPI_PROTOCOL.md`](https://github.com/Protocentral/healthylink-compute-fw/blob/main/docs/SPI_PROTOCOL.md)
  there — it did not exist in writing before the split.

### Changes made during release preparation

Work that landed between the first draft of this entry and the release tag.
Where an entry says what something "was", that earlier behaviour was never
released.

#### Added
- **A backup release key.** MCUboot and the M7's M4/ESP32-C6 verifier trust
  a second release key, held separately, so losing or revoking the primary
  means switching keys with an ordinary update rather than recalling every
  unit to reflash its bootloader. MCUboot's Zephyr port builds a one-key
  table; this project carries a two-line MCUboot patch (`zephyr/patches.yml`,
  applied by `scripts/build.sh`) and generates a two-key table. Without the
  patch the bootloader fails to link instead of quietly trusting one key.
  `HP6_BACKUP_KEY` names the key (a second dev key is generated for dev
  builds). `check_prod_surface.sh --release` refuses a release bootloader
  without one; `release.sh --own-key` does not require one. The release
  workflow embeds `release_keys/hp6_release_backup_ec256.pub.pem`, and
  `tools/ci/release_sign.sh` signs with either key.
- **Release workflow** (`.github/workflows/release.yml`). Pushing a `vX.Y.Z`
  tag builds, signs and drafts a GitHub release. Running it manually is a dry
  run with a throwaway key.
  - The **build** job has no secrets: `scripts/build.sh signed`, given a
    public key, embeds it and leaves the M7 unsigned (`app_m7/sysbuild.cmake`).
  - The **sign** job is the only one with the release key, from the
    `firmware-release` environment. It installs only hash-pinned tools and
    uses `tools/ci/release_sign.sh`, which refuses a key that does not match
    the one the build embedded, or files that do not match the build's
    checksums.
  - The C6 comes from the healthybridge-esp32 `hp6-v*` tag in
    `tools/ci/healthybridge-release.ref`, built with ESP-IDF 6.1.1.
  - The draft release carries the bundle plus the factory images.
- **The ESP32-C6 firmware version is reported.** `device_info` and
  `fw_versions` now fill `espfw` (it was always empty). The connectivity
  service asks the C6 over HealthyBridge (new control command `0x31`
  GET_VERSION) once the link comes up and caches the answer, so a group-64 read
  never waits on the co-processor. The cache is dropped when the C6 is powered
  down, its link faults, or it restarts (including an in-place reboot after its
  own OTA). `espfw` is `""` while the C6 is in reset -- the boot default, until
  `conn_enable` -- before it has answered, and on C6 firmware older than
  HealthyBridge 1.1.0.
- **The ESP32-C6 can be updated over USB, through the M7 -- not yet run on
  hardware.** Group-64 `espfw_begin` / `espfw_chunk` / `espfw_commit` /
  `espfw_status` / `espfw_abort` (`0x00A6`-`0x00AA`, signed builds,
  `CONFIG_HPI_ESP32_UPDATE`; schema version `0x0003`). The M7 relays each chunk
  over HealthyBridge (new frame types `0x80`/`0x81`) into the C6's inactive OTA
  slot; nothing is staged on the M7. The image must carry an ECDSA-P256
  signature with the release key -- checked before anything is sent, with the
  same verifier as the M4 image -- and the C6 is sent COMMIT only once every
  byte has been relayed and their SHA-256 matches the signed digest. The M7 then
  watches the C6 restart and keeps it talking until the new image reports
  VALID (or reports the rollback). `espfw_chunk` blocks for up to 1.6 s, so
  hosts must use a 5 s per-request timeout for `espfw_*`. New group-64 errors
  272 `ESP_NO_REPLY`, 273 `ESP_REFUSED`, 274 `ESP_UPDATE_ACTIVE`, 275
  `IMAGE_INCOMPLETE`. Needs healthybridge-esp32 with the OTA receiver
  (`hp6/c6-ota-receiver`). `healthypi fw update` uses it (next entry).
- **`healthypi fw update` updates the ESP32-C6 -- not yet run on hardware.**
  The host half of the path above (protocentral-healthypi 0.2.0): status
  first, `begin`, poll to receiving, chunks in order (272: resend the same
  chunk; 260: resume at `rx`; 273: start again), `commit` exactly once (never
  resent, even when its reply is lost), then poll to done / rolled back /
  failed, allowing 45 s. Every `espfw_*` request uses the 5 s timeout from the
  command catalog, applied by the transport for any command that states one. The
  C6's version is read while it is powered; on a unit that holds it in reset
  (every boot) the tool powers it with no radio to ask, and puts it back. An
  identical version is skipped and an older one refused unless `--force` (the
  C6 has no downgrade protection). New exit codes: 5 rolled back, 6 outcome not
  confirmed (C6 left powered), 7 C6 firmware predates the update path. New
  verb `healthypi fw esp32c6-status`; new acceptance cases `espfw_status` and
  `espfw rejects a bad signature` (23 cases).
- **Resets that would roll a C6 update back are refused.** While a C6 update is
  in flight or its new image is pending verification, `os reset` (unless
  `force`), `enter_recovery` (arm) and `conn_disable` answer 274, and a
  power-down requested from the UI or the shell waits.
- **Keepalive on the C6 link.** When the link is up and the M7 has sent nothing
  for 5 s it sends one real status request, so a pending C6 image always hears
  from the host.

- **`scripts/release.sh` gates a bundle on hardware.** `--port <CDC1>` (or
  `HP6_RELEASE_PORT`) runs the group-64 acceptance suite (`healthypi test run`)
  on the attached unit first and refuses to build on any FAIL or if the suite
  cannot run. SKIPs are listed and allowed, and the report is kept as
  `build/release/hw-gate.json`. Without a port it refuses unless `--no-hw-gate`
  is given, which prints a warning that the bundle was not hardware-gated.
- **`healthypi catalog --json --full` exports the ESP32-C6 update tables.** A
  new `espfw` section carries `espfw_status`'s state, error and C6-error names
  and the chunk and timeout limits, so hosts that generate from the catalog
  (HealthyPi Studio) need not copy them by hand.
- `CONFIG_HPI_RESP_MIN_AMP_UV` (default 100, unchanged): the respiration-rate
  detector's amplitude floor, now configurable. With `resp_debug.conf` the
  detector logs the filtered amplitude it sees and the rate it produced every
  5 s, so the floor can be set from bench data.

#### Fixed
- **The self-test's `ecg` and `ppg` require samples, not just a ready
  device.** AFE4400 init only writes registers, so `ppg` passed on a unit whose
  front end never produced a sample. Each now needs a sample in the last
  second as well.
- **`healthypi test run` fails `diag_selftest` when the device's self-test
  fails.** It passed whenever the command answered, so a unit reporting
  `sd=FAIL` passed the release gate and the end-of-line run.
- **`healthypi test run` on a port with no SMP server exits 3, not 1.** CDC 0,
  or anything else that opens and never answers, now stops the run with "did
  not answer an SMP echo" before any case, instead of every case timing out as
  a FAIL. `release.sh` reads 3 as "check the port".
- **A refused `release.sh` keeps the previous bundle.** `build/release` was
  wiped before the C6-image and hardware-gate checks, so a refusal deleted the
  last good release. It is now replaced only once the build starts.
- **State of charge is clamped to 100 %.** A MAX17048 whose model does not
  match the cell reported 110 %, which reached the UI, telemetry and the C6.
- **`--pubkey` with a missing file is a usage error** (exit 2), not a
  traceback, on `fw info`, `fw update` and `fw recover`.
- **Live waveforms redraw smoothly again, and no longer lose beats.** Every
  waveform point redrew its whole chart, and LVGL 9.5 (Zephyr 4.4) walks the
  entire object tree on every redraw request. The cost grew with the backlog,
  so once the UI slowed it fell to about 3 updates a second and its 8-frame
  bus ring overflowed, dropping whole 32 ms ECG frames (a QRS each) from the
  display: on a 120 BPM simulator about 1 beat in 7 went missing. Points are
  now written straight into the chart and each chart is redrawn once per UI
  pass, and the UI's ring holds 16 frames (falling back to 12 or 8 if the heap
  is short). Display only: streaming, recordings and the M4 always had every
  sample.
- **ECG beats are drawn at a consistent height.** The display kept every 4th
  sample, which clipped the tip of the R wave by a varying amount, so beats
  differed by 10-20 % and an occasional one looked like a small QRS. It now
  averages adjacent sample pairs and keeps the pair furthest from the last
  point drawn (5-10 % on the bench simulator).
- **Temperature and respiration rate no longer freeze when the M4 goes
  quiet.** Both are M7 measurements, but the vitals sample that carries them
  was published only when an M4 vitals message arrived (or an M4 value
  expired). With no ECG beats and no finger on the PPG they held their last
  values on the display, the stream, recordings and the C6, and with no M4
  they never appeared. The sample is now published at least once a second
  from boot, M4 or not; M4 messages and expiries still publish at once.
- **An idle M4 is no longer reported FAILED.** The M7 judged the M4 alive only
  by its vitals, which stop when there is nothing to compute, so `m4-ipc` went
  DEGRADED after 8 s and FAILED after 16 s with no sensors attached. The M4
  now re-sends its VERSION message every 2 s as a heartbeat, and the M7 counts
  it. An M4 without the heartbeat is still watched by its vitals, as before.
- **A C6 image that fails its link self-test is now reported as rolled back.**
  The M7 waited 20 s for the new image to report VALID, but the C6 allows
  itself 60 s before rolling back, so the M7 gave up first and its status
  stayed at `TIMEOUT` / `NOT_VALID` after the C6 had returned to its old image;
  `healthypi fw update` waited only 45 s and exited 6 ("unconfirmed"). The M7
  now waits 75 s and the tool 95 s, so the same case ends as `ROLLED_BACK`
  and exit 5. Found and re-checked on hardware.
- `healthypi fw update` / `fw info` on a corrupt or unreadable bundle exited 1,
  which the exit-code table defines as "applied, but not as expected". It
  exits 2 (refused): nothing is written.
- After a C6 rollback the tool no longer says the new image "could not hold
  the link" as if that were the only cause: a reset or power loss before the
  image confirmed itself rolls it back too.
- Serial writes to the device now time out after 5 s and are handled as a
  request timeout. A write the OS would not complete could hang
  `fw update` for as long as the OS allowed (about 30 minutes on the bench),
  because the per-request timeout cannot interrupt a blocking write.
- **The C6's radios come back after it restarts on its own.** A C6 restart the
  M7 did not cause (panic, watchdog, the restart after a firmware update) left
  both radios off while the M7 believed them on, so Wi-Fi/BLE streaming stopped
  until toggled by hand. The connectivity service now re-sends the requested
  radio state when it detects the restart.
- **QSPI flash is 64 MiB on HealthyPi 6 v5 and later.** The board definition
  declared the 1 Gbit (128 MiB) W25Q01JV and placed the `/lfs` LittleFS at
  `0x4000000`; the fitted part is 512 Mbit (64 MiB), which ignores the higher
  address bit, so LittleFS aliased the start of the chip -- the M7 update slot.
  An in-app M7 update could hang the device until the watchdog reset it, and
  each M7 update could silently erase stored settings. The QSPI is now declared
  as 64 MiB and every partition sits inside it (`xip` 48 MB, `tflite_model` at
  `0x3000000`, `/lfs` 8 MB at `0x3800000`); the M7 update slot and M4 staging
  are unchanged. **Settings start empty on the first boot after updating**, as
  LittleFS moves. The release check now fails a build whose QSPI partitions do
  not fit the declared part, or a v5+ board that declares anything but 64 MiB.
- `healthypi test run` against a port that does not answer exited 1 with a
  traceback, the same code as a test FAIL. It now exits 3 with a message.
- **Heart rate, SpO2 and HRV no longer stay on screen after the M4 stops
  sending them.** Their 5 s freshness limit was only checked when a new vitals
  message arrived, so if the M4 crashed, hung, was being updated or simply went
  quiet, the last values stayed on the display, in the live stream, on the
  ESP32 link and in the lead-off diagnostic reply as if they were current.
  The M7 now publishes an updated vitals sample at the moment each value
  expires, with expired values reading 0 ("not available"); values return with
  the next message from the M4. SpO2 and the weak-perfusion flag now expire
  with the PPG data they came from -- before, SpO2 had no freshness limit at
  all.
- **HRV frequency domain (M4).** Three defects found by the new host test of the
  HRV maths (`app_m4/tests/hrv/`) are fixed. VLF/LF/HF band powers were exactly
  1/64 of the true value (the frequency step was applied twice). The spectrum
  was taken over the *oldest* 64 s of the up-to-4-minute RR history rather than
  the newest, so LF/HF could describe data about three minutes old. With 32–64 s
  of data the record was tapered with a truncated window and normalised as if it
  were whole, reading 20–50 % low and weighting the record unevenly in time.
  Band powers and LF/HF now agree with an independent reference; only LF/HF is
  carried in `hp6_vitals`, so the scale fix changes nothing a host sees; the
  other two do change the LF/HF it receives. Not yet checked on hardware.
- **ECG heart rate follows a change in seconds, not minutes (M4).** It was the
  mean of the whole 256-beat RR history, so a step from 60 to 100 BPM took 236
  beats (~2.4 minutes) to be reported within 5 BPM. It is now the median of the
  newest 8 RR intervals: the same step, either direction, settles in 5 beats,
  and a single premature, missed or extra beat no longer moves the reading (a
  plain mean of 8 would have swung it by up to 8 BPM). A steady rhythm reads
  exactly as before, and the first rate still appears after 4 beats. HRV is
  unchanged and still uses the full history. Checked on the host
  (`app_m4/tests/hrv/`); not yet checked against real QRS detection on hardware.
- **A stale ECG heart rate is withdrawn after 5 s (M4).** With HRV on (the
  default) the M4 re-sends its ECG vitals every 5 s whether or not a beat was
  detected, still carrying the last rate, and the M7 counts an ECG rate as
  fresh for 5 s from each message's arrival. So if QRS detection stopped while
  the electrodes stayed on -- asystole, a flat or very low-amplitude trace, a
  detector that lost the signal -- the last heart rate could stay on the
  display, in the stream and in recordings indefinitely, as a live ECG rate.
  The M4 now reports no rate (0, confidence 0) once no RR interval has been
  accepted for 5 s of signal, and sends that at once; the M7 then falls back
  to a fresh PPG rate (flagged as such) or shows none. A rhythm below 30 BPM,
  which the M4 cannot measure, now also clears the rate instead of keeping the
  last one. After a pause the rate returns after 4 beats and is built only from
  intervals after the pause. A steady 30 BPM and a single missed beat at
  normal rates do not trigger it; below about 36 BPM one missed beat does.
  Checked on the host; not yet checked on hardware.

#### Changed
- **`scripts/flash.sh esp32` takes `--full` or `--app-only`.** It ran the C6
  repo's `./hp6.sh flash`, which does not erase, so it could not perform the
  first flash onto the C6's A/B partition layout. It now runs healthybridge-esp32's
  `flash_hp6.sh` on its `build.hp6` and makes the choice explicit: `--full`
  (erase the chip, write the merged image; the first flash of every unit;
  erases stored Wi-Fi credentials) or `--app-only` (keeps them). It refuses a
  C6 checkout without A/B support or without an A/B HP6 build, says the C6 must
  first be released from reset (`healthypi conn enable --radios none`), and
  lists the boot log lines to expect instead of the old `hb_spi` tag.
  `scripts/flash.sh factory` points at `esp32 --full`.
- **Update order is M4 → M7 → reset → ESP32-C6** (was ESP32-C6 → M4 → M7).
  Any M7 reset holds the C6 in reset, and a C6 reset before its new image has
  proved itself rolls it back, so the C6 goes after every reset -- which also
  lets one run update a unit whose old M7 predates the C6 commands (the M7 goes
  first, the C6 step runs on the new one). `healthypi device reset`, `conn
  disable` and `fw enter-recovery` check `espfw_status.busy` first and explain,
  instead of surfacing the device's 274.
- **The bundle's ESP32-C6 entry is signed and applied.** Its transport is now
  `hpi-g64-esp` with a `sig` like the M4's (ECDSA-P256 over the image's
  SHA-256, release key), and its version is read from the image's app
  descriptor; `fw info` and the update check every image signature against the
  key. `format` stays 1: an older bundle's unsigned `esp-ota-http` C6 entry is
  reported and skipped (its M4/M7 still apply), and older tools skipped the C6
  anyway. `scripts/release.sh` now **requires** the C6 app image from
  healthybridge-esp32's `build.hp6` -- checking target, HP6 profile, OTA receiver
  and staleness -- and no longer builds it; `--no-esp32` makes a bundle without
  it and says that bundle cannot update the C6.
- **HealthyBridge vitals carry the full canonical record (wire change; flash
  the M7 together with healthybridge-esp32 1.1.0).** The vitals frame (`0x40`)
  sent to the ESP32-C6 is now the 16-byte `hp6_vitals` record as-is: heart rate,
  SpO₂ ×10, respiration rate, temperature ×100, SDNN, RMSSD, LF/HF ×10 and the
  `HP6_VIT_*` flags. It used to be a 12-byte form that clamped every rate to a
  byte, rounded SpO₂ to whole percent and temperature to tenths, dropped HRV,
  and sent the flags as 0 -- so the co-processor could not tell an ECG heart
  rate from a PPG pulse rate, nor show lead-off, weak PPG or motion. A C6 on
  1.1.0 rejects the old payload and an older C6 misreads the new one.
- The release bundle is now named `hpi6-firmware-<version>.zip` instead of
  `hpi6-<version>.hpifw`. The format and signing are unchanged: it was always a
  plain zip. Tools read it by content, so existing `.hpifw` files still work.

### Known limitations
- **SpO₂** is computed, but the R→SpO₂ curve has never been calibrated against a
  reference oximeter on this hardware. The conversion is the `uch_spo2_table`
  lookup inherited from HealthyPi 5. Do not treat the value as clinical.
- **HRV** (SDNN/RMSSD, LF/HF) is computed. Its maths are checked on the host
  against known RR series (`app_m4/tests/hrv/`), but not yet on hardware with
  real QRS timing. There is no ectopic-beat filtering: a premature beat inside
  the accepted RR range counts in full, so the reported SDNN is strictly SDRR
  (and RMSSD likewise). The heart rate itself is median-filtered and not
  affected this way.
- **Slow heart rates.** The ECG rate accepts RR intervals of 300–2000 ms, so
  there is no ECG rate below 30 BPM. Below about 36 BPM, one missed beat
  withdraws the rate until three new intervals arrive.
- **The SD card must be inserted before the device boots.** There is no
  hot-insert detection; a card inserted later is seen after a reset.
- **The M4 image has no downgrade protection.** The M7 checks its signature but
  not its version, so a correctly signed older M4 image is accepted.
- **The ESP32-C6 has no downgrade protection, and does not check signatures
  itself.** The update path through the M7 accepts only release-signed images,
  and `healthypi fw update` refuses an older C6 image unless given `--force`.
  Anyone with access to the C6's own USB port can reflash it directly.
- **Converting a C6 from the old single-partition layout to the A/B layout**
  needs the C6's own USB port and a full erase, which deletes the stored Wi-Fi
  credentials and settings.
- **HealthyPi Studio** cannot yet update the ESP32-C6 or show which sensor
  produced the heart rate over Wi-Fi. The `healthypi` command-line tool does
  both.
- **Lead-off** detects RA, LA and LL. **V1 is not detected on v5** — its bit
  in the lead-off mask never asserts, so the absence of a V1 lead-off warning
  does not mean the V1 electrode is attached. This is a board-level limitation,
  not a firmware one, and 1.0.0 ships with it. The comparator threshold has not been
  checked on a body.
- **EEG and NPU expansion modules** are experimental. The NPU link works; the
  inference path is a stub on the module side, and the module's firmware lives
  in the separate `Protocentral/healthylink-compute-fw` repository.

Camera capture is **not** a limitation — it is outside the product definition.
The board has a CSI connector; no camera support is planned.

---

Development history before this release is not published. Pre-1.0 version
numbers that may appear in older bundles or device reports do not correspond to
any entry above.
