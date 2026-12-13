/*
 * @title WraithDock node status
 * @description Online or not and how to find this node, and its CPU (each core, kernel time, temperature), memory (cache, zram, swap), disk, network (in, out, link speed) and GPUs with their history
 *
 * `wraithdock-node desktop` samples the machine once a second, keeps the history and writes
 * what to show to $XDG_RUNTIME_DIR/wraithdock/status; this widget only reads that file and
 * draws it (PRD-03 NODE-17, NODE-18). The file, schema 2, one item a line, tab-separated:
 *
 *   wraithdock-status 2
 *   head <1 online | 0 offline>
 *   title <text>
 *   line <text>                                   (a few: what to do or how to find it, what it is)
 *   row <title> <percent|rate> <r g b> <big> <style> <line> <line> <line>
 *   tier <average,peak[,second]> ...              (three after each row: 24 h, 1 h, 2 min)
 *   bars <percent> ...                            (optional, after the tiers: one bar a core)
 *
 * A row's style says how its second value is drawn: "split" inside the first (kernel time in
 * the CPU's), "stack" on top of it (cache over used memory), "pair" as a line of its own (sent
 * next to received), empty for none.
 *
 * Geometry, colours and text follow the panel as it was designed at 500 pixels wide; the card
 * scales it to its own size. Installed to ~/.config/tileWin/widgets/ by the helper.
 */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <tilewin-widget.h>

#define WIDTH 500.0
#define LINE 22.0
#define ROW 96.0
#define BARS 18.0
#define MARGIN 14.0
#define LABEL 140.0
#define MAX_ROWS 12
#define MAX_LINES 4
#define MAX_POINTS 120
#define MAX_BARS 128
#define TEXT 160

enum style { PLAIN, SPLIT, STACK, PAIR };
static const double OUT[3] = {1.0, 0.80, 0.40}; /* a pair's second line: what is sent */

static const double SHARES[3] = {0.28, 0.28, 0.44}; /* the day, the hour, the minutes */
static const char *const LABELS[3] = {"24 h", "1 h", "2 min"};
static const int SLOTS[3] = {96, 60, 120};

struct tier {
	int count;
	float average[MAX_POINTS];
	float peak[MAX_POINTS];
	float second[MAX_POINTS];
};

struct row {
	char title[TEXT];
	char big[TEXT];
	char line[3][TEXT];
	int rate;
	enum style style;
	double r, g, b;
	struct tier tiers[3]; /* oldest scale first: the day, the hour, the minutes */
	int bars;
	float bar[MAX_BARS];
};

struct status {
	int valid; /* a fresh file was read */
	int online;
	char title[TEXT];
	int lines;
	char line[MAX_LINES][TEXT];
	int rows;
	struct row row[MAX_ROWS];
};

static void copy(char *to, const char *from) {
	snprintf(to, TEXT, "%s", from ? from : "");
}

/* The next tab-separated field of *cursor, cut off in place. */
static char *field(char **cursor) {
	char *start = *cursor;
	if (!start) {
		return "";
	}
	char *tab = strchr(start, '\t');
	if (tab) {
		*tab = '\0';
		*cursor = tab + 1;
	} else {
		*cursor = NULL;
	}
	return start;
}

static void parse_tier(struct tier *t, char *values) {
	t->count = 0;
	for (char *save = NULL, *pair = strtok_r(values, " ", &save); pair && t->count < MAX_POINTS;
			pair = strtok_r(NULL, " ", &save)) {
		float average = 0, peak = 0, second = 0;
		if (sscanf(pair, "%f,%f,%f", &average, &peak, &second) >= 2) {
			t->average[t->count] = average;
			t->peak[t->count] = peak;
			t->second[t->count] = second;
			t->count++;
		}
	}
}

