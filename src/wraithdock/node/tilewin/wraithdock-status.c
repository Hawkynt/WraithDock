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
 *   row <title> <percent|rate> <r g b> <big> <style> <line> <line> <line> [<inline> ...]
 *   tier <average,peak[,second]> ...              (three after each row: 24 h, 1 h, 2 min)
 *   bars <percent> ...                            (optional, after the tiers: one bar a core)
 *
 * (a "name <machine>" line may follow the title: the compact card lists machines by it.)
 *
 * A row's style says how its second value is drawn: "split" inside the first (kernel time in
 * the CPU's), "stack" on top of it (cache over used memory), "pair" as a line of its own (sent
 * next to received), empty for none.
 *
 * Geometry, colours and text follow the panel as it was designed at 500 pixels wide; the card
 * scales it to its own size. Installed to ~/.config/tileWin/widgets/ by the helper.
 *
 * On a client (PRD-06 DESK-20) the client service writes the same file for this computer and
 * one a bound node in status.d/<node>, streamed from the node while a widget asks for it: the
 * widget touches want/<source> (want/all) every second it shows one. Options of its card:
 *
 *   source <local | node>        the full card's machine; the one picked in its right-click
 *                                menu (widget API 2) wins and is kept in
 *                                ~/.config/wraithdock/widgets/<card>
 *   mode <full | compact>        compact: every machine (source all, or a list of them), a
 *                                line a resource with its value and its last two minutes
 *
 * A click opens the process view of the machine clicked: tanksmanager, or for a node
 * tanksmanager --remote wd-<node> through its SSH connection.
 */
#include <dirent.h>
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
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
#define NAME 64
#define MAX_SOURCES 8
#define COMPACT 300.0 /* the compact card's width as designed */
#define CROW 18.0     /* a resource's line in it */
#define CHEAD 26.0    /* a machine's head in it */
#define LARGEST 1.6   /* above it a bigger card gets taller graphs, not bigger letters */
#define MINROW 50.0   /* a row at its least: its title and value beside a graph */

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
	char inline_fact[3][TEXT];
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
	char name[TEXT];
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

static void split_inline(char facts[3][TEXT], const char *terms) {
	copy(facts[1], terms);
	char *separator = strstr(facts[1], " · ");
	if (separator) {
		copy(facts[2], separator + strlen(" · "));
		*separator = '\0';
	}
}

/* A v2 feed from an older node still has the original detail lines. */
static void legacy_inline(struct row *row) {
	if (row->style == SPLIT) {
		split_inline(row->inline_fact, row->line[1]);
	} else if (row->style == STACK) {
		const char *total = strstr(row->line[0], " of ");
		copy(row->inline_fact[0], total ? total + 4 : "");
		split_inline(row->inline_fact, row->line[2]);
	} else if (row->style == PAIR) {
		const char *link = row->line[2];
		copy(row->inline_fact[0], strncmp(link, "Wi-Fi ", 6) == 0 ? link + 6 : link);
		char *unit_end = strstr(row->inline_fact[0], "bit/s ");
		if (unit_end) {
			unit_end[5] = '\0';
		}
	} else if (strncmp(row->title, "GPU", 3) == 0 && !strstr(row->title, " memory")) {
		memcpy(row->inline_fact[0], row->line[0], TEXT);
	}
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

static const char *runtime_dir(void) {
	const char *runtime = getenv("XDG_RUNTIME_DIR");
	return runtime && *runtime ? runtime : "/tmp";
}

/* A source's name as a file name: "local", or a node's name as the registry allows them. */
static int valid_name(const char *name) {
	size_t n = strlen(name);
	if (n == 0 || n >= NAME || name[0] == '.' || name[0] == '-') {
		return 0;
	}
	for (size_t i = 0; i < n; i++) {
		char c = name[i];
		if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-')) {
			return 0;
		}
	}
	return 1;
}

static void source_path(char *path, size_t size, const char *name) {
	if (strcmp(name, "local") == 0) {
		snprintf(path, size, "%s/wraithdock/status", runtime_dir());
	} else {
		snprintf(path, size, "%s/wraithdock/status.d/%s", runtime_dir(), name);
	}
}

