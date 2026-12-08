"""High-contrast terminal palette and a tiny cell renderer.

The TUI paints its own near-black canvas so contrast does not depend on the
user's terminal theme. Every foreground colour in the Sentinel palette clears
WCAG AA for normal text against that canvas (most clear AAA).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace


RGB = tuple[int, int, int]


def _truecolor_available() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    term = os.environ.get("TERM", "").lower()
    if term in ("dumb", "linux"):
        return False
    colorterm = os.environ.get("COLORTERM", "").lower()
    return colorterm in ("truecolor", "24bit") or "truecolor" in term or "direct" in term


@dataclass(frozen=True)
class Style:
    fg: str | None = None
    bg: str | None = None
    bold: bool = False
    dim: bool = False
    underline: bool = False
    reverse: bool = False


# role -> (truecolor rgb, xterm-256 index)
_SENTINEL = {
    "canvas": ((5, 7, 13), 232),
    "panel": ((10, 15, 29), 233),
    "panel_alt": ((13, 20, 38), 234),
    "border": ((40, 54, 80), 238),
    "border_hot": ((0, 229, 255), 51),
    "text": ((242, 247, 255), 231),
    "muted": ((166, 183, 212), 146),
    "dim": ((132, 153, 188), 103),
    "cyan": ((0, 229, 255), 51),
    "ice": ((190, 248, 255), 195),
    "violet": ((184, 148, 255), 141),
    "magenta": ((255, 95, 174), 205),
    "lime": ((182, 255, 59), 191),
    "amber": ((255, 200, 87), 221),
    "red": ((255, 107, 135), 204),
    "snap": ((255, 122, 198), 211),
    "focus_bg": ((12, 51, 66), 23),
    "chip_apt": ((7, 34, 48), 235),
    "chip_snap": ((52, 12, 38), 233),
    "chip_magenta": ((56, 10, 34), 233),
    "chip_cyan": ((6, 40, 48), 235),
    "chip_violet": ((34, 22, 64), 234),
    "chip_lime": ((20, 42, 10), 234),
    "chip_amber": ((52, 34, 7), 234),
    "chip_red": ((58, 14, 24), 234),
    "black": ((2, 6, 13), 16),
    "white": ((255, 255, 255), 231),
}


class Palette:
    """Resolves role names to ANSI SGR sequences."""

    def __init__(self, name: str = "sentinel", *, truecolor: bool | None = None):
        self.name = name
        self.mono = name == "mono"
        self.truecolor = _truecolor_available() if truecolor is None else truecolor
        self._ansi: dict[Style, str] = {}
        if self.mono:
            self.colors: dict[str, RGB] = {}
            self.xterm: dict[str, int] = {}
        else:
            self.colors = {role: rgb for role, (rgb, _) in _SENTINEL.items()}
            self.xterm = {role: idx for role, (_, idx) in _SENTINEL.items()}

    # -- styles -----------------------------------------------------------
    def style(
        self,
        fg: str | None = None,
        bg: str | None = None,
        *,
        bold: bool = False,
        dim: bool = False,
        underline: bool = False,
        reverse: bool = False,
    ) -> Style:
        if self.mono:
            return Style(bold=bold, dim=dim, underline=underline, reverse=reverse)
        return Style(fg, bg, bold, dim, underline, reverse)

    def ansi(self, style: Style) -> str:
        cached = self._ansi.get(style)
        if cached is not None:
            return cached
        codes: list[str] = []
        if not self.mono:
            if style.fg and style.fg in self.colors:
                rgb = self.colors[style.fg]
                if self.truecolor:
                    codes.append(f"38;2;{rgb[0]};{rgb[1]};{rgb[2]}")
                else:
                    codes.append(f"38;5;{self.xterm[style.fg]}")
            if style.bg and style.bg in self.colors:
                rgb = self.colors[style.bg]
                if self.truecolor:
                    codes.append(f"48;2;{rgb[0]};{rgb[1]};{rgb[2]}")
                else:
                    codes.append(f"48;5;{self.xterm[style.bg]}")
        if style.bold:
            codes.append("1")
        if style.dim:
            codes.append("2")
        if style.underline:
            codes.append("4")
        if style.reverse:
            codes.append("7")
        result = f"\x1b[{';'.join(codes)}m" if codes else ""
        self._ansi[style] = result
        return result


def get_palette(name: str = "sentinel", *, truecolor: bool | None = None) -> Palette:
    return Palette("mono" if name == "mono" else "sentinel", truecolor=truecolor)


@dataclass(frozen=True)
class Glyphs:
    tl: str = "┌"
    tr: str = "┐"
    bl: str = "└"
    br: str = "┘"
    h: str = "─"
    v: str = "│"
    brand: str = "▚"
    brand_alt: str = "▞"
    arrow: str = "▸"
    cursor: str = "▌"
    on: str = "[■]"
    off: str = "[ ]"
    ok: str = "✓"
    fail: str = "✕"
    warn: str = "!"
    dot: str = "·"
    ellipsis: str = "…"
    spinner: tuple[str, ...] = ("◐", "◓", "◑", "◒")
    up: str = "↑"
    down: str = "↓"
    left: str = "←"
    right: str = "→"
    bar_full: str = "█"
    bar_empty: str = "░"
    diamond: str = "◆"
    bullet: str = "●"
    ascii: bool = False
    icons: tuple[tuple[str, str, str], ...] = (
        ("essentials", "✦", "*"),
        ("cyber", "☠", "#"),
        ("arsenal", "⚔", "!"),
        ("wireless", "⌁", "~"),
        ("development", "⌘", "+"),
        ("containers", "▣", "="),
        ("networking", "⇄", "&"),
        ("media", "▷", ">"),
        ("office", "▤", "o"),
        ("internet", "◍", "@"),
        ("utilities", "⚙", "%"),
        ("gaming", "◉", "G"),
        ("virtualization", "⬡", "V"),
        ("education", "◇", "?"),
        ("snap", "⬢", "S"),
    )

    def icon(self, category_id: str) -> str:
        for key, unicode_icon, ascii_icon in self.icons:
            if key == category_id:
                return ascii_icon if self.ascii else unicode_icon
        return self.dot


ASCII_GLYPHS = Glyphs(
    tl="+", tr="+", bl="+", br="+", h="-", v="|",
    brand="#", brand_alt="#", arrow=">", cursor=">", on="[x]", off="[ ]",
    ok="+", fail="x", warn="!", dot=".", ellipsis="..",
    spinner=("|", "/", "-", "\\"), up="^", down="v", left="<", right=">",
    bar_full="#", bar_empty="-", diamond="*", bullet="o", ascii=True,
)


def unicode_ok() -> bool:
    if os.environ.get("SENTINELCLI_ASCII"):
        return False
    encoding = (os.environ.get("LC_ALL") or os.environ.get("LC_CTYPE")
                or os.environ.get("LANG") or "").lower()
    return "utf" in encoding


class Screen:
    """A full-screen character canvas with per-cell styles."""

    def __init__(self, width: int, height: int, palette: Palette,
                 glyphs: Glyphs = Glyphs()):
        self.w = max(1, width)
        self.h = max(1, height)
        self.palette = palette
        self.g = glyphs
        self.base = palette.style(fg="text", bg="canvas")
        self.cells = [[(" ", self.base) for _ in range(self.w)] for _ in range(self.h)]

    def put(self, x: int, y: int, text: str, style: Style | None = None) -> int:
        if style is None:
            style = self.base
        if y < 0 or y >= self.h:
            return x
        if x < 0:
            text = text[-x:]
            x = 0
        for ch in text:
            if ch == "\t":
                ch = " "
            if 0 <= x < self.w:
                # Text without an explicit background inherits the cell's
                # existing background, so highlights stay seamless.
                cell_style = style
                if style.bg is None:
                    bg = self.cells[y][x][1].bg
                    if bg is not None:
                        cell_style = replace(style, bg=bg)
                self.cells[y][x] = (ch, cell_style)
            x += 1
        return x

    def put_right(self, right: int, y: int, text: str,
                  style: Style | None = None) -> int:
        start = right - len(text) + 1
        return self.put(start, y, text, style)

    def fill(self, style: Style | None = None) -> None:
        style = style or self.base
        for y in range(self.h):
            for x in range(self.w):
                self.cells[y][x] = (" ", style)

    def fill_rect(self, x: int, y: int, w: int, h: int,
                  style: Style | None = None) -> None:
        style = style or self.base
        for yy in range(max(0, y), min(self.h, y + h)):
            for xx in range(max(0, x), min(self.w, x + w)):
                self.cells[yy][xx] = (" ", style)

    def box(self, x: int, y: int, w: int, h: int, *,
            title: str = "", border: Style | None = None,
            title_style: Style | None = None, fill: Style | None = None) -> None:
        if w < 2 or h < 2:
            return
        border = border or self.palette.style(fg="border", bg="canvas")
        title_style = title_style or self.palette.style(fg="cyan", bg="canvas", bold=True)
        fill = fill or self.palette.style(bg="panel")
        self.fill_rect(x + 1, y + 1, w - 2, h - 2, fill)
        g = self.g
        self.put(x, y, g.tl + g.h * (w - 2) + g.tr, border)
        self.put(x, y + h - 1, g.bl + g.h * (w - 2) + g.br, border)
        for yy in range(y + 1, y + h - 1):
            self.put(x, yy, g.v, border)
            self.put(x + w - 1, yy, g.v, border)
        if title:
            room = w - 4
            label = " " + title[:room] + " "
            self.put(x + 1, y, label[: w - 2], title_style)

    def hline(self, x: int, y: int, w: int, style: Style | None = None,
              char: str | None = None) -> None:
        self.put(x, y, (char or self.g.h) * w, style)

    def render(self) -> str:
        palette = self.palette
        lines: list[str] = []
        for row in self.cells:
            parts: list[str] = []
            prev: Style | None = None
            for ch, style in row:
                if style != prev:
                    parts.append("\x1b[0m")
                    seq = palette.ansi(style)
                    if seq:
                        parts.append(seq)
                    prev = style
                parts.append(ch)
            parts.append("\x1b[0m")
            lines.append("".join(parts))
        body = "\r\n".join(lines)
        # Synchronised update + no autowrap while painting; both are widely
        # supported and harmless when ignored.
        return ("\x1b[?2026h\x1b[?7l\x1b[H" + body +
                "\x1b[?7h\x1b[?2026l")
