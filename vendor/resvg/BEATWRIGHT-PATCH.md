# Viewport rendering

Local version: `0.48.1+beatwright.2`. Upstream: resvg 0.48.1, archive SHA-256
`67e3803f97b999e80cbf7c6ecdd07a8102204d92e1633cf48783720c521196bd`.

`src/lib.rs` adds `render_viewport`. The timeline worker validates flat PNG
images, normal blending and at most one pointwise color-matrix filter per
image before using it. It rejects masks, clipping paths, spatial filters and
nested isolated layers. The renderer bounds intermediate allocations by the
viewport. The ordinary `render` entry point is unchanged.

The worker tests compare viewport output with the ordinary renderer for
admitted image transforms and paint.

Version `beatwright.2` limits the fill rectangle for a PNG with wide transparent
margins. The viewport path scans alpha after decoding and keeps the original
shader, texture coordinates, layer bounds and filter region. The margin covers
bicubic sampling and the projected pixel footprint. Images near an edge,
extreme transforms and small textures use the original rectangle. Only the
viewport path enables this optimization.

The worker compares padded, empty and edge-touching textures with ordinary
rendering across rotations, translations, reflections, shears and scale changes.
