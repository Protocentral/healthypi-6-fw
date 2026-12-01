/*
 * Copyright (c) 2026 Protocentral Electronics
 * SPDX-License-Identifier: MIT
 *
 * Indicator service (L4): the green and blue status LEDs. See
 * indicator_service.h for what each colour means.
 *
 * TO CHANGE A PATTERN, edit the table below; to change which state shows
 * which pattern, edit pick_patterns(). Everything else is the engine.
 *
 * Timing rules the table keeps:
 *   - a flash is 50 ms (visible, and ~60x less charge than a steady LED);
 *   - flashes in a group are 150 ms apart, so a 3-flash group is 450 ms;
 *   - every slow period is a whole number of seconds. Green groups start on
 *     the second and blue groups half a second later, so the two never light
 *     together. The board has ONE multicolour LED, so green + blue together
 *     is cyan: only "attention" (and the lamp test) shows it, on purpose.
 *     The charger's red is in the same LED and mixes in while charging.
 */
#include "indicator_service.h"

#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/led.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
#include <zephyr/sys/atomic.h>

#include "core/acquisition.h"
#include "core/sample_formats.h"
#include "platform/health.h"
#include "services/config_service.h"
#include "services/esp32_update_service.h"
#include "services/m4_update_service.h"
#include "services/power_service.h"
#include "services/recording_service.h"
#include "services/stream_service.h"
#include "services/connectivity/healthybridge_service.h"
#if IS_ENABLED(CONFIG_USBD_MSC_CLASS)
#include "transport/msc/transfer_mode.h"
#endif

LOG_MODULE_REGISTER(hpi_indicator, CONFIG_HPI_APP_LOG_LEVEL);

/* ------------------------------------------------------------------------ */
/* Patterns                                                                  */
/* ------------------------------------------------------------------------ */

/* `flashes` flashes of `on_ms`, `gap_ms` apart, starting `phase_ms` into
 * every `period_ms`. on_ms >= period_ms is solid; period_ms == 0 is off. */
struct led_pat {
	uint16_t period_ms;
	uint16_t phase_ms;
	uint8_t  flashes;
	uint16_t on_ms;
	uint16_t gap_ms;
};

#define FLASH_MS    50
#define GAP_MS      150
#define BLUE_PHASE  500   /* blue groups start half a second after green */

static const struct led_pat PAT_OFF = { 0 };

/* green: measurement */
static const struct led_pat PAT_G_IDLE       = { 5000, 0, 1, FLASH_MS, 0 };
static const struct led_pat PAT_G_RECORDING  = { 2000, 0, 2, FLASH_MS, GAP_MS };
static const struct led_pat PAT_G_REC_LEADS  = { 2000, 0, 3, FLASH_MS, GAP_MS };
static const struct led_pat PAT_G_REC_PAUSED = { 3000, 0, 1, 250, 0 };

/* blue: link */
static const struct led_pat PAT_B_LINK       = { 5000, BLUE_PHASE, 1, FLASH_MS, 0 };
static const struct led_pat PAT_B_STREAMING  = { 2000, BLUE_PHASE, 2, FLASH_MS, GAP_MS };
static const struct led_pat PAT_B_CONNECTING = { 250, 0, 1, FLASH_MS, 0 };      /* ~4 Hz */
static const struct led_pat PAT_B_TRANSFER   = { 1000, 0, 1, 1000, 0 };         /* solid */

/* both: attention (in sync) and firmware update (alternating) */
static const struct led_pat PAT_ATTENTION    = { 5000, 0, 3, FLASH_MS, GAP_MS };
static const struct led_pat PAT_UPDATE_G     = { 250, 0, 1, 125, 0 };
static const struct led_pat PAT_UPDATE_B     = { 250, 125, 1, 125, 0 };

#define LAMP_TEST_MS     500
#define TICK_MS          25    /* LED edges land on this grid */
#define EVAL_EVERY       10    /* re-read device state every 250 ms */
#define M7_UPDATE_HOLD_MS 3000 /* the update pattern outlives the last chunk by this */

/* The electrodes a recording depends on: every limb electrode (ECG Lead II
 * and respiration). V1 is left out: a 3-lead hookup never connects it. */
#define REC_LEADS HP6_LEAD_OFF_RESP

/* ------------------------------------------------------------------------ */

#define HAVE_LEDS (DT_NODE_HAS_STATUS(DT_NODELABEL(green_led), okay) && \
		   DT_NODE_HAS_STATUS(DT_NODELABEL(blue_led), okay))

