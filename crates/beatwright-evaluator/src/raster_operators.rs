//! Experimental pre-allocation requests for the owned raster bridge.
use crate::backing_grid::BackingGrid;
use crate::fitted_image::FitSample;
use crate::image_sampler::UnitSample;
use crate::raster_bridge::{
    CostReceipt, LinkedMask, OrderedContent, OrderedLayer, PreparedRaster, RasterIdentity,
    RasterProfile,
};
use crate::raster_storage::{OwnedAlphaSource, OwnedRasterSource, RasterFormat, RasterGeometry};
use crate::rectangle_raster::{preflight_rectangle, rasterize_rectangle, RectangleRequest};
use crate::{CancellationToken, ResourceDomain, SamplerUse};
use std::sync::Arc;

#[derive(Clone)]
pub enum RasterOperator {
    AlphaPaint {
        source: OwnedAlphaSource,
        translation: [i32; 2],
        destination: RasterGeometry,
        paint: [u8; 4],
    },
    Rectangle(RectangleRequest),
    UnitSample {
        source: OwnedRasterSource,
        translation: [f64; 2],
        destination: RasterGeometry,
    },
    FitSample {
        source: OwnedRasterSource,
        grid: BackingGrid,
        translation: [f64; 2],
        destination: RasterGeometry,
    },
}
impl RasterOperator {
    fn produce(
        &self,
        domain: &ResourceDomain,
        token: Option<&CancellationToken>,
    ) -> Result<crate::raster_storage::OwnedRaster, String> {
        match self {
            Self::AlphaPaint {
                source,
                translation,
                destination,
                paint,
            } => crate::alpha_paint::paint_alpha(
                domain,
                source,
                *translation,
                *destination,
                *paint,
                token,
            ),
            Self::Rectangle(r) => Ok(rasterize_rectangle(domain, r.clone(), token)?
                .raster()
                .clone()),
            Self::UnitSample {
                source,
                translation,
                destination,
            } => source.sample_unit(domain, *translation, *destination, token),
            Self::FitSample {
                source,
                grid,
                translation,
                destination,
            } => source.sample_fit(domain, grid, *translation, *destination, token),
        }
    }
}
#[derive(Clone)]
pub enum OperatorContent {
    Plane {
        operator: RasterOperator,
        source: RasterIdentity,
    },
    Group(Vec<OperatorLayer>),
}
#[derive(Clone)]
pub struct OperatorLayer {
    pub content: OperatorContent,
    pub clip: Option<RasterGeometry>,
    pub mask: Option<LinkedMask>,
    pub opacity: u8,
}
impl Drop for OperatorLayer {
    fn drop(&mut self) {
        if let OperatorContent::Group(children) = &mut self.content {
            let mut pending = std::mem::take(children);
            while let Some(mut layer) = pending.pop() {
                if let OperatorContent::Group(children) = &mut layer.content {
                    pending.append(children);
                }
            }
        }
    }
}
/// Additional bytes requested beyond retained sources and masks, plus peak
/// active work. Runtime admission also checks excess allocator capacity.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct OperatorReceipt {
    pub derived_bytes: u64,
    pub composition: CostReceipt,
    pub additional_peak_bytes: u64,
    pub peak_work: u64,
    pub producer_work: u64,
}
/// Structural streaming estimates. The work limit applies to concurrent operations.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct StreamingReceipt {
    pub all_derived_bytes: u64,
    pub peak_derived_bytes: u64,
    pub nested_scratch_bytes: u64,
    pub additional_peak_bytes: u64,
    pub cumulative_producer_work: u64,
    pub peak_concurrent_work: u64,
}
#[derive(Clone)]
pub struct OperatorRequest {
    domain: ResourceDomain,
    geometry: RasterGeometry,
    profile: RasterProfile,
    layers: Vec<OperatorLayer>,
    receipt: OperatorReceipt,
    streaming: StreamingReceipt,
}
fn cancelled(token: Option<&CancellationToken>) -> Result<(), String> {
    if token.is_some_and(CancellationToken::is_cancelled) {
        Err("cancelled".into())
    } else {
        Ok(())
    }
}
impl OperatorRequest {
    pub fn new(
        domain: ResourceDomain,
        geometry: RasterGeometry,
        profile: RasterProfile,
        layers: Vec<OperatorLayer>,
        token: Option<&CancellationToken>,
    ) -> Result<Self, String> {
        Self::new_with_hook(domain, geometry, profile, layers, token, false, || {})
    }

    /// Opt in to streaming admission while retaining the same structural limits.
    pub fn new_streaming(
        domain: ResourceDomain,
        geometry: RasterGeometry,
        profile: RasterProfile,
        layers: Vec<OperatorLayer>,
        token: Option<&CancellationToken>,
    ) -> Result<Self, String> {
        Self::new_with_hook(domain, geometry, profile, layers, token, true, || {})
    }

