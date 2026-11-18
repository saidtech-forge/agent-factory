# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Shared building blocks for the generated factory diagrams: status records, badges and a tiny SVG canvas.

Everything here is deterministic: no clocks, no environment lookups, fixed colours and a system font stack, so the
same status file and tree always produce byte-identical SVG.
"""

from __future__ import annotations

from dataclasses import dataclass
from xml.sax.saxutils import escape

FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"

# Badge / dot fill per status key.
COLOURS = {
    "available": "#10b981",
    "pr": "#d97706",
    "progress": "#0284c7",
    "designed": "#94a3b8",
}
STATUS_KEYS = tuple(COLOURS)

LEGEND_TEXT = {
    "available": "available on main",
    "pr": "built, in an open PR",
    "progress": "partly built",
    "designed": "designed, not built yet",
}


@dataclass(frozen=True)
class Status:
    """Computed status of one diagram slot (a part, a plan task, or several of them)."""

    key: str
    text: str
    label: str
    tasks: str = ""
    members: tuple[Status, ...] = ()

    def badge(self, *, labelled: bool = False, with_tasks: bool = True) -> str:
        if self.members:
            if labelled:
                return " · ".join(f"{m.label} {m.text}" for m in self.members)
            return " + ".join(dict.fromkeys(m.text for m in self.members))
        if with_tasks and self.tasks:
            return f"{self.text} · {self.tasks}"
        return self.text


def combine(members: tuple[Status, ...]) -> Status:
    keys = {m.key for m in members}
    if len(keys) == 1:
        key = next(iter(keys))
    elif "pr" in keys:
        key = "pr"
    else:
        key = "progress"
    texts = tuple(dict.fromkeys(m.text for m in members))
    text = texts[0] if len(texts) == 1 else " + ".join(texts)
    return Status(key=key, text=text, label=" + ".join(m.label for m in members), members=members)


_WIDTHS = {
    **dict.fromkeys("il.,:;'|!", 0.28),
    **dict.fromkeys("fjrt()[]/ ", 0.34),
    **dict.fromkeys("mwMW", 0.86),
    "·": 0.32,
    "#": 0.62,
    "+": 0.6,
}


def text_width(text: str, size: float, *, bold: bool = True) -> float:
    """Rough advance width of ``text`` in a sans-serif font; good enough to size badges and wrap table cells."""
    em = sum(_WIDTHS.get(ch, 0.66 if ch.isupper() else 0.56) for ch in text)
    return em * size * (1.05 if bold else 1.0)


def wrap(text: str, width: float, size: float) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if current and text_width(candidate, size, bold=False) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def num(value: float) -> str:
    rounded = round(value, 1)
    return str(int(rounded)) if rounded == int(rounded) else f"{rounded:.1f}"


def style(*, s: float, xs: float) -> str:
    return f"""text{{font-family:{FONT};fill:#0f172a}}
.h2{{font-size:18px;font-weight:700}}
.sub{{font-size:12px;fill:#475569}}
.L{{font-size:15px;font-weight:800}}
.t{{font-size:12.5px;font-weight:650}}
.s{{font-size:{num(s)}px;fill:#475569}}
.xs{{font-size:{num(xs)}px;fill:#475569}}
.hd{{font-size:11px;font-weight:700;letter-spacing:.06em;fill:#475569}}
.bt{{font-weight:700;fill:#ffffff}}
.box{{fill:#ffffff;stroke:#cbd5e1;stroke-width:1.2}}
.ln{{stroke:#64748b;stroke-width:1.5;fill:none}}
.dash{{stroke-dasharray:4 3}}
.agent{{fill:#ece6fd;stroke:#8b5cf6;stroke-width:1.5}}
.det{{fill:#dcf5ec;stroke:#10b981;stroke-width:1.5}}
.wait{{fill:#fde7eb;stroke:#f43f5e;stroke-width:1.4}}
.term{{fill:#fdf0d5;stroke:#f59e0b;stroke-width:1.5}}
.src{{fill:#dff2fc;stroke:#0ea5e9;stroke-width:1.4}}
.orch{{fill:#eef0f3;stroke:#64748b;stroke-width:1.4}}
.des{{fill:#f8f9fb;stroke:#94a3b8;stroke-width:1.3;stroke-dasharray:6 4}}
.adv{{fill:#f3f4f6;stroke:#94a3b8;stroke-width:1.3;stroke-dasharray:5 3}}
.chip{{fill:#ffffff;stroke:#cbd5e1}}
.on{{fill:#e8e0fd;stroke:#8b5cf6}}
.th{{fill:#eef0f3;stroke:#cbd5e1}}
.redl{{stroke:#f43f5e;stroke-width:1.3;fill:none;stroke-dasharray:5 3}}
.redt{{fill:#f43f5e}}
.jev{{stroke:#0284c7;stroke-width:1.3;fill:none;stroke-dasharray:3 3}}"""


class Canvas:
    """Accumulates SVG elements; ``finish()`` wraps them in a self-contained document."""

    def __init__(self, width: int, height: int, *, title: str, desc: str, s: float = 10.5, xs: float = 9.5) -> None:
        self.width = width
        self.height = height
        self.title = title
        self.desc = desc
        self.css = style(s=s, xs=xs)
        self.parts: list[str] = []

    def raw(self, markup: str) -> None:
        self.parts.append(markup)

    def rect(self, x: float, y: float, w: float, h: float, *, rx: float = 8, cls: str = "box", extra: str = "") -> None:
        attrs = f' x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}" rx="{num(rx)}" class="{cls}"'
        self.parts.append(f"<rect{attrs}{extra}/>")

    def text(self, x: float, y: float, cls: str, body: str, *, anchor: str = "", extra: str = "") -> None:
        anchor_attr = f' text-anchor="{anchor}"' if anchor else ""
        self.parts.append(f'<text x="{num(x)}" y="{num(y)}" class="{cls}"{anchor_attr}{extra}>{escape(body)}</text>')

    def path(self, d: str, cls: str = "ln", *, arrow: str = "") -> None:
        marker = {"": "", "a": ' marker-end="url(#a)"', "r": ' marker-end="url(#r)"'}[arrow]
        self.parts.append(f'<path d="{d}" class="{cls}"{marker}/>')

    def box(
        self, x: float, y: float, w: float, h: float, native: str, status: Status, *, rx: float = 10, extra: str = ""
    ) -> None:
        """A box whose style is ``native`` once built, and the dashed 'designed' style before that."""
        self.rect(x, y, w, h, rx=rx, cls="des" if status.key == "designed" else native, extra=extra)

    def badge(
        self, right: float, y: float, h: float, status: Status, *, text: str | None = None, size: float = 9.0
    ) -> float:
        """Right-aligned pill whose colour and text follow ``status``; returns its left edge."""
        label = status.badge() if text is None else text
        w = round(text_width(label, size) + h)
        x = right - w
        self.parts.append(
            f'<rect x="{num(x)}" y="{num(y)}" width="{w}" height="{num(h)}" rx="{num(h / 2)}" '
            f'fill="{COLOURS[status.key]}"/>'
        )
        self.parts.append(
            f'<text x="{num(x + w / 2)}" y="{num(y + h / 2 + size * 0.36)}" class="bt" text-anchor="middle" '
            f'style="font-size:{num(size)}px">{escape(label)}</text>'
        )
        return x

    def dot(self, cx: float, cy: float, status: Status, r: float = 4.5) -> None:
        self.parts.append(
            f'<circle cx="{num(cx)}" cy="{num(cy)}" r="{num(r)}" fill="{COLOURS[status.key]}" '
            f'stroke="#ffffff" stroke-width="1.2"><title>{escape(status.badge())}</title></circle>'
        )

    def status_legend(self, x: float, y: float, *, step: float = 150) -> None:
        for i, key in enumerate(STATUS_KEYS):
            left = x + i * step
            self.parts.append(
                f'<rect x="{num(left)}" y="{num(y)}" width="30" height="10" rx="5" fill="{COLOURS[key]}"/>'
            )
            self.text(left + 36, y + 9, "xs", LEGEND_TEXT[key])

    def finish(self) -> str:
        head = (
            "<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->\n"
            "<!-- Generated by scripts/render_factory_diagram.py from docs/assets/factory-status.toml. "
            "Do not edit by hand. -->\n"
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" height="{self.height}" '
            f'viewBox="0 0 {self.width} {self.height}" role="img" aria-labelledby="title desc">\n'
            f'<title id="title">{escape(self.title)}</title>\n'
            f'<desc id="desc">{escape(self.desc)}</desc>\n'
            f"<style>\n{self.css}\n</style>\n"
            "<defs>\n"
            '<marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#64748b"/></marker>\n'
            '<marker id="r" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#f43f5e"/></marker>\n'
            "</defs>\n"
            f'<rect x="0" y="0" width="{self.width}" height="{self.height}" fill="#ffffff"/>\n'
        )
        return head + "\n".join(self.parts) + "\n</svg>\n"
