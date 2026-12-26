"""Forge caption looks for reels: word-timed cues, line layout and highlights.

The looks come from ``subtitle-presets.js`` shared with the web subtitle editor,
so a preset means the same thing in both. A cue is built from transcript words:
it ends at a pause, at the duration or word limit, and is wrapped into at most
``max_lines`` lines, shorter on top. Highlight modes dress the active word:
``word`` colours it, ``fill`` colours everything spoken so far, ``reveal``
types the cue out, ``pop`` scales the word in, ``karaoke`` sweeps it with \\kf.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any

from studio.core.ass_utils import ass_color as _ass_color
from studio.core.ass_utils import ass_time as _clock

PLAY_RES = (1080, 1920)
REFERENCE_FONT_SIZE = 96

# Family names of the packaged fonts (fc-scan) and their average glyph width
# per pixel of font size, for a font-aware characters-per-line estimate.
FONTS = {
    "assets/fonts/MontserratBlack.ttf": ("Montserrat Black", 0.72),
    "assets/fonts/OswaldBold.ttf": ("Oswald Bold", 0.5),
    "assets/fonts/PressStart2P-Regular.ttf": ("Press Start 2P", 1.0),
    "assets/fonts/RubikMonoOne-Regular.ttf": ("Rubik Mono One", 0.95),
    "assets/fonts/RussoOne-Regular.ttf": ("Russo One", 0.62),
    "assets/fonts/UnboundedBlack.ttf": ("Unbounded Black", 0.8),
}
HIGHLIGHTS = {"none", "word", "fill", "reveal", "pop", "karaoke"}
CASES = {"none", "upper", "lower", "title"}
PUNCTUATION = {"keep", "periods", "all"}
CENSOR_STYLES = {"middle", "first", "whole"}


@lru_cache(maxsize=1)
def load_presets() -> dict[str, Any]:
    """``{"lookDefaults", "presets", ...}`` from the editor's generated presets file."""
    text = (files("studio.resources") / "subtitle_editor" / "assets" /
            "subtitle-presets.js").read_text(encoding="utf-8")
    value, _end = json.JSONDecoder().raw_decode(text[text.index("{"):])
    if not isinstance(value, dict) or "presets" not in value:
        raise ValueError("subtitle-presets.js has no presets")
    return value


def preset_names() -> list[str]:
    return sorted(load_presets()["presets"])


