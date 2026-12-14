//! Assemble already sampled device-grid pixels for diagnostics. Callers
//! supply the pixels after appearance selection and spatial sampling.

const BYTE_LIMIT: usize = 64 * 1024 * 1024;
const WORK_LIMIT: usize = 16 * 1024 * 1024;
use crate::raster_bridge::DEPTH_LIMIT;

#[derive(Clone, Copy)]
pub(crate) struct Rect {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
}

#[derive(Clone, Copy)]
pub(crate) struct Plane<'a> {
    pub rect: Rect,
    pub stride: usize,
    pub bytes: &'a [u8],
}

/// The caller supplies device-grid coverage and owns any source identity and shaping evidence.
pub(crate) struct Mask<'a> {
    pub rect: Rect,
    pub stride: usize,
    pub bytes: &'a [u8],
}

pub(crate) enum Content<'a> {
    Plane(Plane<'a>),
    Group(&'a [Layer<'a>]),
}

pub(crate) struct Layer<'a> {
    pub content: Content<'a>,
    pub clip: Option<Rect>,
    pub mask: Option<Mask<'a>>,
    pub opacity: u8,
}

/// Immutable pre-order nodes. `end` skips a group and all of its descendants.
#[derive(Clone)]
pub(crate) struct IndexedLayer {
    pub plane: Option<crate::raster_storage::OwnedRaster>,
    pub mask: Option<crate::raster_storage::OwnedRaster>,
    pub clip: Option<Rect>,
    pub opacity: u8,
    pub depth: usize,
    pub end: usize,
}

pub(crate) struct Limits {
    pub max_bytes: u64,
    pub max_work: u64,
    /// Other caller-owned live bytes, including any retained outputs.
    pub parent_bytes: u64,
}

fn size(rect: Rect, stride: usize, channels: usize) -> Result<usize, &'static str> {
    let row = (rect.width as usize)
        .checked_mul(channels)
        .ok_or("size overflow")?;
    let len = stride
        .checked_mul(rect.height as usize)
        .ok_or("size overflow")?;
    if rect.width == 0 || rect.height == 0 || stride < row {
        return Err("invalid rectangle or stride");
    }
    Ok(len)
}

fn contains(r: Rect, x: i64, y: i64) -> bool {
    x >= i64::from(r.x)
        && y >= i64::from(r.y)
        && x < i64::from(r.x) + i64::from(r.width)
        && y < i64::from(r.y) + i64::from(r.height)
}

fn index(r: Rect, stride: usize, channels: usize, x: i64, y: i64) -> usize {
    (y - i64::from(r.y)) as usize * stride + (x - i64::from(r.x)) as usize * channels
}

// Round a nonnegative rational to nearest integer, with ties to even.
fn round(n: u64, d: u64) -> u8 {
    let q = n / d;
    let r = n % d;
    (q + u64::from(r * 2 > d || (r * 2 == d && q % 2 == 1))) as u8
}

// Straight, encoded RGB source-over. The alpha denominator is kept exact for
// RGB and only the final channel values are rounded. Zero alpha is black.
fn over(dst: &mut [u8], src: &[u8], opacity: u8, mask: u8) {
    let a = round(u64::from(src[3]) * u64::from(opacity), 255);
    let sa = u64::from(round(u64::from(a) * u64::from(mask), 255));
    let da = u64::from(dst[3]);
    let alpha = sa * 255 + da * (255 - sa);
    if alpha == 0 {
        dst.copy_from_slice(&[0, 0, 0, 0]);
        return;
    }
    for c in 0..3 {
        dst[c] = round(
            u64::from(src[c]) * sa * 255 + u64::from(dst[c]) * da * (255 - sa),
            alpha,
        );
    }
    dst[3] = round(alpha, 255);
}

