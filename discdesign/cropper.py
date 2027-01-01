"""Moving and zooming an image within the shape it is cropped to (Artwork, and booklet pages)."""
from __future__ import annotations

import threading

from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk

from .model import MAX_CROP_ZOOM
from .render import _load_image, crop_box

WHOLE = [1.0, 0.5, 0.5]     # as large as it can be seen, from the middle


def _rgba(text):
    c = Gdk.RGBA()
    c.parse(text)
    return c


class CropArea(Gtk.Widget):
    """The image, bright where it is kept and dim where it is cropped off. Drag it to move it;
    scroll, pinch or use the keys to zoom."""

    def __init__(self, crop, changed):
        super().__init__(hexpand=True, vexpand=True, focusable=True, overflow=Gtk.Overflow.HIDDEN,
                         width_request=420, height_request=340)
        self.crop, self.changed = list(crop or WHOLE), changed
        self.texture = None
        self.size = (1, 1)          # the image's own pixels
        self.frame = None           # one of render.art_frames
        self.set_cursor_from_name("grab")
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             ["Image position: arrow keys move it, plus and minus zoom"])
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._drag_begin)
        drag.connect("drag-update", self._drag_update)
        drag.connect("drag-end", lambda *_: self.set_cursor_from_name("grab"))
        self.add_controller(drag)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", lambda _c, _x, dy: self.zoom_to(self.crop[0] * 1.1 ** -dy) or True)
        self.add_controller(scroll)
        pinch = Gtk.GestureZoom()
        pinch.connect("begin", lambda *_: setattr(self, "_pinch", self.crop[0]))
        pinch.connect("scale-changed", lambda _g, k: self.zoom_to(self._pinch * k))
        self.add_controller(pinch)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

    def set_image(self, im):
        self.size = im.size
        small = im.copy()
        small.thumbnail((2400, 2400))
        self.texture = Gdk.MemoryTexture.new(small.width, small.height, Gdk.MemoryFormat.R8G8B8,
                                             GLib.Bytes.new(small.tobytes()), small.width * 3)
        self.queue_draw()

    def set_frame(self, frame):
        self.frame = frame
        self.queue_draw()

    def kept(self):
        """The part of the image that is kept, in its pixels."""
        return crop_box(*self.size, self.frame["w"] / self.frame["h"], self.crop)

    def dpi(self) -> float:
        x0, _, x1, _ = self.kept()
        return (x1 - x0) / (self.frame["w"] / 25.4)

    def _geometry(self):
        """(frame x, y, w, h, widget pixels per image pixel)"""
        W, H = self.get_width(), self.get_height()
        k = min(W * 0.72 / self.frame["w"], H * 0.72 / self.frame["h"])
        w, h = self.frame["w"] * k, self.frame["h"] * k
        x0, _, x1, _ = self.kept()
        return (W - w) / 2, (H - h) / 2, w, h, w / max(1, x1 - x0)

    def _settle(self, zoom, cx, cy):
        """Set the crop, with its centre no further than where the image's edge meets the frame's."""
        zoom = max(1.0, min(MAX_CROP_ZOOM, zoom))
        x0, y0, x1, y1 = crop_box(*self.size, self.frame["w"] / self.frame["h"], [zoom, 0.5, 0.5])
        hx, hy = (x1 - x0) / self.size[0] / 2, (y1 - y0) / self.size[1] / 2
        self.crop = [zoom, max(hx, min(1 - hx, cx)), max(hy, min(1 - hy, cy))]
        self.queue_draw()
        self.changed()

    def zoom_to(self, zoom):
        if self.texture is not None:
            self._settle(zoom, *self.crop[1:])

    def move(self, dx, dy, start=None):
        """Move the image by widget pixels."""
        if self.texture is not None:
            k = self._geometry()[4]
            _, cx, cy = start or self.crop
            self._settle(self.crop[0], cx - dx / k / self.size[0], cy - dy / k / self.size[1])

    def reset(self):
        self.crop = list(WHOLE)
        self.queue_draw()
        self.changed()

    def _drag_begin(self, *_):
        self.grab_focus()
        self.set_cursor_from_name("grabbing")
        if self.texture is not None:    # from where it is drawn, not from beyond an edge
            self._settle(*self.crop)
        self._start = list(self.crop)

    def _drag_update(self, _g, dx, dy):
        self.move(dx, dy, self._start)

    def _key(self, _c, key, _code, mods):
        step = 40 if mods & Gdk.ModifierType.SHIFT_MASK else 8
        way = {Gdk.KEY_Left: (-1, 0), Gdk.KEY_Right: (1, 0), Gdk.KEY_Up: (0, -1), Gdk.KEY_Down: (0, 1)}.get(key)
        if way:
            self.move(way[0] * step, way[1] * step)
        elif key in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            self.zoom_to(self.crop[0] * 1.1)
        elif key in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self.zoom_to(self.crop[0] / 1.1)
        else:
            return False
        return True

    def do_snapshot(self, snap):
        if self.texture is None or self.frame is None:
            return
        fx, fy, fw, fh, k = self._geometry()
        x0, y0, _, _ = self.kept()
        whole = Graphene.Rect().init(fx - x0 * k, fy - y0 * k, self.size[0] * k, self.size[1] * k)
        rect = Graphene.Rect().init(fx, fy, fw, fh)

        def rounded(r, radius):
            rr = Gsk.RoundedRect()
            rr.init_from_rect(r, radius)
            return rr
        snap.push_opacity(0.3)
        snap.append_scaled_texture(self.texture, Gsk.ScalingFilter.TRILINEAR, whole)
        snap.pop()
        shape = rounded(rect, fw / 2 if self.frame["hole"] else 0)
        snap.push_rounded_clip(shape)
        snap.append_scaled_texture(self.texture, Gsk.ScalingFilter.TRILINEAR, whole)
        snap.pop()
        white, mm = _rgba("rgba(255,255,255,0.9)"), fw / self.frame["w"]
        snap.append_border(shape, [1.5] * 4, [white] * 4)
        if self.frame["hole"]:
            r = self.frame["hole"] / 2 * mm
            hole = rounded(Graphene.Rect().init(fx + fw / 2 - r, fy + fh / 2 - r, 2 * r, 2 * r), r)
            snap.push_rounded_clip(hole)
            snap.append_color(_rgba("rgba(40,40,40,0.9)"), hole.bounds)
            snap.pop()
            snap.append_border(hole, [1.5] * 4, [white] * 4)
        elif any(self.frame["bleed"]):
            l, b, r, t = (x * mm for x in self.frame["bleed"])
            cut = Graphene.Rect().init(fx + l, fy + t, fw - l - r, fh - t - b)
            snap.append_border(rounded(cut, 0), [1 if e else 0 for e in (t, r, b, l)], [_rgba("rgba(230,30,140,0.95)")] * 4)