@dataclass(frozen=True, slots=True)
class CaptionOptions:
    preset: str = "forge"
    highlight: str = "none"
    text_case: str = "none"
    punctuation: str = "keep"
    max_words: int = 0
    max_chars: int = 0
    max_lines: int = 2
    width_ratio: float = 0.74
    font_size: int = REFERENCE_FONT_SIZE
    highlight_color: str = ""
    pause_split_s: float = 0.5
    max_duration_s: float = 7.0
    min_duration_s: float = 0.0
    min_gap_s: float = 0.15
    fade_in_s: float = 0.12
    fade_out_s: float = 0.08
    fade_min_gap_s: float = 0.3
    blur: float = 0.0
    censor: tuple[str, ...] = ()
    censor_style: str = "middle"
    # A change of speaker starts a new cue; colours go to speakers in order.
    split_on_speaker: bool = True
    speaker_colors: tuple[str, ...] = ()
    # "style" keeps the look's row; top/center/bottom move it. The offset is a
    # share of the frame height pushed away from the anchored edge.
    vertical_align: str = "style"
    vertical_offset: float = 0.0
    emojis: bool = False
    look: dict[str, Any] = field(default_factory=dict)
    # Looks are designed for 9:16; a landscape reel scales them by its height.
    play_res: tuple[int, int] = PLAY_RES

    @property
    def scale(self) -> float:
        return self.font_size / REFERENCE_FONT_SIZE * self.play_res[1] / PLAY_RES[1]

    @classmethod
    def from_settings(cls, reels: dict[str, Any]) -> CaptionOptions:
        """Preset render defaults, overridden by explicitly set reels.caption_* keys."""
        data = load_presets()
        name = str(reels.get("caption_preset") or "forge")
        if name not in data["presets"]:
            raise ValueError(f"unknown caption preset: {name}")
        preset = data["presets"][name]
        render = preset.get("render", {})

        def chosen(key: str, render_key: str, default: object, unset: object = "") -> Any:
            value = reels.get(key, unset)
            return render.get(render_key, default) if value == unset else value

        return cls(
            preset=name,
            highlight=str(chosen("caption_highlight", "highlight", "none")),
            text_case=str(chosen("caption_case", "text_case", "none")),
            punctuation=str(chosen("caption_punctuation", "strip_punctuation", "keep")),
            max_words=int(chosen("caption_max_words", "max_words_per_cue", 0, -1)),
            max_chars=int(reels.get("caption_max_chars", 0)),
            max_lines=int(chosen("caption_max_lines", "max_lines", 2, 0)),
            width_ratio=float(reels.get("caption_width_ratio", 0.74)),
            font_size=int(reels.get("caption_font_size", REFERENCE_FONT_SIZE)),
            highlight_color=str(reels.get("caption_highlight_color", "")),
            pause_split_s=float(reels.get("caption_pause_split_s", 0.5)),
            max_duration_s=float(reels.get("caption_max_duration_s", 7.0)),
            min_duration_s=float(render.get("min_duration_s", 0.0)),
            min_gap_s=float(reels.get("caption_min_gap_s", 0.15)),
            fade_in_s=float(render.get("fade_in_duration", 0.12)),
            fade_out_s=float(render.get("fade_out_duration", 0.08)),
            fade_min_gap_s=float(reels.get("caption_fade_min_gap_s", 0.3)),
            blur=float(render.get("blur", 0.0)),
            censor=tuple(str(item) for item in reels.get("caption_censor", [])),
            censor_style=str(reels.get("caption_censor_style", "middle")),
            split_on_speaker=bool(reels.get("caption_split_on_speaker", True)),
            speaker_colors=tuple(str(item) for item in reels.get("caption_speaker_colors", [])),
            vertical_align=str(reels.get("caption_vertical_align", "style")),
            vertical_offset=float(reels.get("caption_vertical_offset", 0.0)),
            emojis=bool(reels.get("caption_emojis", False)),
            look={**data["lookDefaults"], **preset.get("look", {})},
        )

    @classmethod
    def from_ass_file(
        cls,
        path: Path,
        reels: dict[str, Any],
        *,
        play_res: tuple[int, int] = PLAY_RES,
    ) -> CaptionOptions:
        """Build caption options with styles imported from a user-exported ``.ass`` file."""
        base = cls.from_settings(reels)
        parsed_look, _source_res = parse_ass_style(path)
        merged_look = {**base.look, **parsed_look}
        # Respect explicit font size override only if the caller changed it from default;
        # otherwise keep the ASS file's Fontsize verbatim.
        font_size = base.font_size if base.font_size > 0 else REFERENCE_FONT_SIZE
        return cls(
            preset="custom_ass",
            highlight=base.highlight,
            text_case=base.text_case,
            punctuation=base.punctuation,
            max_words=base.max_words,
            max_chars=base.max_chars,
            max_lines=base.max_lines,
            width_ratio=base.width_ratio,
            font_size=font_size,
            highlight_color=base.highlight_color,
            pause_split_s=base.pause_split_s,
            max_duration_s=base.max_duration_s,
            min_duration_s=base.min_duration_s,
            min_gap_s=base.min_gap_s,
            fade_in_s=base.fade_in_s,
            fade_out_s=base.fade_out_s,
            fade_min_gap_s=base.fade_min_gap_s,
            blur=base.blur,
            censor=base.censor,
            censor_style=base.censor_style,
            split_on_speaker=base.split_on_speaker,
            speaker_colors=base.speaker_colors,
            vertical_align=base.vertical_align,
            vertical_offset=base.vertical_offset,
            look=merged_look,
            play_res=play_res,
        )


def resolve_caption_ass_style(
    raw: str, work_dir: Path, source_dir: Path | None = None
) -> Path | None:
    """Resolve ``reels.caption_ass_style`` against ``work_dir`` or ``source_dir``."""
    text = raw.strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    if candidate.is_absolute():
        return candidate if candidate.is_file() else None
    for base in (work_dir, source_dir):
        if base is None:
            continue
        joined = base / candidate
        if joined.is_file():
            return joined
    return None


def _parse_ass_color(raw: str) -> tuple[str, float]:
    """Parse an ASS ``&HAABBGGRR`` (or ``&HBBGGRR``) colour into ``(#RRGGBB, opacity)``."""
    cleaned = raw.strip().lstrip("&").rstrip("&")
    if cleaned.lower().startswith("h"):
        cleaned = cleaned[1:]
    if not re.fullmatch(r"[0-9a-fA-F]{6,8}", cleaned):
        return "#FFFFFF", 1.0
    if len(cleaned) == 8:
        aa = int(cleaned[0:2], 16)
        bb, gg, rr = cleaned[2:4], cleaned[4:6], cleaned[6:8]
        opacity = max(0.0, min(1.0, round(1.0 - aa / 255.0, 4)))
    else:
        bb, gg, rr = cleaned[0:2], cleaned[2:4], cleaned[4:6]
        opacity = 1.0
    return f"#{rr.upper()}{gg.upper()}{bb.upper()}", opacity


def _font_family_from_ttf(path: Path) -> str | None:
    """Read a font's family name via fontTools when available."""
    try:
        from fontTools.ttLib import TTFont  # type: ignore[import-not-found]

        font = TTFont(str(path), lazy=True)
        name_table = font["name"]
        for name_id in (16, 1):
            rec = name_table.getDebugName(name_id)
            if rec:
                return str(rec).strip()
    except Exception:
        return None
    return None