    fn new_with_hook(
        domain: ResourceDomain,
        geometry: RasterGeometry,
        profile: RasterProfile,
        layers: Vec<OperatorLayer>,
        token: Option<&CancellationToken>,
        streaming_admission: bool,
        before_publish: impl FnOnce(),
    ) -> Result<Self, String> {
        cancelled(token)?;
        if geometry.format != RasterFormat::Rgba8 {
            return Err("output requires rgba8 raster".into());
        }
        let output = geometry.byte_len()? as u64;
        let pixels = u64::from(geometry.width) * u64::from(geometry.height);
        let (
            mut nodes,
            mut groups,
            mut depth,
            mut input,
            mut derived,
            mut producer_work,
            mut peak_producer,
            mut peak_derived,
            mut peak_producer_bytes,
            mut materializing_producer_peak,
        ) = (0u64, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64);
        // One sibling iterator per admitted depth, independent of sibling count.
        let mut frames: [Option<std::slice::Iter<'_, OperatorLayer>>;
            crate::raster_bridge::DEPTH_LIMIT + 1] = std::array::from_fn(|_| None);
        frames[0] = Some(layers.iter());
        let mut current_depth = 0usize;
        loop {
            let Some(layer) = frames[current_depth].as_mut().unwrap().next() else {
                frames[current_depth] = None;
                if current_depth == 0 {
                    break;
                }
                current_depth -= 1;
                continue;
            };
            let d = current_depth as u64;
            cancelled(token)?;
            nodes += 1;
            if nodes > crate::raster_bridge::LAYER_LIMIT as u64 {
                return Err("layer count exceeded".into());
            }
            depth = depth.max(d);
            if layer.clip.is_some_and(|c| c.width == 0 || c.height == 0) {
                return Err("invalid clip".into());
            }
            if let Some(mask) = &layer.mask {
                if mask.raster.geometry().format != RasterFormat::Alpha8 {
                    return Err("mask requires alpha8 raster".into());
                }
                if !mask.raster.belongs_to(&domain) {
                    return Err("mask belongs to another resource domain".into());
                }
                crate::raster_bridge::validate_identity(&mask.source, "source")?;
                input = input
                    .checked_add(mask.raster.bytes().len() as u64)
                    .ok_or("input size overflow")?;
            }
            match &layer.content {
                OperatorContent::Group(children) => {
                    if d + 1 > crate::raster_bridge::DEPTH_LIMIT as u64 {
                        return Err("group depth exceeded".into());
                    }
                    depth = depth.max(d + 1);
                    groups += 1;
                    current_depth += 1;
                    frames[current_depth] = Some(children.iter());
                }
                OperatorContent::Plane { operator, source } => {
                    crate::raster_bridge::validate_identity(source, "source")?;
                    if layer.mask.as_ref().is_some_and(|m| m.source != *source) {
                        return Err("mask source identity mismatch".into());
                    }
                    let (g, work) = match operator {
                        RasterOperator::AlphaPaint {
                            source,
                            translation,
                            destination,
                            ..
                        } => {
                            if !source.raster().belongs_to(&domain) {
                                return Err("alpha belongs to another resource domain".into());
                            }
                            input = input
                                .checked_add(source.raster().bytes().len() as u64)
                                .ok_or("input size overflow")?;
                            (
                                *destination,
                                crate::alpha_paint::preflight_alpha_paint(
                                    source,
                                    *translation,
                                    *destination,
                                )?,
                            )
                        }
                        RasterOperator::Rectangle(r) => (r.destination, preflight_rectangle(r)?),
                        RasterOperator::UnitSample {
                            source,
                            translation,
                            destination,
                        } => {
                            if !source.raster().belongs_to(&domain) {
                                return Err("source belongs to another resource domain".into());
                            }
                            let sg = source.raster().geometry();
                            (
                                *destination,
                                UnitSample::prepare(
                                    sg.width,
                                    sg.height,
                                    *translation,
                                    *destination,
                                )?
                                .work,
                            )
                        }
                        RasterOperator::FitSample {
                            source,
                            grid,
                            translation,
                            destination,
                        } => {
                            if !source.raster().belongs_to(&domain) {
                                return Err("source belongs to another resource domain".into());
                            }
                            let sg = source.raster().geometry();
                            (
                                *destination,
                                FitSample::prepare(
                                    grid,
                                    [sg.width, sg.height],
                                    *translation,
                                    *destination,
                                )?
                                .work,
                            )
                        }
                    };
                    let len = g.byte_len()? as u64;
                    let transient = if matches!(operator, RasterOperator::FitSample { .. }) {
                        crate::fitted_image::WIDE_POLICY_ALLOWANCE_BYTES
                    } else {
                        0
                    };
                    input = input.checked_add(len).ok_or("input size overflow")?;
                    derived = derived.checked_add(len).ok_or("derived size overflow")?;
                    peak_derived = peak_derived.max(len);
                    peak_producer_bytes =
                        peak_producer_bytes.max(len.checked_add(transient).ok_or("size overflow")?);
                    materializing_producer_peak = materializing_producer_peak
                        .max(derived.checked_add(transient).ok_or("size overflow")?);
                    producer_work = producer_work.checked_add(work).ok_or("work overflow")?;
                    peak_producer = peak_producer.max(work);
                }
            }
        }
        let (composition_bytes, composition_work) = crate::device_grid_compositor::estimate_counts(
            usize::try_from(output).map_err(|_| "size overflow")?,
            usize::try_from(pixels).map_err(|_| "size overflow")?,
            usize::try_from(input).map_err(|_| "size overflow")?,
            nodes as usize,
            depth as usize,
            groups as usize,
            crate::raster_bridge::limits(),
        )
        .map_err(str::to_owned)?;
        let composition_phase_bytes = derived
            .checked_add(output.checked_mul(depth + 1).ok_or("size overflow")?)
            .ok_or("size overflow")?;
        // Producer scratch ends before composition. Earlier planes remain live
        // while each later producer allocates its own plane.
        let additional_peak_bytes = materializing_producer_peak.max(composition_phase_bytes);
        let receipt = OperatorReceipt {
            derived_bytes: derived,
            composition: CostReceipt {
                bytes: composition_bytes,
                work: composition_work,
            },
            additional_peak_bytes,
            peak_work: peak_producer.max(composition_work),
            producer_work,
        };
        let nested_scratch_bytes = output.checked_mul(depth).ok_or("size overflow")?;
        let streaming = StreamingReceipt {
            all_derived_bytes: derived,
            peak_derived_bytes: peak_derived,
            nested_scratch_bytes,
            additional_peak_bytes: output
                .checked_add(nested_scratch_bytes)
                .and_then(|n| n.checked_add(peak_producer_bytes))
                .ok_or("size overflow")?,
            cumulative_producer_work: producer_work,
            peak_concurrent_work: composition_work
                .checked_add(peak_producer)
                .ok_or("work overflow")?,
        };
        // Check capacity atomically against current leases. Producers and rendering
        // reserve their own resources later.
        let probe = domain.reserve_sampler(SamplerUse {
            bytes: if streaming_admission {
                streaming.additional_peak_bytes
            } else {
                additional_peak_bytes
            },
            work: if streaming_admission {
                streaming.peak_concurrent_work
            } else {
                receipt.peak_work
            },
        })?;
        drop(probe);
        before_publish();
        cancelled(token)?;
        Ok(Self {
            domain,
            geometry,
            profile,
            layers,
            receipt,
            streaming,
        })
    }
    pub fn receipt(&self) -> OperatorReceipt {
        self.receipt
    }
    pub fn streaming_receipt(&self) -> StreamingReceipt {
        self.streaming
    }

