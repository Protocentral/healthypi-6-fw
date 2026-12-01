/*
 * Copyright (c) 2026 Protocentral Electronics
 * SPDX-License-Identifier: MIT
 *
 * Display-unit conversion for the UI. Only what is drawn changes: the bus,
 * the .HP6 stream and recordings, and HealthyBridge all carry °C.
 */
#ifndef HPI_UI_UNITS_H
#define HPI_UI_UNITS_H

#include <stdbool.h>
#include <stdint.h>

#include "services/config_service.h"

static inline bool hpi_ui_temp_is_f(void)
{
	return hpi_config_temp_unit() == HPI_CONFIG_TEMP_F;
}

/* "°C" or "°F", for the unit chosen in Settings. */
static inline const char *hpi_ui_temp_unit_str(void)
{
	return hpi_ui_temp_is_f() ? "\xC2\xB0" "F" : "\xC2\xB0" "C";
}

/* A temperature in °C x scale, converted to the chosen unit at the same
 * scale (scale is 10 or 100). Rounds to nearest. */
static inline int32_t hpi_ui_temp_disp(int32_t c_scaled, int32_t scale)
{
	if (!hpi_ui_temp_is_f()) {
		return c_scaled;
	}
	int32_t num = c_scaled * 9;
	int32_t f = (num >= 0 ? num + 2 : num - 2) / 5;   /* x 9/5, rounded */

	return f + 32 * scale;
}

#endif /* HPI_UI_UNITS_H */
