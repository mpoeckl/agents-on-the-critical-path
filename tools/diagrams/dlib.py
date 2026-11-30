"""Small SVG diagram toolkit with an optional PNG preview renderer (Pillow).

Layout is explicit (coordinates). Text is measured with Liberation Sans and the Raqm layout
engine; Liberation Sans is metric compatible with Arial, so the SVG (font-family Arial first)
renders with the same widths.
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field
from xml.sax.saxutils import escape
from PIL import Image, ImageDraw, ImageFont, features

import os
from pathlib import Path

# Liberation Sans is metric compatible with Arial, which the SVG files name first.
FONT_DIR = os.environ.get("DIAGRAM_FONT_DIR", "/usr/share/fonts/metric-compat")
FONT_REG = os.path.join(FONT_DIR, "LiberationSans-Regular.ttf")
FONT_BOLD = os.path.join(FONT_DIR, "LiberationSans-Bold.ttf")
FONT_ITAL = os.path.join(FONT_DIR, "LiberationSans-Italic.ttf")
IMAGES = Path(__file__).resolve().parents[2] / "docs" / "images"
FAMILY = "Arial, 'Liberation Sans', Helvetica, sans-serif"

# Text widths depend on the layout engine; the committed SVG files were generated with Raqm.
if not features.check("raqm"):
    raise SystemExit("Pillow has no Raqm layout engine (libraqm); text widths would differ from the committed diagrams.")
for _f in (FONT_REG, FONT_BOLD, FONT_ITAL):
    if not os.path.exists(_f):
        raise SystemExit(f"Font not found: {_f}. Set DIAGRAM_FONT_DIR to the folder with Liberation Sans.")
DRIFT: list[str] = []

_font_cache: dict = {}

def font(size: float, bold=False, italic=False, scale=1.0):
    key = (round(size * scale, 2), bold, italic)
    if key not in _font_cache:
        path = FONT_BOLD if bold else (FONT_ITAL if italic else FONT_REG)
        _font_cache[key] = ImageFont.truetype(path, int(round(size * scale * 4)), layout_engine=ImageFont.Layout.RAQM)  # 4x for precision
    return _font_cache[key]

def text_width(s: str, size: float, bold=False, italic=False) -> float:
    f = font(size, bold, italic)
    return f.getlength(s) / 4.0

def wrap(s: str, width: float, size: float, bold=False, italic=False) -> list[str]:
    lines = []
    for para in s.split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            trial = (cur + " " + w).strip()
            if text_width(trial, size, bold, italic) <= width or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines

# Palette
P = {
    "ink": "#1F2933", "muted": "#52606D", "line": "#7B8794", "white": "#FFFFFF",
    "local": "#0B6E4F", "local_bg": "#E6F4EE", "local_box": "#FFFFFF",
    "cloud": "#0F62AE", "cloud_bg": "#E8F1FB", "cloud_box": "#FFFFFF",
    "mgmt": "#5B3E96", "mgmt_bg": "#F1ECF9",
    "ext": "#52606D", "ext_bg": "#F5F7FA",
    "people": "#A84E09", "people_bg": "#FDF0E3",
    "agent": "#6B3FA0", "agent_bg": "#F3EDFB",
    "det": "#0F4C81", "det_bg": "#E7EEF6",
    "data": "#3E4C59", "data_bg": "#EEF0F2",
    "integ": "#0C727B", "integ_bg": "#E4F4F5",
    "warn": "#B42318", "warn_bg": "#FDECEA",
    "ok": "#1B7F3B", "amber": "#B7791F", "amber_bg": "#FEF6E4",
}

@dataclass
class Item:
    kind: str
    args: dict

@dataclass
class Diagram:
    width: int
    height: int
    items: list = field(default_factory=list)
    title: str | None = None
    desc: str | None = None

    # ---------- primitives ----------
    def rect(self, x, y, w, h, fill="#fff", stroke="#000", sw=1.0, rx=6, dash=None, opacity=1.0):
        self.items.append(Item("rect", dict(x=x, y=y, w=w, h=h, fill=fill, stroke=stroke, sw=sw, rx=rx, dash=dash, opacity=opacity)))

    def text(self, x, y, s, size=12, color=None, bold=False, italic=False, anchor="start", baseline="alphabetic"):
        self.items.append(Item("text", dict(x=x, y=y, s=s, size=size, color=color or P["ink"], bold=bold, italic=italic, anchor=anchor)))

    def line(self, pts, color=None, sw=1.4, dash=None, arrow_end=True, arrow_start=False, head=7):
        self.items.append(Item("line", dict(pts=pts, color=color or P["line"], sw=sw, dash=dash, ae=arrow_end, as_=arrow_start, head=head)))

    def circle(self, cx, cy, r, fill, stroke=None, sw=1.0):
        self.items.append(Item("circle", dict(cx=cx, cy=cy, r=r, fill=fill, stroke=stroke or fill, sw=sw)))

    # ---------- composites ----------
    def zone(self, x, y, w, h, label, color, bg, sub=None, dash=None, label_size=14, label_dx=14):
        self.rect(x, y, w, h, fill=bg, stroke=color, sw=1.6, rx=10, dash=dash)
        self.text(x + label_dx, y + 22, label, size=label_size, color=color, bold=True)
        if sub:
            self.text(x + label_dx, y + 39, sub, size=11, color=P["muted"])

    def box(self, x, y, w, h, title, body=None, color=None, fill="#fff", title_size=12.5, body_size=10.5,
            align="center", dash=None, badge=None, badge_color=None, sw=1.2, title_color=None, valign="middle"):
        color = color or P["ink"]
        self.rect(x, y, w, h, fill=fill, stroke=color, sw=sw, rx=7, dash=dash)
        pad = 9
        tlines = wrap(title, w - 2 * pad, title_size, bold=True)
        blines = wrap(body, w - 2 * pad, body_size) if body else []
        lh_t = title_size * 1.22
        lh_b = body_size * 1.3
        total = len(tlines) * lh_t + (4 + len(blines) * lh_b if blines else 0)
        if valign == "top":
            cy = y + pad + title_size
        else:
            cy = y + (h - total) / 2 + title_size * 0.95
        if align == "center":
            ax, anchor = x + w / 2, "middle"
        else:
            ax, anchor = x + pad, "start"
        for t in tlines:
            self.text(ax, cy, t, size=title_size, bold=True, color=title_color or color, anchor=anchor)
            cy += lh_t
        if blines:
            cy += 4 - lh_t + lh_b
            for b in blines:
                self.text(ax, cy, b, size=body_size, color=P["muted"], anchor=anchor)
                cy += lh_b
        if badge:
            bw = text_width(badge, 9, bold=True) + 10
            self.rect(x + w - bw - 6, y - 8, bw, 16, fill=badge_color or color, stroke=badge_color or color, rx=8)
            self.text(x + w - bw / 2 - 6, y + 4, badge, size=9, bold=True, color="#fff", anchor="middle")
        return (x, y, w, h)

    def label(self, x, y, s, size=10, color=None, bg="#fff", bold=False, anchor="middle", pad=3):
        tw = text_width(s, size, bold=bold)
        if anchor == "middle":
            bx = x - tw / 2 - pad
        elif anchor == "start":
            bx = x - pad
        else:
            bx = x - tw - pad
        self.rect(bx, y - size - 1, tw + 2 * pad, size + 6, fill=bg, stroke=bg, sw=0, rx=3)
        self.text(x, y + 1, s, size=size, color=color or P["muted"], bold=bold, anchor=anchor)

    def pill(self, x, y, s, color, size=9.5):
        tw = text_width(s, size, bold=True)
        self.rect(x, y, tw + 14, size + 8, fill=color, stroke=color, rx=(size + 8) / 2)
        self.text(x + 7 + tw / 2, y + size + 2.5, s, size=size, bold=True, color="#fff", anchor="middle")
        return tw + 14

    # ---------- output ----------
    def svg(self) -> str:
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" height="{self.height}" viewBox="0 0 {self.width} {self.height}" role="img"' + (f' aria-labelledby="t d"' if self.title else '') + '>']
        if self.title:
            out.append(f'<title id="t">{escape(self.title)}</title>')
        if self.desc:
            out.append(f'<desc id="d">{escape(self.desc)}</desc>')
        out.append('<defs>')
        colors = sorted({it.args["color"] for it in self.items if it.kind == "line"})
        for i, c in enumerate(colors):
            cid = c.strip('#')
            out.append(f'<marker id="ah{cid}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>')
        out.append('</defs>')
        out.append(f'<rect x="0" y="0" width="{self.width}" height="{self.height}" fill="#FFFFFF"/>')
        out.append(f'<g font-family="{FAMILY}">')
        for it in self.items:
            a = it.args
            if it.kind == "rect":
                d = f' stroke-dasharray="{a["dash"]}"' if a["dash"] else ''
                op = f' opacity="{a["opacity"]}"' if a["opacity"] != 1.0 else ''
                out.append(f'<rect x="{a["x"]:.1f}" y="{a["y"]:.1f}" width="{a["w"]:.1f}" height="{a["h"]:.1f}" rx="{a["rx"]}" fill="{a["fill"]}" stroke="{a["stroke"]}" stroke-width="{a["sw"]}"{d}{op}/>')
            elif it.kind == "text":
                w = ' font-weight="bold"' if a["bold"] else ''
                st = ' font-style="italic"' if a["italic"] else ''
                out.append(f'<text x="{a["x"]:.1f}" y="{a["y"]:.1f}" font-size="{a["size"]}" fill="{a["color"]}" text-anchor="{a["anchor"]}"{w}{st}>{escape(a["s"])}</text>')
            elif it.kind == "line":
                pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in a["pts"])
                d = f' stroke-dasharray="{a["dash"]}"' if a["dash"] else ''
                cid = a["color"].strip('#')
                me = f' marker-end="url(#ah{cid})"' if a["ae"] else ''
                ms = f' marker-start="url(#ah{cid})"' if a["as_"] else ''
                out.append(f'<polyline points="{pts}" fill="none" stroke="{a["color"]}" stroke-width="{a["sw"]}" stroke-linejoin="round"{d}{me}{ms}/>')
            elif it.kind == "circle":
                out.append(f'<circle cx="{a["cx"]}" cy="{a["cy"]}" r="{a["r"]}" fill="{a["fill"]}" stroke="{a["stroke"]}" stroke-width="{a["sw"]}"/>')
        out.append('</g></svg>')
        return "\n".join(out)

    def png(self, path, scale=1.5):
        W, H = int(self.width * scale), int(self.height * scale)
        img = Image.new("RGB", (W, H), "white")
        dr = ImageDraw.Draw(img)
        def S(v): return v * scale
        for it in self.items:
            a = it.args
            if it.kind == "rect":
                box = [S(a["x"]), S(a["y"]), S(a["x"] + a["w"]), S(a["y"] + a["h"])]
                fill = None if a["fill"] in ("none",) else a["fill"]
                if a["dash"]:
                    dr.rounded_rectangle(box, radius=S(a["rx"]), fill=fill, outline=None)
                    # dashed outline approximation
                    x0, y0, x1, y1 = box
                    seg = [(x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)]
                    for (sx, sy, ex, ey) in seg:
                        L = math.hypot(ex - sx, ey - sy); n = int(L // S(8))
                        for k in range(0, n, 2):
                            t0, t1 = k / max(n, 1), min((k + 1) / max(n, 1), 1)
                            dr.line([sx + (ex - sx) * t0, sy + (ey - sy) * t0, sx + (ex - sx) * t1, sy + (ey - sy) * t1], fill=a["stroke"], width=max(1, int(S(a["sw"]))))
                else:
                    dr.rounded_rectangle(box, radius=S(a["rx"]), fill=fill, outline=a["stroke"] if a["sw"] else None, width=max(1, int(S(a["sw"]))) if a["sw"] else 0)
            elif it.kind == "text":
                f = ImageFont.truetype(FONT_BOLD if a["bold"] else (FONT_ITAL if a["italic"] else FONT_REG), int(round(S(a["size"]))))
                anchor = {"start": "ls", "middle": "ms", "end": "rs"}[a["anchor"]]
                dr.text((S(a["x"]), S(a["y"])), a["s"], font=f, fill=a["color"], anchor=anchor)
            elif it.kind == "line":
                pts = [(S(x), S(y)) for x, y in a["pts"]]
                width = max(1, int(S(a["sw"])))
                if a["dash"]:
                    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                        L = math.hypot(x1 - x0, y1 - y0); n = max(1, int(L // S(5)))
                        for k in range(0, n, 2):
                            t0, t1 = k / n, min((k + 1) / n, 1)
                            dr.line([x0 + (x1 - x0) * t0, y0 + (y1 - y0) * t0, x0 + (x1 - x0) * t1, y0 + (y1 - y0) * t1], fill=a["color"], width=width)
                else:
                    dr.line(pts, fill=a["color"], width=width, joint="curve")
                def head(p_from, p_to):
                    ang = math.atan2(p_to[1] - p_from[1], p_to[0] - p_from[0])
                    hl = S(a["head"]) * 1.3
                    left = (p_to[0] - hl * math.cos(ang - 0.42), p_to[1] - hl * math.sin(ang - 0.42))
                    right = (p_to[0] - hl * math.cos(ang + 0.42), p_to[1] - hl * math.sin(ang + 0.42))
                    dr.polygon([p_to, left, right], fill=a["color"])
                if a["ae"] and len(pts) >= 2:
                    head(pts[-2], pts[-1])
                if a["as_"] and len(pts) >= 2:
                    head(pts[1], pts[0])
            elif it.kind == "circle":
                dr.ellipse([S(a["cx"] - a["r"]), S(a["cy"] - a["r"]), S(a["cx"] + a["r"]), S(a["cy"] + a["r"])], fill=a["fill"], outline=a["stroke"])
        img.save(path)

    def save(self, name):
        """Write docs/images/<name>.svg, or only compare with it when DIAGRAM_CHECK is set.

        Writes a PNG preview when DIAGRAM_PREVIEW_DIR is set.
        """
        target = IMAGES / f"{name}.svg"
        content = self.svg()
        if os.environ.get("DIAGRAM_CHECK"):
            if not target.exists() or target.read_text(encoding="utf-8") != content:
                DRIFT.append(name)
            return target
        target.write_text(content, encoding="utf-8", newline="\n")
        preview = os.environ.get("DIAGRAM_PREVIEW_DIR")
        if preview:
            self.png(os.path.join(preview, f"{name}.png"))
        return target