    /// Render one derived plane at a time. Existing frame and source leases remain live.
    pub fn render_streaming(
        &self,
        token: Option<&CancellationToken>,
    ) -> Result<crate::raster_storage::OwnedRaster, String> {
        use crate::device_grid_compositor as c;
        fn render_layers(
            domain: &ResourceDomain,
            layers: &[OperatorLayer],
            geometry: RasterGeometry,
            out: &mut [u8],
            token: Option<&CancellationToken>,
        ) -> Result<(), String> {
            for layer in layers {
                cancelled(token)?;
                enum Ready {
                    Plane(crate::raster_storage::OwnedRaster),
                    Group(c::Scratch),
                }
                let ready = match &layer.content {
                    OperatorContent::Plane { operator, .. } => {
                        Ready::Plane(operator.produce(domain, token)?)
                    }
                    OperatorContent::Group(children) => {
                        let mut pixels =
                            c::scratch(out.len(), Some(domain)).map_err(str::to_owned)?;
                        render_layers(domain, children, geometry, pixels.as_mut_slice(), token)?;
                        Ready::Group(pixels)
                    }
                };
                let content = match &ready {
                    Ready::Plane(plane) => c::BlendContent::Plane(c::raster_plane(plane)),
                    Ready::Group(pixels) => c::BlendContent::Group(pixels.as_slice()),
                };
                c::blend_layer(
                    crate::raster_bridge::rect(geometry),
                    geometry.stride as usize,
                    out,
                    layer.clip.map(crate::raster_bridge::rect),
                    layer.mask.as_ref().map(|m| c::raster_mask(&m.raster)),
                    content,
                    layer.opacity,
                    token,
                )
                .map_err(str::to_owned)?;
            }
            Ok(())
        }
        cancelled(token)?;
        let output = self.geometry.byte_len()? as u64;
        let _active = self.domain.reserve_sampler(SamplerUse {
            bytes: self.streaming.nested_scratch_bytes,
            work: self
                .receipt
                .composition
                .work
                .checked_sub(output)
                .ok_or("invalid work receipt")?,
        })?;
        let _profile = self.profile;
        crate::raster_storage::OwnedRaster::allocate(&self.domain, self.geometry, 0, token, |out| {
            render_layers(&self.domain, &self.layers, self.geometry, out, token)
        })
    }
    pub fn prepare(&self, token: Option<&CancellationToken>) -> Result<PreparedRaster, String> {
        fn build(
            domain: &ResourceDomain,
            layers: &[OperatorLayer],
            token: Option<&CancellationToken>,
        ) -> Result<Vec<OrderedLayer>, String> {
            let mut out = Vec::with_capacity(layers.len());
            for layer in layers {
                cancelled(token)?;
                let content = match &layer.content {
                    OperatorContent::Group(children) => {
                        OrderedContent::Group(build(domain, children, token)?)
                    }
                    OperatorContent::Plane { operator, source } => {
                        let raster = operator.produce(domain, token)?;
                        OrderedContent::Plane {
                            raster,
                            source: source.clone(),
                        }
                    }
                };
                out.push(OrderedLayer {
                    content,
                    clip: layer.clip,
                    mask: layer.mask.clone(),
                    opacity: layer.opacity,
                });
            }
            Ok(out)
        }
        cancelled(token)?;
        // Recheck immediately before the first derived allocation. Concurrent work
        // may still consume capacity after this probe and cause a later refusal.
        let probe = self.domain.reserve_sampler(SamplerUse {
            bytes: self.receipt.additional_peak_bytes,
            work: self.receipt.peak_work,
        })?;
        drop(probe);
        let layers = build(&self.domain, &self.layers, token)?;
        let prepared = PreparedRaster::new(
            self.domain.clone(),
            self.geometry,
            self.profile,
            layers,
            token,
        )?;
        if prepared.receipt() != self.receipt.composition {
            return Err("actual cost differs from operator receipt".into());
        }
        cancelled(token)?;
        Ok(prepared)
    }
}