def _match_packaged_font(font_name: str) -> tuple[str, str] | None:
    """Match an ASS Fontname (stem or family) to a packaged font path and family."""
    target = re.sub(r"[\s_-]+", "", font_name.strip().lower())
    if not target:
        return None
    for rel_path, (family, _ratio) in FONTS.items():
        stem = Path(rel_path).stem
        if re.sub(r"[\s_-]+", "", stem.lower()) == target:
            return rel_path, family
        if re.sub(r"[\s_-]+", "", family.lower()) == target:
            return rel_path, family
        # Check fontTools metadata on packaged TTF if present.
        try:
            res_rel = rel_path.removeprefix("assets/")
            ttf = files("studio.resources").joinpath(*res_rel.split("/"))
            if ttf.is_file():
                meta = _font_family_from_ttf(Path(str(ttf)))
                if meta and re.sub(r"[\s_-]+", "", meta.lower()) == target:
                    return rel_path, family
        except Exception:
            continue
    return None


def _ass_bool(raw: str) -> bool:
    try:
        return int(raw.strip()) != 0
    except ValueError:
        return False


def _ass_float(raw: str, default: float = 0.0) -> float:
    try:
        return float(raw.strip())
    except ValueError:
        return default


def parse_ass_style(path: Path) -> tuple[dict[str, Any], tuple[int, int]]:
    """Parse ``[Script Info]`` and ``[V4+ Styles]`` from a custom ``.ass`` file.

    Returns ``(look, source_play_res)`` where numeric sizes/margins in ``look``
    are normalized to the canonical ``PLAY_RES = (1080, 1920)`` reference height
    so ``CaptionOptions.scale`` renders consistently on both 9:16 and 16:9.
    """
    text = path.read_text(encoding="utf-8-sig")
    section = ""
    play_x, play_y = PLAY_RES
    fmt_fields: list[str] = []
    styles: dict[str, dict[str, str]] = {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if section == "script info":
            if ":" in line:
                key, value = line.split(":", 1)
                k = key.strip().lower()
                if k == "playresx":
                    play_x = max(1, int(round(_ass_float(value, PLAY_RES[0]))))
                elif k == "playresy":
                    play_y = max(1, int(round(_ass_float(value, PLAY_RES[1]))))
        elif section == "v4+ styles":
            if line.lower().startswith("format:"):
                fmt_fields = [f.strip().lower() for f in line.split(":", 1)[1].split(",")]
            elif line.lower().startswith("style:") and fmt_fields:
                values = [v.strip() for v in line.split(":", 1)[1].split(",", len(fmt_fields) - 1)]
                if len(values) != len(fmt_fields):
                    continue
                row = dict(zip(fmt_fields, values, strict=True))
                name = row.get("name", "").strip()
                if name:
                    styles[name.lower()] = row

    if "default" not in styles:
        raise ValueError(f"{path}: [V4+ Styles] has no 'Default' style")

    default = styles["default"]
    norm = PLAY_RES[1] / play_y
    font_name = default.get("fontname", "Oswald Bold").strip()
    matched = _match_packaged_font(font_name)
    primary_color, primary_op = _parse_ass_color(default.get("primarycolour", "&H00FFFFFF"))
    secondary_color, secondary_op = _parse_ass_color(default.get("secondarycolour", "&H00FFFFFF"))
    outline_color, outline_op = _parse_ass_color(default.get("outlinecolour", "&H00000000"))
    back_color, back_op = _parse_ass_color(default.get("backcolour", "&H80000000"))
    base_scale_x = _ass_float(default.get("scalex", "100"), 100.0)
    base_scale_y = _ass_float(default.get("scaley", "100"), 100.0)

    look: dict[str, Any] = {
        "fontPath": matched[0] if matched else "assets/fonts/OswaldBold.ttf",
        "customFontName": "" if matched else font_name,
        "fontSizePx": round(_ass_float(default.get("fontsize", str(REFERENCE_FONT_SIZE)),
                                       REFERENCE_FONT_SIZE) * norm),
        "primaryColor": primary_color,
        "primaryOp": primary_op,
        "secondaryColor": secondary_color,
        "secondaryOp": secondary_op,
        "outlineColor": outline_color,
        "outlineOp": outline_op,
        "backColor": back_color,
        "backOp": back_op,
        "bold": _ass_bool(default.get("bold", "0")),
        "italic": _ass_bool(default.get("italic", "0")),
        "underline": _ass_bool(default.get("underline", "0")),
        "strikeout": _ass_bool(default.get("strikeout", "0")),
        "scaleX": base_scale_x,
        "scaleY": base_scale_y,
        "spacingPx": _ass_float(default.get("spacing", "0")) * norm,
        "angle": _ass_float(default.get("angle", "0")),
        "borderStyle": int(_ass_float(default.get("borderstyle", "1"), 1)),
        "outline": _ass_float(default.get("outline", "0")) * norm,
        "shadow": _ass_float(default.get("shadow", "0")) * norm,
        "alignment": int(_ass_float(default.get("alignment", "2"), 2)),
        "marginL": round(_ass_float(default.get("marginl", "140"), 140) * norm),
        "marginR": round(_ass_float(default.get("marginr", "140"), 140) * norm),
        "marginV": round(_ass_float(default.get("marginv", "470"), 470) * norm),
        "hlEnabled": False,
    }

    if "highlight" in styles:
        hl = styles["highlight"]
        hl_color, hl_op = _parse_ass_color(hl.get("primarycolour", "&H000AD6FF"))
        hl_outline_color, hl_outline_op = _parse_ass_color(hl.get("outlinecolour", "&H00000000"))
        hl_back_color, hl_back_op = _parse_ass_color(hl.get("backcolour", "&H80000000"))
        hl_scale_x = _ass_float(hl.get("scalex", str(base_scale_x)), base_scale_x)
        hl_scale_y = _ass_float(hl.get("scaley", str(base_scale_y)), base_scale_y)
        look.update({
            "hlEnabled": True,
            "hlColor": hl_color,
            "hlOp": hl_op,
            "hlOutlineColor": hl_outline_color,
            "hlOutlineOp": hl_outline_op,
            "hlBackColor": hl_back_color,
            "hlBackOp": hl_back_op,
            "hlBorderStyle": int(_ass_float(hl.get("borderstyle", "1"), 1)),
            "hlOutline": _ass_float(hl.get("outline", "0")) * norm,
            "hlShadow": _ass_float(hl.get("shadow", "0")) * norm,
            "hlScaleX": hl_scale_x,
            "hlScaleY": hl_scale_y,
            "hlScale": hl_scale_x,
        })

    return look, (play_x, play_y)


@dataclass(frozen=True, slots=True)
class TimedWord:
    text: str
    start: float
    end: float
    speaker: str = ""


@dataclass(frozen=True, slots=True)
class CaptionCue:
    start: float
    end: float
    words: tuple[TimedWord, ...]

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words)


