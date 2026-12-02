/*
 * Copyright (c) 2024-2026 Protocentral Electronics
 * SPDX-License-Identifier: MIT
 *
 * Live screen. Three waveform lanes (ECG · PPG · Resp) with inline numerics, a
 * control row (Pause · zoom · sweep · leads-OK) and the shared status bar.
 * Truthful-data rule: unproduced numerics render "--"; Pause freezes the sweep
 * only (acquisition is untouched).
 */
#include "scr_live.h"
#include "../components/hpi_ui_components.h"
#include "../theme/hpi_m3_theme.h"

#include <stdio.h>
#include <zephyr/sys/util.h>

#include "core/sample_formats.h"

/* ~2.4 s window: ECG/PPG are decimated to ~125 Hz upstream, so 300 pts ~= 2.4 s. */
#define HPI_LIVE_WAVE_POINTS  300
#define NA_STR                "--"
#define HPI_UI_TEST_VALUES    0   /* keep in step with scr_home.c (layout testing) */

struct live_lane {
	struct hpi_ui_waveform wf;
	lv_obj_t *value;
};

/* Zoom and sweep steps. Never label these in mV/division or mm/s: the waveform
 * component auto-scales to fill its lane and the firmware does not know the
 * panel's physical width, so only a multiplier on the auto-scaled amplitude
 * and a window width in samples can be stated truthfully. */
static const int32_t ZOOM_Q8[]     = { 128,    256,  512,  1024 };
static const char *const ZOOM_LBL[] = { "x0.5", "x1", "x2", "x4" };
#define ZOOM_N  ((int)ARRAY_SIZE(ZOOM_Q8))

/* Window in chart points; ~125 Hz push rate upstream, so points/125 = seconds. */
static const uint16_t SWEEP_PTS[]    = { 600,   300,    150,    75 };
static const char *const SWEEP_LBL[] = { "5 s", "2.4 s", "1.2 s", "0.6 s" };
#define SWEEP_N  ((int)ARRAY_SIZE(SWEEP_PTS))

static struct {
	struct live_lane ecg, ppg, resp;
	lv_obj_t *leads;        /* "LEADS OK" / "LEADS OFF · RA" */
	lv_obj_t *beat;         /* "BEAT —" / "BEAT V" from HPI_CH_INFER */
	lv_obj_t *pause_lbl;
	lv_obj_t *zoom_lbl, *sweep_lbl;
	uint8_t   zoom_i, sweep_i;
	bool      paused;
	int16_t   leads_shown;  /* last mask rendered; -1 = nothing yet */
	uint8_t   vit_flags;    /* HP6_VIT_* from the last vitals frame */
} s_l;

/* ---- control row ---- */

static void lanes_reset(void);

static void pause_cb(lv_event_t *e)
{
	ARG_UNUSED(e);
	s_l.paused = !s_l.paused;
	lv_label_set_text(s_l.pause_lbl, s_l.paused ? "RESUME" : "PAUSE");
	if (!s_l.paused) {
		/* Samples were dropped while paused: start clean rather than join
		 * the frozen trace onto new data. */
		lanes_reset();
	}
}

/* An outlined pill showing a read-only setting (gain / sweep). */
/* Apply the current zoom/sweep step to all three lanes. */
static void zoom_apply(void)
{
	int32_t q = ZOOM_Q8[s_l.zoom_i];

	hpi_ui_waveform_set_zoom(&s_l.ecg.wf, q);
	hpi_ui_waveform_set_zoom(&s_l.ppg.wf, q);
	hpi_ui_waveform_set_zoom(&s_l.resp.wf, q);
	lv_label_set_text(s_l.zoom_lbl, ZOOM_LBL[s_l.zoom_i]);
}

static void sweep_apply(void)
{
	uint16_t n = SWEEP_PTS[s_l.sweep_i];

	hpi_ui_waveform_set_points(&s_l.ecg.wf, n);
	hpi_ui_waveform_set_points(&s_l.ppg.wf, n);
	hpi_ui_waveform_set_points(&s_l.resp.wf, n);
	lv_label_set_text(s_l.sweep_lbl, SWEEP_LBL[s_l.sweep_i]);
}

static void zoom_cb(lv_event_t *e)
{
	ARG_UNUSED(e);
	s_l.zoom_i = (uint8_t)((s_l.zoom_i + 1) % ZOOM_N);
	zoom_apply();
}

static void sweep_cb(lv_event_t *e)
{
	ARG_UNUSED(e);
	s_l.sweep_i = (uint8_t)((s_l.sweep_i + 1) % SWEEP_N);
	sweep_apply();
}

