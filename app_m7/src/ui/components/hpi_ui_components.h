/*
 * Copyright (c) 2024-2026 Protocentral Electronics
 * SPDX-License-Identifier: MIT
 *
 * Modular, theme-driven UI components (the building blocks screens compose).
 * Each builder applies Material-3 tokens from theme/hpi_m3_theme.h via direct
 * setters — no static styles, no cross-screen knowledge.
 */
#ifndef HPI_UI_COMPONENTS_H
#define HPI_UI_COMPONENTS_H

#include <lvgl.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* M3 top app bar: a title row on the surface-container. Returns the bar. */
lv_obj_t *hpi_ui_appbar_create(lv_obj_t *parent, const char *title);

/* The HealthyPi 6 brand lockup, `width_px` wide (any size), aspect preserved.
 * Two A8 alpha masks stacked and recoloured from the theme (see ui/assets/).
 * Returns a transparent container sized exactly to the lockup, so it drops
 * into a flex layout. */
lv_obj_t *hpi_ui_logo_create(lv_obj_t *parent, int width_px);

/* The ProtoCentral long logo (round mark + wordmark), PC_LOGO_W x PC_LOGO_H
 * (240 x 40), coloured from the palette (pc_mark / pc_text). Fixed size:
 * regenerate with ui/assets/convert_pc_logo.py to change it. */
lv_obj_t *hpi_ui_pc_logo_create(lv_obj_t *parent);

/* The shared top status bar — one implementation for every screen.
 *
 * Left slot: `title` when non-NULL, otherwise the live date ("TUE 15 JUL").
 * Right cluster, identical everywhere: ESP32 link · USB · battery · clock.
 * Every instance is registered here; hpi_ui_statusbar_refresh() updates them
 * all from one RTC read and one power-service read. Screens are built once at
 * boot and never deleted, so there is no unregister path. Returns the bar. */
lv_obj_t *hpi_ui_statusbar_create(lv_obj_t *parent, const char *title);

/* Retitle a bar created with a title (Record: "New Recording" -> "Recording").
 * No-op on a date bar — that slot is owned by the clock. */
void hpi_ui_statusbar_set_title(lv_obj_t *bar, const char *title);

/* The bar's left group, for a screen that puts something ahead of the title
 * (the sub-screen back chevron). Children are appended, so move yours to
 * index 0 to place it before the title. */
lv_obj_t *hpi_ui_statusbar_left(lv_obj_t *bar);

/* The bar's right group (REC badge, link/USB/battery, clock), for a screen
 * action that belongs at the right edge. A child added straight to the bar
 * instead becomes a third flex item and pushes the icons to the middle. */
lv_obj_t *hpi_ui_statusbar_right(lv_obj_t *bar);

/* Refresh every status bar: clock, date, battery, USB and link glyphs. Call from
 * the UI thread (~2 Hz) regardless of which screen is showing — bars on hidden
 * screens are updated too, so switching tabs never reveals a stale clock. */
void hpi_ui_statusbar_refresh(void);

/* Sub-screen header: a status bar with a back chevron ahead of the title. The
 * chevron returns to the screen this one was entered from (hpi_ui_go_back);
 * `back_to` is only the fallback when that is not known. Used by the More-submenu screens (Link/Settings/Alert/
 * OTA/HRV), so they carry the same clock + battery as the main tabs. */
lv_obj_t *hpi_ui_subbar_create(lv_obj_t *parent, const char *title, int back_to);

/* M3 navigation bar with Home/Record/Status; each item calls
 * hpi_ui_show_screen(). `active` highlights the current destination. */
lv_obj_t *hpi_ui_navbar_create(lv_obj_t *parent, int active);

/* Move the active highlight without rebuilding the bar (safe from a nav click
 * event — never delete the bar from inside its own callback). */
void hpi_ui_navbar_set_active(lv_obj_t *bar, int active);

/* Name the electrodes in an HP6_LEAD_OFF_* mask, e.g. "RA · LL". Writes ""
 * for mask 0. Shared so Home and Live say the same thing. */
void hpi_ui_lead_off_text(uint8_t mask, char *buf, size_t len);

/* Pill-shaped status chip: a short upper-case word tinted with the state's own
 * colour ("ACTIVE" in HPI_M3_SUCCESS, "NO LINK" in HPI_M3_ERROR). The tint is
 * applied to both the text and a 20 % wash behind it, so one token carries the
 * whole state.
 *
 * Returns the LABEL, not the container — that is what hpi_ui_chip_set() takes,
 * and holding the label is what lets a screen keep one handle per chip. */
lv_obj_t *hpi_ui_chip_create(lv_obj_t *parent, const char *text, lv_color_t col);

/* Retext/recolour a chip. Skips the work when neither moved: lv_label_set_text()
 * reallocates and invalidates unconditionally, and these are repainted ~2 Hz on
 * screens carrying several of them. */
