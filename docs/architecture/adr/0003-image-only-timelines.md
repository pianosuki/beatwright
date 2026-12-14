# 0003: Sprite timelines store images and rasterized text

## Context

Full-song storyboards can outgrow a single scene. The osu! timeline target needs
images and rasterized text. The native scene renderer also handles shapes and
effects.

## Decision

An authored sprite timeline is a flat sequence of `Image` and `Text` drawables
in draw order. The compiler shapes text natively, then stores a glyph raster at
osu! density and positions it by its glyph-box center. One drawn pixel spans
exactly 9/8 logical units.

## Consequences

- The same compiled sprite pages can supply osu! and video delivery.
- The sprite timeline format is limited to flat images. Shapes, clips and
  effects use the scene path. [Connected paths](0009-connected-paths.md) use a
  separate timeline format for preview and video.
- A wording change makes the baked glyph raster stale. Recompile to update it.