struct EstimateBudget {
    output: usize,
    pixels: usize,
    input: usize,
    nodes: usize,
    depth: usize,
    groups: usize,
    limits: Limits,
}
impl EstimateBudget {
    fn check(&self) -> Result<(u64, u64), &'static str> {
        let bytes = self
            .output
            .checked_mul(self.depth.checked_add(1).ok_or("size overflow")?)
            .and_then(|n| n.checked_add(self.input))
            .ok_or("size overflow")?;
        let bytes = (bytes as u64)
            .checked_add(self.limits.parent_bytes)
            .ok_or("size overflow")?;
        let work = self
            .pixels
            .checked_mul(self.nodes)
            .and_then(|n| n.checked_add(self.output.checked_mul(self.groups.checked_add(1)?)?))
            .and_then(|n| n.checked_add(self.input))
            .ok_or("work overflow")?;
        if bytes > self.limits.max_bytes
            || bytes > BYTE_LIMIT as u64
            || work as u64 > self.limits.max_work
            || work > WORK_LIMIT
        {
            return Err("resource limit exceeded");
        }
        Ok((bytes, work as u64))
    }
}

/// Apply the same checked cost formula to a structural operator description.
pub(crate) fn estimate_counts(
    output: usize,
    pixels: usize,
    input: usize,
    nodes: usize,
    depth: usize,
    groups: usize,
    limits: Limits,
) -> Result<(u64, u64), &'static str> {
    EstimateBudget {
        output,
        pixels,
        input,
        nodes,
        depth,
        groups,
        limits,
    }
    .check()
}

/// Pixels drop before the capacity-excess reservation is released.
pub(crate) struct Scratch {
    pixels: Vec<u8>,
    _excess: Option<crate::resources::SamplerLease>,
}
impl Scratch {
    pub(crate) fn as_slice(&self) -> &[u8] {
        &self.pixels
    }
    pub(crate) fn as_mut_slice(&mut self) -> &mut [u8] {
        &mut self.pixels
    }
}
pub(crate) fn scratch(
    len: usize,
    domain: Option<&crate::ResourceDomain>,
) -> Result<Scratch, &'static str> {
    let pixels = zeroed(len)?;
    let excess = match domain {
        Some(domain) => Some(
            domain
                .reserve_sampler(crate::SamplerUse {
                    bytes: (pixels.capacity() - pixels.len()) as u64,
                    work: 0,
                })
                .map_err(|_| "scratch capacity exceeds resource domain")?,
        ),
        None => None,
    };
    Ok(Scratch {
        pixels,
        _excess: excess,
    })
}

fn validate(
    layers: &[Layer<'_>],
    depth: usize,
    budget: &mut EstimateBudget,
    token: Option<&crate::CancellationToken>,
) -> Result<(), &'static str> {
    if depth > DEPTH_LIMIT {
        return Err("group depth exceeded");
    }
    budget.depth = budget.depth.max(depth);
    budget.check()?;
    for layer in layers {
        if token.is_some_and(|t| t.is_cancelled()) {
            return Err("cancelled");
        }
        budget.nodes = budget.nodes.checked_add(1).ok_or("work overflow")?;
        budget.check()?;
        if let Some(mask) = &layer.mask {
            let len = size(mask.rect, mask.stride, 1)?;
            if mask.bytes.len() != len {
                return Err("invalid mask length");
            }
            budget.input = budget.input.checked_add(len).ok_or("size overflow")?;
            budget.check()?;
        }
        if let Some(clip) = layer.clip {
            if clip.width == 0 || clip.height == 0 {
                return Err("invalid clip");
            }
        }
        match &layer.content {
            Content::Plane(plane) => {
                let len = size(plane.rect, plane.stride, 4)?;
                if plane.bytes.len() != len {
                    return Err("invalid plane length");
                }
                budget.input = budget.input.checked_add(len).ok_or("size overflow")?;
                budget.check()?;
            }
            Content::Group(children) => {
                budget.groups = budget.groups.checked_add(1).ok_or("work overflow")?;
                budget.check()?;
                validate(children, depth + 1, budget, token)?;
            }
        }
    }
    Ok(())
}