#if IS_ENABLED(CONFIG_HPI_INDICATOR) && HAVE_LEDS

static const struct led_dt_spec s_green = LED_DT_SPEC_GET(DT_NODELABEL(green_led));
static const struct led_dt_spec s_blue  = LED_DT_SPEC_GET(DT_NODELABEL(blue_led));

static atomic_t s_display_awake;          /* 0 until the UI says otherwise */
static atomic_t s_m7_update_ms;           /* uptime of the last M7 chunk, 0 = never */

static const struct led_pat *s_pat_g = &PAT_OFF;
static const struct led_pat *s_pat_b = &PAT_OFF;
static bool s_lit_g;
static bool s_lit_b;
static uint32_t s_last_reason;            /* for a log line on change only */

#define IND_STACK_SIZE 1536
#define IND_PRIORITY   12
static struct k_thread s_thread;
static K_THREAD_STACK_DEFINE(s_stack, IND_STACK_SIZE);

static bool pat_lit(const struct led_pat *p, uint32_t t)
{
	if (p->period_ms == 0U) {
		return false;
	}
	if (p->on_ms >= p->period_ms) {
		return true;
	}
	uint32_t x = (t + p->period_ms - (p->phase_ms % p->period_ms)) % p->period_ms;

	for (uint8_t i = 0; i < p->flashes; i++) {
		uint32_t start = (uint32_t)i * (p->on_ms + p->gap_ms);

		if (x >= start && x < start + p->on_ms) {
			return true;
		}
	}
	return false;
}

static void drive(const struct led_dt_spec *led, bool *lit, bool want)
{
	if (*lit == want) {
		return;
	}
	*lit = want;
	if (want) {
		(void)led_on_dt(led);
	} else {
		(void)led_off_dt(led);
	}
}

/* Bit per condition, only for logging what changed. */
enum {
	R_DISPLAY  = BIT(0), R_MODE_OFF = BIT(1), R_UPDATE = BIT(2),
	R_ATTN     = BIT(3), R_REC      = BIT(4), R_PAUSED = BIT(5),
	R_LEADS    = BIT(6), R_TRANSFER = BIT(7), R_CONNECTING = BIT(8),
	R_STREAM   = BIT(9), R_LINK     = BIT(10), R_REC_ONLY = BIT(11),
};

static bool update_running(void)
{
	struct hpi_m4fw_status m4;
	uint32_t m7 = (uint32_t)atomic_get(&s_m7_update_ms);

	hpi_m4_update_status(&m4);
	return hpi_esp32_update_busy() || m4.state == HPI_M4FW_RECEIVING ||
	       (m7 != 0U && k_uptime_get_32() - m7 < M7_UPDATE_HOLD_MS);
}

/* The green recording pattern for a live recording: paused, leads off, or
 * capturing. Sets the matching reason bits. */
static const struct led_pat *rec_green(const struct hpi_recording_status *rec,
				       uint8_t leads, uint32_t *why)
{
	*why |= R_REC | (rec->paused ? R_PAUSED : 0) | (leads ? R_LEADS : 0);
	return rec->paused ? &PAT_G_REC_PAUSED :
	       leads       ? &PAT_G_REC_LEADS  : &PAT_G_RECORDING;
}

