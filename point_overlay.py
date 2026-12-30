"""Temporary click-through highlight, run by the system Python with GTK3 layer-shell."""
import sys


def main(left: int, top: int, width: int, height: int):
    import cairo
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GLib, Gtk, GtkLayerShell as layer

    display = Gdk.Display.get_default()
    if not display or not layer.is_supported():
        return 1
    monitor = display.get_monitor_at_point(left + width // 2, top + height // 2)
    if not monitor:
        return 1
    geo = monitor.get_geometry()
    x, y = max(0, left - geo.x - 5), max(0, top - geo.y - 5)
    w = min(geo.width, left - geo.x + width + 5) - x
    h = min(geo.height, top - geo.y + height + 5) - y
    if min(w, h) < 6:
        return 1
    win = Gtk.Window()
    win.set_app_paintable(True)
    win.set_visual(win.get_screen().get_rgba_visual())
    win.set_accept_focus(False)
    win.set_default_size(w, h)
    layer.init_for_window(win)
    layer.set_namespace(win, "digidaw-pointer")
    layer.set_layer(win, layer.Layer.OVERLAY)
    layer.set_monitor(win, monitor)
    layer.set_exclusive_zone(win, -1)
    layer.set_keyboard_mode(win, layer.KeyboardMode.NONE)
    for edge, margin in ((layer.Edge.LEFT, x), (layer.Edge.TOP, y)):
        layer.set_anchor(win, edge, True)
        layer.set_margin(win, edge, margin)

    def draw(_win, ctx):
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(0, 0, 0, 0)
        ctx.paint()
        ctx.rectangle(2, 2, w - 4, h - 4)
        ctx.set_source_rgba(0, 0.10, 0.16, 0.85)
        ctx.set_line_width(4)
        ctx.stroke_preserve()
        ctx.set_source_rgba(0.2, 0.96, 1, 1)
        ctx.set_line_width(2)
        ctx.stroke()
        return True

    win.connect("draw", draw)
    win.connect("realize", lambda widget: widget.get_window().input_shape_combine_region(cairo.Region(), 0, 0))
    win.show_all()
    GLib.timeout_add(1300, Gtk.main_quit)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main(*map(int, sys.argv[1:])))