/// Keeps the last successful streaming frame and request across refusals.
pub struct StreamingRasterSession {
    request: Arc<OperatorRequest>,
    latest: Option<crate::raster_storage::OwnedRaster>,
}
impl StreamingRasterSession {
    pub fn new(request: OperatorRequest) -> Self {
        Self::new_shared(Arc::new(request))
    }
    pub(crate) fn new_shared(request: Arc<OperatorRequest>) -> Self {
        Self {
            request,
            latest: None,
        }
    }
    pub fn latest(&self) -> Option<crate::raster_storage::OwnedRaster> {
        self.latest.clone()
    }
    pub fn render(
        &mut self,
        token: Option<&CancellationToken>,
    ) -> Result<crate::raster_storage::OwnedRaster, String> {
        self.render_with_hook(token, || {})
    }
    fn render_with_hook(
        &mut self,
        token: Option<&CancellationToken>,
        hook: impl FnOnce(),
    ) -> Result<crate::raster_storage::OwnedRaster, String> {
        let frame = self.request.render_streaming(token)?;
        let latest = frame.clone();
        hook();
        cancelled(token)?;
        // The check above is the cooperative commit boundary. Retire the old
        // frame only after the new one is published.
        let old_frame = std::mem::replace(&mut self.latest, Some(latest));
        drop(old_frame);
        Ok(frame)
    }
    pub fn replace_request(
        &mut self,
        request: OperatorRequest,
        token: Option<&CancellationToken>,
    ) -> Result<crate::raster_storage::OwnedRaster, String> {
        self.replace_shared_request(Arc::new(request), token)
    }
    pub(crate) fn replace_shared_request(
        &mut self,
        request: Arc<OperatorRequest>,
        token: Option<&CancellationToken>,
    ) -> Result<crate::raster_storage::OwnedRaster, String> {
        self.replace_shared_with_hook(request, token, || {})
    }
    #[cfg(test)]
    fn replace_with_hook(
        &mut self,
        request: OperatorRequest,
        token: Option<&CancellationToken>,
        hook: impl FnOnce(),
    ) -> Result<crate::raster_storage::OwnedRaster, String> {
        self.replace_shared_with_hook(Arc::new(request), token, hook)
    }
    fn replace_shared_with_hook(
        &mut self,
        request: Arc<OperatorRequest>,
        token: Option<&CancellationToken>,
        hook: impl FnOnce(),
    ) -> Result<crate::raster_storage::OwnedRaster, String> {
        if !self.request.domain.same_domain(&request.domain) {
            return Err("request belongs to another resource domain".into());
        }
        let frame = request.render_streaming(token)?;
        let latest = frame.clone();
        hook();
        cancelled(token)?;
        // Publish both fields without retiring either old owner between them.
        // Cancellation during retirement is after this cooperative boundary.
        let old_request = std::mem::replace(&mut self.request, request);
        let old_frame = std::mem::replace(&mut self.latest, Some(latest));
        drop(old_request);
        drop(old_frame);
        Ok(frame)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::backing_grid::BackingGrid;
    use crate::raster_storage::{OwnedRaster, RasterFormat};
    use crate::{ResourceLimitsV1, SamplerLimits};
    fn domain(bytes: u64, work: u64) -> ResourceDomain {
        ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits { bytes, work },
        )
        .unwrap()
    }
    fn geometry() -> RasterGeometry {
        RasterGeometry {
            format: RasterFormat::Rgba8,
            x: 0,
            y: 0,
            width: 1,
            height: 1,
            stride: 4,
        }
    }
    fn rect(color: [u8; 4]) -> OperatorLayer {
        OperatorLayer {
            content: OperatorContent::Plane {
                operator: RasterOperator::Rectangle(RectangleRequest {
                    grid: BackingGrid::new([1, 1], [1, 1], [1.0, 1.0], 1.0).unwrap(),
                    logical_edges: [0.0, 0.0, 1.0, 1.0],
                    rgba: color,
                    destination: geometry(),
                }),
                source: RasterIdentity("shape".into()),
            },
            clip: None,
            mask: None,
            opacity: 255,
        }
    }
    fn request(d: &ResourceDomain, layers: Vec<OperatorLayer>) -> Result<OperatorRequest, String> {
        OperatorRequest::new(
            d.clone(),
            geometry(),
            RasterProfile::ExperimentalStraightEncodedBytes,
            layers,
            None,
        )
    }
    #[test]
    fn ordering_and_nested_groups_match_receipt() {
        let d = domain(1000, 100_000);
        let group = OperatorLayer {
            content: OperatorContent::Group(vec![rect([255, 0, 0, 255]), rect([0, 0, 255, 255])]),
            clip: Some(geometry()),
            mask: None,
            opacity: 128,
        };
        let plan = request(&d, vec![group]).unwrap();
        assert_eq!(plan.receipt().derived_bytes, 8);
        let p = plan.prepare(None).unwrap();
        assert_eq!(p.receipt(), plan.receipt().composition);
        assert_eq!(p.render(None).unwrap().bytes(), &[0, 0, 255, 128]);
    }
    #[test]
    fn invalid_later_operator_and_budget_refuse_before_allocation() {
        let d = domain(1000, 100_000);
        let mut bad = rect([1, 2, 3, 255]);
        if let OperatorContent::Plane {
            operator: RasterOperator::Rectangle(r),
            ..
        } = &mut bad.content
        {
            r.logical_edges[0] = f64::NAN;
        }
        assert!(request(&d, vec![rect([1, 2, 3, 255]), bad]).is_err());
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
        let narrow = domain(7, 100_000);
        assert!(request(&narrow, vec![rect([1, 2, 3, 255])]).is_err());
        assert_eq!(narrow.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn cancellation_and_live_pressure_preserve_leases() {
        let d = domain(16, 100_000);
        let p = request(&d, vec![rect([1, 2, 3, 255])]).unwrap();
        let token = CancellationToken::new();
        token.cancel();
        assert!(p.prepare(Some(&token)).is_err());
        let held = OwnedRaster::allocate(&d, geometry(), 0, None, |_| Ok(())).unwrap();
        let pressure = d.reserve_sampler(SamplerUse { bytes: 5, work: 0 }).unwrap();
        assert!(p.prepare(None).is_err());
        drop(pressure);
        drop(held);
        assert!(p.prepare(None).is_ok());
    }
    #[test]
    fn shared_source_is_retained_once_and_each_use_is_sampled() {
        let d = domain(1000, 100_000);
        let source = OwnedRasterSource::decode_cold(&d, 1, 1, 4, None, |out| {
            out.copy_from_slice(&[5, 6, 7, 255]);
            Ok(())
        })
        .unwrap();
        let layer = || OperatorLayer {
            content: OperatorContent::Plane {
                operator: RasterOperator::UnitSample {
                    source: source.clone(),
                    translation: [0.0, 0.0],
                    destination: geometry(),
                },
                source: RasterIdentity("image".into()),
            },
            clip: None,
            mask: None,
            opacity: 255,
        };
        let plan = request(&d, vec![layer(), layer()]).unwrap();
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 4);
        assert_eq!(plan.receipt().derived_bytes, 8);
        let prepared = plan.prepare(None).unwrap();
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 12);
        assert_eq!(prepared.render(None).unwrap().bytes(), &[5, 6, 7, 255]);
    }