void hpi_ui_chip_set(lv_obj_t *chip_label, const char *text, lv_color_t col);

/* ---- button: the ONE way to make a tappable button --------------------------
 *
 * Every button in the UI comes from here, so they all share one shape, one
 * font, one touch floor and one pressed/disabled/selected behaviour. What each
 * kind LOOKS like is not decided here: it is the HPI_M3_BTN_* table in
 * theme/hpi_m3_theme.h. Restyle there, not at a call site.
 *
 * Layout is fixed so callers can reach the parts:
 *   child 0 = icon label  (hidden when `icon` is NULL)
 *   child 1 = text label  (hidden when `text` is NULL) -- hpi_ui_button_label()
 * The text colour is set on the button and inherited by both labels, so do not
 * colour the labels yourself or the pressed/selected states stop reaching them.
 *
 * Size: HPI_M3_TOUCH_MIN tall, content-wide (never below TOUCH_MIN). Set
 * lv_obj_set_width(btn, lv_pct(100)) or flex_grow for a full-width button.
 * `icon` may be an LV_SYMBOL_* (Montserrat glyph) or an HPI_SYM_* (Material
 * Symbols); the right font is picked automatically. `cb` fires on CLICKED with
 * `user` as the event user data; NULL for none. */
enum hpi_ui_btn_kind {
	HPI_UI_BTN_CTA,        /* the one main action per screen (amber)   */
	HPI_UI_BTN_FILLED,     /* primary action that is not the CTA       */
	HPI_UI_BTN_TONAL,      /* quieter primary action                    */
	HPI_UI_BTN_SECONDARY,  /* everything else; can be "selected"        */
	HPI_UI_BTN_DANGER,     /* destructive                               */
};

lv_obj_t *hpi_ui_button_create(lv_obj_t *parent, enum hpi_ui_btn_kind kind,
			       const char *icon, const char *text,
			       lv_event_cb_t cb, void *user);

/* Re-skin an existing button as another kind (e.g. an armed STOP). */
void hpi_ui_button_set_kind(lv_obj_t *btn, enum hpi_ui_btn_kind kind);

/* The text label (child 1), for relabelling: PAUSE -> RESUME. */
lv_obj_t *hpi_ui_button_label(lv_obj_t *btn);

/* Selected look (HPI_M3_BTN_SELECTED_*) for tab-like buttons. */
void hpi_ui_button_set_selected(lv_obj_t *btn, bool selected);

/* Override the selected look for ONE button -- Trends fills each tab with its
 * vital's colour. `bg` is the fill (and edge), `fg` the text. */
void hpi_ui_button_set_selected_colors(lv_obj_t *btn, lv_color_t bg, lv_color_t fg);

/* ---- segmented control ------------------------------------------------------
 * A full-width HPI_M3_TOUCH_MIN-tall row of `n` equal segments, one selected.
 * `cb` fires on CLICKED with the segment INDEX as the user data
 * ((int)(intptr_t)lv_event_get_user_data(e)); it should then call
 * hpi_ui_segmented_select(). With `cb` NULL it is a read-only indicator
 * (follow with hpi_m3_apply_inert()). Colours: HPI_M3_BTN_SECONDARY_* for the
 * bar, HPI_M3_BTN_SELECTED_* for the chosen segment. */
lv_obj_t *hpi_ui_segmented_create(lv_obj_t *parent, const char *const *items,
				  int n, int sel, lv_event_cb_t cb);
void hpi_ui_segmented_select(lv_obj_t *seg, int sel);

/* [ − ] value [ + ] stepper — the touch-friendly way to set a number.
 *
 * Prefer this to lv_slider: a slider's track is ~10 px tall and emits a
 * value-changed event per touch sample (~119 Hz) on the LVGL thread; the
 * stepper is two HPI_M3_TOUCH_MIN keys and one event per tap.
 *
 * `fmt` is a printf format taking one int, e.g. "%d%%". `on_change` is called
 * from the UI thread after the value moves and must not block. Clamps to
 * [min,max]; `step` is applied per tap. */
struct hpi_ui_stepper {
	lv_obj_t *root;
	lv_obj_t *value;
	int32_t   v, min, max, step;
	const char *fmt;
	void (*on_change)(int32_t v, void *user);
	void *user;
};
void hpi_ui_stepper_create(struct hpi_ui_stepper *s, lv_obj_t *parent,
			   int32_t min, int32_t max, int32_t step, int32_t init,
			   const char *fmt,
			   void (*on_change)(int32_t v, void *user), void *user);
/* Set the value programmatically (clamped, relabels, does NOT call on_change). */
void hpi_ui_stepper_set(struct hpi_ui_stepper *s, int32_t v);