fn zeroed(len: usize) -> Result<Vec<u8>, &'static str> {
    let mut result = Vec::new();
    result
        .try_reserve_exact(len)
        .map_err(|_| "allocation failed")?;
    result.resize(len, 0);
    Ok(result)
}

fn assemble(
    layers: &[Layer<'_>],
    rect: Rect,
    stride: usize,
    output: &mut [u8],
    token: Option<&crate::CancellationToken>,
    domain: Option<&crate::ResourceDomain>,
) -> Result<(), &'static str> {
    for layer in layers {
        enum Ready<'a> {
            Plane(&'a Plane<'a>),
            Group(Scratch),
        }
        let ready = match &layer.content {
            Content::Plane(plane) => Ready::Plane(plane),
            Content::Group(children) => {
                let mut pixels = scratch(output.len(), domain)?;
                assemble(children, rect, stride, pixels.as_mut_slice(), token, domain)?;
                Ready::Group(pixels)
            }
        };
        let content = match &ready {
            Ready::Plane(plane) => BlendContent::Plane(**plane),
            Ready::Group(pixels) => BlendContent::Group(pixels.as_slice()),
        };
        blend_layer(
            rect,
            stride,
            output,
            layer.clip,
            layer.mask.as_ref().map(|m| Mask {
                rect: m.rect,
                stride: m.stride,
                bytes: m.bytes,
            }),
            content,
            layer.opacity,
            token,
        )?;
    }
    Ok(())
}

#[derive(Clone, Copy)]
pub(crate) enum BlendContent<'a> {
    Plane(Plane<'a>),
    Group(&'a [u8]),
}
pub(crate) fn blend_layer(
    rect: Rect,
    stride: usize,
    output: &mut [u8],
    clip: Option<Rect>,
    mask: Option<Mask<'_>>,
    content: BlendContent<'_>,
    opacity: u8,
    token: Option<&crate::CancellationToken>,
) -> Result<(), &'static str> {
    for row in 0..rect.height {
        if token.is_some_and(|t| t.is_cancelled()) {
            return Err("cancelled");
        }
        let y = i64::from(rect.y) + i64::from(row);
        for col in 0..rect.width {
            let x = i64::from(rect.x) + i64::from(col);
            if clip.is_some_and(|clip| !contains(clip, x, y)) {
                continue;
            }
            let mask = match &mask {
                Some(mask) if contains(mask.rect, x, y) => {
                    mask.bytes[index(mask.rect, mask.stride, 1, x, y)]
                }
                Some(_) => 0,
                None => 255,
            };
            let src: &[u8] = match content {
                BlendContent::Plane(plane) if contains(plane.rect, x, y) => {
                    let i = index(plane.rect, plane.stride, 4, x, y);
                    &plane.bytes[i..i + 4]
                }
                BlendContent::Plane(_) => continue,
                BlendContent::Group(group) => {
                    let i = index(rect, stride, 4, x, y);
                    &group[i..i + 4]
                }
            };
            let i = index(rect, stride, 4, x, y);
            over(&mut output[i..i + 4], src, opacity, mask);
        }
    }
    Ok(())
}

pub(crate) fn raster_plane(raster: &crate::raster_storage::OwnedRaster) -> Plane<'_> {
    let g = raster.geometry();
    Plane {
        rect: Rect {
            x: g.x,
            y: g.y,
            width: g.width,
            height: g.height,
        },
        stride: g.stride as usize,
        bytes: raster.bytes(),
    }
}
pub(crate) fn raster_mask(raster: &crate::raster_storage::OwnedRaster) -> Mask<'_> {
    let p = raster_plane(raster);
    Mask {
        rect: p.rect,
        stride: p.stride,
        bytes: p.bytes,
    }
}