static void pick_patterns(void)
{
	uint8_t mode = hpi_config_led_mode();
	uint32_t why = 0;
	const struct led_pat *g = &PAT_OFF;
	const struct led_pat *b = &PAT_OFF;

	if (mode == HPI_CONFIG_LED_OFF) {
		why = R_MODE_OFF;
		goto out;
	}

	struct hpi_recording_status rec;
	uint32_t lead_age;
	uint8_t leads = hpi_acquisition_lead_off(&lead_age) & REC_LEADS;

	hpi_recording_get_status(&rec);

	if (atomic_get(&s_display_awake)) {
		/* The screen is the indicator -- except for a recording, which
		 * is the one state worth confirming from any tab. The Rec tab
		 * alone says it on screen, and the flash costs ~5% duty. */
		why = R_DISPLAY;
		if (rec.active && !rec.error) {
			g = rec_green(&rec, leads, &why);
		}
		goto out;
	}

	if (mode == HPI_CONFIG_LED_RECORDING) {
		/* Discreet: only what an overnight recording needs. */
		why = R_REC_ONLY;
		if (rec.error) {
			g = b = &PAT_ATTENTION;
			why |= R_ATTN;
		} else if (rec.active) {
			g = rec_green(&rec, leads, &why);
		}
		goto out;
	}

	if (update_running()) {
		g = &PAT_UPDATE_G;
		b = &PAT_UPDATE_B;
		why = R_UPDATE;
		goto out;
	}

	struct hpi_power_status pwr;
	struct hpi_conn_status conn;

	hpi_power_get(&pwr);
	hpi_connectivity_get_status(&conn);

	bool low_batt = pwr.valid && !pwr.usb_present &&
			pwr.soc_pct <= CONFIG_HPI_INDICATOR_LOW_BATT_PCT;

	if (rec.error || low_batt || conn.link_state == HPI_CONN_LINK_FAULT ||
	    hpi_health_overall() == HPI_HEALTH_FAILED) {
		g = b = &PAT_ATTENTION;
		why = R_ATTN;
		goto out;
	}

	/* green */
	if (rec.active) {
		g = rec_green(&rec, leads, &why);
	} else {
		g = &PAT_G_IDLE;
	}

	/* blue */
	struct hpi_stream_status st;

	hpi_stream_get_status(&st);
	bool transfer = false;
#if IS_ENABLED(CONFIG_USBD_MSC_CLASS)
	transfer = hpi_transfer_armed();
#endif
	bool connecting = conn.link_state == HPI_CONN_LINK_STARTING ||
			  conn.wifi_state == HPI_CONN_WIFI_CONNECTING ||
			  conn.wifi_state == HPI_CONN_WIFI_AP_MODE;
	/* Frames reach the C6 whenever its link is up, client or not, so they
	 * do not mean anyone is watching. A USB stream or a BLE central does. */
	bool streaming = st.active || conn.ble_conn;
	bool link = conn.link_state == HPI_CONN_LINK_UP &&
		    (conn.wifi_state == HPI_CONN_WIFI_CONNECTED || conn.ble_adv);

	if (transfer) {
		b = &PAT_B_TRANSFER;
		why |= R_TRANSFER;
	} else if (connecting) {
		b = &PAT_B_CONNECTING;
		why |= R_CONNECTING;
	} else if (streaming) {
		b = &PAT_B_STREAMING;
		why |= R_STREAM;
	} else if (link) {
		b = &PAT_B_LINK;
		why |= R_LINK;
	}

out:
	s_pat_g = g;
	s_pat_b = b;
	if (why != s_last_reason) {
		LOG_DBG("indicator: 0x%03x", why);
		s_last_reason = why;
	}
}

static void indicator_thread(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1);
	ARG_UNUSED(p2);
	ARG_UNUSED(p3);

	/* Lamp test: proves both LEDs work, at power-on and on the line. */
	(void)led_on_dt(&s_green);
	(void)led_on_dt(&s_blue);
	k_msleep(LAMP_TEST_MS);
	(void)led_off_dt(&s_green);
	(void)led_off_dt(&s_blue);
	s_lit_g = s_lit_b = false;

	uint32_t n = 0;

	for (;;) {
		if (n++ % EVAL_EVERY == 0U) {
			pick_patterns();
		}
		uint32_t t = k_uptime_get_32();

		drive(&s_green, &s_lit_g, pat_lit(s_pat_g, t));
		drive(&s_blue, &s_lit_b, pat_lit(s_pat_b, t));
		/* Sleep to the next tick boundary, so edges stay on the grid
		 * however long the evaluation took. */
		k_msleep(TICK_MS - (k_uptime_get_32() % TICK_MS));
	}
}

int hpi_indicator_init(void)
{
	if (!led_is_ready_dt(&s_green) || !led_is_ready_dt(&s_blue)) {
		LOG_WRN("indicator: status LEDs not ready");
		return -ENODEV;
	}
	k_thread_create(&s_thread, s_stack, K_THREAD_STACK_SIZEOF(s_stack),
			indicator_thread, NULL, NULL, NULL,
			IND_PRIORITY, 0, K_NO_WAIT);
	k_thread_name_set(&s_thread, "hpi_indicator");
	return 0;
}

void hpi_indicator_set_display_awake(bool awake)
{
	atomic_set(&s_display_awake, awake ? 1 : 0);
}

void hpi_indicator_note_m7_update(void)
{
	/* +1 keeps an update at uptime 0 distinct from "never". */
	atomic_set(&s_m7_update_ms, (atomic_val_t)(k_uptime_get_32() | 1U));
}

#else /* no LEDs, or CONFIG_HPI_INDICATOR=n */

int hpi_indicator_init(void) { return 0; }
void hpi_indicator_set_display_awake(bool awake) { ARG_UNUSED(awake); }
void hpi_indicator_note_m7_update(void) { }

#endif