/* Tappable pill that cycles a setting. Returns the value label so the caller can
 * relabel it as the value changes. */
static lv_obj_t *pill_cycle(lv_obj_t *row, const char *text, lv_event_cb_t cb)
{
	lv_obj_t *p = hpi_ui_button_create(row, HPI_UI_BTN_SECONDARY, NULL, text,
					   cb, NULL);
	lv_obj_t *l = hpi_ui_button_label(p);

	/* Three controls + the lead indicator share one 480 px row. */
	lv_obj_set_style_pad_hor(p, HPI_M3_SPACE_3, 0);
	lv_obj_set_style_text_font(l, HPI_M3_FONT_MONO, 0);   /* a value, not a verb */
	return l;
}

static void controls_create(lv_obj_t *root)
{
	lv_obj_t *row = lv_obj_create(root);
	lv_obj_set_size(row, lv_pct(100), LV_SIZE_CONTENT);
	lv_obj_set_style_bg_opa(row, LV_OPA_TRANSP, 0);
	lv_obj_set_style_border_width(row, 0, 0);
	lv_obj_set_style_pad_hor(row, HPI_M3_SPACE_3, 0);
	lv_obj_set_style_pad_ver(row, HPI_M3_SPACE_1, 0);
	lv_obj_set_style_pad_column(row, HPI_M3_SPACE_2, 0);
	lv_obj_clear_flag(row, LV_OBJ_FLAG_SCROLLABLE);
	lv_obj_set_flex_flow(row, LV_FLEX_FLOW_ROW);
	lv_obj_set_flex_align(row, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER,
			      LV_FLEX_ALIGN_CENTER);

	/* Pause (functional). */
	lv_obj_t *pause = hpi_ui_button_create(row, HPI_UI_BTN_TONAL, NULL, "PAUSE",
					       pause_cb, NULL);
	lv_obj_set_style_pad_hor(pause, HPI_M3_SPACE_3, 0);
	s_l.pause_lbl = hpi_ui_button_label(pause);

	/* Zoom / sweep — live; both cycle their step on tap. Applied to all three
	 * lanes at once, and only to the display: acquisition, the stream and the
	 * recording are untouched. */
	s_l.zoom_lbl  = pill_cycle(row, ZOOM_LBL[s_l.zoom_i], zoom_cb);
	s_l.sweep_lbl = pill_cycle(row, SWEEP_LBL[s_l.sweep_i], sweep_cb);

	/* Leads-OK indicator (right-aligned, live from lead_off). */
	lv_obj_t *lead = lv_obj_create(row);
	lv_obj_set_size(lead, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
	lv_obj_set_style_bg_opa(lead, LV_OPA_TRANSP, 0);
	lv_obj_set_style_border_width(lead, 0, 0);
	lv_obj_set_style_pad_all(lead, 0, 0);
	lv_obj_set_style_pad_column(lead, HPI_M3_SPACE_1, 0);
	lv_obj_set_style_margin_left(lead, LV_SIZE_CONTENT, 0);
	lv_obj_set_flex_grow(lead, 1);
	lv_obj_clear_flag(lead, LV_OBJ_FLAG_SCROLLABLE);
	lv_obj_set_flex_flow(lead, LV_FLEX_FLOW_ROW);
	lv_obj_set_flex_align(lead, LV_FLEX_ALIGN_END, LV_FLEX_ALIGN_CENTER,
			      LV_FLEX_ALIGN_CENTER);
	s_l.leads = lv_label_create(lead);
	s_l.leads_shown = 0;   /* matches the text/colour set just below */
	lv_label_set_text(s_l.leads, "LEADS OK");
	lv_obj_set_style_text_font(s_l.leads, HPI_M3_FONT_CAPS_SM, 0);
	lv_obj_set_style_text_color(s_l.leads, HPI_M3_SUCCESS, 0);

	s_l.beat = lv_label_create(lead);
	lv_label_set_text(s_l.beat, "BEAT \xE2\x80\x94");
	lv_obj_set_style_text_font(s_l.beat, HPI_M3_FONT_CAPS_SM, 0);
	lv_obj_set_style_text_color(s_l.beat, HPI_M3_ON_SURFACE_MUTED, 0);
}

/* ---- one waveform lane: header (dot/label/value/unit) + waveform ---- */

static void lane_create(struct live_lane *ln, lv_obj_t *parent, const char *label,
			const char *unit, lv_color_t color, lv_color_t trace,
			uint8_t bl_shift, int32_t yseed, bool border_bottom)
{
	/* Each lane is a card: header (label, value, unit) on the card, and
	 * the trace in the waveform's own PLOT_WELL rectangle below it. Only
	 * that rectangle is black; `color` styles the header, `trace` the line.
	 * The gaps between cards separate the lanes, so there is no divider. */
	ARG_UNUSED(border_bottom);
	lv_obj_t *lane = lv_obj_create(parent);
	lv_obj_set_width(lane, lv_pct(100));
	lv_obj_set_flex_grow(lane, 1);
	hpi_m3_apply_card(lane, HPI_M3_SURFACE_CONTAINER, HPI_M3_RADIUS_MD);
	lv_obj_set_style_border_width(lane, 0, 0);
	lv_obj_set_style_pad_hor(lane, HPI_M3_SPACE_3, 0);
	lv_obj_set_style_pad_ver(lane, HPI_M3_SPACE_2, 0);
	lv_obj_clear_flag(lane, LV_OBJ_FLAG_SCROLLABLE);
	lv_obj_set_flex_flow(lane, LV_FLEX_FLOW_COLUMN);

	lv_obj_t *hdr = lv_obj_create(lane);
	lv_obj_set_width(hdr, lv_pct(100));
	lv_obj_set_height(hdr, LV_SIZE_CONTENT);
	lv_obj_set_style_bg_opa(hdr, LV_OPA_TRANSP, 0);
	lv_obj_set_style_border_width(hdr, 0, 0);
	lv_obj_set_style_pad_all(hdr, 0, 0);
	lv_obj_set_style_pad_column(hdr, HPI_M3_SPACE_2, 0);
	lv_obj_clear_flag(hdr, LV_OBJ_FLAG_SCROLLABLE);
	lv_obj_set_flex_flow(hdr, LV_FLEX_FLOW_ROW);
	lv_obj_set_flex_align(hdr, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_END,
			      LV_FLEX_ALIGN_END);

	lv_obj_t *lbl = lv_label_create(hdr);
	lv_label_set_text(lbl, label);
	lv_obj_set_style_text_font(lbl, HPI_M3_FONT_CAPS, 0);
	lv_obj_set_style_text_color(lbl, color, 0);
	lv_obj_set_style_text_letter_space(lbl, 2, 0);

	ln->value = lv_label_create(hdr);
	lv_label_set_text(ln->value, NA_STR);
	lv_obj_set_style_text_font(ln->value, HPI_M3_FONT_NUMERAL, 0);
	lv_obj_set_style_text_color(ln->value, color, 0);
	lv_obj_set_flex_grow(ln->value, 1);
	lv_obj_set_style_text_align(ln->value, LV_TEXT_ALIGN_RIGHT, 0);

	lv_obj_t *un = lv_label_create(hdr);
	lv_label_set_text(un, unit);
	lv_obj_set_style_text_font(un, HPI_M3_FONT_CAPS_SM, 0);
	lv_obj_set_style_text_color(un, HPI_M3_ON_SURFACE_MUTED, 0);

	hpi_ui_waveform_create(&ln->wf, lane, "", trace, HPI_LIVE_WAVE_POINTS,
			       -yseed, yseed, bl_shift);
	lv_obj_set_style_border_width(ln->wf.panel, 0, 0);
	lv_obj_set_style_bg_opa(ln->wf.panel, LV_OPA_TRANSP, 0);
	lv_obj_set_style_pad_all(ln->wf.panel, 0, 0);
	lv_obj_set_flex_grow(ln->wf.panel, 1);
	lv_obj_t *cap = lv_obj_get_child(ln->wf.panel, 0);   /* hide empty caption */
	if (cap) {
		lv_obj_add_flag(cap, LV_OBJ_FLAG_HIDDEN);
	}
}

/* ---- respiration conditioning ---- */

/* Respiration lane noise floor, uV: below this the auto-scaler stops
 * enlarging, so a breath-hold with electrodes on reads as a near-flat line
 * instead of amplifier noise zoomed up to look like breathing. PROVISIONAL --
 * set from a bench measurement of breath-hold noise on v5 hardware. */
#define RESP_FLOOR_UV     50
/* Peak scaled to ~23% of the lane: breathing reads as a calm, slow trace. */
#define RESP_TARGET       230

/* Smoothing before display: EMA with shift 3, ~2.5 Hz at the ~125/s push
 * rate. Keeps cardiac artefact off the impedance trace without touching
 * breathing (0.1-1 Hz). Unity gain, Q8 state. Reset on a lead-off change: a
 * floating electrode leaves the state far from the reconnected signal. */
static int64_t s_resp_lp_q8;
static bool    s_resp_lp_primed;

static int32_t resp_lowpass(int32_t x)
{
	int64_t xq = (int64_t)x << 8;

	if (!s_resp_lp_primed) {
		s_resp_lp_q8 = xq;
		s_resp_lp_primed = true;
	}
	s_resp_lp_q8 += (xq - s_resp_lp_q8) >> 3;
	return (int32_t)(s_resp_lp_q8 >> 8);
}

/* Blank all three traces and restart their filters (see
 * hpi_ui_waveform_reset()). */
static void lanes_reset(void)
{
	hpi_ui_waveform_reset(&s_l.ecg.wf);
	hpi_ui_waveform_reset(&s_l.ppg.wf);
	hpi_ui_waveform_reset(&s_l.resp.wf);
	s_resp_lp_primed = false;
}

/* ---- screen ---- */

lv_obj_t *hpi_scr_live_create(lv_obj_t *parent)
{
	lv_obj_t *root = lv_obj_create(parent);
	lv_obj_set_size(root, lv_pct(100), lv_pct(100));
	hpi_m3_apply_card(root, HPI_M3_SURFACE, 0);
	lv_obj_set_style_border_width(root, 0, 0);
	lv_obj_set_style_pad_all(root, 0, 0);
	lv_obj_set_style_pad_row(root, 0, 0);
	lv_obj_clear_flag(root, LV_OBJ_FLAG_SCROLLABLE);
	lv_obj_set_flex_flow(root, LV_FLEX_FLOW_COLUMN);

	/* Start at x1 zoom and at the SWEEP_PTS entry matching the window the lanes
	 * are built with — found by search so editing either table cannot desync it. */
	s_l.zoom_i = 0;
	s_l.sweep_i = 0;
	for (int i = 0; i < SWEEP_N; i++) {
		if (SWEEP_PTS[i] == HPI_LIVE_WAVE_POINTS) {
			s_l.sweep_i = (uint8_t)i;
			break;
		}
	}

	hpi_ui_statusbar_create(root, "Live Waveforms");
	controls_create(root);

	lv_obj_t *lanes = lv_obj_create(root);
	lv_obj_set_width(lanes, lv_pct(100));
	lv_obj_set_flex_grow(lanes, 1);
	lv_obj_set_style_bg_opa(lanes, LV_OPA_TRANSP, 0);
	lv_obj_set_style_border_width(lanes, 0, 0);
	lv_obj_set_style_pad_hor(lanes, HPI_M3_SPACE_2, 0);
	lv_obj_set_style_pad_ver(lanes, HPI_M3_SPACE_1, 0);
	lv_obj_set_style_pad_row(lanes, HPI_M3_SPACE_2, 0);
	lv_obj_clear_flag(lanes, LV_OBJ_FLAG_SCROLLABLE);
	lv_obj_set_flex_flow(lanes, LV_FLEX_FLOW_COLUMN);

	/* DC-block: ECG steady -> slow (9); PPG wanders -> fast (5). Respiration
	 * is slow (9, ~0.04 Hz): a faster block (6, ~0.33 Hz) cut into normal
	 * breathing at 0.2-0.5 Hz. */
	lane_create(&s_l.ecg,  lanes, "ECG \xC2\xB7 LEAD II", "BPM",   HPI_M3_SIG_ECG,  HPI_M3_TRACE_ECG,  9, 2000,   true);
	lane_create(&s_l.ppg,  lanes, "PPG \xC2\xB7 IR",      "% SPO2",       HPI_M3_SIG_PPG,  HPI_M3_TRACE_PPG,  5, 200000, true);
	lane_create(&s_l.resp, lanes, "RESP \xC2\xB7 BIOZ",   "/MIN",  HPI_M3_SIG_RESP, HPI_M3_TRACE_RESP, 9, 2000,   false);
	hpi_ui_waveform_set_target(&s_l.resp.wf, RESP_TARGET);
	hpi_ui_waveform_set_floor(&s_l.resp.wf, RESP_FLOOR_UV);

#if HPI_UI_TEST_VALUES
	lv_label_set_text(s_l.ecg.value,  "72");
	lv_label_set_text(s_l.ppg.value,  "98");
	lv_label_set_text(s_l.resp.value, "16");
#endif

	return root;
}

void hpi_scr_live_on_show(void)
{
	if (!s_l.paused) {
		lanes_reset();
	}
}

void hpi_scr_live_push_ecg(int32_t lead_ii_uv, int32_t resp_uv, uint8_t lead_off)
{
	if (s_l.paused) {
		return;
	}
	hpi_ui_waveform_push(&s_l.ecg.wf, lead_ii_uv);
	hpi_ui_waveform_push(&s_l.resp.wf, resp_lowpass(resp_uv));

	/* Touch LVGL only on a real transition. This runs once per ECG *sample*
	 * (~125/s after decimation); an unconditional set_text/style call per
	 * sample costs more than the producer takes to make one and starves
	 * lv_timer_handler(). The producer debounces the mask, so a transition
	 * here is a real one. */
	if ((int16_t)lead_off == s_l.leads_shown) {
		return;
	}
	s_l.leads_shown = (int16_t)lead_off;
	s_resp_lp_primed = false;   /* restart smoothing from the new signal */

	if (lead_off == 0) {
		lv_label_set_text(s_l.leads, "LEADS OK");
	} else {
		char names[24];
		char line[48];

		hpi_ui_lead_off_text(lead_off, names, sizeof(names));
		snprintf(line, sizeof(line), "LEADS OFF \xC2\xB7 %s", names);
		lv_label_set_text(s_l.leads, line);
	}
	lv_obj_set_style_text_color(s_l.leads,
				    lead_off == 0 ? HPI_M3_SUCCESS : HPI_M3_ERROR, 0);
	/* A floating electrode rails; dim a trace rather than let the artefact
	 * scroll past at full contrast as though it were a signal -- but only
	 * for the electrodes THAT trace uses. Lead II needs RA + LL; V1 or LA
	 * off leaves it valid. Respiration needs RA/LA/LL, not V1. The warning
	 * text above still names every electrode that is off. */
	lv_obj_set_style_line_opa(s_l.ecg.wf.chart,
				  (lead_off & HP6_LEAD_OFF_LEAD_II) ? LV_OPA_20 : LV_OPA_COVER,
				  LV_PART_ITEMS);
	lv_obj_set_style_line_opa(s_l.resp.wf.chart,
				  (lead_off & HP6_LEAD_OFF_RESP) ? LV_OPA_20 : LV_OPA_COVER,
				  LV_PART_ITEMS);
}

void hpi_scr_live_push_ppg(int32_t ir)
{
	if (s_l.paused) {
		return;
	}
	hpi_ui_waveform_push(&s_l.ppg.wf, ir);
}

void hpi_scr_live_set_vitals(const struct hp6_vitals *v)
{
	char buf[12];

	if (s_l.ecg.value == NULL || v == NULL) {
		return;
	}

#if HPI_UI_TEST_VALUES
	if (!v->hr_bpm && !v->spo2_x10 && !v->rr_bpm) {
		return;   /* keep seeded samples until real data arrives */
	}
#endif
	s_l.vit_flags = v->flags;

	/* The ECG lane's inline number must be an ECG-derived rate: never show a
	 * rate with HP6_VIT_HR_FROM_PPG set under the "ECG · LEAD II" header. Home
	 * presents the fallback rate with its source marked. */
	if (v->hr_bpm && (v->flags & HP6_VIT_HR_FROM_PPG) == 0) {
		snprintf(buf, sizeof(buf), "%u", v->hr_bpm);
		lv_label_set_text(s_l.ecg.value, buf);
	} else {
		lv_label_set_text(s_l.ecg.value, NA_STR);
	}
	if (v->spo2_x10) {
		snprintf(buf, sizeof(buf), "%u", (v->spo2_x10 + 5u) / 10u);
		lv_label_set_text(s_l.ppg.value, buf);
	} else {
		lv_label_set_text(s_l.ppg.value, NA_STR);
	}
	if (v->rr_bpm) {
		snprintf(buf, sizeof(buf), "%u", v->rr_bpm);
		lv_label_set_text(s_l.resp.value, buf);
	} else {
		lv_label_set_text(s_l.resp.value, NA_STR);
	}
}

void hpi_scr_live_set_infer(const struct hp6_infer_sample *s)
{
	static const char letters[] = "NSVFQ";

	if (s_l.beat == NULL || s == NULL) {
		return;
	}
	if (s->flags & HP6_INF_STUB) {
		lv_label_set_text(s_l.beat, "BEAT \xE2\x80\x94");
		lv_obj_set_style_text_color(s_l.beat, HPI_M3_ON_SURFACE_MUTED, 0);
		return;
	}

	char buf[12];
	char letter = (s->class_id < 5) ? letters[s->class_id] : '?';

	snprintf(buf, sizeof(buf), "BEAT %c", letter);
	lv_label_set_text(s_l.beat, buf);
	lv_obj_set_style_text_color(s_l.beat,
				    (s->flags & HP6_INF_LOW_CONF) ? HPI_M3_WARNING
								 : HPI_M3_ON_SURFACE,
				    0);
}