pub(crate) fn estimate_indexed(
    rect: Rect,
    stride: usize,
    layers: &[IndexedLayer],
    limits: Limits,
    token: Option<&crate::CancellationToken>,
) -> Result<(u64, u64), &'static str> {
    if token.is_some_and(|t| t.is_cancelled()) {
        return Err("cancelled");
    }
    let output = size(rect, stride, 4)?;
    let pixels = (rect.width as usize)
        .checked_mul(rect.height as usize)
        .ok_or("work overflow")?;
    let mut budget = EstimateBudget {
        output,
        pixels,
        input: 0,
        nodes: 0,
        depth: 0,
        groups: 0,
        limits,
    };
    budget.check()?;
    for layer in layers {
        // Entering a group's child list increases depth even when it is empty.
        budget.depth = budget.depth.max(layer.depth);
        budget.check()?;
        if token.is_some_and(|t| t.is_cancelled()) {
            return Err("cancelled");
        }
        budget.nodes = budget.nodes.checked_add(1).ok_or("work overflow")?;
        budget.check()?;
        if let Some(mask) = &layer.mask {
            let m = raster_mask(mask);
            let len = size(m.rect, m.stride, 1)?;
            if m.bytes.len() != len {
                return Err("invalid mask length");
            }
            budget.input = budget.input.checked_add(len).ok_or("size overflow")?;
            budget.check()?;
        }
        if layer.clip.is_some_and(|c| c.width == 0 || c.height == 0) {
            return Err("invalid clip");
        }
        if let Some(raster) = &layer.plane {
            let p = raster_plane(raster);
            let len = size(p.rect, p.stride, 4)?;
            if p.bytes.len() != len {
                return Err("invalid plane length");
            }
            budget.input = budget.input.checked_add(len).ok_or("size overflow")?;
            budget.check()?;
        } else {
            budget.groups = budget.groups.checked_add(1).ok_or("work overflow")?;
            budget.check()?;
            if layer.depth + 1 > DEPTH_LIMIT {
                return Err("group depth exceeded");
            }
            budget.depth = budget.depth.max(layer.depth + 1);
            budget.check()?;
        }
    }
    budget.check()
}

fn assemble_indexed(
    layers: &[IndexedLayer],
    start: usize,
    end: usize,
    rect: Rect,
    stride: usize,
    output: &mut [u8],
    token: Option<&crate::CancellationToken>,
    domain: &crate::ResourceDomain,
) -> Result<(), &'static str> {
    let mut i = start;
    while i < end {
        let layer = &layers[i];
        enum Ready<'a> {
            Plane(&'a crate::raster_storage::OwnedRaster),
            Group(Scratch),
        }
        let ready = if let Some(plane) = &layer.plane {
            Ready::Plane(plane)
        } else {
            let mut pixels = scratch(output.len(), Some(domain))?;
            assemble_indexed(
                layers,
                i + 1,
                layer.end,
                rect,
                stride,
                pixels.as_mut_slice(),
                token,
                domain,
            )?;
            Ready::Group(pixels)
        };
        let content = match &ready {
            Ready::Plane(plane) => BlendContent::Plane(raster_plane(plane)),
            Ready::Group(pixels) => BlendContent::Group(pixels.as_slice()),
        };
        blend_layer(
            rect,
            stride,
            output,
            layer.clip,
            layer.mask.as_ref().map(raster_mask),
            content,
            layer.opacity,
            token,
        )?;
        i = layer.end;
    }
    Ok(())
}

pub(crate) fn compose_indexed_into(
    rect: Rect,
    stride: usize,
    layers: &[IndexedLayer],
    token: Option<&crate::CancellationToken>,
    domain: &crate::ResourceDomain,
    output: &mut [u8],
) -> Result<(), String> {
    if output.len() != size(rect, stride, 4).map_err(str::to_owned)? {
        return Err("invalid destination length".into());
    }
    assemble_indexed(layers, 0, layers.len(), rect, stride, output, token, domain)
        .map_err(str::to_owned)?;
    if token.is_some_and(crate::CancellationToken::is_cancelled) {
        return Err("cancelled".into());
    }
    Ok(())
}

