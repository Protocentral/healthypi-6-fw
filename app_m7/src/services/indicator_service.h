/*
 * Copyright (c) 2026 Protocentral Electronics
 * SPDX-License-Identifier: MIT
 *
 * Indicator service (L4) -- the green and blue parts of the board's single
 * multicolour status LED, beside the On/Off switch.
 *
 * The LED stands in for the screen while the display is asleep. While the
 * display is awake it shows one thing only: the green recording flash, since
 * only the Rec tab says on screen that a recording is running. Two lanes,
 * each with one meaning:
 *
 *   green  "is my signal being captured?"   (recording, paused, leads off)
 *   blue   "is my data leaving the device?" (streaming, links, transfer)
 *   cyan   "look at the screen"             (both at once: attention)
 *
 * Blink count is the code: 1 = ready, 2 = active, 3 = needs attention. The
 * LED's red part belongs to the charger and is not touched here; it mixes
 * into the flashes while the device charges.
 *
 * The patterns themselves are a table at the top of indicator_service.c --
 * edit them there. State is read from the other services' getters; nothing
 * calls into this service except the two notifiers below.
 */
#ifndef HPI_SERVICES_INDICATOR_SERVICE_H
#define HPI_SERVICES_INDICATOR_SERVICE_H

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Lamp test (both LEDs on for 500 ms), then start the pattern thread.
 * No-op if the board has no status LEDs or CONFIG_HPI_INDICATOR=n. */
int hpi_indicator_init(void);

/* The UI reports whether the display is awake. While it is, only the green
 * recording flash runs; everything else waits for sleep. Defaults to asleep, so a build without a display uses the LEDs
 * from boot. Cheap and safe from the LVGL thread; call it every UI poll. */
void hpi_indicator_set_display_awake(bool awake);

/* An M7 image upload chunk was just written (the MCUmgr img-group hook).
 * The update pattern runs while notes keep arriving. Safe from any thread. */
void hpi_indicator_note_m7_update(void);

#ifdef __cplusplus
}
#endif

#endif /* HPI_SERVICES_INDICATOR_SERVICE_H */
