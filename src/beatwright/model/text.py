"""Text delivery and sampling records shared by authors and the renderer."""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import Self, TypedDict

from beatwright.model import JsonObject
from beatwright.model.curves.values import number
from beatwright.model.ir.curves import identifier
from beatwright.model.scene import ImageAsset

_SHA256_REF = re.compile(r"sha256:[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class TextRasterTarget:
    """Projection used for preparation. Output dimensions are pixels for video only."""

    kind: str
    canvas_width: int
    canvas_height: int
    output_width: int | None = None
    output_height: int | None = None

    def __post_init__(self: Self) -> None:
        if type(self.kind) is not str or self.kind not in ("canvas", "video", "osu"):
            raise ValueError("Unknown text raster target")
        if any(
            type(n) is not int or not 1 <= n <= 16384
            for n in (self.canvas_width, self.canvas_height)
        ):
            raise ValueError("Text raster canvas dimensions must be integers in 1..16384")
        if self.kind == "video":
            if any(
                type(n) is not int or not 64 <= n <= 4096 or n % 2
                for n in (self.output_width, self.output_height)
            ):
                raise ValueError("Text raster video dimensions must be even integers in 64..4096")
        elif self.output_width is not None or self.output_height is not None:
            raise ValueError("Only a video text raster target takes output dimensions")

    @classmethod
    def canvas(cls: type[Self], width: int, height: int) -> Self:
        """Choose one raster pixel per logical canvas unit."""
        return cls("canvas", width, height)

    @classmethod
    def video(
        cls: type[Self], canvas_width: int, canvas_height: int, width: int, height: int
    ) -> Self:
        """Choose density from the fitted video frame dimensions."""
        return cls("video", canvas_width, canvas_height, width, height)

    @classmethod
    def osu(cls: type[Self], canvas_width: int, canvas_height: int) -> Self:
        """Choose density from the fitted storyboard reference grid."""
        return cls("osu", canvas_width, canvas_height)

    @property
    def pixel_ratio(self: Self) -> Fraction:
        """Exact target fit for allocation decisions at density bucket boundaries."""
        if self.kind == "canvas":
            return Fraction(1)
        if self.kind == "video":
            assert self.output_width is not None and self.output_height is not None
            return min(
                Fraction(self.output_width, self.canvas_width),
                Fraction(self.output_height, self.canvas_height),
            )
        return min(Fraction(960, self.canvas_width), Fraction(540, self.canvas_height)) * Fraction(
            8, 9
        )

    @property
    def pixel_scale(self: Self) -> float:
        """Return the fitted target pixels per logical canvas unit."""
        if self.kind == "canvas":
            return 1.0
        if self.kind == "video":
            assert self.output_width is not None and self.output_height is not None
            return min(
                self.output_width / self.canvas_width, self.output_height / self.canvas_height
            )
        return float(self.pixel_ratio)

    def to_dict(self: Self) -> JsonObject:
        """Encode the raster target and its derived pixel scale."""
        return {"version": 1, **asdict(self), "pixel_scale": self.pixel_scale}

    @classmethod
    def from_dict(cls: type[Self], value: JsonObject) -> Self:
        """Check a serialized raster target and recompute its scale."""
        keys = {"kind", "canvas_width", "canvas_height", "output_width", "output_height"}
        if type(value) is not dict or set(value) != keys | {"version", "pixel_scale"}:
            raise ValueError("Text raster target fields are invalid")
        if type(value["version"]) is not int or value["version"] != 1:
            raise ValueError("Unsupported text raster target version")
        target = cls(**{key: value[key] for key in keys})
        if (
            type(value["pixel_scale"]) not in (int, float)
            or value["pixel_scale"] != target.pixel_scale
        ):
            raise ValueError("Text raster target scale differs from its projection")
        return target


@dataclass(frozen=True, slots=True)
class StretchBound:
    """A saturated bound represents an unknown magnitude above the f64 range."""

    value: float = 1.0
    saturated: bool = False

    def __post_init__(self: Self) -> None:
        value = number(self.value, "Text stretch bound")
        if (
            value < 0
            or type(self.saturated) is not bool
            or (self.saturated and value != sys.float_info.max)
        ):
            raise ValueError(
                "Text stretch bound must be nonnegative with explicit finite saturation"
            )
        object.__setattr__(self, "value", value)


@dataclass(frozen=True, slots=True)
class TextSampling:
    """The delivery target and maximum authored stretch for text sampling."""

    target: TextRasterTarget
    stretch: StretchBound

    def __post_init__(self: Self) -> None:
        if type(self.target) is not TextRasterTarget or type(self.stretch) is not StretchBound:
            raise TypeError("Text sampling requires a raster target and stretch bound")


class _TextFields(TypedDict, total=False):
    text: str | None
    cue_text_id: str | None
    font: str | None
    font_size: float
    direction: str
    language: str | None
    fallback_fonts: tuple[str, ...]
    outline: float
    raster_em: int


@dataclass(frozen=True, slots=True)
class TextRequest:
    """Placement-independent wording and shaping inputs for a text resolver."""

    text: str | None
    cue_text_id: str | None
    font: str | None
    font_size: float
    direction: str
    language: str | None
    fallback_fonts: tuple[str, ...]
    sampling: TextSampling | None = None
    outline: float = 0
    raster_em: int | None = None

    def __post_init__(self: Self) -> None:
        if (self.text is None) == (self.cue_text_id is None):
            raise ValueError("Text requires exactly one of text or cue_text_id")
        if self.text is not None:
            if (
                type(self.text) is not str
                or not self.text.strip()
                or len(self.text) > 2048
                or any(c in self.text for c in "\r\n\u2028\u2029")
            ):
                raise ValueError(
                    "Text literal requires nonempty single-line text up to 2048 characters"
                )
        elif self.cue_text_id is not None:
            identifier(self.cue_text_id)
        if self.font is not None and (
            type(self.font) is not str or _SHA256_REF.fullmatch(self.font) is None
        ):
            raise ValueError("Text font requires a sha256 asset reference")
        font_size = number(self.font_size, "Text font_size")
        if font_size <= 0:
            raise ValueError("Text font_size must be positive")
        object.__setattr__(self, "font_size", font_size)
        from beatwright.model.typography import text_options

        text_options(self.direction, self.language, self.fallback_fonts)
        object.__setattr__(self, "fallback_fonts", tuple(self.fallback_fonts))
        if self.sampling is not None and type(self.sampling) is not TextSampling:
            raise TypeError("Text sampling requires TextSampling")
        if type(self.outline) not in (int, float) or not 0 <= self.outline <= 0.1:
            raise ValueError("Text outline must be in 0..0.1 em")
        if self.raster_em is not None and (
            type(self.raster_em) is not int or not 1 <= self.raster_em <= 2048
        ):
            raise ValueError("Text raster_em must be an integer in 1..2048")

    def to_dict(self: Self) -> _TextFields:
        """Source wording and font intent, independent of target preparation."""
        result: _TextFields = {
            "text": self.text,
            "cue_text_id": self.cue_text_id,
            "font": self.font,
            "font_size": self.font_size,
            "direction": self.direction,
            "language": self.language,
            "fallback_fonts": self.fallback_fonts,
        }
        if self.outline:
            result["outline"] = self.outline
        if self.raster_em is not None:
            result["raster_em"] = self.raster_em
        return result


@dataclass(frozen=True, slots=True)
class PreparedText:
    """A resolved image and its logical bounds relative to the text baseline."""

    asset: ImageAsset
    width: float
    height: float
    center: tuple[float, float]
    source_json: str


def reference_features(
    features: Sequence[tuple[str, int]],
) -> tuple[tuple[str, int], ...]:
    """Validate OpenType overrides and sort them by tag for stable capture keys."""
    if not isinstance(features, (list, tuple)) or len(features) > 32:
        raise ValueError("Reference features require up to 32 (OpenType tag, value) pairs")
    for item in features:
        if (
            not isinstance(item, (list, tuple))
            or len(item) != 2
            or type(item[0]) is not str
            or not re.fullmatch("[A-Za-z0-9]{4}", item[0])
            or type(item[1]) is not int
            or not 0 <= item[1] <= 65535
        ):
            raise ValueError("Invalid reference OpenType feature")
    if len(dict(features)) != len(features):
        raise ValueError("Duplicate reference OpenType feature")
    return tuple(sorted(dict(features).items()))
