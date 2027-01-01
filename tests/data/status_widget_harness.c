/* Stands in for tileWin's taskbar: loads the widget class, updates it once and draws it on a
 * desktop card of the given size into a PNG; prints the colour of one pixel. The card's options
 * come from HARNESS_OPTIONS ("mode=compact;source=all"); HARNESS_CLICKS left clicks follow the
 * draw, at HARNESS_CLICK_AT ("x y" on the card, default 10 10), as on the card; the commands the
 * widget gives tileWin go to the file HARNESS_COMMANDS, a line each. With HARNESS_MENU set the
 * card's own right-click entries go to stderr ("menu\tlabel\tid\tchecked"), after choosing the
 * entry HARNESS_MENU_CHOOSE when it is set, as tileWin's menu does. */
#include <cairo.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <tilewin-widget.h>

extern const struct tw_widget_class tw_widget_class;

void __real_cairo_show_text(cairo_t *cr, const char *text);

void __wrap_cairo_show_text(cairo_t *cr, const char *text) {
	if (getenv("HARNESS_TRACE_TEXT")) {
		double x, y;
		cairo_get_current_point(cr, &x, &y);
		fprintf(stderr, "%.1f\t%.1f\t%s\n", x, y, text);
	}
	__real_cairo_show_text(cr, text);
}

void tw_widget_redraw(struct tw_widget *w) { (void)w; }
const char *tw_widget_name(struct tw_widget *w) { (void)w; return "wraithdock-status"; }
bool tw_widget_on_desktop(struct tw_widget *w) { (void)w; return true; }
double tw_widget_scale(struct tw_widget *w) { (void)w; return 1.0; }
uint32_t tw_widget_color(struct tw_widget *w, enum tw_color c) { (void)w; (void)c; return 0xffffffff; }
void tw_widget_set_source(struct tw_widget *w, cairo_t *cr, enum tw_color c) {
	(void)w; (void)c;
	cairo_set_source_rgb(cr, 1, 1, 1);
}
void tw_widget_text(struct tw_widget *w, cairo_t *cr, const char *text, double x, double y,
		double width, double height, double size, int flags) {
	(void)w; (void)cr; (void)text; (void)x; (void)y; (void)width; (void)height; (void)size; (void)flags;
}
double tw_widget_text_width(struct tw_widget *w, cairo_t *cr, const char *text, double size, int flags) {
	(void)w; (void)cr; (void)text; (void)size; (void)flags;
	return 0;
}
const char *tw_widget_option(struct tw_widget *w, const char *key, const char *fallback) {
	(void)w;
	static char value[256];
	const char *all = getenv("HARNESS_OPTIONS");
	size_t n = strlen(key);
	for (const char *at = all; at && *at;) {
		const char *end = strchr(at, ';');
		size_t len = end ? (size_t)(end - at) : strlen(at);
		if (len > n && strncmp(at, key, n) == 0 && at[n] == '=') {
			snprintf(value, sizeof(value), "%.*s", (int)(len - n - 1), at + n + 1);
			return value;
		}
		at = end ? end + 1 : NULL;
	}
	return fallback;
}
void tw_widget_command(struct tw_widget *w, const char *command) {
	(void)w;
	const char *path = getenv("HARNESS_COMMANDS");
	FILE *out = path ? fopen(path, "a") : NULL;
	if (out) {
		fprintf(out, "%s\n", command);
		fclose(out);
	}
}

#if TW_WIDGET_API >= 2
void tw_menu_add(struct tw_menu *menu, const char *label, int id, bool checked) {
	(void)menu;
	fprintf(stderr, "menu\t%s\t%d\t%d\n", label, id, checked ? 1 : 0);
}
void tw_menu_separator(struct tw_menu *menu) { (void)menu; fprintf(stderr, "menu\t-\n"); }

static void menu(void *state) {
	const char *choose = getenv("HARNESS_MENU_CHOOSE");
	if (!tw_widget_class.menu) {
		return;
	}
	if (choose && tw_widget_class.menu_chosen) {
		tw_widget_class.menu_chosen(NULL, state, atoi(choose));
	}
	tw_widget_class.menu(NULL, state, NULL);
}
#endif

int main(int argc, char **argv) {
	if (argc != 6) {
		fprintf(stderr, "usage: harness out.png width height x y\n");
		return 2;
	}
	int width = atoi(argv[2]), height = atoi(argv[3]), x = atoi(argv[4]), y = atoi(argv[5]);
	void *state = calloc(1, tw_widget_class.state_size);
	if (tw_widget_class.update) {
		tw_widget_class.update(NULL, state);
	}
	cairo_surface_t *surface = cairo_image_surface_create(CAIRO_FORMAT_RGB24, width, height);
	cairo_t *cr = cairo_create(surface);
	cairo_set_source_rgb(cr, 0.2, 0.45, 0.8); /* a wallpaper behind the card */
	cairo_paint(cr);
	tw_widget_class.draw(NULL, state, cr, width, height);
	const char *clicks = getenv("HARNESS_CLICKS"), *at = getenv("HARNESS_CLICK_AT");
	double cx = 10, cy = 10;
	if (at) {
		sscanf(at, "%lf %lf", &cx, &cy);
	}
	for (int i = clicks ? atoi(clicks) : 0; i > 0 && tw_widget_class.click; i--) {
		tw_widget_class.click(NULL, state, 1, cx, cy);
		if (tw_widget_class.update) {
			tw_widget_class.update(NULL, state);
		}
		cairo_set_source_rgb(cr, 0.2, 0.45, 0.8);
		cairo_paint(cr);
		tw_widget_class.draw(NULL, state, cr, width, height);
	}
#if TW_WIDGET_API >= 2
	if (getenv("HARNESS_MENU")) {
		menu(state);
	}
#endif
	cairo_surface_flush(surface);
	unsigned char *data = cairo_image_surface_get_data(surface);
	uint32_t pixel = *(uint32_t *)(data + y * cairo_image_surface_get_stride(surface) + x * 4);
	printf("%d %d %d\n", (pixel >> 16) & 0xff, (pixel >> 8) & 0xff, pixel & 0xff);
	cairo_surface_write_to_png(surface, argv[1]);
	cairo_destroy(cr);
	cairo_surface_destroy(surface);
	free(state);
	return 0;
}
