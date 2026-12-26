"""Mixed-script text measurement, balanced wrapping, and alpha rendering."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from PIL import Image, ImageColor, ImageDraw

from .common import canonical_text
from .fonts import Face, FontManager, is_cjk_char


SOFT_CJK = set("的了和与及或在为中后前将对由从并而则且乃之其于以把被给让使向着过地得")
HARD_PUNCT = set("，。；：、！？）》】」』〕〉…—－,.;:!?)]}")
OPEN_PUNCT = set("（《【「『〔〈([{")
CLOSING_PUNCT = HARD_PUNCT | set('"\u201d\u2019')


def parse_color(value: Any, default: tuple[int, int, int] = (20, 24, 31)) -> tuple[int, int, int]:
    if value is None or value == "auto" or value == "":
        return default
    if isinstance(value, (tuple, list)) and len(value) >= 3:
        return tuple(max(0, min(255, int(round(float(x))))) for x in value[:3])  # type: ignore[return-value]
    text = str(value).strip()
    try:
        rgb = ImageColor.getrgb(text)
        return tuple(rgb[:3])  # type: ignore[return-value]
    except Exception as exc:
        raise ValueError(f"invalid RGB/hex color {value!r}") from exc


@dataclass
class LayoutResult:
    fit: bool
    image: Image.Image
    width: int
    height: int
    font_size: int
    lines: list[str]
    line_ink_heights: list[int]
    line_widths: list[int]
    line_gap_px: int
    fonts: list[dict[str, Any]] = field(default_factory=list)
    font_files: list[str] = field(default_factory=list)
    requested_px: int = 0
    accepted_px: int | None = None
    tried_px: list[int] = field(default_factory=list)
    overflow_width: bool = False
    overflow_height: bool = False
    content_ok: bool = False
    max_lines: int = 1
    align: str = "center"
    natural_breaks: bool = True


class TextLayoutEngine:
    def __init__(self, manager: FontManager) -> None:
        self.fm = manager

    @staticmethod
    def _segments(text: str) -> list[str]:
        units: list[str] = []
        buf = ""

        def flush() -> None:
            nonlocal buf
            if buf:
                units.append(buf)
                buf = ""

        for ch in text:
            if ch.isspace():
                flush()
                if units and units[-1].isspace():
                    units[-1] += " "
                else:
                    units.append(" ")
            elif is_cjk_char(ch):
                flush()
                if ch in CLOSING_PUNCT and units and not units[-1].isspace():
                    units[-1] += ch
                elif units and len(units[-1]) >= 1 and all(c in OPEN_PUNCT for c in units[-1]):
                    units[-1] += ch
                else:
                    units.append(ch)
            else:
                buf += ch
        flush()
        return units

    @staticmethod
    def _break_allowed(units: list[str], left: int, right: int) -> bool:
        a, b = units[left], units[right]
        if a.isspace() or b.isspace():
            return True
        if is_cjk_char(a[-1]) or is_cjk_char(b[0]):
            if b[0] in CLOSING_PUNCT or a[-1] in OPEN_PUNCT:
                return False
            return True
        return False

    def _render_line(
        self,
        text: str,
        size: int,
        color: tuple[int, int, int],
        role: str,
        bold: bool,
        italic: bool,
        explicit: Face | None,
        explicit_cjk: Face | None,
    ) -> tuple[Image.Image, int, list[Face]]:
        if not text:
            raise ValueError("empty visible line")
        chars: list[tuple[str, Face]] = []
        for ch in text:
            face = self.fm.choose(ch, role, bold, italic, explicit, explicit_cjk)
            chars.append((ch, face))
        runs: list[tuple[str, Face]] = []
        for ch, face in chars:
            if runs and runs[-1][1] == face:
                runs[-1] = (runs[-1][0] + ch, face)
            else:
                runs.append((ch, face))
        faces: list[Face] = []
        for _, face in runs:
            if face not in faces:
                faces.append(face)
        metrics = [self.fm.font(face, size).getmetrics() for _, face in runs]
        ascent = max(a for a, _ in metrics)
        descent = max(d for _, d in metrics)
        margin = max(4, int(math.ceil(size * 0.22)))
        total_adv = sum(float(self.fm.font(face, size).getlength(run)) for run, face in runs)
        raw_w = max(8, int(math.ceil(total_adv)) + 2 * margin + 2)
        raw_h = max(8, ascent + descent + 2 * margin + 2)
        canvas = Image.new("RGBA", (raw_w, raw_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        x = float(margin)
        baseline = float(margin + ascent)
        for run, face in runs:
            f = self.fm.font(face, size)
            try:
                draw.text((x, baseline), run, font=f, fill=(color[0], color[1], color[2], 255), anchor="ls")
            except Exception:
                # Rare bitmap-only faces do not support anchors; fall back to top-left.
                top = baseline - ascent
                draw.text((x, top), run, font=f, fill=(color[0], color[1], color[2], 255))
            x += float(f.getlength(run))
        bbox = canvas.getchannel("A").getbbox()
        if bbox is None:
            raise ValueError(f"text {text!r} rendered no visible ink")
        cropped = canvas.crop(bbox)
        return cropped, int(round(total_adv)), faces

    @staticmethod
    def _line_break_penalty(text: str) -> float:
        if not text:
            return 0.0
        ch = text[-1]
        if ch.isspace() or ch in HARD_PUNCT:
            return 0.0
        if ch in SOFT_CJK:
            return 15.0
        if is_cjk_char(ch):
            return 1400.0
        return 5.0

    @staticmethod
    def _split_fixed(text: str, forced_lines: Any) -> tuple[list[str], bool]:
        if forced_lines is not None:
            if isinstance(forced_lines, str):
                arr = forced_lines.splitlines()
            elif isinstance(forced_lines, list):
                arr = [str(x) for x in forced_lines]
            else:
                arr = []
            return arr, True
        if "\n" in text or "\r" in text:
            return text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), True
        return [text], False

    def _wrap_paragraph(
        self,
        text: str,
        size: int,
        role: str,
        bold: bool,
        italic: bool,
        explicit: Face | None,
        explicit_cjk: Face | None,
        max_width: int,
        max_lines: int,
    ) -> tuple[list[str], float] | None:
        units = self._segments(text)
        if not units:
            return [""], 0.0
        widths: dict[str, float] = {}
        for unit in set(units):
            widths[unit] = sum(
                float(self.fm.font(self.fm.choose(ch, role, bold, italic, explicit, explicit_cjk), size).getlength(ch))
                for ch in unit
            )
        n = len(units)
        # State at boundary i with k used lines: (cost, raggedness, lines).
        states: dict[tuple[int, int], tuple[float, float, list[str]]] = {(0, 0): (0.0, 0.0, [])}
        for k in range(max_lines):
            snapshot = [(pos, data) for (pos, used), data in list(states.items()) if used == k]
            for pos, (cost, rag, lines) in snapshot:
                start = pos
                while start < n and units[start].isspace():
                    start += 1
                if start >= n:
                    continue
                width = 0.0
                parts: list[str] = []
                for end in range(start, n):
                    unit = units[end]
                    width += widths[unit]
                    parts.append(unit)
                    raw = "".join(parts).rstrip()
                    if not raw:
                        continue
                    # Measurement is advance width; a small overhang allowance is applied at final fit.
                    if width > max_width + 0.01:
                        break
                    boundary_ok = end == n - 1 or self._break_allowed(units, end, end + 1)
                    if not boundary_ok:
                        continue
                    next_pos = end + 1
                    new_cost = cost
                    new_rag = rag
                    remaining = max(1.0, max_width - width)
                    if end < n - 1:
                        word_ok = units[end + 1].isspace()
                        if word_ok:
                            break_pen = 0.0
                        else:
                            break_pen = self._line_break_penalty(raw) * max(1.0, size / 28.0) ** 2
                        # Strongly prefer balanced lines; sum of squared slack is the classical measure.
                        new_cost += (remaining / max(1.0, max_width)) ** 2 * 1000.0 + break_pen
                    else:
                        new_cost += (remaining / max(1.0, max_width)) ** 2 * 600.0
                    new_rag += (remaining / max(1.0, max_width)) ** 2
                    key = (next_pos, k + 1)
                    old = states.get(key)
                    if old is None or (new_cost, new_rag) < (old[0], old[1]):
                        states[key] = (new_cost, new_rag, lines + [raw])
                # Also allow a single very long word to be split only at existing punctuation/hyphens.
                if not parts:
                    unit = units[start]
                    if len(unit) > 3 and any(c in "-/\u2010\u2011\u2013/" for c in unit):
                        chunks = [x for x in re.split(r"(?<=[-/\u2010\u2011\u2013])", unit) if x]
                        if len(chunks) > 1:
                            # This rare fallback is handled by recursive tokenization in caller.
                            continue
        finals: list[tuple[tuple[int, int], tuple[float, float, list[str]]]] = []
        for (pos, used), data in states.items():
            if pos == n:
                finals.append(((pos, used), data))
        if not finals:
            return None
        best = min(finals, key=lambda item: (item[0][1], item[1][0], item[1][1]))
        return best[1][2], best[1][0]

    def _make_layout(
        self,
        text: str,
        forced_lines: Any,
        size: int,
        color: tuple[int, int, int],
        role: str,
        bold: bool,
        italic: bool,
        explicit: Face | None,
        explicit_cjk: Face | None,
        max_width: int,
        max_height: int,
        max_lines: int,
        gap_ratio: float,
        gap_px: int | None,
        align: str,
    ) -> LayoutResult:
        fixed, is_fixed = self._split_fixed(text, forced_lines)
        lines: list[str] = []
        if is_fixed:
            lines = fixed
            if len(lines) > max_lines or any(x == "" for x in lines):
                return LayoutResult(False, Image.new("RGBA", (1, 1)), 1, 1, size, lines, [], [], 0,
                                    requested_px=size, tried_px=[size], max_lines=max_lines, align=align,
                                    content_ok=False)
        else:
            paragraphs = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            remaining_lines = max_lines
            for pidx, paragraph in enumerate(paragraphs):
                allowance = remaining_lines - (len(paragraphs) - pidx - 1)
                wrapped = self._wrap_paragraph(paragraph, size, role, bold, italic, explicit, explicit_cjk, max_width, max(1, allowance))
                if wrapped is None:
                    return LayoutResult(False, Image.new("RGBA", (1, 1)), 1, 1, size, [], [], [], 0,
                                        requested_px=size, tried_px=[size], max_lines=max_lines, align=align,
                                        overflow_width=True, content_ok=False)
                lines.extend(wrapped[0])
                remaining_lines -= len(wrapped[0])
        # Empty text is valid only for deletions, which do not call the layout engine.
        natural_breaks = True
        if not is_fixed:
            for left, right in zip(lines, lines[1:]):
                a = left.rstrip()[-1:]
                b = right.lstrip()[:1]
                # A break between two content Han characters is a last resort;
                # punctuation and function-character boundaries read better.
                if a and b and is_cjk_char(a) and is_cjk_char(b):
                    if a not in HARD_PUNCT and a not in SOFT_CJK and b not in CLOSING_PUNCT:
                        natural_breaks = False
                        break
        if not lines or any(line == "" for line in lines):
            return LayoutResult(False, Image.new("RGBA", (1, 1)), 1, 1, size, lines, [], [], 0,
                                requested_px=size, tried_px=[size], max_lines=max_lines, align=align,
                                content_ok=False)
        images: list[Image.Image] = []
        advances: list[int] = []
        all_faces: list[Face] = []
        try:
            for line in lines:
                im, adv, faces = self._render_line(line, size, color, role, bold, italic, explicit, explicit_cjk)
                images.append(im)
                advances.append(adv)
                for face in faces:
                    if face not in all_faces:
                        all_faces.append(face)
        except Exception:
            return LayoutResult(False, Image.new("RGBA", (1, 1)), 1, 1, size, lines, [], [], 0,
                                requested_px=size, tried_px=[size], max_lines=max_lines, align=align,
                                content_ok=False)
        widths = [im.width for im in images]
        heights = [im.height for im in images]
        gap = int(gap_px) if gap_px is not None else max(0, int(round(size * gap_ratio)))
        final_w = max(widths) if widths else 0
        final_h = sum(heights) + gap * max(0, len(heights) - 1)
        overflow_w = final_w > max_width
        overflow_h = final_h > max_height
        content_ok = canonical_text(text, lines)
        if overflow_w or overflow_h or not content_ok:
            return LayoutResult(False, Image.new("RGBA", (max(1, final_w), max(1, final_h))), final_w, final_h, size,
                                lines, heights, widths, gap, requested_px=size, tried_px=[size], max_lines=max_lines,
                                align=align, overflow_width=overflow_w, overflow_height=overflow_h, content_ok=content_ok)
        layer = Image.new("RGBA", (final_w, final_h), (0, 0, 0, 0))
        y = 0
        for im, line_w, line_h in zip(images, widths, heights):
            if align == "left":
                x = 0
            elif align == "right":
                x = final_w - line_w
            else:
                x = (final_w - line_w) // 2
            layer.alpha_composite(im, (x, y))
            y += line_h + gap
        fonts = [{"family": f.family, "style": f.style, "font": f.label, "file": f.path, "index": f.index} for f in all_faces]
        files: list[str] = []
        for f in all_faces:
            if f.path not in files:
                files.append(f.path)
        return LayoutResult(True, layer, final_w, final_h, size, lines, heights, widths, gap, fonts=fonts,
                            font_files=files, requested_px=size, accepted_px=size, tried_px=[size],
                            max_lines=max_lines, align=align, content_ok=content_ok,
                            natural_breaks=natural_breaks)

    def fit(
        self,
        *,
        text: str,
        requested_px: int,
        min_px: int,
        max_width: int,
        max_height: int,
        max_lines: int,
        color: tuple[int, int, int],
        role: str = "sans",
        bold: bool = False,
        italic: bool = False,
        explicit: Face | None = None,
        explicit_cjk: Face | None = None,
        forced_lines: Any = None,
        gap_ratio: float = 0.20,
        gap_px: int | None = None,
        align: str = "center",
    ) -> LayoutResult:
        requested_px = max(4, int(requested_px))
        min_px = max(4, min(int(min_px), requested_px))
        tried: list[int] = []
        last_diag: LayoutResult | None = None
        first_fit: LayoutResult | None = None
        # A few percent smaller is preferable to splitting a Chinese word when
        # no punctuation boundary fits at the requested size.
        natural_floor = max(min_px, int(math.floor(requested_px * 0.84)) - 1)
        for size in range(requested_px, min_px - 1, -1):
            tried.append(size)
            res = self._make_layout(text, forced_lines, size, color, role, bold, italic, explicit, explicit_cjk,
                                    max_width, max_height, max_lines, gap_ratio, gap_px, align)
            res.requested_px = requested_px
            res.tried_px = list(tried)
            if res.fit:
                res.accepted_px = size
                if res.natural_breaks:
                    return res
                if first_fit is None:
                    first_fit = res
                if size <= natural_floor:
                    first_fit.tried_px = list(tried)
                    return first_fit
            last_diag = res
        if first_fit is not None:
            first_fit.tried_px = list(tried)
            return first_fit
        if last_diag is not None:
            last_diag.requested_px = requested_px
            last_diag.accepted_px = None
            last_diag.tried_px = list(tried)
            last_diag.fit = False
            return last_diag
        return LayoutResult(False, Image.new("RGBA", (1, 1)), 1, 1, min_px, [], [], [], 0,
                            requested_px=requested_px, accepted_px=None, tried_px=tried, max_lines=max_lines,
                            align=align, content_ok=False, overflow_width=True, overflow_height=True)