static int fresh(const char *path) {
	struct stat st;
	return stat(path, &st) == 0 && time(NULL) - st.st_mtime <= 10;
}

/* The client service streams a node, and samples this computer, while a widget asks. */
static void want(const char *name) {
	char path[512];
	snprintf(path, sizeof(path), "%s/wraithdock", runtime_dir());
	mkdir(path, 0700);
	snprintf(path, sizeof(path), "%s/wraithdock/want", runtime_dir());
	mkdir(path, 0700);
	snprintf(path, sizeof(path), "%s/wraithdock/want/%s", runtime_dir(), name);
	int fd = open(path, O_WRONLY | O_CREAT | O_CLOEXEC, 0600);
	if (fd >= 0) {
		futimens(fd, NULL);
		close(fd);
	}
}

static int by_name(const void *a, const void *b) {
	return strcmp((const char *)a, (const char *)b);
}

/* The machines there are status files for: this one first, then the nodes by name. */
static int available(char names[][NAME], int most) {
	char path[512];
	int n = 0;
	source_path(path, sizeof(path), "local");
	if (fresh(path)) {
		snprintf(names[n++], NAME, "local");
	}
	snprintf(path, sizeof(path), "%s/wraithdock/status.d", runtime_dir());
	DIR *dir = opendir(path);
	if (!dir) {
		return n;
	}
	int first = n;
	for (struct dirent *e; n < most && (e = readdir(dir));) {
		if (valid_name(e->d_name) && strcmp(e->d_name, "local") != 0) {
			memcpy(names[n++], e->d_name, strlen(e->d_name) + 1); /* valid_name: shorter than NAME */
		}
	}
	closedir(dir);
	qsort(names[first], n - first, NAME, by_name);
	return n;
}