    #[test]
    fn fitted_operator_receipt_and_retained_frame_retry() {
        fn source(d: &ResourceDomain) -> OwnedRasterSource {
            OwnedRasterSource::decode_cold(d, 1, 1, 4, None, |out| {
                out.copy_from_slice(&[19, 37, 73, 255]);
                Ok(())
            })
            .unwrap()
        }
        fn fit(source: OwnedRasterSource) -> OperatorLayer {
            OperatorLayer {
                content: OperatorContent::Plane {
                    operator: RasterOperator::FitSample {
                        source,
                        grid: BackingGrid::new([2, 2], [1, 1], [2.0, 2.0], 1.5).unwrap(),
                        translation: [0.0, 0.0],
                        destination: geometry(),
                    },
                    source: RasterIdentity("fitted-image".into()),
                },
                clip: None,
                mask: None,
                opacity: 255,
            }
        }
        let ample = domain(100_000, 100_000);
        let receipt = OperatorRequest::new_streaming(
            ample.clone(),
            geometry(),
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![fit(source(&ample))],
            None,
        )
        .unwrap()
        .streaming_receipt();
        assert!(
            receipt.additional_peak_bytes >= crate::fitted_image::WIDE_POLICY_ALLOWANCE_BYTES + 8
        );
        let exact = domain(
            4 + receipt.additional_peak_bytes,
            receipt.peak_concurrent_work,
        );
        let exact_source = source(&exact);
        let p = OperatorRequest::new_streaming(
            exact.clone(),
            geometry(),
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![fit(exact_source)],
            None,
        )
        .unwrap();
        assert!(p.render_streaming(None).is_ok());
        let one_byte = domain(
            4 + receipt.additional_peak_bytes - 1,
            receipt.peak_concurrent_work,
        );
        assert!(OperatorRequest::new_streaming(
            one_byte.clone(),
            geometry(),
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![fit(source(&one_byte))],
            None,
        )
        .is_err());
        let one_work = domain(
            4 + receipt.additional_peak_bytes,
            receipt.peak_concurrent_work - 1,
        );
        assert!(OperatorRequest::new_streaming(
            one_work.clone(),
            geometry(),
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![fit(source(&one_work))],
            None,
        )
        .is_err());

        let roomy = domain(100_000, 100_000);
        let shared = source(&roomy);
        let new_request = || {
            OperatorRequest::new_streaming(
                roomy.clone(),
                geometry(),
                RasterProfile::ExperimentalStraightEncodedBytes,
                vec![fit(shared.clone())],
                None,
            )
            .unwrap()
        };
        let mut session = StreamingRasterSession::new(new_request());
        let old = session.render(None).unwrap();
        let transport = old.transport_copy(&roomy, None).unwrap();
        let replacement = new_request();
        let available = 100_000 - roomy.sampler_snapshot().unwrap().bytes;
        let pressure = roomy
            .reserve_sampler(SamplerUse {
                bytes: available - receipt.additional_peak_bytes + 1,
                work: 0,
            })
            .unwrap();
        assert!(session.replace_request(replacement, None).is_err());
        assert_eq!(session.latest().unwrap().bytes(), old.bytes());
        drop(pressure);
        assert_eq!(
            session
                .replace_request(new_request(), None)
                .unwrap()
                .bytes(),
            old.bytes()
        );
        drop(transport);
    }
    #[test]
    fn mixed_fit_and_unit_account_only_overlapping_producer_bytes() {
        fn mixed(
            d: &ResourceDomain,
            fit_first: bool,
            streaming: bool,
        ) -> Result<OperatorRequest, String> {
            let source = OwnedRasterSource::decode_cold(d, 1, 1, 4, None, |out| {
                out.copy_from_slice(&[13, 99, 201, 255]);
                Ok(())
            })?;
            let fit = OperatorLayer {
                content: OperatorContent::Plane {
                    operator: RasterOperator::FitSample {
                        source: source.clone(),
                        grid: BackingGrid::new([1, 1], [1, 1], [1.0, 1.0], 1.0)?,
                        translation: [0.0, 0.0],
                        destination: geometry(),
                    },
                    source: RasterIdentity("fit".into()),
                },
                clip: None,
                mask: None,
                opacity: 255,
            };
            let unit = OperatorLayer {
                content: OperatorContent::Plane {
                    operator: RasterOperator::UnitSample {
                        source,
                        translation: [0.0, 0.0],
                        destination: RasterGeometry {
                            width: 4096,
                            stride: 16_384,
                            ..geometry()
                        },
                    },
                    source: RasterIdentity("unit".into()),
                },
                clip: None,
                mask: None,
                opacity: 255,
            };
            let layers = if fit_first {
                vec![fit, unit]
            } else {
                vec![unit, fit]
            };
            if streaming {
                OperatorRequest::new_streaming(
                    d.clone(),
                    geometry(),
                    RasterProfile::ExperimentalStraightEncodedBytes,
                    layers,
                    None,
                )
            } else {
                OperatorRequest::new(
                    d.clone(),
                    geometry(),
                    RasterProfile::ExperimentalStraightEncodedBytes,
                    layers,
                    None,
                )
            }
        }
        for fit_first in [true, false] {
            for streaming in [true, false] {
                let ample = domain(100_000, 1_000_000);
                let probe = mixed(&ample, fit_first, streaming).unwrap();
                let peak = if streaming {
                    probe.streaming_receipt().additional_peak_bytes
                } else {
                    probe.receipt().additional_peak_bytes
                };
                assert_eq!(
                    peak,
                    if streaming || fit_first {
                        16_392
                    } else {
                        32_772
                    }
                );
                let exact = domain(4 + peak, 1_000_000);
                let request = mixed(&exact, fit_first, streaming).unwrap();
                let frame = if streaming {
                    request.render_streaming(None).unwrap()
                } else {
                    request.prepare(None).unwrap().render(None).unwrap()
                };
                assert_eq!(frame.bytes(), &[13, 99, 201, 255]);
                let below = domain(4 + peak - 1, 1_000_000);
                assert!(mixed(&below, fit_first, streaming).is_err());
                assert_eq!(below.sampler_snapshot().unwrap().bytes, 0);
                for bystander_before in [true, false] {
                    let pressured = domain(4 + peak + 64, 1_000_000);
                    let mut bystander = None;
                    if bystander_before {
                        bystander = Some(
                            pressured
                                .reserve_sampler(SamplerUse { bytes: 64, work: 0 })
                                .unwrap(),
                        );
                    }
                    let request = mixed(&pressured, fit_first, streaming).unwrap();
                    if !bystander_before {
                        bystander = Some(
                            pressured
                                .reserve_sampler(SamplerUse { bytes: 64, work: 0 })
                                .unwrap(),
                        );
                    }
                    let frame = if streaming {
                        request.render_streaming(None).unwrap()
                    } else {
                        request.prepare(None).unwrap().render(None).unwrap()
                    };
                    assert_eq!(frame.bytes(), &[13, 99, 201, 255]);
                    drop(bystander);
                }
            }
        }
    }