static void read_status(struct status *s) {
	char path[512];
	const char *runtime = getenv("XDG_RUNTIME_DIR");
	snprintf(path, sizeof(path), "%s/wraithdock/status", runtime ? runtime : "/tmp");
	struct stat st;
	s->valid = 0;
	if (stat(path, &st) != 0 || time(NULL) - st.st_mtime > 10) {
		return; /* no helper, or one that stopped: say so instead of a stale picture */
	}
	FILE *file = fopen(path, "r");
	if (!file) {
		return;
	}
	char *buffer = NULL;
	size_t size = 0;
	int tier = 3;
	s->lines = s->rows = 0;
	int header = 0;
	while (getline(&buffer, &size, file) > 0) {
		buffer[strcspn(buffer, "\n")] = '\0';
		char *rest = strchr(buffer, ' ');
		if (rest) {
			*rest++ = '\0';
		}
		if (strcmp(buffer, "wraithdock-status") == 0) {
			header = rest && atoi(rest) == 2;
		} else if (!header) {
			break; /* another schema: show nothing rather than guess */
		} else if (strcmp(buffer, "head") == 0) {
			s->online = rest && atoi(rest) == 1;
		} else if (strcmp(buffer, "title") == 0) {
			copy(s->title, rest);
		} else if (strcmp(buffer, "line") == 0 && s->lines < MAX_LINES) {
			copy(s->line[s->lines++], rest);
		} else if (strcmp(buffer, "row") == 0 && s->rows < MAX_ROWS && rest) {
			struct row *row = &s->row[s->rows++];
			memset(row, 0, sizeof(*row));
			char *cursor = rest;
			copy(row->title, field(&cursor));
			row->rate = strcmp(field(&cursor), "rate") == 0;
			if (sscanf(field(&cursor), "%lf %lf %lf", &row->r, &row->g, &row->b) != 3) {
				row->r = row->g = row->b = 0.6;
			}
			copy(row->big, field(&cursor));
			const char *style = field(&cursor);
			row->style = strcmp(style, "split") == 0 ? SPLIT
				: strcmp(style, "stack") == 0 ? STACK
				: strcmp(style, "pair") == 0 ? PAIR : PLAIN;
			for (int i = 0; i < 3; i++) {
				copy(row->line[i], field(&cursor));
			}
			tier = 0;
		} else if (strcmp(buffer, "tier") == 0 && s->rows > 0 && tier < 3) {
			parse_tier(&s->row[s->rows - 1].tiers[tier++], rest ? rest : (char[]){""});
		} else if (strcmp(buffer, "bars") == 0 && s->rows > 0 && rest) {
			struct row *row = &s->row[s->rows - 1];
			row->bars = 0;
			for (char *save = NULL, *v = strtok_r(rest, " ", &save); v && row->bars < MAX_BARS;
					v = strtok_r(NULL, " ", &save)) {
				row->bar[row->bars++] = (float)atof(v);
			}
		}
	}
	free(buffer);
	fclose(file);
	s->valid = header;
}

/* ---------- drawing: the panel's geometry at 500 pixels wide ---------- */

static double header_height(const struct status *s) {
	return 70 + LINE * s->lines;
}

static double row_height(const struct row *row) {
	return ROW + (row->bars > 0 ? BARS : 0);
}

static double natural_height(const struct status *s) {
	double h = header_height(s) + MARGIN;
	for (int i = 0; i < s->rows; i++) {
		h += row_height(&s->row[i]);
	}
	return h;
}

static void rounded(cairo_t *cr, double x, double y, double w, double h, double r) {
	cairo_new_sub_path(cr);
	cairo_arc(cr, x + w - r, y + r, r, -M_PI / 2, 0);
	cairo_arc(cr, x + w - r, y + h - r, r, 0, M_PI / 2);
	cairo_arc(cr, x + r, y + h - r, r, M_PI / 2, M_PI);
	cairo_arc(cr, x + r, y + r, r, M_PI, 3 * M_PI / 2);
	cairo_close_path(cr);
}