/// Assemble a caller-supplied integer grid. All inputs are borrowed and every
/// output/scratch buffer is private until a complete output is returned.
/// Limits count each referenced input, destination, maximum nested scratch,
/// caller-declared live bytes, and a conservative pixel visit per layer.
pub(crate) fn estimate(
    rect: Rect,
    stride: usize,
    layers: &[Layer<'_>],
    limits: Limits,
    token: Option<&crate::CancellationToken>,
) -> Result<(u64, u64), &'static str> {
    if token.is_some_and(|t| t.is_cancelled()) {
        return Err("cancelled");
    }
    let output_len = size(rect, stride, 4)?;
    let pixels = (rect.width as usize)
        .checked_mul(rect.height as usize)
        .ok_or("work overflow")?;
    let mut budget = EstimateBudget {
        output: output_len,
        pixels,
        input: 0,
        nodes: 0,
        depth: 0,
        groups: 0,
        limits,
    };
    budget.check()?;
    validate(layers, 0, &mut budget, token)?;
    budget.check()
}

pub(crate) fn compose(
    rect: Rect,
    stride: usize,
    layers: &[Layer<'_>],
    limits: Limits,
    token: Option<&crate::CancellationToken>,
) -> Result<Vec<u8>, &'static str> {
    estimate(rect, stride, layers, limits, token)?;
    let output_len = size(rect, stride, 4)?;
    let mut output = zeroed(output_len)?;
    assemble(layers, rect, stride, &mut output, token, None)?;
    if token.is_some_and(|t| t.is_cancelled()) {
        return Err("cancelled");
    }
    Ok(output)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn rect(x: i32, y: i32, width: u32, height: u32) -> Rect {
        Rect {
            x,
            y,
            width,
            height,
        }
    }
    fn layer<'a>(r: Rect, bytes: &'a [u8]) -> Layer<'a> {
        Layer {
            content: Content::Plane(Plane {
                rect: r,
                stride: r.width as usize * 4,
                bytes,
            }),
            clip: None,
            mask: None,
            opacity: 255,
        }
    }
    fn render(r: Rect, stride: usize, layers: &[Layer<'_>]) -> Vec<u8> {
        compose(
            r,
            stride,
            layers,
            Limits {
                max_bytes: 1_000_000,
                max_work: 1_000_000,
                parent_bytes: 0,
            },
            None,
        )
        .unwrap()
    }
    #[test]
    fn ordered_source_over_uses_encoded_straight_bytes() {
        let r = rect(0, 0, 1, 1);
        let red = [255, 0, 0, 255];
        let blue = [0, 0, 255, 128];
        assert_eq!(
            render(r, 4, &[layer(r, &red), layer(r, &blue)]),
            [127, 0, 128, 255]
        );
        assert_eq!(render(r, 4, &[layer(r, &blue), layer(r, &red)]), red);
    }
    #[test]
    fn clip_mask_and_isolated_opacity_apply_once() {
        let r = rect(-1, 3, 2, 1);
        let red = [255, 0, 0, 255, 255, 0, 0, 255];
        let blue = [0, 0, 255, 255, 0, 0, 255, 255];
        let children = [layer(r, &red), layer(r, &blue)];
        let masks = [255, 128];
        let group = Layer {
            content: Content::Group(&children),
            clip: Some(rect(0, 3, 1, 1)),
            mask: Some(Mask {
                rect: r,
                stride: 2,
                bytes: &masks,
            }),
            opacity: 128,
        };
        assert_eq!(render(r, 10, &[group]), [0, 0, 0, 0, 0, 0, 255, 64, 0, 0]);
    }
    #[test]
    fn partition_uses_global_positions() {
        let r = rect(-2, -1, 3, 1);
        let pixels = [1, 2, 3, 255, 4, 5, 6, 128, 7, 8, 9, 255];
        let full = render(r, 12, &[layer(r, &pixels)]);
        let left = render(rect(-2, -1, 1, 1), 4, &[layer(r, &pixels)]);
        let right = render(rect(-1, -1, 2, 1), 8, &[layer(r, &pixels)]);
        assert_eq!(full, [left, right].concat());
    }
    #[test]
    fn sibling_group_initialization_is_charged_and_depth_is_bounded() {
        let r = rect(0, 0, 1, 1);
        let empty = [];
        let group = || Layer {
            content: Content::Group(&empty),
            clip: None,
            mask: None,
            opacity: 255,
        };
        let layers = [group(), group()];
        // Two pixel visits plus three four-byte buffer initializations.
        let limits = Limits {
            max_bytes: 8,
            max_work: 13,
            parent_bytes: 0,
        };
        assert!(compose(r, 4, &layers, limits, None).is_err());
        let limits = Limits {
            max_bytes: 8,
            max_work: 14,
            parent_bytes: 0,
        };
        assert_eq!(compose(r, 4, &layers, limits, None).unwrap(), [0; 4]);
    }
    #[test]
    fn cancelled_before_publication() {
        let token = crate::CancellationToken::new();
        token.cancel();
        let result = compose(
            rect(0, 0, 1, 1),
            4,
            &[],
            Limits {
                max_bytes: 4,
                max_work: 4,
                parent_bytes: 0,
            },
            Some(&token),
        );
        assert_eq!(result.unwrap_err(), "cancelled");
    }
    #[test]
    fn rejects_bad_inputs_and_limits_before_reading() {
        let r = rect(0, 0, 1, 1);
        let bad = [0; 3];
        let limits = || Limits {
            max_bytes: 100,
            max_work: 100,
            parent_bytes: 0,
        };
        assert!(compose(r, 4, &[layer(r, &bad)], limits(), None).is_err());
        let good = [0; 4];
        assert!(compose(
            r,
            4,
            &[layer(r, &good)],
            Limits {
                max_bytes: 7,
                ..limits()
            },
            None
        )
        .is_err());
        assert!(compose(
            r,
            4,
            &[layer(r, &good)],
            Limits {
                max_work: 8,
                ..limits()
            },
            None
        )
        .is_err());
    }
    #[test]
    fn shared_branching_tree_stops_at_admission_before_deep_validation() {
        let bad: &'static [u8] = &[];
        let mut children: &'static [Layer<'static>] =
            Box::leak(vec![layer(rect(0, 0, 1, 1), bad)].into_boxed_slice());
        for _ in 0..16 {
            children = Box::leak(
                vec![
                    Layer {
                        content: Content::Group(children),
                        clip: None,
                        mask: None,
                        opacity: 255,
                    },
                    Layer {
                        content: Content::Group(children),
                        clip: None,
                        mask: None,
                        opacity: 255,
                    },
                ]
                .into_boxed_slice(),
            );
        }
        // The invalid leaf proves admission stopped before traversing the subtree.
        let result = estimate(
            rect(0, 0, 1, 1),
            4,
            children,
            Limits {
                max_bytes: 8,
                max_work: 100,
                parent_bytes: 0,
            },
            None,
        );
        assert_eq!(result.unwrap_err(), "resource limit exceeded");
        assert_eq!(
            estimate(
                rect(0, 0, 1, 1),
                4,
                children,
                Limits {
                    max_bytes: 1_000_000,
                    max_work: 9,
                    parent_bytes: 0,
                },
                None,
            )
            .unwrap_err(),
            "resource limit exceeded"
        );
        // Even an empty list checks its destination before inspecting children.
        assert_eq!(
            estimate(
                rect(0, 0, 1, 1),
                4,
                children,
                Limits {
                    max_bytes: 3,
                    max_work: 100,
                    parent_bytes: 0
                },
                None
            )
            .unwrap_err(),
            "resource limit exceeded"
        );
    }
}