static void read_status(struct status *s, const char *path) {
	s->valid = 0;
	if (!fresh(path)) {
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
	s->name[0] = '\0';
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
		} else if (strcmp(buffer, "name") == 0) {
			copy(s->name, rest);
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
			if (cursor) {
				for (int i = 0; i < 3; i++) {
					copy(row->inline_fact[i], field(&cursor));
				}
			} else {
				legacy_inline(row);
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

/* What one placed widget keeps: its options, the machines it can show, what they said. */
struct state {
	int ready;
	int compact;
	int fixed;          /* its source was set by an option: shown even while it says nothing */
	char current[NAME]; /* the full card's machine */
	int count;          /* machines there are files for */
	char names[MAX_SOURCES][NAME];
	int shown; /* the compact card's machines */
	char shown_name[MAX_SOURCES][NAME];
	double bottom[MAX_SOURCES]; /* where each of their blocks ends on the card, as drawn */
	struct status status[MAX_SOURCES]; /* the full card: [0] */
};

/* Where the machine picked for this card in its menu is kept. */
static void picked_path(struct tw_widget *w, char *out, size_t size) {
	const char *home = getenv("HOME"), *card = tw_widget_name(w);
	snprintf(out, size, "%s/.config/wraithdock/widgets/%s", home ? home : "",
		card && *card && !strchr(card, '/') ? card : "wraithdock-status");
}

/* The machine picked for this card, or "" for none. */
static void read_picked(struct tw_widget *w, char *out) {
	char path[512], line[NAME + 2] = "";
	picked_path(w, path, sizeof(path));
	FILE *file = fopen(path, "r");
	out[0] = 0;
	if (file) {
		if (fgets(line, sizeof(line), file)) {
			line[strcspn(line, "\n")] = 0;
			if (valid_name(line)) {
				snprintf(out, NAME, "%s", line);
			}
		}
		fclose(file);
	}
}

static void configure(struct tw_widget *w, struct state *st) {
	st->ready = 1;
	st->compact = strcmp(tw_widget_option(w, "mode", "full"), "compact") == 0;
	const char *source = tw_widget_option(w, "source", "");
	if (!st->compact) {
		char picked[NAME];
		read_picked(w, picked);
		st->fixed = *picked || valid_name(source);
		snprintf(st->current, NAME, "%s", *picked ? picked : st->fixed ? source : "local");
	}
}

/* The compact card's machines: all of them, or those its `source` names, in that order. */
static void pick(struct tw_widget *w, struct state *st) {
	const char *source = tw_widget_option(w, "source", "all");
	st->shown = 0;
	if (strcmp(source, "all") == 0 || !*source) {
		for (int i = 0; i < st->count; i++) {
			snprintf(st->shown_name[st->shown++], NAME, "%s", st->names[i]);
		}
		want("all");
		return;
	}
	char list[512];
	snprintf(list, sizeof(list), "%s", source);
	for (char *save = NULL, *name = strtok_r(list, " ,", &save); name && st->shown < MAX_SOURCES;
			name = strtok_r(NULL, " ,", &save)) {
		if (valid_name(name)) {
			snprintf(st->shown_name[st->shown++], NAME, "%s", name);
			want(name);
		}
	}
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

static double text_width(cairo_t *cr, const char *s, double size, int bold) {
	cairo_select_font_face(cr, "sans-serif", CAIRO_FONT_SLANT_NORMAL,
		bold ? CAIRO_FONT_WEIGHT_BOLD : CAIRO_FONT_WEIGHT_NORMAL);
	cairo_set_font_size(cr, size);
	cairo_text_extents_t e;
	cairo_text_extents(cr, s, &e);
	return e.x_advance;
}

/* Draw one part of a long label and leave its remaining words for the next free line. */
static const char *inline_words(cairo_t *cr, const char *s, double x, double y, double room) {
	if (!*s || room <= 0) {
		return s;
	}
	char part[TEXT];
	copy(part, s);
	if (text_width(cr, part, 10, 0) > room) {
		for (char *space = strrchr(part, ' '); space; space = strrchr(part, ' ')) {
			*space = '\0';
			if (text_width(cr, part, 10, 0) <= room) {
				white(cr, x, y, part, 10, 0, 0.75, room);
				return s + (space - part) + 1;
			}
		}
	}
	white(cr, x, y, s, 10, 0, 0.75, room);
	return "";
}

static void inline_text(cairo_t *cr, const char *s, double x, double y, double end) {
	if (*s && x < end) {
		double room = end - x;
		double width = text_width(cr, s, 10, 0);
		double size = width > room ? fmax(8.5, 10 * room / width) : 10;
		white(cr, x, y, s, size, 0, 0.75, room);
	}
}

static void draw_inline(cairo_t *cr, const struct row *row, double left, double top) {
	double end = left + LABEL - 5;
	double title_x = left + text_width(cr, row->title, 14, 1) + 6;
	double value_x = left + text_width(cr, row->big, 21, 1) + 6;
	const char (*facts)[TEXT] = row->inline_fact;
	if (*facts[1] || *facts[2]) {
		inline_text(cr, facts[0], title_x, top + 18, end);
		if (*facts[2]) {
			inline_text(cr, facts[1], value_x, top + 31, end);
		}
		inline_text(cr, *facts[2] ? facts[2] : facts[1], value_x, top + 42, end);
		return;
	}
	const char *rest = inline_words(cr, facts[0], title_x, top + 18, end - title_x);
	rest = inline_words(cr, rest, value_x, top + 31, end - value_x);
	if (*rest && value_x < end) {
		white(cr, value_x, top + 42, rest, 10, 0, 0.75, end - value_x);
	}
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

/* A row `height` tall (its bars below that): the graph takes the height, and the label column
   keeps what fits of the title, the value and the three small lines. */
static void draw_row(cairo_t *cr, double top, const struct row *row, double width, double height) {
	double left = MARGIN;
	double r = row->r, g = row->g, b = row->b;
	white(cr, left, top + 18, row->title, 14, 1, 1, 0);
	text(cr, left, top + 42, row->big, 21, 1, r * 0.6 + 0.4, g * 0.6 + 0.4, b * 0.6 + 0.4, 1, 0);
	draw_inline(cr, row, left, top);
	for (int i = 0; i < 3 && 62 + 14 * i <= height; i++) {
		if ((row->style == SPLIT && i == 1) || (row->style == STACK && i == 2)
				|| strcmp(row->line[i], row->inline_fact[0]) == 0) {
			continue; /* these facts are already beside the title or value */
		}
		if (row->style == PAIR && i < 2) { /* in and out, each in the colour of its line */
			double lr = i == 0 ? r * 0.5 + 0.5 : OUT[0], lg = i == 0 ? g * 0.5 + 0.5 : OUT[1],
				lb = i == 0 ? b * 0.5 + 0.5 : OUT[2];
			text(cr, left, top + 58 + 14 * i, row->line[i], 10, 0, lr, lg, lb, 0.95, LABEL - 8);
		} else {
			white(cr, left, top + 58 + 14 * i, row->line[i], 10, 0, 0.7, LABEL - 8);
		}
	}
	double x0 = left + LABEL, y0 = top + 8, w = width - MARGIN - x0, h = height - 16;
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

/* The panel `width` wide with `lines` of its head's lines, each row `rows` tall. */
static void draw_panel(cairo_t *cr, const struct status *s, double reserve, double width,
		double rows, int lines) {
	double top = 70 + LINE * lines, h = top + MARGIN;
	for (int i = 0; i < s->rows; i++) {
		h += rows + (s->row[i].bars > 0 ? BARS : 0);
	}
	rounded(cr, 0, 0, width, h, 12);
	cairo_set_source_rgba(cr, 0.06, 0.07, 0.09, 0.82);
	cairo_fill(cr);
	rounded(cr, 8, 8, width - 16, top - 16, 9);
	if (s->online) {
		cairo_set_source_rgba(cr, 0.10, 0.36, 0.18, 0.95);
	} else {
		cairo_set_source_rgba(cr, 0.62, 0.12, 0.10, 0.95);
	}
	cairo_fill(cr);
	cairo_set_source_rgb(cr, 1, 1, 1);
	cairo_arc(cr, 30, 34, 7, 0, 2 * M_PI);
	cairo_fill(cr);
	white(cr, 46, 41, s->title, 19, 1, 1, width - 70 - reserve);
	for (int i = 0; i < lines; i++) {
		int last = i == s->lines - 1; /* what the node is: quieter */
		white(cr, 22, 68 + LINE * i, s->line[i], last ? 12 : 13.5, 0, last ? 0.75 : 1.0, width - 44);
	}
	for (int i = 0; i < s->rows; i++) {
		draw_row(cr, top, &s->row[i], width, rows);
		top += rows + (s->row[i].bars > 0 ? BARS : 0);
	}
}

static void draw_waiting(cairo_t *cr, const char *name, double width) {
	rounded(cr, 0, 0, width, 92, 12);
	cairo_set_source_rgba(cr, 0.06, 0.07, 0.09, 0.82);
	cairo_fill(cr);
	char says[TEXT];
	if (strcmp(name, "local") == 0) {
		snprintf(says, sizeof(says), "Waiting for wraithdock-node desktop…");
	} else {
		snprintf(says, sizeof(says), "Waiting for %s…", name);
	}
	white(cr, 22, 40, "WraithDock node status", 19, 1, 1, width - 44);
	white(cr, 22, 66, says, 13.5, 0, 0.75, width - 44);
}

/* ---------- the compact card: a block a machine, a line a resource ---------- */

/* The lines a machine takes in the compact card: one a resource, one saying why there are none. */
static int block_lines(const struct status *s) {
	return s->valid && s->rows > 0 ? s->rows : 1;
}

static double block_height(const struct status *s, double crow) {
	return CHEAD + block_lines(s) * crow + 6;
}

static double compact_height(const struct status *list, int n, double crow) {
	double h = 8;
	for (int i = 0; i < n; i++) {
		h += block_height(&list[i], crow);
	}
	return n ? h + 2 : 70;
}

static void text_right(cairo_t *cr, double right, double y, const char *s, double size, int bold,
		double r, double g, double b, double alpha) {
	text(cr, right - text_width(cr, s, size, bold), y, s, size, bold, r, g, b, alpha, 0);
}

/* The last two minutes of a resource, as small as a line. */
static void spark(cairo_t *cr, const struct row *row, double x0, double y0, double w, double h) {
	const struct tier *t = &row->tiers[2];
	cairo_set_source_rgba(cr, 1, 1, 1, 0.05);
	cairo_rectangle(cr, x0, y0, w, h);
	cairo_fill(cr);
	if (t->count < 1) {
		return;
	}
	double top_value = fmax(scale_of(row, t), 1e-9);
	double step = w / (SLOTS[2] - 1);
	double start = x0 + w - step * (t->count - 1);
	trace(cr, t, 0, start, step, y0, h, top_value);
	area(cr, start, step, t->count, y0, h, row->r, row->g, row->b, 0.95, 0.30);
	if (row->style == PAIR) {
		trace(cr, t, 2, start, step, y0, h, top_value);
		cairo_set_source_rgba(cr, OUT[0], OUT[1], OUT[2], 0.95);
		cairo_set_line_width(cr, 1.1);
		cairo_stroke(cr);
	}
}

static void draw_block(cairo_t *cr, double top, const struct status *s, const char *name,
		double width, double crow, double reserve) {
	double dot_r = 0.55, dot_g = 0.55, dot_b = 0.58; /* no status: grey */
	if (s->valid) {
		dot_r = s->online ? 0.30 : 0.90;
		dot_g = s->online ? 0.80 : 0.25;
		dot_b = s->online ? 0.40 : 0.20;
	}
	cairo_set_source_rgb(cr, dot_r, dot_g, dot_b);
	cairo_arc(cr, 16, top + 13, 5, 0, 2 * M_PI);
	cairo_fill(cr);
	const char *shown = s->valid && s->name[0] ? s->name
		: strcmp(name, "local") == 0 ? "This computer" : name;
	white(cr, 28, top + 18, shown, 13, 1, 1, width - 40 - reserve);
	double y = top + CHEAD, base = crow / 2 + 3.5; /* a line's text, in its middle */
	if (!s->valid || s->rows == 0) {
		const char *says = !s->valid ? "No status" : s->lines ? s->line[0] : s->title;
		white(cr, 28, y + base, says, 10.5, 0, 0.7, width - 40);
		return;
	}
	for (int i = 0; i < s->rows; i++, y += crow) {
		const struct row *row = &s->row[i];
		white(cr, 14, y + base, row->title, 10.5, 0, 0.85, 78);
		spark(cr, row, 96, y + 2, width - 96 - 72, crow - 5);
		text_right(cr, width - 12, y + base, row->big, 11, 1, row->r * 0.6 + 0.4,
			row->g * 0.6 + 0.4, row->b * 0.6 + 0.4, 1);
	}
}

/* The machines of `list`, a block each, in a card `width` x `height`: the lines share what the
   card has beyond the design, so the graphs grow with it. */
static void draw_compact(cairo_t *cr, const struct status *list, const char *const *names, int n,
		double width, double height, double reserve, double *bottom) {
	int lines = 0;
	for (int i = 0; i < n; i++) {
		lines += block_lines(&list[i]);
	}
	double crow = CROW + (lines ? fmax(0, height - compact_height(list, n, CROW)) / lines : 0);
	rounded(cr, 0, 0, width, n ? compact_height(list, n, crow) : fmax(70, height), 12);
	cairo_set_source_rgba(cr, 0.06, 0.07, 0.09, 0.82);
	cairo_fill(cr);
	if (n == 0) {
		white(cr, 16, 30, "WraithDock status", 15, 1, 1, width - 32);
		white(cr, 16, 52, "No machine to show yet", 11, 0, 0.75, width - 32);
		return;
	}
	double top = 8;
	for (int i = 0; i < n; i++) {
		if (i > 0) {
			cairo_set_source_rgba(cr, 1, 1, 1, 0.10);
			cairo_set_line_width(cr, 1);
			cairo_move_to(cr, 12, top - 3 + 0.5);
			cairo_line_to(cr, width - 12, top - 3 + 0.5);
			cairo_stroke(cr);
		}
		draw_block(cr, top, &list[i], names[i], width, crow, i == 0 ? reserve : 0);
		top += block_height(&list[i], crow);
		bottom[i] = top;
	}
}

/* ---------- the widget ---------- */

static int index_of(const struct state *st, const char *name) {
	for (int i = 0; i < st->count; i++) {
		if (strcmp(st->names[i], name) == 0) {
			return i;
		}
	}
	return -1;
}

/* The scale that fits `natural` design pixels into the card, its letters never larger than
   LARGEST times their design size. */
static double fit(double width, double height, double design, double natural) {
	return fmin(LARGEST, fmin(width / design, height / natural));
}

static void draw(struct tw_widget *w, void *state, cairo_t *cr, double width, double height) {
	struct state *st = state;
	const struct status *s = &st->status[0];
	if (!tw_widget_on_desktop(w)) { /* on the taskbar: the state in a few words */
		char says[TEXT];
		if (st->compact) {
			int online = 0, valid = 0;
			for (int i = 0; i < st->shown; i++) {
				valid += st->status[i].valid;
				online += st->status[i].valid && st->status[i].online;
			}
			snprintf(says, sizeof(says), valid ? "● %d/%d online" : "WraithDock …", online,
				st->shown);
			tw_widget_set_source(w, cr, valid && online < st->shown ? TW_COLOR_WARNING : TW_COLOR_TEXT);
		} else {
			snprintf(says, sizeof(says), "%s", !s->valid ? "WraithDock …"
				: s->online ? "● online" : "● no network");
			tw_widget_set_source(w, cr, s->valid && !s->online ? TW_COLOR_CRITICAL : TW_COLOR_TEXT);
		}
		tw_widget_text(w, cr, says, 0, 0, width, height, 0, TW_TEXT_CENTER);
		return;
	}
	/* The card is laid out for its own size: k scales the design's letters, and what the card
	   has beyond that at this scale widens the graphs and makes them taller. */
	double k;
	cairo_save(cr);
	if (st->compact) {
		const char *names[MAX_SOURCES];
		for (int i = 0; i < st->shown; i++) {
			names[i] = st->shown_name[i];
		}
		k = fit(width, height, COMPACT, compact_height(st->status, st->shown, CROW));
		cairo_scale(cr, k, k);
		draw_compact(cr, st->status, names, st->shown, width / k, height / k, 0, st->bottom);
		for (int i = 0; i < st->shown; i++) {
			st->bottom[i] *= k; /* on the card, as clicks arrive */
		}
	} else if (!s->valid) {
		k = fit(width, height, WIDTH, 92);
		cairo_scale(cr, k, k);
		draw_waiting(cr, st->current, width / k);
	} else {
		int at = index_of(st, st->current), several = st->count > 1 && at >= 0;
		char which[32];
		snprintf(which, sizeof(which), "%d/%d", at + 1, st->count);
		/* the least the panel can be: its title and rows of MINROW; the letters as large as
		   that and the width allow, then the head's lines if they fit, and the rest to the rows */
		double fixed = MARGIN, natural = natural_height(s);
		for (int i = 0; i < s->rows; i++) {
			fixed += s->row[i].bars > 0 ? BARS : 0;
		}
		k = fit(width, height, WIDTH, fmin(natural, 70 + fixed + s->rows * MINROW));
		double room = height / k;
		int lines = 70 + LINE * s->lines + fixed + s->rows * MINROW <= room ? s->lines : 0;
		double rows = s->rows ? (room - 70 - LINE * lines - fixed) / s->rows : 0;
		cairo_scale(cr, k, k);
		draw_panel(cr, s, several ? 40 : 0, width / k, fmax(MINROW, rows), lines);
		if (several) { /* which of the machines */
			text_right(cr, width / k - 20, 41, which, 12, 0, 1, 1, 1, 0.75);
		}
	}
	cairo_restore(cr);
}

static void update(struct tw_widget *w, void *state) {
	struct state *st = state;
	if (!st->ready) {
		configure(w, st);
	}
	st->count = available(st->names, MAX_SOURCES);
	char path[512];
	if (st->compact) {
		pick(w, st);
		for (int i = 0; i < st->shown; i++) {
			source_path(path, sizeof(path), st->shown_name[i]);
			read_status(&st->status[i], path);
		}
		return;
	}
	if (!st->fixed && index_of(st, st->current) < 0 && st->count > 0) {
		snprintf(st->current, NAME, "%s", st->names[0]); /* this one says nothing: the first that does */
	}
	want(st->current);
	source_path(path, sizeof(path), st->current);
	read_status(&st->status[0], path);
}

/* The process view of `name`: tanksManager, for a node through its SSH connection. */
static void open_processes(struct tw_widget *w, const char *name) {
	char command[NAME + 64];
	if (strcmp(name, "local") == 0) {
		snprintf(command, sizeof(command), "exec tanksmanager");
	} else if (valid_name(name)) { /* the registry's names: no character the shell would read */
		snprintf(command, sizeof(command), "exec tanksmanager --remote wd-%s", name);
	} else {
		return;
	}
	tw_widget_command(w, command);
}

static bool click(struct tw_widget *w, void *state, int button, double x, double y) {
	struct state *st = state;
	(void)x;
	if (button != TW_BUTTON_LEFT) {
		return false;
	}
	if (!st->compact) {
		open_processes(w, st->current);
		return true;
	}
	for (int i = 0; i < st->shown; i++) {
		if (y < st->bottom[i]) {
			open_processes(w, st->shown_name[i]);
			return true;
		}
	}
	return false;
}

static char *tooltip(struct tw_widget *w, void *state) {
	struct state *st = state;
	(void)w;
	char *out = malloc(TEXT);
	if (out) {
		snprintf(out, TEXT, st->compact ? "Click a machine for its processes"
			: "Click for the processes of %s", strcmp(st->current, "local") ? st->current
			: "this computer");
	}
	return out;
}

#if TW_WIDGET_API >= 2
/* The right-click menu: the machines this card can show, the one it shows ticked. */
static void menu(struct tw_widget *w, void *state, struct tw_menu *m) {
	struct state *st = state;
	(void)w;
	if (st->compact) {
		return;
	}
	for (int i = 0; i < st->count; i++) {
		char label[NAME + 16];
		snprintf(label, sizeof(label), "%s", strcmp(st->names[i], "local") ? st->names[i]
			: "This computer");
		tw_menu_add(m, label, i, strcmp(st->names[i], st->current) == 0);
	}
}

static void menu_chosen(struct tw_widget *w, void *state, int id) {
	struct state *st = state;
	if (st->compact || id < 0 || id >= st->count) {
		return;
	}
	snprintf(st->current, NAME, "%s", st->names[id]);
	st->fixed = 1;
	char path[512];
	picked_path(w, path, sizeof(path));
	char *slash = strrchr(path, '/');
	if (slash) { /* ~/.config/wraithdock/widgets */
		*slash = 0;
		char *up = strrchr(path, '/');
		if (up) {
			*up = 0;
			mkdir(path, 0755);
			*up = '/';
		}
		mkdir(path, 0755);
		*slash = '/';
	}
	FILE *file = fopen(path, "w");
	if (file) {
		fprintf(file, "%s\n", st->current);
		fclose(file);
	}
	update(w, st);
	tw_widget_redraw(w);
}
#endif

static int width(struct tw_widget *w, void *state, int height) {
	return 110;
}

TW_WIDGET_CLASS = {
	.api = TW_WIDGET_API,
	.state_size = sizeof(struct state),
	.interval_ms = 1000,
	.update = update,
	.width = width,
	.draw = draw,
	.click = click,
	.tooltip = tooltip,
#if TW_WIDGET_API >= 2
	.menu = menu,
	.menu_chosen = menu_chosen,
#endif
};