/* Draw an lv_chart series as a bare line, with no per-sample marker. Call this
 * on EVERY chart: LVGL's default theme styles LV_PART_INDICATOR with an 8 px
 * circle, so every point gets a dot otherwise. The markers live on
 * LV_PART_INDICATOR, *not* LV_PART_ITEMS (the line itself) — zeroing the wrong
 * part is a silent no-op — and the series' final point is drawn
 * unconditionally with no size guard, so opacity must be killed too. */
void hpi_ui_chart_hide_points(lv_obj_t *chart);

/* Scrolling waveform panel backed by an lv_chart (shift mode).
 *
 * The chart keeps a FIXED Y range, set once at create and never touched again
 * — lv_chart_set_range per frame flickers the whole screen under full-refresh
 * double-buffering. The component conditions the data instead: a slow EMA
 * baseline (DC-block) removes the offset, then a slowly-adapted gain maps the
 * AC swing into the fixed window, always centred and ~full-height. */
struct hpi_ui_waveform {
	lv_obj_t          *panel;
	lv_obj_t          *chart;
	lv_chart_series_t *series;
	int32_t            baseline;   /* DC estimate (EMA over samples)        */
	int32_t            peak;       /* decaying max |AC| over the window     */
	int32_t            floor;      /* min peak (noise-zoom guard, raw units)*/
	int32_t            gain_q;     /* Q16 gain: display = (ac*gain_q)>>16    */
	uint16_t           recount;    /* samples since last gain update         */
	int32_t            user_q;     /* user zoom on top of gain_q, Q8 (256=x1) */
	uint8_t            bl_shift;   /* DC-block EMA shift: larger = slower     */
	bool               primed;
	int64_t            bl_q;       /* baseline EMA in Q8 (baseline = bl_q>>8) */
	int32_t            target;     /* display units the peak is scaled to    */
	bool               dirty;      /* points written since the last flush    */
};

/* Display zoom applied ON TOP of the automatic scaling, Q8 (256 = x1).
 * A multiplier, never a mV/division gain: nothing here maps pixels to
 * millivolts, so an absolute unit would be a fabricated number. */
void hpi_ui_waveform_set_zoom(struct hpi_ui_waveform *w, int32_t mult_q8);

/* Auto-scale target: the windowed peak is scaled to this many display units
 * of the ±1000 window (default 800). Lower it for a trace that should sit
 * smaller in its lane. Clamped to 50..1000. */
void hpi_ui_waveform_set_target(struct hpi_ui_waveform *w, int32_t target);

/* Noise floor, in the units pushed: the smallest peak the auto-scaler will
 * enlarge to the target. A signal below it is drawn smaller rather than
 * zoomed, so a flat input does not show its noise at full height. Defaults to
 * (ymax - ymin) / 128 from create; set it explicitly where that seed is wrong. */
void hpi_ui_waveform_set_floor(struct hpi_ui_waveform *w, int32_t floor);

/* Resize the sweep window, in chart points; fewer points is a faster sweep.
 * Label it in seconds (points / push rate), never mm/s — the firmware does not
 * know the panel's physical width. Reallocates the series, so call it on a
 * user action, not per frame. */
void hpi_ui_waveform_set_points(struct hpi_ui_waveform *w, uint16_t points);
/* bl_shift sets the baseline (DC-block) high-pass: cutoff ~= push_rate /
 * (2*pi*2^bl_shift). Use a small shift for signals with heavy baseline wander
 * (PPG ~5 -> ~0.6 Hz) and a larger one for steadier signals (ECG ~9). */
void hpi_ui_waveform_create(struct hpi_ui_waveform *w, lv_obj_t *parent,
			    const char *label, lv_color_t color,
			    uint16_t points, int32_t ymin, int32_t ymax,
			    uint8_t bl_shift);
/* Push one sample (call from the UI thread only). DC-blocks and auto-scales. */
void hpi_ui_waveform_push(struct hpi_ui_waveform *w, int32_t v);
/* Blank the trace and re-seed the DC-block on the next sample. For a screen
 * that stopped receiving samples (hidden, paused): the old trace would be
 * joined onto new data, and the stale baseline would pin the new samples to
 * the edge of the window until it caught up. The auto-scale gain is kept, so
 * the trace returns at its last size. UI thread only. */
void hpi_ui_waveform_reset(struct hpi_ui_waveform *w);

/* Redraw every waveform that received points since the last call. The UI loop
 * calls this once per pass, after draining the bus: a push only writes the
 * point, so the chart is invalidated once per pass, not once per point. */
void hpi_ui_waveform_flush_all(void);

/* Metric tile (HR/SpO2/RR/Temp): caption + big value + unit. */
struct hpi_ui_vitals_tile {
	lv_obj_t *value;
};
void hpi_ui_vitals_tile_create(struct hpi_ui_vitals_tile *t, lv_obj_t *parent,
			       const char *caption, lv_color_t value_color);
void hpi_ui_vitals_tile_set(struct hpi_ui_vitals_tile *t, const char *text);

#ifdef __cplusplus
}
#endif

#endif /* HPI_UI_COMPONENTS_H */