class CropDialog(Adw.Dialog):
    """Choose what part of an image is seen. apply(crop): [zoom, centre x, centre y], or None
    for the whole image, centred."""

    def __init__(self, title, path, crop, frames, apply):
        super().__init__(title=f"Position {title}", content_width=720, content_height=640)
        self.frames = frames
        self._busy = False
        view = Adw.ToolbarView()
        bar = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.close())
        self.done_btn = Gtk.Button(label="Apply", css_classes=["suggested-action"], sensitive=False)
        bar.pack_start(cancel)
        bar.pack_end(self.done_btn)
        view.add_top_bar(bar)
        self.set_child(view)

        self.area = CropArea(crop, self._sync)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_start=12, margin_end=12,
                      margin_bottom=12)
        box.append(self.area)
        tools = Gtk.Box(spacing=10)
        box.append(tools)
        self.shapes = Gtk.DropDown(model=Gtk.StringList.new([f["name"] for f in frames]),
                                   tooltip_text="Where the image is used: the same position is used on each",
                                   visible=len(frames) > 1)
        self.shapes.connect("notify::selected", lambda *_: self._shape())
        tools.append(self.shapes)
        tools.append(Gtk.Image(icon_name="zoom-out-symbolic"))
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, MAX_CROP_ZOOM, 0.05)
        self.scale.set_hexpand(True)
        self.scale.set_draw_value(True)
        self.scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.scale.set_format_value_func(lambda _s, v: f"{round(v * 100)}%")
        self.scale.connect("value-changed", lambda s: None if self._busy else self.area.zoom_to(s.get_value()))
        tools.append(self.scale)
        tools.append(Gtk.Image(icon_name="zoom-in-symbolic"))
        reset = Gtk.Button(label="Reset", tooltip_text="The whole width or height, centred")
        reset.connect("clicked", lambda *_: self.area.reset())
        tools.append(reset)
        self.note = Gtk.Label(wrap=True, xalign=0, css_classes=["dim-label", "caption"])
        box.append(self.note)
        view.set_content(box)

        def finish(*_):
            crop = [round(x, 4) for x in self.area.crop]
            apply(None if crop == WHOLE else crop)
            self.close()
        self.done_btn.connect("clicked", finish)
        self.area.set_frame(frames[0])
        self._shape()

        def load():
            GLib.idle_add(loaded, _load_image(path))

        def loaded(im):
            if im is None:
                self.note.set_label("This image can't be opened.")
                return False
            self.area.set_image(im)
            self.done_btn.set_sensitive(True)
            self._sync()
            self.area.grab_focus()
            return False
        threading.Thread(target=load, daemon=True).start()

    def _shape(self):
        self.area.set_frame(self.frames[min(self.shapes.get_selected(), len(self.frames) - 1)])
        self._sync()

    def _sync(self):
        self._busy = True
        self.scale.set_value(self.area.crop[0])
        self._busy = False
        text = "Drag the image to move it, and scroll to zoom."
        if any(self.area.frame["bleed"]):
            text += " The pink line is where it is cut out."
        if self.area.texture is not None and self.area.dpi() < 150:
            text += f" At this size it prints at {round(self.area.dpi())} dpi, so it may look soft."
        self.note.set_label(text)