def _censored(word: str, patterns: tuple[str, ...], style: str) -> str:
    core = re.sub(r"[^\w]", "", word.lower())
    for pattern in patterns:
        pattern = pattern.lower().strip()
        hit = core.startswith(pattern[:-1]) if pattern.endswith("*") else core == pattern
        if pattern and hit:
            letters = [index for index, char in enumerate(word) if char.isalnum()]
            if style == "whole":
                hidden = set(letters)
            elif style == "first":
                hidden = set(letters[1:])
            else:
                hidden = set(letters[1:-1]) if len(letters) > 2 else set(letters[1:])
            return "".join("*" if index in hidden else char for index, char in enumerate(word))
    return word


def display_word(text: str, options: CaptionOptions) -> str:
    """A word as shown: censored, with the chosen case and punctuation."""
    word = _censored(text.strip(), options.censor, options.censor_style)
    if options.punctuation == "all":
        word = re.sub(r"(?<!\w)[^\w*]+|[^\w*]+(?!\w)", "", word)
    elif options.punctuation == "periods":
        word = re.sub(r"[.,;:]+$", "", word)
    if options.text_case == "upper":
        word = word.upper()
    elif options.text_case == "lower":
        word = word.lower()
    elif options.text_case == "title":
        word = "-".join(part[:1].upper() + part[1:].lower() for part in word.split("-"))
    return word


def chars_per_line(options: CaptionOptions) -> int:
    if options.max_chars > 0:
        return options.max_chars
    look = options.look
    size = look.get("fontSizePx", REFERENCE_FONT_SIZE) * options.scale
    width = FONTS.get(str(look.get("fontPath")), ("", 0.55))[1]
    usable = options.play_res[0] * options.width_ratio - 2 * float(look.get("outline", 0))
    return max(4, int(usable / (size * width)))