/* Text at a baseline, shortened with … to fit (fit 0: as it is). */
static void text(cairo_t *cr, double x, double y, const char *s, double size, int bold,
		double r, double g, double b, double alpha, double fit) {
	char shown[TEXT + 4];
	snprintf(shown, sizeof(shown), "%s", s);
	cairo_select_font_face(cr, "sans-serif", CAIRO_FONT_SLANT_NORMAL,
		bold ? CAIRO_FONT_WEIGHT_BOLD : CAIRO_FONT_WEIGHT_NORMAL);
	cairo_set_font_size(cr, size);
	cairo_text_extents_t e;
	cairo_text_extents(cr, shown, &e);
	size_t n = strlen(shown);
	while (fit > 0 && e.x_advance > fit && n > 3) {
		n -= 2;
		while (n > 0 && ((unsigned char)shown[n] & 0xC0) == 0x80) {
			n--; /* never cut a UTF-8 character in half */
		}
		while (n > 0 && shown[n - 1] == ' ') {
			n--;
		}
		strcpy(shown + n, "…");
		cairo_text_extents(cr, shown, &e);
	}
	cairo_set_source_rgba(cr, r, g, b, alpha);
	cairo_move_to(cr, x, y);
	cairo_show_text(cr, shown);
}

static void white(cairo_t *cr, double x, double y, const char *s, double size, int bold,
		double alpha, double fit) {
	text(cr, x, y, s, size, bold, 1, 1, 1, alpha, fit);
}

static double scale_of(const struct row *row, const struct tier *t) {
	if (!row->rate) {
		return 100.0;
	}
	double peak = 0;
	for (int i = 0; i < t->count; i++) {
		peak = fmax(peak, t->peak[i]);
		if (row->style == PAIR) {
			peak = fmax(peak, t->second[i]);
		}
	}
	return peak > 0 ? peak * 1.1 : 1000.0; /* each time scale its own: today's peak would hide now */
}

static void grid(cairo_t *cr, double x, double y, double w, double h) {
	cairo_set_source_rgba(cr, 1, 1, 1, 0.07);
	cairo_set_line_width(cr, 1);
	for (int i = 1; i < 4; i++) {
		cairo_move_to(cr, x, y + h * i / 4 + 0.5);
		cairo_line_to(cr, x + w, y + h * i / 4 + 0.5);
	}
	cairo_stroke(cr);
}

/* The line through one series of a tier: the average, the peak, or the second value. */
static void trace(cairo_t *cr, const struct tier *t, int which, double start, double step,
		double y0, double h, double top_value) {
	cairo_new_path(cr);
	for (int i = 0; i < t->count; i++) {
		double v = which == 0 ? t->average[i] : which == 1 ? t->peak[i] : t->second[i];
		if (which == 3) { /* stacked: the second on top of the first */
			v = t->average[i] + t->second[i];
		}
		double py = y0 + h - h * fmin(1.0, v / top_value);
		if (i == 0) {
			cairo_move_to(cr, start, py);
		} else {
			cairo_line_to(cr, start + i * step, py);
		}
	}
}

/* Stroke the current path, then fill down to the baseline (or back along `under`). */
static void area(cairo_t *cr, double start, double step, int count, double y0, double h,
		double r, double g, double b, double line_alpha, double fill_alpha) {
	cairo_set_source_rgba(cr, r, g, b, line_alpha);
	cairo_set_line_width(cr, 1.4);
	cairo_path_t *path = cairo_copy_path(cr);
	cairo_stroke(cr);
	cairo_append_path(cr, path);
	cairo_path_destroy(path);
	cairo_line_to(cr, start + step * (count - 1), y0 + h);
	cairo_line_to(cr, start, y0 + h);
	cairo_close_path(cr);
	cairo_set_source_rgba(cr, r, g, b, fill_alpha);
	cairo_fill(cr);
}