    #[test]
    fn linked_padded_mask_clips_and_bad_link_fails_early() {
        let d = domain(1000, 100_000);
        let mg = RasterGeometry {
            format: RasterFormat::Alpha8,
            stride: 3,
            ..geometry()
        };
        let mask = OwnedRaster::allocate(&d, mg, 1, None, |out| {
            out[0] = 128;
            Ok(())
        })
        .unwrap();
        let mut layer = rect([255, 0, 0, 255]);
        layer.mask = Some(LinkedMask {
            raster: mask.clone(),
            source: RasterIdentity("shape".into()),
        });
        let p = request(&d, vec![layer.clone()]).unwrap();
        assert_eq!(
            p.prepare(None).unwrap().render(None).unwrap().bytes(),
            &[255, 0, 0, 128]
        );
        layer.mask.as_mut().unwrap().source = RasterIdentity("other".into());
        assert!(request(&d, vec![layer]).is_err());
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 3);
    }
    #[test]
    fn depth_and_sibling_caps_are_checked_before_allocation() {
        let d = domain(10_000, 100_000);
        let mut layer = rect([1, 2, 3, 255]);
        for _ in 0..16 {
            layer = OperatorLayer {
                content: OperatorContent::Group(vec![layer]),
                clip: None,
                mask: None,
                opacity: 255,
            };
        }
        let p = request(&d, vec![layer.clone()]).unwrap();
        assert!(p.prepare(None).unwrap().render(None).is_ok());
        let too_deep = OperatorLayer {
            content: OperatorContent::Group(vec![layer]),
            clip: None,
            mask: None,
            opacity: 255,
        };
        assert!(request(&d, vec![too_deep]).is_err());
        let layers: Vec<_> = (0..256).map(|_| rect([1, 2, 3, 255])).collect();
        assert!(request(&d, layers.clone()).unwrap().prepare(None).is_ok());
        let mut too_many = layers;
        too_many.push(rect([1, 2, 3, 255]));
        assert!(request(&d, too_many).is_err());
    }
    #[test]
    fn invalid_breadth_and_deep_rejection_drop_on_small_stack() {
        std::thread::Builder::new()
            .stack_size(128 * 1024)
            .spawn(|| {
                let d = domain(10_000, 100_000);
                let empty_group = || OperatorLayer {
                    content: OperatorContent::Group(Vec::new()),
                    clip: None,
                    mask: None,
                    opacity: 255,
                };
                let broad = (0..50_000).map(|_| empty_group()).collect();
                assert!(matches!(request(&d, broad), Err(e) if e == "layer count exceeded"));
                let mut deep = empty_group();
                for _ in 0..50_000 {
                    deep = OperatorLayer {
                        content: OperatorContent::Group(vec![deep]),
                        clip: None,
                        mask: None,
                        opacity: 255,
                    };
                }
                assert!(matches!(request(&d, vec![deep]), Err(e) if e == "group depth exceeded"));
                assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
            })
            .unwrap()
            .join()
            .unwrap();
    }

    #[test]
    fn cancellation_before_publication_refuses_and_releases_probe() {
        let d = domain(1000, 100_000);
        let token = CancellationToken::new();
        let result = OperatorRequest::new_with_hook(
            d.clone(),
            geometry(),
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![rect([1, 2, 3, 255])],
            Some(&token),
            false,
            || token.cancel(),
        );
        assert!(matches!(result, Err(e) if e == "cancelled"));
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());
    }

    #[test]
    fn exact_requested_byte_and_work_thresholds() {
        let probe = domain(1000, 100_000);
        let receipt = request(&probe, vec![rect([1, 2, 3, 255])])
            .unwrap()
            .receipt();
        let exact = domain(receipt.additional_peak_bytes, receipt.peak_work);
        let p = request(&exact, vec![rect([1, 2, 3, 255])]).unwrap();
        assert!(p.prepare(None).unwrap().render(None).is_ok());
        assert!(request(
            &domain(receipt.additional_peak_bytes - 1, receipt.peak_work),
            vec![rect([1, 2, 3, 255])]
        )
        .is_err());
        assert!(request(
            &domain(receipt.additional_peak_bytes, receipt.peak_work - 1),
            vec![rect([1, 2, 3, 255])]
        )
        .is_err());
    }
    #[test]
    fn streaming_matches_prepared_and_uses_one_plane() {
        let d = domain(1000, 1_000_000);
        let group = OperatorLayer {
            content: OperatorContent::Group(vec![rect([255, 0, 0, 200]), rect([0, 0, 255, 128])]),
            clip: Some(geometry()),
            mask: None,
            opacity: 128,
        };
        let p = request(&d, vec![rect([0, 255, 0, 255]), group]).unwrap();
        let receipt = p.streaming_receipt();
        assert_eq!(
            (
                receipt.all_derived_bytes,
                receipt.peak_derived_bytes,
                receipt.nested_scratch_bytes,
                receipt.additional_peak_bytes
            ),
            (12, 4, 4, 12)
        );
        assert_eq!(
            p.render_streaming(None).unwrap().bytes(),
            p.prepare(None).unwrap().render(None).unwrap().bytes()
        );
        let narrow = domain(12, receipt.peak_concurrent_work);
        let layers = vec![
            rect([1, 2, 3, 255]),
            rect([4, 5, 6, 255]),
            rect([7, 8, 9, 255]),
        ];
        assert!(request(&narrow, layers.clone()).is_err());
        let streaming = OperatorRequest::new_streaming(
            narrow.clone(),
            geometry(),
            RasterProfile::ExperimentalStraightEncodedBytes,
            layers,
            None,
        )
        .unwrap();
        assert!(streaming.render_streaming(None).is_ok());
        assert_eq!(narrow.sampler_snapshot().unwrap(), SamplerUse::default());
    }
    #[test]
    fn streaming_session_refusal_retry_and_cancel_preserve_frame() {
        let d = domain(20, 1_000_000);
        let p = OperatorRequest::new_streaming(
            d.clone(),
            geometry(),
            RasterProfile::ExperimentalStraightEncodedBytes,
            vec![rect([1, 2, 3, 255])],
            None,
        )
        .unwrap();
        let mut session = StreamingRasterSession::new(p.clone());
        let old = session.render(None).unwrap();
        let transport = old.transport_copy(&d, None).unwrap();
        let pressure = d.reserve_sampler(SamplerUse { bytes: 5, work: 0 }).unwrap();
        assert!(session.replace_request(p.clone(), None).is_err());
        assert_eq!(session.latest().unwrap().bytes(), old.bytes());
        drop(pressure);
        let token = CancellationToken::new();
        assert!(session
            .replace_with_hook(p.clone(), Some(&token), || token.cancel())
            .is_err());
        assert_eq!(session.latest().unwrap().bytes(), old.bytes());
        drop(transport);
        let token = CancellationToken::new();
        assert!(session
            .render_with_hook(Some(&token), || token.cancel())
            .is_err());
        assert_eq!(session.latest().unwrap().bytes(), old.bytes());
        assert!(session.replace_request(p, None).is_ok());
    }

    #[test]
    fn cancelled_replacement_keeps_old_request_and_frame() {
        let d = domain(1000, 1_000_000);
        let profile = RasterProfile::ExperimentalStraightEncodedBytes;
        let old = OperatorRequest::new_streaming(
            d.clone(),
            geometry(),
            profile,
            vec![rect([1, 2, 3, 255])],
            None,
        )
        .unwrap();
        let next = OperatorRequest::new_streaming(
            d.clone(),
            geometry(),
            profile,
            vec![rect([4, 5, 6, 255])],
            None,
        )
        .unwrap();
        let mut session = StreamingRasterSession::new(old);
        let old_frame = session.render(None).unwrap();
        let token = CancellationToken::new();
        assert!(session
            .replace_with_hook(next, Some(&token), || token.cancel())
            .is_err());
        assert_eq!(session.latest().unwrap().bytes(), old_frame.bytes());
        assert_eq!(session.render(None).unwrap().bytes(), &[1, 2, 3, 255]);
    }
    #[test]
    fn streaming_resize_overlap_and_exact_admission() {
        let d = domain(24, 1_000_000);
        let profile = RasterProfile::ExperimentalStraightEncodedBytes;
        let first = OperatorRequest::new_streaming(
            d.clone(),
            geometry(),
            profile,
            vec![rect([1, 2, 3, 255])],
            None,
        )
        .unwrap();
        let mut session = StreamingRasterSession::new(first);
        let held = session.render(None).unwrap();
        let mut larger = geometry();
        larger.width = 2;
        larger.stride = 8;
        let next = OperatorRequest::new_streaming(
            d.clone(),
            larger,
            profile,
            vec![rect([4, 5, 6, 255])],
            None,
        )
        .unwrap();
        let transport = held.transport_copy(&d, None).unwrap();
        let pressure = d.reserve_sampler(SamplerUse { bytes: 5, work: 0 }).unwrap();
        assert!(session.replace_request(next.clone(), None).is_err());
        drop(pressure);
        let new = session.replace_request(next, None).unwrap();
        assert_eq!(new.bytes(), &[4, 5, 6, 255, 0, 0, 0, 0]);
        assert_eq!(held.bytes(), &[1, 2, 3, 255]);
        assert_eq!(d.sampler_snapshot().unwrap().bytes, 16);
        drop(transport);
        drop(held);
        drop(new);
        drop(session);
        assert_eq!(d.sampler_snapshot().unwrap(), SamplerUse::default());

        let probe = domain(1000, 1_000_000);
        let p = OperatorRequest::new_streaming(
            probe,
            geometry(),
            profile,
            vec![rect([1, 2, 3, 255])],
            None,
        )
        .unwrap();
        let r = p.streaming_receipt();
        let exact = domain(r.additional_peak_bytes, r.peak_concurrent_work);
        let p = OperatorRequest::new_streaming(
            exact.clone(),
            geometry(),
            profile,
            vec![rect([1, 2, 3, 255])],
            None,
        )
        .unwrap();
        exact.reset_sampler_peak();
        assert!(p.render_streaming(None).is_ok());
        assert_eq!(
            exact.sampler_peak(),
            SamplerUse {
                bytes: r.additional_peak_bytes,
                work: r.peak_concurrent_work
            }
        );
        assert!(OperatorRequest::new_streaming(
            domain(r.additional_peak_bytes - 1, r.peak_concurrent_work),
            geometry(),
            profile,
            vec![rect([1, 2, 3, 255])],
            None
        )
        .is_err());
        assert!(OperatorRequest::new_streaming(
            domain(r.additional_peak_bytes, r.peak_concurrent_work - 1),
            geometry(),
            profile,
            vec![rect([1, 2, 3, 255])],
            None
        )
        .is_err());
    }
}