def build_cues(words: list[TimedWord], options: CaptionOptions) -> list[CaptionCue]:
    """Group words into readable cues and keep the timing rules between them."""
    limit = chars_per_line(options) * max(1, options.max_lines)
    shown = [TimedWord(display_word(w.text, options), w.start, w.end, w.speaker) for w in words]
    shown = [word for word in shown if word.text]
    # Whisper sometimes emits closing punctuation as its own word ("«Почему" "?»")
    # and splits hyphenated words ("кто" "-то", "карго" "-культ"); both belong to
    # the word before, never at the start of the next line or cue.
    joined: list[TimedWord] = []
    for word in shown:
        # Even across a speaker boundary: diarization cuts between words, not
        # inside "«Почему?»".
        hyphenated = word.text[:1] == "-" and word.text[1:2].isalpha()
        # A dash stands between words with spaces around it ("да — нет").
        dash = word.text.strip() in {"—", "–", "-"}
        if joined and not dash and (hyphenated or not any(ch.isalnum() for ch in word.text)):
            last = joined[-1]
            joined[-1] = TimedWord(last.text + word.text, last.start, max(last.end, word.end),
                                   last.speaker)
        else:
            joined.append(word)
    shown = joined
    groups: list[list[TimedWord]] = []
    for word in shown:
        current = groups[-1] if groups else None
        if (
            current is None
            or word.start - current[-1].end >= options.pause_split_s
            or (options.split_on_speaker and word.speaker != current[-1].speaker)
            or word.end - current[0].start > options.max_duration_s
            or 0 < options.max_words <= len(current)
            or len(" ".join(w.text for w in [*current, word])) > limit
        ):
            groups.append([word])
        else:
            current.append(word)
    cues: list[CaptionCue] = []
    for index, group in enumerate(groups):
        start, end = group[0].start, group[-1].end
        following = groups[index + 1][0].start if index + 1 < len(groups) else None
        if options.min_duration_s > 0:
            end = max(end, start + options.min_duration_s)
        if following is not None:
            end = min(end, following - options.min_gap_s)
        cue_words = list(group)
        if options.emojis and cue_words:
            from studio.stages.reel_layout import apply_caption_emoji

            full_text = " ".join(w.text for w in cue_words)
            with_emoji = apply_caption_emoji(full_text)
            if with_emoji != full_text:
                suffix = with_emoji[len(full_text):].strip()
                if suffix:
                    last = cue_words[-1]
                    cue_words[-1] = TimedWord(
                        f"{last.text} {suffix}", last.start, last.end, last.speaker
                    )
        cues.append(CaptionCue(start, max(end, start + 0.05), tuple(cue_words)))
    return cues


# Prepositions, conjunctions, and short particles that should not dangle at line end.
NO_LINE_END: frozenset[str] = frozenset({
    # Russian
    "и", "а", "но", "или", "да", "ни", "не", "же", "ли", "бы", "в", "во", "на",
    "к", "ко", "с", "со", "о", "об", "обо", "у", "за", "из", "изо", "от", "ото",
    "до", "по", "под", "подо", "при", "про", "над", "надо", "без", "безо", "для",
    "что", "чтобы", "как", "если", "когда", "где", "чем", "то", "это", "ведь",
    # English
    "a", "an", "the", "in", "on", "at", "to", "of", "for", "by", "with", "from",
    "and", "or", "but", "so", "if", "as", "is", "are", "was", "were", "be", "my",
    "your", "his", "her", "our", "its", "not", "no",
})


@lru_cache(maxsize=32)
def _load_pil_font(path: str, ass_size: float) -> Any:
    """Load a PIL font sized the way libass scales ``Fontsize`` (OS/2 winAscent+winDescent)."""
    from PIL import ImageFont  # type: ignore[import-not-found]

    em_size = max(8, round(ass_size))
    try:
        from fontTools.ttLib import TTFont  # type: ignore[import-not-found]

        face = TTFont(path, lazy=True)
        upm = int(face["head"].unitsPerEm)
        os2 = face["OS/2"] if "OS/2" in face else None
        span = (int(os2.usWinAscent) + int(os2.usWinDescent)) if os2 is not None else 0
        if span <= 0:
            hhea = face["hhea"]
            span = int(hhea.ascent) - int(hhea.descent)
        if span > 0:
            em_size = max(1, round(ass_size * upm / span))
    except Exception:
        pass
    return ImageFont.truetype(path, size=em_size)


class TextMeasurer:
    """Measures pixel width of caption text using fontTools/Pillow with libass metrics."""

    def __init__(
        self,
        font_path: str | None = None,
        font_size: float = REFERENCE_FONT_SIZE,
        *,
        scale_x: float = 100.0,
        spacing_px: float = 0.0,
    ):
        self.font_size = float(font_size)
        self.scale_x = float(scale_x)
        self.spacing_px = float(spacing_px)
        self._font_scale = (
            FONTS.get(font_path, ("", 0.55))[1] / 0.55 if font_path else 1.0
        )
        self._font: Any = None
        if font_path:
            try:
                res_rel = font_path.removeprefix("assets/")
                candidate = files("studio.resources").joinpath(*res_rel.split("/"))
                if candidate.is_file():
                    self._font = _load_pil_font(str(candidate), self.font_size)
            except Exception:
                self._font = None

    def width(self, text: str) -> float:
        base: float | None = None
        if self._font is not None:
            try:
                base = float(self._font.getlength(text))
            except Exception:
                try:
                    box = self._font.getbbox(text)
                    base = float(box[2] - box[0])
                except Exception:
                    base = None
        if base is None:
            # Proportional glyph heuristic when Pillow/font file is unavailable.
            total = 0.0
            for ch in text:
                if ch in "ilIj1.,:;!'|()[] ":
                    total += 0.30
                elif ch in "WMmwЖШЩЮФДЖжшщюф":
                    total += 0.85
                elif ch.isupper():
                    total += 0.65
                else:
                    total += 0.55
            base = total * self.font_size * self._font_scale
        tracking = max(0, len(text) - 1) * self.spacing_px
        return (base + tracking) * (self.scale_x / 100.0)

    def average_char_width(self) -> float:
        sample = "оаеитнсрвл ОАЕИТНСРВЛ etaoinsrhld"
        return max(1.0, self.width(sample) / len(sample))