static void draw_bars(cairo_t *cr, const struct row *row, double x0, double y0, double w) {
	double gap = 2, bw = (w - gap * (row->bars - 1)) / row->bars, h = BARS - 6;
	for (int i = 0; i < row->bars; i++) {
		double x = x0 + i * (bw + gap), v = fmin(100.0, fmax(0.0, row->bar[i])) / 100.0;
		cairo_set_source_rgba(cr, 1, 1, 1, 0.07);
		cairo_rectangle(cr, x, y0, bw, h);
		cairo_fill(cr);
		/* the row's colour, lighter the busier the core */
		cairo_set_source_rgba(cr, row->r + (1 - row->r) * 0.6 * v, row->g + (1 - row->g) * 0.6 * v,
			row->b + (1 - row->b) * 0.6 * v, 0.95);
		cairo_rectangle(cr, x, y0 + h * (1 - v), bw, h * v);
		cairo_fill(cr);
	}
}

static void draw_row(cairo_t *cr, double top, const struct row *row) {
	double left = MARGIN;
	double r = row->r, g = row->g, b = row->b;
	white(cr, left, top + 18, row->title, 14, 1, 1, 0);
	text(cr, left, top + 42, row->big, 21, 1, r * 0.6 + 0.4, g * 0.6 + 0.4, b * 0.6 + 0.4, 1, 0);
	for (int i = 0; i < 3; i++) {
		if (row->style == PAIR && i < 2) { /* in and out, each in the colour of its line */
			double lr = i == 0 ? r * 0.5 + 0.5 : OUT[0], lg = i == 0 ? g * 0.5 + 0.5 : OUT[1],
				lb = i == 0 ? b * 0.5 + 0.5 : OUT[2];
			text(cr, left, top + 58 + 14 * i, row->line[i], 10, 0, lr, lg, lb, 0.95, LABEL - 8);
		} else {
			white(cr, left, top + 58 + 14 * i, row->line[i], 10, 0, 0.7, LABEL - 8);
		}
	}
	double x0 = left + LABEL, y0 = top + 8, w = WIDTH - MARGIN - x0, h = ROW - 16;
	cairo_set_source_rgba(cr, 1, 1, 1, 0.04);
	cairo_rectangle(cr, x0, y0, w, h);
	cairo_fill(cr);
	double x = x0;
	for (int k = 0; k < 3; k++) {
		const struct tier *t = &row->tiers[k];
		double seg = w * SHARES[k];
		grid(cr, x, y0, seg, h);
		double top_value = fmax(scale_of(row, t), 1e-9);
		double step = seg / (SLOTS[k] > 1 ? SLOTS[k] - 1 : 1);
		double start = x + seg - step * (t->count - 1);
		if (t->count > 0) {
			if (row->style == STACK) { /* cache above what is used, fainter */
				trace(cr, t, 3, start, step, y0, h, top_value);
				area(cr, start, step, t->count, y0, h, r, g, b, 0.35, 0.12);
			}
			trace(cr, t, 0, start, step, y0, h, top_value);
			area(cr, start, step, t->count, y0, h, r, g, b, 0.95, 0.28);
			if (row->style == SPLIT) { /* the kernel's share, darker, from the bottom */
				trace(cr, t, 2, start, step, y0, h, top_value);
				area(cr, start, step, t->count, y0, h, r * 0.55, g * 0.55, b * 0.55, 0.9, 0.55);
			}
			if (row->style == PAIR) { /* what is sent: a line of its own */
				trace(cr, t, 2, start, step, y0, h, top_value);
				cairo_set_source_rgba(cr, OUT[0], OUT[1], OUT[2], 0.95);
				cairo_set_line_width(cr, 1.3);
				cairo_stroke(cr);
			}
		}
		if (k < 2 && t->count > 1 && row->style != PAIR) { /* the peak over the average */
			trace(cr, t, 1, start, step, y0, h, top_value);
			cairo_set_source_rgba(cr, r, g, b, 0.45);
			cairo_set_line_width(cr, 0.8);
			cairo_stroke(cr);
		}
		white(cr, x + 3, y0 + h - 3, LABELS[k], 9, 0, 0.45, 0);
		x += seg;
		if (k < 2) {
			cairo_set_source_rgba(cr, 1, 1, 1, 0.25);
			cairo_set_line_width(cr, 1);
			cairo_move_to(cr, x + 0.5, y0);
			cairo_line_to(cr, x + 0.5, y0 + h);
			cairo_stroke(cr);
		}
	}
	cairo_set_source_rgba(cr, r, g, b, 0.9);
	cairo_set_line_width(cr, 1);
	cairo_rectangle(cr, x0 + 0.5, y0 + 0.5, w - 1, h - 1);
	cairo_stroke(cr);
	if (row->bars > 0) {
		draw_bars(cr, row, x0, y0 + h + 4, w);
	}
}

