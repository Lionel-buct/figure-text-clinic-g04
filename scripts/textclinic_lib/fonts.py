"""Cross-platform font discovery, role matching, and per-glyph fallback."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from PIL import ImageFont


@dataclass(frozen=True)
class Face:
    path: str
    index: int
    family: str
    style: str
    role_hint: str = ""

    @property
    def label(self) -> str:
        return f"{self.family} {self.style}".strip()


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _style_flags(text: str) -> tuple[bool, bool]:
    low = text.lower()
    bold = bool(re.search(r"\b(bold|semibold|demibold|extrabold|heavy|black)\b", low))
    bold = bold or any(x in low for x in ("bold", "semibold", "demibold", "extrabold"))
    italic = any(x in low for x in ("italic", "oblique"))
    return bold, italic


def is_cjk_char(ch: str) -> bool:
    o = ord(ch)
    return (
        0x2E80 <= o <= 0x9FFF
        or 0xF900 <= o <= 0xFAFF
        or 0xFF00 <= o <= 0xFFEF
        or 0x20000 <= o <= 0x2FA1F
        or 0x3040 <= o <= 0x30FF
        or 0xAC00 <= o <= 0xD7AF
    )


def _default_dirs() -> list[Path]:
    dirs: list[Path] = []
    env = os.environ.get("TEXTSURGEON_FONT_DIRS") or os.environ.get("FIGFIX_FONT_DIRS")
    if env:
        dirs.extend(Path(p) for p in env.split(os.pathsep) if p)
    win = os.environ.get("WINDIR")
    if win:
        dirs.append(Path(win) / "Fonts")
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "Microsoft" / "Windows" / "Fonts")
    home = Path.home()
    dirs.extend([
        home / "Library" / "Fonts",
        home / ".local" / "share" / "fonts",
        home / ".fonts",
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
    ])
    # Preserve order while removing duplicates.
    seen: set[str] = set()
    out: list[Path] = []
    for p in dirs:
        key = str(p).lower()
        if key not in seen and p.is_dir():
            seen.add(key)
            out.append(p)
    return out


ROLE_PREFERENCES: dict[str, list[str]] = {
    "sans": [
        "arial", "liberationsans", "dejavusans", "notosans", "helvetica",
        "segoeui", "roboto", "ubuntu", "freesans", "lato", "opensans",
        "carlito", "verdana", "tahoma",
    ],
    "serif": [
        "timesnewroman", "liberationserif", "dejavuserif", "notoserif",
        "georgia", "cambria", "stix", "freeserif", "garamond", "tinos",
    ],
    "mono": [
        "consolas", "liberationmono", "dejavusansmono", "notosansmono",
        "couriernew", "ubuntuMono", "freemono", "cascadia",
    ],
    "cjk_sans": [
        "notosanscjksc", "notosanssc", "notosanscjk", "sourcehansanssc",
        "sourcehansans", "microsoftyahei", "msyh", "wenquanyizenhei",
        "wenquanyimicrohei", "simhei", "dengxian", "pingfangsc", "heitisc",
        "fangsong", "kaiti", "simsun", "notoserifcjk", "sourcehanserif",
        "songti", "ariblk", "arialunicodems",
    ],
    "cjk_serif": [
        "notoserifcjksc", "notoserifsc", "sourcehanserifsc",
        "sourcehanserif", "simsun", "songti", "fangsong", "stsong",
        "notosanscjksc", "sourcehansanssc", "microsoftyahei",
    ],
    "symbol": [
        "dejavusans", "notosansmath", "stix", "cambriamath",
        "segoeuisymbol", "symbola", "notosanssymbols", "dejavuserif",
        "freeserif", "symbol",
    ],
}

EXCLUDED_PRIMARY = (
    "wingding", "webding", "marlett", "segmdl", "seguiemj", "emoji",
    "mtextra", "symbola", "notosanssymbols", "holomdl", "lmroman",
)


class FontManager:
    def __init__(self, extra_dirs: Iterable[str | os.PathLike[str]] = ()) -> None:
        dirs = [Path(x) for x in extra_dirs] + _default_dirs()
        self.faces: list[Face] = []
        self._file_faces: dict[str, list[Face]] = {}
        self._discover(dirs)
        self._font_cache: dict[tuple[str, int, int], ImageFont.FreeTypeFont] = {}
        self._coverage_cache: dict[tuple[str, int, str], bool] = {}
        self._choice_cache: dict[tuple[str, bool, bool, str], Face] = {}
        self._missing_probe = "\U000f0000"
        self._unassigned_probe = "\u0378"
        if not self.faces:
            raise RuntimeError("no usable TrueType/OpenType fonts found; set TEXTSURGEON_FONT_DIRS")

    def _faces_from_path(self, path: Path) -> list[Face]:
        key = str(path).lower()
        if key in self._file_faces:
            return self._file_faces[key]
        found: list[Face] = []
        ext = path.suffix.lower()
        indices = range(0, 16) if ext == ".ttc" else range(0, 1)
        misses = 0
        for index in indices:
            try:
                f = ImageFont.truetype(str(path), size=24, index=index)
                fam, sty = f.getname()
                found.append(Face(str(path), index, fam or path.stem, sty or ""))
                misses = 0
            except Exception:
                if ext != ".ttc" or index >= 1:
                    misses += 1
                    if misses >= 3:
                        break
        self._file_faces[key] = found
        return found

    def _discover(self, dirs: Iterable[Path]) -> None:
        seen: set[str] = set()
        for root in dirs:
            if not root.is_dir():
                continue
            for base, dirs_here, files in os.walk(root):
                dirs_here[:] = [d for d in dirs_here if not d.startswith(".git")]
                for name in files:
                    if Path(name).suffix.lower() not in {".ttf", ".otf", ".ttc"}:
                        continue
                    p = (Path(base) / name).resolve()
                    key = str(p).lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    self.faces.extend(self._faces_from_path(p))

    def font(self, face: Face, size: int) -> ImageFont.FreeTypeFont:
        key = (face.path, face.index, int(size))
        cached = self._font_cache.get(key)
        if cached is None:
            cached = ImageFont.truetype(face.path, size=int(size), index=face.index)
            self._font_cache[key] = cached
        return cached

    def _role_score(self, face: Face, role: str, bold: bool, italic: bool) -> float:
        fam = _norm(face.family)
        sty = _norm(face.style)
        base = _norm(Path(face.path).stem)
        joined_family = fam + sty
        prefs = ROLE_PREFERENCES.get(role, ROLE_PREFERENCES["sans"])
        best = -10000.0
        for i, pref in enumerate(prefs):
            p = _norm(pref)
            weight = 1300 - i * 35
            if fam == p:
                best = max(best, weight + 45)
            elif fam.startswith(p) or p in joined_family:
                best = max(best, weight)
            elif p in base:
                best = max(best, weight - 12)
        actual_bold, actual_italic = _style_flags(face.style + " " + face.family + " " + Path(face.path).stem)
        if role in {"sans", "serif", "mono", "cjk_sans", "cjk_serif"}:
            if bold:
                best += 75 if actual_bold else -85
            else:
                best += 30 if not actual_bold else -100
            if role in {"sans", "serif", "mono"}:
                if italic:
                    best += 70 if actual_italic else -90
                else:
                    best += 25 if not actual_italic else -100
        # Avoid decorative faces unless explicitly requested as a file.
        low = (face.family + " " + Path(face.path).stem).lower()
        if role in {"sans", "serif", "mono"} and any(x in low for x in EXCLUDED_PRIMARY):
            best -= 1700
        # Slight preference for regular weight names over condensed variants.
        if any(x in sty for x in ("thin", "extralight", "ultralight")):
            best -= 190
        elif "light" in sty:
            best -= 90
        if not bold and any(x in sty for x in ("condensed", "narrow")):
            best -= 30
        return best

    def candidates(self, role: str = "sans", bold: bool = False, italic: bool = False, cjk: bool = False) -> list[Face]:
        if cjk:
            primary_role = "cjk_serif" if role == "serif" else "cjk_sans"
        else:
            primary_role = role if role in {"sans", "serif", "mono"} else "sans"
        return sorted(
            self.faces,
            key=lambda f: (-self._role_score(f, primary_role, bold, italic), f.path.lower(), f.index),
        )

    def primary(self, role: str = "sans", bold: bool = False, italic: bool = False, cjk: bool = False) -> Face:
        return self.candidates(role, bold, italic, cjk)[0]

    def face_from_file(self, path: str, role: str = "sans", bold: bool = False, italic: bool = False, cjk: bool = False) -> Face | None:
        p = Path(path).expanduser()
        if not p.is_file():
            return None
        faces = self._faces_from_path(p.resolve())
        if not faces:
            return None
        return sorted(faces, key=lambda f: -self._role_score(f, role if not cjk else ("cjk_serif" if role == "serif" else "cjk_sans"), bold, italic))[0]

    def covers(self, face: Face, ch: str) -> bool:
        if ch.isspace() or ord(ch) in {0x200B, 0x200C, 0x200D, 0xFE0E, 0xFE0F}:
            return True
        key = (face.path, face.index, ch)
        cached = self._coverage_cache.get(key)
        if cached is not None:
            return cached
        try:
            f = self.font(face, 32)
            mask = f.getmask(ch)
            raw = bytes(mask)
            miss1 = bytes(f.getmask(self._missing_probe))
            miss2 = bytes(f.getmask(self._unassigned_probe))
            nonempty = mask.getbbox() is not None or f.getlength(ch) > 0
            ok = nonempty and raw != miss1 and raw != miss2
        except Exception:
            ok = False
        self._coverage_cache[key] = ok
        return ok

    def choose(
        self,
        ch: str,
        role: str = "sans",
        bold: bool = False,
        italic: bool = False,
        explicit: Face | None = None,
        explicit_cjk: Face | None = None,
    ) -> Face:
        role = role if role in {"sans", "serif", "mono"} else "sans"
        if ch.isspace() or ord(ch) in {0x200B, 0x200C, 0x200D, 0xFE0E, 0xFE0F}:
            return explicit or explicit_cjk or self.primary(role, bold, italic, is_cjk_char(ch))
        key = (role, bool(bold), bool(italic), ch, explicit.path if explicit else "", explicit.index if explicit else -1, explicit_cjk.path if explicit_cjk else "", explicit_cjk.index if explicit_cjk else -1)
        cached = self._choice_cache.get(key)
        if cached is not None:
            return cached
        cjk = is_cjk_char(ch)
        order: list[Face] = []
        for preferred in ((explicit_cjk if cjk else explicit), explicit, explicit_cjk):
            if preferred is not None and preferred not in order:
                order.append(preferred)
        if cjk:
            order.extend(self.candidates(role, bold, italic, cjk=True))
        order.extend(self.candidates(role, bold, italic, cjk=False))
        order.extend(self.candidates("symbol", bold, italic, cjk=False))
        seen: set[tuple[str, int]] = set()
        for face in order:
            ident = (face.path, face.index)
            if ident in seen:
                continue
            seen.add(ident)
            if self.covers(face, ch):
                self._choice_cache[key] = face
                return face
        raise RuntimeError(f"no installed font covers U+{ord(ch):04X} {ch!r}")

    def describe(self, limit: int = 16) -> dict:
        out = {}
        for role, bold, italic, cjk in [
            ("sans", False, False, False), ("sans", True, False, False),
            ("serif", False, False, False), ("mono", False, False, False),
            ("sans", False, False, True), ("sans", True, False, True),
        ]:
            key = f"{role}{'_bold' if bold else ''}{'_italic' if italic else ''}{'_cjk' if cjk else ''}"
            out[key] = [
                {"font": f.label, "file": f.path, "index": f.index}
                for f in self.candidates(role, bold, italic, cjk)[:limit]
            ]
        return {"count": len(self.faces), "roles": out}