def _line_break_penalty(left_word: str) -> float:
    """Penalty/bonus for breaking a line right after ``left_word``."""
    stripped = left_word.strip()
    if not stripped:
        return 0.0
    if stripped[-1] in ".!?…":
        return -45.0
    if stripped[-1] in ",;:—–":
        return -25.0
    bare = re.sub(r"[^\w]", "", stripped).lower()
    if bare in NO_LINE_END:
        return 180.0
    return 0.0


def wrap(
    texts: list[str],
    per_line: int,
    max_lines: int,
    *,
    balance: str = "bottom_heavy",
    measurer: TextMeasurer | None = None,
    max_width_px: float | None = None,
) -> set[int]:
    """Word indices that start a new line for ``max_lines`` 1..4.

    Avoids dangling prepositions/conjunctions (``NO_LINE_END``), prefers breaking
    after punctuation, and respects ``balance`` (``bottom_heavy``, ``balanced``,
    ``top_heavy``, ``greedy``).
    """
    n = len(texts)
    if max_lines < 2 or n < 2:
        return set()
    if max_width_px is not None:
        limit = float(max_width_px)
    elif measurer is None:
        limit = float(per_line)
    else:
        limit = float(per_line) * measurer.average_char_width()

    def _w(start: int, end: int) -> float:
        segment = " ".join(texts[start:end])
        return float(len(segment)) if measurer is None else measurer.width(segment)

    if _w(0, n) <= limit:
        return set()

    if balance == "greedy":
        breaks: set[int] = set()
        line_start = 0
        for idx in range(1, n):
            if _w(line_start, idx + 1) > limit and len(breaks) < max_lines - 1:
                breaks.add(idx)
                line_start = idx
        return breaks

    # Dynamic programming over (lines_used, word_index) -> (cost, prev_index).
    max_l = min(max(2, max_lines), 4, n)
    best_solution: tuple[float, set[int]] | None = None
    for target_lines in range(2, max_l + 1):
        dp: list[dict[int, tuple[float, int | None]]] = [{} for _ in range(target_lines + 1)]
        dp[0][0] = (0.0, None)
        for line_no in range(1, target_lines + 1):
            for end in range(line_no, n + 1):
                if line_no == target_lines and end != n:
                    continue
                for start in range(line_no - 1, end):
                    if start not in dp[line_no - 1]:
                        continue
                    prev_cost, _ = dp[line_no - 1][start]
                    w = _w(start, end)
                    over = max(0.0, w - limit)
                    penalty = _line_break_penalty(texts[end - 1]) if end < n else 0.0
                    # Small per-line rag penalty + balance bias.
                    cost = prev_cost + over * 100.0 + penalty
                    if end in dp[line_no] and dp[line_no][end][0] <= cost:
                        continue
                    dp[line_no][end] = (cost, start)
        if n not in dp[target_lines]:
            continue
        cuts: list[int] = []
        cursor: int | None = n
        for line_no in range(target_lines, 0, -1):
            assert cursor is not None
            prev = dp[line_no][cursor][1]
            if prev is not None and prev > 0:
                cuts.append(prev)
            cursor = prev
        cuts.reverse()
        bounds = [0, *cuts, n]
        widths = [_w(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
        spread = max(widths) - min(widths)
        order_penalty = 0.0
        for i in range(len(widths) - 1):
            if balance == "bottom_heavy" and widths[i] > widths[i + 1]:
                order_penalty += 50.0
            elif balance == "top_heavy" and widths[i] < widths[i + 1]:
                order_penalty += 50.0
        total_cost = dp[target_lines][n][0] + spread + order_penalty + (target_lines - 2) * 35.0
        if best_solution is None or total_cost < best_solution[0]:
            best_solution = (total_cost, set(cuts))
    return best_solution[1] if best_solution is not None else set()


def _override(hex_color: str) -> str:
    value = hex_color.lstrip("#").upper()
    return f"\\1c&H{value[4:6]}{value[2:4]}{value[0:2]}&"


def style_lines(options: CaptionOptions) -> list[str]:
    look = options.look
    scale = options.scale
    margin = options.play_res[1] / PLAY_RES[1]
    custom_font = str(look.get("customFontName") or "").strip()
    family = custom_font or FONTS.get(str(look.get("fontPath")), ("Oswald Bold", 0))[0]
    underline = -1 if look.get("underline") else 0
    strikeout = -1 if look.get("strikeout") else 0
    angle = float(look.get("angle", 0))

    def style(name: str, primary: str, outline: float, outline_color: str, back: str,
              shadow: float, border: int, scale_x: float, scale_y: float) -> str:
        return (
            f"Style: {name},{family},{round(look['fontSizePx'] * scale)},{primary},"
            f"{_ass_color(look['secondaryColor'], look.get('secondaryOp', 1.0))},"
            f"{outline_color},{back},{-1 if look.get('bold') else 0},"
            f"{-1 if look.get('italic') else 0},{underline},{strikeout},"
            f"{scale_x:g},{scale_y:g},"
            f"{look.get('spacingPx', 0) * margin:g},{angle:g},{border},{outline * scale:g},"
            f"{shadow * scale:g},{look.get('alignment', 2)},"
            f"{round(look.get('marginL', 140) * margin)},"
            f"{round(look.get('marginR', 140) * margin)},"
            f"{round(look.get('marginV', 470) * margin)},1"
        )

    base_sx = float(look.get("scaleX", 100))
    base_sy = float(look.get("scaleY", base_sx))
    lines = [style(
        "Default", _ass_color(look["primaryColor"], look.get("primaryOp", 1.0)),
        look.get("outline", 0), _ass_color(look["outlineColor"], look.get("outlineOp", 1.0)),
        _ass_color(look["backColor"], look.get("backOp", 0.5)), look.get("shadow", 0),
        int(look.get("borderStyle", 1)), base_sx, base_sy,
    )]
    if look.get("hlEnabled"):
        hl_sx = float(look.get("hlScaleX", look.get("hlScale", 100)))
        hl_sy = float(look.get("hlScaleY", look.get("hlScale", 100)))
        lines.append(style(
            "Highlight", _ass_color(look["hlColor"], look.get("hlOp", 1.0)),
            look.get("hlOutline", 0),
            _ass_color(look["hlOutlineColor"], look.get("hlOutlineOp", 1.0)),
            _ass_color(look["hlBackColor"], look.get("hlBackOp", 0.5)), look.get("hlShadow", 0),
            int(look.get("hlBorderStyle", 1)), hl_sx, hl_sy,
        ))
    return lines


def _escape(text: str) -> str:
    return text.replace("\\", "").replace("{", "").replace("}", "")


def _fades(cues: list[CaptionCue], index: int, options: CaptionOptions) -> tuple[int, int]:
    cue = cues[index]
    gap_before = cue.start - cues[index - 1].end if index else float("inf")
    gap_after = cues[index + 1].start - cue.end if index + 1 < len(cues) else float("inf")
    fade_in = options.fade_in_s if gap_before >= options.fade_min_gap_s else 0.0
    fade_out = options.fade_out_s if gap_after >= options.fade_min_gap_s else 0.0
    total, duration = fade_in + fade_out, cue.end - cue.start
    if total > duration > 0:
        fade_in, fade_out = fade_in * duration / total, fade_out * duration / total
    return round(fade_in * 1000), round(fade_out * 1000)


def _tag(body: str) -> str:
    return "{" + body + "}" if body else ""


def _join(parts: list[str], breaks: set[int]) -> str:
    return "".join(("\\N" if index in breaks else " ") + part if index else part
                   for index, part in enumerate(parts))


def _position(options: CaptionOptions) -> tuple[str, int]:
    """``\\an``/``\\pos`` tags and the event MarginV for vertical_align/offset.

    MarginV 0 inherits the style, which is what an unmoved cue keeps.
    """
    look = options.look
    width, height = options.play_res
    scale = height / PLAY_RES[1]
    alignment = int(look.get("alignment", 2))
    style_row = "bottom" if alignment in (1, 2, 3) else "center" if alignment in (4, 5, 6) \
        else "top"
    align, offset = options.vertical_align, options.vertical_offset
    margin_v = round(look.get("marginV", 470) * scale)
    tag = ""
    if align != "style":
        column = (alignment - 1) % 3
        tag = f"\\an{ {'bottom': 1, 'center': 4, 'top': 7}[align] + column}"
        if align == "center" and offset:
            # libass ignores MarginV for middle rows, so an offset needs \\pos.
            left = round(look.get("marginL", 140) * scale)
            right = round(look.get("marginR", 140) * scale)
            x = (left, left + (width - left - right) / 2, width - right)[column]
            tag += f"\\pos({round(x)},{round(height / 2 - offset * height)})"
    if align in ("style", "center", style_row):
        return tag, max(1, margin_v + round(offset * height)) if offset else 0
    # Moving a centred look to an edge: start from that edge's safe zone.
    base = round((470 if align == "bottom" else 250) * scale)
    return tag, max(1, base + round(offset * height))


def speaker_colours(cues: list[CaptionCue], options: CaptionOptions) -> dict[str, str]:
    """Speaker label to colour, in order of first appearance."""
    colours: dict[str, str] = {}
    if not options.speaker_colors:
        return colours
    for cue in cues:
        label = cue.words[0].speaker if cue.words else ""
        if label and label not in colours:
            colours[label] = options.speaker_colors[len(colours) % len(options.speaker_colors)]
    return colours


def cue_events(cues: list[CaptionCue], options: CaptionOptions) -> list[str]:
    look = options.look
    anchor, margin_v = _position(options)
    colours = speaker_colours(cues, options)
    per_line = chars_per_line(options)
    font_size_px = float(look.get("fontSizePx", REFERENCE_FONT_SIZE)) * options.scale
    scale_x = float(look.get("scaleX", 100.0))
    spacing_px = float(look.get("spacingPx", 0.0)) * options.scale
    measurer = TextMeasurer(
        str(look.get("fontPath") or "") or None,
        font_size_px,
        scale_x=scale_x,
        spacing_px=spacing_px,
    )
    usable_px = (
        options.play_res[0] * options.width_ratio
        - 2.0 * float(look.get("outline", 0)) * options.scale
    )
    if options.max_chars > 0:
        usable_px = min(usable_px, options.max_chars * measurer.average_char_width())
    blur = f"\\blur{options.blur:g}" if options.blur > 0 else ""
    has_highlight_style = bool(look.get("hlEnabled"))
    if has_highlight_style:
        active = "\\rHighlight" + blur + (_override(options.highlight_color)
                                         if options.highlight_color else "")
        inactive, after = blur, "\\rDefault" + blur
    else:
        spoken = options.highlight_color or look["primaryColor"]
        unspoken = look["secondaryColor"] if options.highlight != "reveal" else spoken
        active, inactive = blur + _override(spoken), blur + _override(unspoken)
        after = inactive
    events: list[str] = []

    def event(start: float, end: float, text: str) -> None:
        events.append(
            f"Dialogue: 0,{_clock(start)},{_clock(end)},Default,,0,0,{margin_v},,{text}")

    base_inactive = inactive
    for index, cue in enumerate(cues):
        # A speaker's colour replaces the unspoken words' colour.
        colour = colours.get(cue.words[0].speaker, "") if cue.words else ""
        inactive = base_inactive + (_override(colour) if colour else "")
        texts = [_escape(word.text) for word in cue.words]
        breaks = wrap(
            texts,
            per_line,
            options.max_lines,
            measurer=measurer,
            max_width_px=usable_px,
        )
        fade_in, fade_out = _fades(cues, index, options)
        fade = f"\\fad({fade_in},{fade_out})" if fade_in or fade_out else ""
        mode = options.highlight
        if mode == "none" or len(cue.words) == 0:
            event(cue.start, cue.end, _tag(anchor + fade + blur
                                           + (_override(colour) if colour else ""))
                  + _join(texts, breaks))
            continue
        if mode == "karaoke":
            lead = round((cue.words[0].start - cue.start) * 100)
            parts = [(f"{{\\k{lead}}}" if position == 0 and lead > 0 else "")
                     + f"{{\\kf{round((word.end - word.start) * 100)}}}" + text
                     for position, (word, text) in enumerate(zip(cue.words, texts, strict=True))]
            event(cue.start, cue.end, _tag(anchor + fade + blur
                                           + (_override(colour) if colour else ""))
                  + _join(parts, breaks))
            continue
        # One event per spoken word with the whole cue laid out the same way,
        # so the text does not jump between words.
        count = len(cue.words)
        previous = cue.start
        for position in range(count):
            start = cue.start if position == 0 else max(previous, cue.words[position].start)
            end = cue.end if position == count - 1 else max(start,
                                                            cue.words[position + 1].start)
            if end - start < 0.01:
                continue
            previous = end
            parts = []
            for other, text in enumerate(texts):
                if mode == "reveal" and other > position:
                    parts.append(("{\\alpha&HFF&}" if other == position + 1 else "") + text)
                elif other == position or (mode == "fill" and other < position):
                    pop = ""
                    if mode == "pop" and other == position:
                        size = look.get("hlScale", 100) if has_highlight_style else 100
                        pop = (f"\\fscx{size * 1.25:g}\\fscy{size * 1.25:g}"
                               f"\\t(0,{min(120, round((end - start) * 1000))},"
                               f"\\fscx{size:g}\\fscy{size:g})")
                    parts.append(_tag(active + pop) + text + _tag(after))
                else:
                    parts.append(text)
            edge = (f"\\fad({fade_in if position == 0 else 0},"
                    f"{fade_out if position == count - 1 else 0})"
                    if (position == 0 and fade_in) or (position == count - 1 and fade_out)
                    else "")
            event(start, end, _tag(anchor + edge + inactive) + _join(parts, breaks))
    return events


def to_styled_ass(cues: list[CaptionCue], options: CaptionOptions) -> str:
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {options.play_res[0]}\nPlayResY: {options.play_res[1]}\nWrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        + "\n".join(style_lines(options))
        + "\n\n[Events]\nFormat: Layer, Start, End, Style, Name, "
        "MarginL, MarginR, MarginV, Effect, Text\n"
    )
    return header + "\n".join(cue_events(cues, options)) + "\n"
