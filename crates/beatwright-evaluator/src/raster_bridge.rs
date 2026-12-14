//! Internal, experimental bridge for supplied device-grid rasters. Appearance
//! selection and mask provenance are outside this bridge.
use crate::device_grid_compositor as compositor;
use crate::raster_storage::{OwnedRaster, RasterFormat, RasterGeometry};
use crate::resources::SamplerUse;
use crate::{CancellationToken, ResourceDomain};

pub(crate) const LAYER_LIMIT: usize = 256;
pub(crate) const DEPTH_LIMIT: usize = 16;
pub(crate) fn validate_identity(id: &RasterIdentity, kind: &str) -> Result<(), String> {
    if id.0.is_empty() || id.0.len() > 128 {
        Err(format!("invalid {kind} identity"))
    } else {
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RasterProfile {
    /// Straight encoded-byte source-over with ties-to-even rounding.
    ExperimentalStraightEncodedBytes,
}

/// The caller supplies the identity. It carries no proof of glyph or shape rasterization.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RasterIdentity(pub String);

#[derive(Clone)]
pub struct LinkedMask {
    pub raster: OwnedRaster,
    pub source: RasterIdentity,
}
#[derive(Clone)]
pub enum OrderedContent {
    Plane {
        raster: OwnedRaster,
        source: RasterIdentity,
    },
    Group(Vec<OrderedLayer>),
}
#[derive(Clone)]
pub struct OrderedLayer {
    pub content: OrderedContent,
    pub clip: Option<RasterGeometry>,
    pub mask: Option<LinkedMask>,
    pub opacity: u8,
}
// Unvalidated callers can supply arbitrarily deep trees. Drain descendants
// iteratively even when admission fails before the normal depth check.
impl Drop for OrderedLayer {
    fn drop(&mut self) {
        if let OrderedContent::Group(children) = &mut self.content {
            let mut pending = std::mem::take(children);
            while let Some(mut layer) = pending.pop() {
                if let OrderedContent::Group(children) = &mut layer.content {
                    if !children.is_empty() {
                        pending.append(children);
                    }
                }
                // Any group is empty before this element's own Drop runs.
            }
        }
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CostReceipt {
    pub bytes: u64,
    pub work: u64,
}
#[derive(Clone)]
pub struct PreparedRaster {
    geometry: RasterGeometry,
    profile: RasterProfile,
    layers: Vec<compositor::IndexedLayer>,
    input_bytes: u64,
    _identities: Vec<(Option<RasterIdentity>, Option<RasterIdentity>)>,
    receipt: CostReceipt,
    domain: ResourceDomain,
}

pub(crate) fn rect(g: RasterGeometry) -> compositor::Rect {
    compositor::Rect {
        x: g.x,
        y: g.y,
        width: g.width,
        height: g.height,
    }
}
fn check_layers(
    layers: &[OrderedLayer],
    domain: &ResourceDomain,
    depth: usize,
    count: &mut usize,
    token: Option<&CancellationToken>,
) -> Result<(), String> {
    if depth > DEPTH_LIMIT {
        return Err("group depth exceeded".into());
    }
    for layer in layers {
        if token.is_some_and(CancellationToken::is_cancelled) {
            return Err("cancelled".into());
        }
        *count = count.checked_add(1).ok_or("layer count overflow")?;
        if *count > LAYER_LIMIT {
            return Err("layer count exceeded".into());
        }
        if let Some(mask) = &layer.mask {
            if mask.raster.geometry().format != RasterFormat::Alpha8 {
                return Err("mask requires alpha8 raster".into());
            }
            if !mask.raster.belongs_to(domain) {
                return Err("mask belongs to another resource domain".into());
            }
            validate_identity(&mask.source, "mask")?;
        }
        match &layer.content {
            OrderedContent::Plane { raster, source } => {
                if raster.geometry().format != RasterFormat::Rgba8 {
                    return Err("plane requires rgba8 raster".into());
                }
                if !raster.belongs_to(domain) {
                    return Err("plane belongs to another resource domain".into());
                }
                validate_identity(source, "source")?;
                if let Some(mask) = &layer.mask {
                    if mask.source != *source {
                        return Err("mask source identity mismatch".into());
                    }
                }
            }
            OrderedContent::Group(children) => {
                check_layers(children, domain, depth + 1, count, token)?
            }
        }
    }
    Ok(())
}

fn index_layers(
    layers: &[OrderedLayer],
    depth: usize,
    indexed: &mut Vec<compositor::IndexedLayer>,
    input: &mut u64,
    identities: &mut Vec<(Option<RasterIdentity>, Option<RasterIdentity>)>,
) -> Result<(), String> {
    for layer in layers {
        let mask = layer.mask.as_ref().map(|m| m.raster.clone());
        if let Some(mask) = &mask {
            *input = input
                .checked_add(mask.bytes().len() as u64)
                .ok_or("input size overflow")?;
        }
        let plane = match &layer.content {
            OrderedContent::Plane { raster, .. } => {
                *input = input
                    .checked_add(raster.bytes().len() as u64)
                    .ok_or("input size overflow")?;
                Some(raster.clone())
            }
            OrderedContent::Group(_) => None,
        };
        let source = match &layer.content {
            OrderedContent::Plane { source, .. } => Some(source.clone()),
            OrderedContent::Group(_) => None,
        };
        identities.push((source, layer.mask.as_ref().map(|m| m.source.clone())));
        let i = indexed.len();
        indexed.push(compositor::IndexedLayer {
            plane,
            mask,
            clip: layer.clip.map(rect),
            opacity: layer.opacity,
            depth,
            end: 0,
        });
        if let OrderedContent::Group(children) = &layer.content {
            index_layers(children, depth + 1, indexed, input, identities)?;
        }
        indexed[i].end = indexed.len();
    }
    Ok(())
}
pub(crate) fn limits() -> compositor::Limits {
    compositor::Limits {
        max_bytes: 64 * 1024 * 1024,
        max_work: 16 * 1024 * 1024,
        parent_bytes: 0,
    }
}
impl PreparedRaster {
    pub fn new(
        domain: ResourceDomain,
        geometry: RasterGeometry,
        profile: RasterProfile,
        layers: Vec<OrderedLayer>,
        token: Option<&CancellationToken>,
    ) -> Result<Self, String> {
        if geometry.format != RasterFormat::Rgba8 {
            return Err("output requires rgba8 raster".into());
        }
        geometry.byte_len()?;
        check_layers(&layers, &domain, 0, &mut 0, token)?;
        let mut indexed = Vec::new();
        let mut input_bytes = 0;
        let mut identities = Vec::new();
        index_layers(&layers, 0, &mut indexed, &mut input_bytes, &mut identities)?;
        let (bytes, work) = compositor::estimate_indexed(
            rect(geometry),
            geometry.stride as usize,
            &indexed,
            limits(),
            token,
        )
        .map_err(str::to_owned)?;
        Ok(Self {
            geometry,
            profile,
            layers: indexed,
            input_bytes,
            _identities: identities,
            receipt: CostReceipt { bytes, work },
            domain,
        })
    }
    pub fn receipt(&self) -> CostReceipt {
        self.receipt
    }
    pub fn render(&self, token: Option<&CancellationToken>) -> Result<OwnedRaster, String> {
        if token.is_some_and(CancellationToken::is_cancelled) {
            return Err("cancelled".into());
        }
        let CostReceipt { bytes, work } = self.receipt;
        // Inputs and the output are leased separately. Reserve maximum nested
        // scratch here. The compositor charges any excess allocator capacity.
        let output_len = self.geometry.byte_len()? as u64;
        let scratch = bytes
            .checked_sub(self.input_bytes)
            .and_then(|n| n.checked_sub(output_len))
            .ok_or("invalid receipt")?;
        // OwnedRaster admits output initialization separately. Together these
        // reservations equal the compositor's complete runtime work estimate.
        let remaining_work = work.checked_sub(output_len).ok_or("invalid work receipt")?;
        let _active = self.domain.reserve_sampler(SamplerUse {
            bytes: scratch,
            work: remaining_work,
        })?;
        let geometry = self.geometry;
        let _profile = self.profile;
        OwnedRaster::allocate(&self.domain, geometry, 0, token, |out| {
            compositor::compose_indexed_into(
                rect(geometry),
                geometry.stride as usize,
                &self.layers,
                token,
                &self.domain,
                out,
            )
        })
    }
}

/// A retained latest frame. Failed or cancelled renders leave it unchanged.
pub struct RasterSession {
    request: PreparedRaster,
    latest: Option<OwnedRaster>,
}
impl RasterSession {
    pub fn new(request: PreparedRaster) -> Self {
        Self {
            request,
            latest: None,
        }
    }
    pub fn latest(&self) -> Option<OwnedRaster> {
        self.latest.clone()
    }
    pub fn render(&mut self, token: Option<&CancellationToken>) -> Result<OwnedRaster, String> {
        self.render_with_hook(token, || {})
    }
    /// Keep the current request and frame live while rendering a replacement.
    /// Commit the new pair after rendering and the cancellation check succeed.
    pub fn replace_request(
        &mut self,
        request: PreparedRaster,
        token: Option<&CancellationToken>,
    ) -> Result<OwnedRaster, String> {
        self.replace_with_hook(request, token, || {})
    }
    fn replace_with_hook(
        &mut self,
        request: PreparedRaster,
        token: Option<&CancellationToken>,
        hook: impl FnOnce(),
    ) -> Result<OwnedRaster, String> {
        if !self.request.domain.same_domain(&request.domain) {
            return Err("request belongs to another resource domain".into());
        }
        let frame = request.render(token)?;
        hook();
        if token.is_some_and(CancellationToken::is_cancelled) {
            return Err("cancelled".into());
        }
        self.request = request;
        self.latest = Some(frame.clone());
        Ok(frame)
    }
    fn render_with_hook(
        &mut self,
        token: Option<&CancellationToken>,
        hook: impl FnOnce(),
    ) -> Result<OwnedRaster, String> {
        let frame = self.request.render(token)?;
        hook();
        if token.is_some_and(CancellationToken::is_cancelled) {
            return Err("cancelled".into());
        }
        self.latest = Some(frame.clone());
        Ok(frame)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ResourceLimitsV1, SamplerLimits};

    fn domain(bytes: u64) -> ResourceDomain {
        ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits {
                bytes,
                work: 1_000_000,
            },
        )
        .unwrap()
    }
    fn geometry(x: i32, width: u32, format: RasterFormat) -> RasterGeometry {
        RasterGeometry {
            x,
            y: 3,
            width,
            height: 1,
            stride: width * if format == RasterFormat::Rgba8 { 4 } else { 1 },
            format,
        }
    }
    fn raster(d: &ResourceDomain, g: RasterGeometry, data: &[u8]) -> OwnedRaster {
        OwnedRaster::allocate(d, g, data.len() as u64, None, |out| {
            out.copy_from_slice(data);
            Ok(())
        })
        .unwrap()
    }
    fn plane(raster: OwnedRaster, identity: &str) -> OrderedLayer {
        OrderedLayer {
            content: OrderedContent::Plane {
                raster,
                source: RasterIdentity(identity.into()),
            },
            clip: None,
            mask: None,
            opacity: 255,
        }
    }
    fn prepare(d: &ResourceDomain, g: RasterGeometry, layers: Vec<OrderedLayer>) -> PreparedRaster {
        PreparedRaster::new(
            d.clone(),
            g,
            RasterProfile::ExperimentalStraightEncodedBytes,
            layers,
            None,
        )
        .unwrap()
    }
    #[test]
    fn indexed_matches_borrowed_nested_masked_composition_and_cost() {
        let d = domain(100_000);
        let g = geometry(-1, 2, RasterFormat::Rgba8);
        let a = raster(&d, g, &[200, 10, 20, 128, 1, 2, 3, 0]);
        let b = raster(&d, g, &[5, 40, 220, 190, 20, 60, 90, 255]);
        let m = raster(&d, geometry(-1, 2, RasterFormat::Alpha8), &[90, 200]);
        let mut child = plane(a.clone(), "a");
        child.mask = Some(LinkedMask {
            raster: m.clone(),
            source: RasterIdentity("a".into()),
        });
        let group = OrderedLayer {
            content: OrderedContent::Group(vec![child, plane(b.clone(), "b")]),
            clip: Some(geometry(0, 1, RasterFormat::Rgba8)),
            mask: None,
            opacity: 137,
        };
        let prepared = prepare(
            &d,
            g,
            vec![plane(a.clone(), "a"), group, plane(b.clone(), "b")],
        );
        fn to_plane(r: &OwnedRaster) -> compositor::Plane<'_> {
            compositor::Plane {
                rect: rect(r.geometry()),
                stride: r.geometry().stride as usize,
                bytes: r.bytes(),
            }
        }
        let children = [
            compositor::Layer {
                content: compositor::Content::Plane(to_plane(&a)),
                clip: None,
                mask: Some(compositor::Mask {
                    rect: rect(m.geometry()),
                    stride: m.geometry().stride as usize,
                    bytes: m.bytes(),
                }),
                opacity: 255,
            },
            compositor::Layer {
                content: compositor::Content::Plane(to_plane(&b)),
                clip: None,
                mask: None,
                opacity: 255,
            },
        ];
        let borrowed = [
            compositor::Layer {
                content: compositor::Content::Plane(to_plane(&a)),
                clip: None,
                mask: None,
                opacity: 255,
            },
            compositor::Layer {
                content: compositor::Content::Group(&children),
                clip: Some(rect(geometry(0, 1, RasterFormat::Rgba8))),
                mask: None,
                opacity: 137,
            },
            compositor::Layer {
                content: compositor::Content::Plane(to_plane(&b)),
                clip: None,
                mask: None,
                opacity: 255,
            },
        ];
        let cost =
            compositor::estimate(rect(g), g.stride as usize, &borrowed, limits(), None).unwrap();
        assert_eq!((prepared.receipt().bytes, prepared.receipt().work), cost);
        let expected =
            compositor::compose(rect(g), g.stride as usize, &borrowed, limits(), None).unwrap();
        assert_eq!(prepared.render(None).unwrap().bytes(), expected);
    }

    #[test]
    fn maximum_breadth_renders_on_small_stack() {
        std::thread::Builder::new()
            .stack_size(128 * 1024)
            .spawn(|| {
                let d = domain(100_000);
                let g = geometry(0, 1, RasterFormat::Rgba8);
                let p = raster(&d, g, &[7, 8, 9, 255]);
                let layers = (0..256)
                    .map(|i| {
                        if i % 2 == 0 {
                            plane(p.clone(), "a")
                        } else {
                            OrderedLayer {
                                content: OrderedContent::Group(Vec::new()),
                                clip: None,
                                mask: None,
                                opacity: 255,
                            }
                        }
                    })
                    .collect();
                let prepared = prepare(&d, g, layers);
                assert_eq!(prepared.render(None).unwrap().bytes(), &[7, 8, 9, 255]);
                let groups = (0..256)
                    .map(|_| OrderedLayer {
                        content: OrderedContent::Group(Vec::new()),
                        clip: None,
                        mask: None,
                        opacity: 255,
                    })
                    .collect();
                assert_eq!(
                    prepare(&d, g, groups).render(None).unwrap().bytes(),
                    &[0, 0, 0, 0]
                );
                let token = CancellationToken::new();
                token.cancel();
                assert!(matches!(prepared.render(Some(&token)), Err(e) if e == "cancelled"));
            })
            .unwrap()
            .join()
            .unwrap();
    }
    #[test]
    fn deep_unvalidated_trees_drop_on_small_stack_for_all_rejection_paths() {
        std::thread::Builder::new()
            .stack_size(128 * 1024)
            .spawn(|| {
                let d = domain(10_000);
                let g = geometry(0, 1, RasterFormat::Rgba8);
                let deep = || {
                    let p = raster(&d, g, &[1, 2, 3, 255]);
                    let mut layer = plane(p, "deep");
                    for _ in 0..50_000 {
                        layer = OrderedLayer {
                            content: OrderedContent::Group(vec![layer]),
                            clip: None,
                            mask: None,
                            opacity: 255,
                        };
                    }
                    layer
                };
                let profile = RasterProfile::ExperimentalStraightEncodedBytes;
                let mut invalid = g;
                invalid.width = 0;
                assert!(PreparedRaster::new(d.clone(), invalid, profile, vec![deep()], None).is_err());
                assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);

                let cancelled = CancellationToken::new();
                cancelled.cancel();
                assert!(PreparedRaster::new(d.clone(), g, profile, vec![deep()], Some(&cancelled)).is_err());
                assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);

                assert!(matches!(PreparedRaster::new(d.clone(), g, profile, vec![deep()], None), Err(e) if e == "group depth exceeded"));
                assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);

                let mut layers = Vec::new();
                for _ in 0..256 {
                    layers.push(OrderedLayer {
                        content: OrderedContent::Group(Vec::new()),
                        clip: None,
                        mask: None,
                        opacity: 255,
                    });
                }
                layers.push(deep());
                assert!(matches!(PreparedRaster::new(d.clone(), g, profile, layers, None), Err(e) if e == "layer count exceeded"));
                assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);

                let never_submitted = deep();
                drop(never_submitted);
                assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);
            })
            .unwrap()
            .join()
            .unwrap();
    }
    #[test]
    fn ordered_groups_masks_and_global_geometry() {
        let d = domain(10_000);
        let g = geometry(-1, 2, RasterFormat::Rgba8);
        let red = raster(&d, g, &[255, 0, 0, 255, 255, 0, 0, 255]);
        let blue = raster(&d, g, &[0, 0, 255, 255, 0, 0, 255, 255]);
        let mask = raster(&d, geometry(-1, 2, RasterFormat::Alpha8), &[255, 128]);
        let group = OrderedLayer {
            content: OrderedContent::Group(vec![
                plane(red.clone(), "red"),
                plane(blue.clone(), "blue"),
            ]),
            clip: Some(geometry(0, 1, RasterFormat::Rgba8)),
            mask: Some(LinkedMask {
                raster: mask,
                source: RasterIdentity("group".into()),
            }),
            opacity: 128,
        };
        let out = prepare(&d, g, vec![group]).render(None).unwrap();
        assert_eq!(out.geometry(), g);
        assert_eq!(out.bytes(), &[0, 0, 0, 0, 0, 0, 255, 64]);
        let one = geometry(0, 1, RasterFormat::Rgba8);
        let a = prepare(
            &d,
            one,
            vec![plane(red.clone(), "red"), plane(blue.clone(), "blue")],
        )
        .render(None)
        .unwrap();
        let b = prepare(&d, one, vec![plane(blue, "blue"), plane(red, "red")])
            .render(None)
            .unwrap();
        assert_eq!(a.bytes(), &[0, 0, 255, 255]);
        assert_eq!(b.bytes(), &[255, 0, 0, 255]);
    }
    #[test]
    fn rectangle_and_image_keep_original_order() {
        use crate::backing_grid::BackingGrid;
        use crate::rectangle_raster::{rasterize_rectangle, RectangleRequest};
        let d = domain(100_000);
        let mut g = geometry(0, 1, RasterFormat::Rgba8);
        g.y = 0;
        let shape = rasterize_rectangle(
            &d,
            RectangleRequest {
                grid: BackingGrid::new([1, 1], [1, 1], [1.0, 1.0], 1.0).unwrap(),
                logical_edges: [0.0, 0.0, 1.0, 1.0],
                rgba: [255, 0, 0, 128],
                destination: g,
            },
            None,
        )
        .unwrap();
        let image = raster(&d, g, &[0, 0, 255, 255]);
        let identity = format!("{:02x?}", shape.identity());
        let first = prepare(
            &d,
            g,
            vec![
                plane(image.clone(), "image"),
                plane(shape.raster().clone(), &identity),
            ],
        )
        .render(None)
        .unwrap();
        let second = prepare(
            &d,
            g,
            vec![
                plane(shape.raster().clone(), &identity),
                plane(image, "image"),
            ],
        )
        .render(None)
        .unwrap();
        assert_eq!(first.bytes(), &[128, 0, 127, 255]);
        assert_eq!(second.bytes(), &[0, 0, 255, 255]);
    }
    #[test]
    fn layer_count_is_bounded_before_adapter_recursion() {
        let d = domain(10_000);
        let g = geometry(0, 1, RasterFormat::Rgba8);
        let p = raster(&d, g, &[1, 2, 3, 255]);
        let layers = (0..257).map(|_| plane(p.clone(), "a")).collect();
        assert!(
            matches!(PreparedRaster::new(d, g, RasterProfile::ExperimentalStraightEncodedBytes, layers, None), Err(e) if e == "layer count exceeded")
        );
    }
    #[test]
    fn rejects_cross_domain_bad_mask_format_and_identity() {
        let d = domain(10_000);
        let other = domain(10_000);
        let g = geometry(0, 1, RasterFormat::Rgba8);
        let p = raster(&d, g, &[1, 2, 3, 255]);
        let m = raster(&d, geometry(0, 1, RasterFormat::Alpha8), &[128]);
        let mut l = plane(p.clone(), "a");
        l.mask = Some(LinkedMask {
            raster: m,
            source: RasterIdentity("b".into()),
        });
        assert!(PreparedRaster::new(
            d.clone(),
            g,
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![l],
            None
        )
        .is_err());
        let mut l = plane(p.clone(), "a");
        l.mask = Some(LinkedMask {
            raster: p.clone(),
            source: RasterIdentity("a".into()),
        });
        assert!(PreparedRaster::new(
            d,
            g,
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![l],
            None
        )
        .is_err());
        assert!(PreparedRaster::new(
            other,
            g,
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![plane(p, "a")],
            None
        )
        .is_err());
    }
    #[test]
    fn resize_replacement_is_transactional_and_same_domain() {
        let d = domain(32);
        let g = geometry(0, 1, RasterFormat::Rgba8);
        let big = geometry(0, 2, RasterFormat::Rgba8);
        let p = raster(&d, g, &[1, 2, 3, 255]);
        let original = prepare(&d, g, vec![plane(p.clone(), "a")]);
        let replacement = prepare(&d, big, vec![plane(p, "a")]);
        let mut s = RasterSession::new(original);
        let old = s.render(None).unwrap();
        let transport = old.transport_copy(&d, None).unwrap();
        let pressure = d
            .reserve_sampler(SamplerUse { bytes: 13, work: 0 })
            .unwrap();
        assert!(s.replace_request(replacement.clone(), None).is_err());
        assert_eq!(s.latest().unwrap().geometry(), g);
        drop(pressure);
        let token = CancellationToken::new();
        assert!(s
            .replace_with_hook(replacement.clone(), Some(&token), || token.cancel())
            .is_err());
        assert_eq!(s.latest().unwrap().geometry(), g);
        let next = s.replace_request(replacement, None).unwrap();
        assert_eq!(next.geometry(), big);
        assert_eq!(old.bytes(), transport.bytes());
        let other = domain(32);
        let wrong = prepare(&other, g, vec![]);
        assert!(s.replace_request(wrong, None).is_err());
        assert_eq!(s.latest().unwrap().geometry(), big);
        let mut empty = RasterSession::new(prepare(&d, g, vec![]));
        assert!(empty
            .replace_request(prepare(&other, g, vec![]), None)
            .is_err());
        assert!(empty.latest().is_none());
    }
    #[test]
    fn retained_frames_failure_cancellation_and_repeated_work() {
        let d = domain(28);
        let g = geometry(0, 1, RasterFormat::Rgba8);
        let p = raster(&d, g, &[9, 8, 7, 255]);
        let once = prepare(&d, g, vec![plane(p.clone(), "a")]);
        let twice = prepare(&d, g, vec![plane(p.clone(), "a"), plane(p, "a")]);
        assert!(twice.receipt().work > once.receipt().work);
        let mut session = RasterSession::new(once);
        let old = session.render(None).unwrap();
        let pressure = d
            .reserve_sampler(SamplerUse { bytes: 17, work: 0 })
            .unwrap();
        assert!(session.render(None).is_err());
        assert_eq!(session.latest().unwrap().bytes(), old.bytes());
        drop(pressure);
        let cancelled = CancellationToken::new();
        cancelled.cancel();
        assert!(session.render(Some(&cancelled)).is_err());
        assert_eq!(session.latest().unwrap().bytes(), old.bytes());
        let at_publish = CancellationToken::new();
        assert!(session
            .render_with_hook(Some(&at_publish), || at_publish.cancel())
            .is_err());
        assert_eq!(session.latest().unwrap().bytes(), old.bytes());
        let new = session.render(None).unwrap();
        assert_eq!(new.bytes(), old.bytes());
        // Input, latest and externally retained old result all remain charged.
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 12);
        drop(old);
        drop(new);
        drop(session);
        drop(twice);
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 0);
    }
    #[test]
    fn compositor_receipt_includes_one_output_initialization() {
        let g = geometry(0, 2, RasterFormat::Rgba8);
        let probe = domain(64);
        let receipt = prepare(&probe, g, vec![]).receipt();
        let make = |work| {
            ResourceDomain::with_sampler_limits(
                ResourceLimitsV1 {
                    plans: 1,
                    selections: 1,
                    results: 1,
                    active_calls: 1,
                    plan_wire_bytes: 1,
                },
                SamplerLimits { bytes: 64, work },
            )
            .unwrap()
        };
        let exact = make(receipt.work);
        assert!(prepare(&exact, g, vec![]).render(None).is_ok());
        let insufficient = make(receipt.work - 1);
        assert!(prepare(&insufficient, g, vec![]).render(None).is_err());
        assert_eq!(
            insufficient.sampler_snapshot().unwrap(),
            SamplerUse::default()
        );
    }
}