static void draw_panel(cairo_t *cr, const struct status *s) {
	double h = natural_height(s), top = header_height(s);
	rounded(cr, 0, 0, WIDTH, h, 12);
	cairo_set_source_rgba(cr, 0.06, 0.07, 0.09, 0.82);
	cairo_fill(cr);
	rounded(cr, 8, 8, WIDTH - 16, top - 16, 9);
	if (s->online) {
		cairo_set_source_rgba(cr, 0.10, 0.36, 0.18, 0.95);
	} else {
		cairo_set_source_rgba(cr, 0.62, 0.12, 0.10, 0.95);
	}
	cairo_fill(cr);
	cairo_set_source_rgb(cr, 1, 1, 1);
	cairo_arc(cr, 30, 34, 7, 0, 2 * M_PI);
	cairo_fill(cr);
	white(cr, 46, 41, s->title, 19, 1, 1, WIDTH - 70);
	for (int i = 0; i < s->lines; i++) {
		int last = i == s->lines - 1; /* what the node is: quieter */
		white(cr, 22, 68 + LINE * i, s->line[i], last ? 12 : 13.5, 0, last ? 0.75 : 1.0, WIDTH - 44);
	}
	for (int i = 0; i < s->rows; i++) {
		draw_row(cr, top, &s->row[i]);
		top += row_height(&s->row[i]);
	}
}

static void draw_waiting(cairo_t *cr) {
	rounded(cr, 0, 0, WIDTH, 92, 12);
	cairo_set_source_rgba(cr, 0.06, 0.07, 0.09, 0.82);
	cairo_fill(cr);
	white(cr, 22, 40, "WraithDock node status", 19, 1, 1, WIDTH - 44);
	white(cr, 22, 66, "Waiting for wraithdock-node desktop…", 13.5, 0, 0.75, WIDTH - 44);
}

static void draw(struct tw_widget *w, void *state, cairo_t *cr, double width, double height) {
	struct status *s = state;
	if (!tw_widget_on_desktop(w)) { /* on the taskbar: the state in a few words */
		tw_widget_set_source(w, cr, s->valid && !s->online ? TW_COLOR_CRITICAL : TW_COLOR_TEXT);
		tw_widget_text(w, cr, !s->valid ? "WraithDock …" : s->online ? "● online" : "● no network",
			0, 0, width, height, 0, TW_TEXT_CENTER);
		return;
	}
	double natural = s->valid ? natural_height(s) : 92;
	double k = fmin(width / WIDTH, height / natural);
	cairo_save(cr);
	cairo_translate(cr, (width - WIDTH * k) / 2, 0);
	cairo_scale(cr, k, k);
	if (s->valid) {
		draw_panel(cr, s);
	} else {
		draw_waiting(cr);
	}
	cairo_restore(cr);
}

static void update(struct tw_widget *w, void *state) {
	read_status(state);
}

static int width(struct tw_widget *w, void *state, int height) {
	return 110;
}

TW_WIDGET_CLASS = {
	.api = TW_WIDGET_API,
	.state_size = sizeof(struct status),
	.interval_ms = 1000,
	.update = update,
	.width = width,
	.draw = draw,
};
