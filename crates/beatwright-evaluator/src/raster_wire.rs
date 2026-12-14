//! Private raster commands. This experimental protocol can change.
use crate::backing_grid::BackingGrid;
use crate::raster_bridge::{RasterIdentity, RasterProfile};
use crate::raster_operators::{OperatorContent, OperatorLayer, RasterOperator};
use crate::raster_owner::{RasterOwner, RasterView};
use crate::raster_storage::{RasterFormat, RasterGeometry};
use crate::rectangle_raster::RectangleRequest;
use crate::{CancellationToken, EvaluationError, PreparationPhase, ResourceDomain};
use serde::de::{value::MapAccessDeserializer, MapAccess, Visitor};
use serde::{Deserialize, Deserializer};
use serde_json::json;
use std::fmt;
use std::marker::PhantomData;

/// Require a map for each protocol object before deserializing its fields.
struct MapOnly<T>(T);
impl<'de, T: Deserialize<'de>> Deserialize<'de> for MapOnly<T> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct MapVisitor<T>(PhantomData<T>);
        impl<'de, T: Deserialize<'de>> Visitor<'de> for MapVisitor<T> {
            type Value = MapOnly<T>;
            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("an object")
            }
            fn visit_map<M: MapAccess<'de>>(self, map: M) -> Result<Self::Value, M::Error> {
                T::deserialize(MapAccessDeserializer::new(map)).map(MapOnly)
            }
        }
        deserializer.deserialize_map(MapVisitor(PhantomData))
    }
}
pub(crate) const MAX_COMMAND: usize = 1024 * 1024;
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Geometry {
    x: i32,
    y: i32,
    width: u32,
    height: u32,
    stride: u32,
}
impl Geometry {
    fn into_geometry(self) -> RasterGeometry {
        RasterGeometry {
            format: RasterFormat::Rgba8,
            x: self.x,
            y: self.y,
            width: self.width,
            height: self.height,
            stride: self.stride,
        }
    }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Grid {
    logical: [u32; 2],
    backing: [u32; 2],
    css: [String; 2],
    dpr: String,
}
fn bits(s: &str) -> Result<f64, String> {
    if s.len() != 16
        || !s
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    {
        return Err("invalid binary64 bits".into());
    }
    Ok(f64::from_bits(
        u64::from_str_radix(s, 16).map_err(|_| "invalid binary64 bits")?,
    ))
}
#[derive(Deserialize)]
#[serde(tag = "type", deny_unknown_fields)]
enum Layer {
    #[serde(rename = "alpha")]
    Alpha {
        opacity: u8,
        clip: Option<MapOnly<Geometry>>,
        alpha: String,
        paint: [u8; 4],
        translation: [i32; 2],
        destination: MapOnly<Geometry>,
    },
    #[serde(rename = "group")]
    Group {
        opacity: u8,
        clip: Option<MapOnly<Geometry>>,
        children: Vec<MapOnly<Layer>>,
    },
    #[serde(rename = "sample")]
    Sample {
        opacity: u8,
        clip: Option<MapOnly<Geometry>>,
        source: String,
        identity: String,
        translation: [String; 2],
        destination: MapOnly<Geometry>,
    },
    #[serde(rename = "fit_sample")]
    FitSample {
        opacity: u8,
        clip: Option<MapOnly<Geometry>>,
        source: String,
        identity: String,
        grid: MapOnly<Grid>,
        translation: [String; 2],
        destination: MapOnly<Geometry>,
    },
    #[serde(rename = "rectangle")]
    Rectangle {
        opacity: u8,
        clip: Option<MapOnly<Geometry>>,
        identity: String,
        grid: MapOnly<Grid>,
        edges: [String; 4],
        rgba: [u8; 4],
        destination: MapOnly<Geometry>,
    },
}
#[derive(Deserialize)]
#[serde(tag = "op", deny_unknown_fields)]
enum Command {
    #[serde(rename = "request")]
    Request {
        version: u8,
        profile: String,
        geometry: MapOnly<Geometry>,
        layers: Vec<MapOnly<Layer>>,
    },
    #[serde(rename = "session")]
    Session { version: u8, request: String },
    #[serde(rename = "render")]
    Render {
        version: u8,
        session: String,
        replacement: Option<String>,
    },
    #[serde(rename = "transport")]
    Transport { version: u8, frame: String },
    #[serde(rename = "snapshot")]
    Snapshot { version: u8 },
    #[serde(rename = "release")]
    Release {
        version: u8,
        kind: String,
        handle: String,
    },
}
impl Command {
    fn version(&self) -> u8 {
        match self {
            Self::Request { version, .. }
            | Self::Session { version, .. }
            | Self::Render { version, .. }
            | Self::Transport { version, .. }
            | Self::Release { version, .. }
            | Self::Snapshot { version } => *version,
        }
    }
}

/// One raster-wire failure, classified once so bindings never parse messages.
#[derive(Debug)]
pub enum RasterError {
    Request(String),
    Cancelled,
}

impl std::fmt::Display for RasterError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Request(message) => formatter.write_str(message),
            Self::Cancelled => formatter.write_str("cancelled"),
        }
    }
}

impl std::error::Error for RasterError {}

impl From<String> for RasterError {
    fn from(message: String) -> Self {
        if message == "cancelled" {
            Self::Cancelled
        } else {
            Self::Request(message)
        }
    }
}

impl From<&str> for RasterError {
    fn from(message: &str) -> Self {
        Self::from(message.to_owned())
    }
}

pub struct RasterWireOwner {
    owner: RasterOwner,
    #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
    domain: ResourceDomain,
}
impl RasterWireOwner {
    pub fn new(domain: ResourceDomain) -> Result<Self, RasterError> {
        Ok(Self {
            owner: RasterOwner::new(domain.clone())?,
            #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
            domain,
        })
    }
    #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
    pub(crate) fn shared_owner(&self) -> Result<Self, RasterError> {
        self.owner.usage_snapshot()?;
        Self::new(self.domain.clone())
    }
    pub fn ingest_rgba(
        &self,
        width: u32,
        height: u32,
        bytes: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<String, RasterError> {
        Ok(self
            .owner
            .ingest_source(width, height, bytes, token)?
            .encode())
    }
    pub fn ingest_alpha(
        &self,
        width: u32,
        height: u32,
        bytes: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<Vec<u8>, RasterError> {
        let (handle, identity) = self.owner.ingest_alpha(width, height, bytes, token)?;
        serde_json::to_vec(&json!({"status":"ok", "handle":handle.encode(), "identity":identity}))
            .map_err(|e| RasterError::Request(e.to_string()))
    }
    pub fn ingest_png(
        &self,
        bytes: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<Vec<u8>, RasterError> {
        let (handle, identity) = self.owner.ingest_png(bytes, token)?;
        Ok(serde_json::to_vec(&serde_json::json!({
            "status": "ok", "handle": handle.encode(), "identity": identity
        }))
        .expect("PNG source identity is serializable"))
    }
    /// Bindings only. Retire a handle that could not be published to the caller.
    #[doc(hidden)]
    pub fn retire_unpublished_handle(&self, handle: &str) -> Result<(), RasterError> {
        let released = match handle.split(':').nth(1) {
            Some("a") => self.owner.release_alpha(&self.owner.decode_alpha(handle)?),
            Some("s") => self
                .owner
                .release_source(&self.owner.decode_source(handle)?),
            Some("r") => self
                .owner
                .release_request(&self.owner.decode_request(handle)?),
            Some("n") => self
                .owner
                .release_session(&self.owner.decode_session(handle)?),
            Some("f") => self.owner.release_frame(&self.owner.decode_frame(handle)?),
            Some("t") => self
                .owner
                .release_transport(&self.owner.decode_transport(handle)?),
            _ => return Err("invalid raster handle".into()),
        };
        released.map_err(RasterError::Request)
    }
    /// Inspect a small reply emitted by `command`. Only replies with handles need cleanup.
    #[doc(hidden)]
    pub fn retire_unpublished_reply(&self, reply: &[u8]) -> Result<(), RasterError> {
        if reply.len() > 4096 {
            return Err("reply byte limit".into());
        }
        #[derive(Deserialize)]
        struct Reply<'a> {
            #[serde(borrow)]
            handle: Option<&'a str>,
        }
        let reply: Reply<'_> = serde_json::from_slice(reply).map_err(|_| "invalid owner reply")?;
        match reply.handle {
            Some(handle) => self.retire_unpublished_handle(handle),
            None => Ok(()),
        }
    }
    pub fn frame(&self, handle: &str) -> Result<RasterView, RasterError> {
        Ok(self.owner.frame(&self.owner.decode_frame(handle)?)?)
    }
    pub fn transport(&self, handle: &str) -> Result<RasterView, RasterError> {
        Ok(self
            .owner
            .transport(&self.owner.decode_transport(handle)?)?)
    }
    pub fn view(&self, handle: &str) -> Result<RasterView, RasterError> {
        match handle.split(':').nth(1) {
            Some("f") => self.frame(handle),
            Some("t") => self.transport(handle),
            _ => Err("expected frame or transport handle".into()),
        }
    }
    pub fn close(&self) {
        self.owner.close();
    }
    fn layer(
        &self,
        layer: Layer,
        depth: usize,
        count: &mut usize,
        token: Option<&CancellationToken>,
    ) -> Result<OperatorLayer, RasterError> {
        if token.is_some_and(CancellationToken::is_cancelled) {
            return Err("cancelled".into());
        }
        *count += 1;
        if depth > 16 || *count > 256 {
            return Err("layer limit exceeded".into());
        }
        let (opacity, clip, content) = match layer {
            Layer::Alpha {
                opacity,
                clip,
                alpha,
                paint,
                translation,
                destination,
            } => {
                let source = self
                    .owner
                    .alpha_with_token(&self.owner.decode_alpha_with_token(&alpha, token)?, token)?;
                let identity = format!("alpha8:{}", source.identity().sha256);
                (
                    opacity,
                    clip,
                    OperatorContent::Plane {
                        source: RasterIdentity(identity),
                        operator: RasterOperator::AlphaPaint {
                            source,
                            paint,
                            translation,
                            destination: destination.0.into_geometry(),
                        },
                    },
                )
            }
            Layer::Group {
                opacity,
                clip,
                children,
            } => {
                let mut out = Vec::with_capacity(children.len().min(256));
                for child in children {
                    out.push(self.layer(child.0, depth + 1, count, token)?);
                }
                (opacity, clip, OperatorContent::Group(out))
            }
            Layer::Sample {
                opacity,
                clip,
                source,
                identity,
                translation,
                destination,
            } => (
                opacity,
                clip,
                OperatorContent::Plane {
                    source: RasterIdentity(identity),
                    operator: RasterOperator::UnitSample {
                        source: self.owner.source_with_token(
                            &self.owner.decode_source_with_token(&source, token)?,
                            token,
                        )?,
                        translation: [bits(&translation[0])?, bits(&translation[1])?],
                        destination: destination.0.into_geometry(),
                    },
                },
            ),
            Layer::FitSample {
                opacity,
                clip,
                source,
                identity,
                grid,
                translation,
                destination,
            } => {
                let grid = grid.0;
                let grid = BackingGrid::new(
                    grid.logical,
                    grid.backing,
                    [bits(&grid.css[0])?, bits(&grid.css[1])?],
                    bits(&grid.dpr)?,
                )?;
                (
                    opacity,
                    clip,
                    OperatorContent::Plane {
                        source: RasterIdentity(identity),
                        operator: RasterOperator::FitSample {
                            source: self.owner.source_with_token(
                                &self.owner.decode_source_with_token(&source, token)?,
                                token,
                            )?,
                            grid,
                            translation: [bits(&translation[0])?, bits(&translation[1])?],
                            destination: destination.0.into_geometry(),
                        },
                    },
                )
            }
            Layer::Rectangle {
                opacity,
                clip,
                identity,
                grid,
                edges,
                rgba,
                destination,
            } => {
                let grid = grid.0;
                let grid = BackingGrid::new(
                    grid.logical,
                    grid.backing,
                    [bits(&grid.css[0])?, bits(&grid.css[1])?],
                    bits(&grid.dpr)?,
                )?;
                let logical_edges = [
                    bits(&edges[0])?,
                    bits(&edges[1])?,
                    bits(&edges[2])?,
                    bits(&edges[3])?,
                ];
                (
                    opacity,
                    clip,
                    OperatorContent::Plane {
                        source: RasterIdentity(identity),
                        operator: RasterOperator::Rectangle(RectangleRequest {
                            grid,
                            logical_edges,
                            rgba,
                            destination: destination.0.into_geometry(),
                        }),
                    },
                )
            }
        };
        Ok(OperatorLayer {
            content,
            clip: clip.map(|value| value.0.into_geometry()),
            mask: None,
            opacity,
        })
    }
    pub fn command(
        &self,
        bytes: &[u8],
        token: Option<&CancellationToken>,
    ) -> Result<Vec<u8>, RasterError> {
        if bytes.len() > MAX_COMMAND {
            return Err("command byte limit".into());
        }
        let value = crate::wire::strict_json_with_token(
            bytes,
            token.map(|t| (t, PreparationPhase::Decode)),
        )
        .map_err(|e| match e {
            EvaluationError::Cancelled => RasterError::Cancelled,
            EvaluationError::Request(message) => RasterError::Request(message),
        })?;
        let command: MapOnly<Command> = serde_json::from_value(value)
            .map_err(|e| RasterError::Request(format!("invalid raster command: {e}")))?;
        let command = command.0;
        if command.version() != 1 {
            return Err("unsupported raster wire version".into());
        }
        if token.is_some_and(CancellationToken::is_cancelled) {
            return Err("cancelled".into());
        }
        if matches!(command, Command::Snapshot { .. }) {
            let usage = self.owner.usage_snapshot_with_token(token)?;
            return serde_json::to_vec(
                &json!({"status":"ok", "bytes":usage.bytes, "work":usage.work}),
            )
            .map_err(|e| RasterError::Request(e.to_string()));
        }
        let handle = match command {
            Command::Request {
                profile,
                geometry,
                layers,
                ..
            } => {
                if profile != "straight-encoded-v1" {
                    return Err("unsupported raster profile".into());
                }
                let mut count = 0;
                let mut result = Vec::with_capacity(layers.len().min(256));
                for layer in layers {
                    result.push(self.layer(layer.0, 0, &mut count, token)?);
                }
                Some(
                    self.owner
                        .create_request(
                            geometry.0.into_geometry(),
                            RasterProfile::ExperimentalStraightEncodedBytes,
                            result,
                            token,
                        )?
                        .encode(),
                )
            }
            Command::Session { request, .. } => Some(
                self.owner
                    .create_session_with_token(
                        &self.owner.decode_request_with_token(&request, token)?,
                        token,
                    )?
                    .encode(),
            ),
            Command::Render {
                session,
                replacement,
                ..
            } => {
                let s = self.owner.decode_session_with_token(&session, token)?;
                let r = replacement
                    .as_deref()
                    .map(|s| self.owner.decode_request_with_token(s, token))
                    .transpose()?;
                Some(self.owner.render(&s, r.as_ref(), token)?.encode())
            }
            Command::Transport { frame, .. } => Some(
                self.owner
                    .transport_copy(&self.owner.decode_frame_with_token(&frame, token)?, token)?
                    .encode(),
            ),
            Command::Snapshot { .. } => unreachable!(),
            Command::Release { kind, handle, .. } => {
                match kind.as_str() {
                    "alpha" => self.owner.release_alpha_with_token(
                        &self.owner.decode_alpha_with_token(&handle, token)?,
                        token,
                    )?,
                    "source" => self.owner.release_source_with_token(
                        &self.owner.decode_source_with_token(&handle, token)?,
                        token,
                    )?,
                    "request" => self.owner.release_request_with_token(
                        &self.owner.decode_request_with_token(&handle, token)?,
                        token,
                    )?,
                    "session" => self.owner.release_session_with_token(
                        &self.owner.decode_session_with_token(&handle, token)?,
                        token,
                    )?,
                    "frame" => self.owner.release_frame_with_token(
                        &self.owner.decode_frame_with_token(&handle, token)?,
                        token,
                    )?,
                    "transport" => self.owner.release_transport_with_token(
                        &self.owner.decode_transport_with_token(&handle, token)?,
                        token,
                    )?,
                    _ => return Err("unknown raster kind".into()),
                };
                None
            }
        };
        serde_json::to_vec(&match handle {
            Some(h) => json!({"status":"ok","handle":h}),
            None => json!({"status":"ok"}),
        })
        .map_err(|e| RasterError::Request(e.to_string()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{ResourceLimitsV1, SamplerLimits};
    fn owner() -> RasterWireOwner {
        RasterWireOwner::new(
            ResourceDomain::with_sampler_limits(
                ResourceLimitsV1 {
                    plans: 1,
                    selections: 1,
                    results: 1,
                    active_calls: 1,
                    plan_wire_bytes: 1,
                },
                SamplerLimits {
                    bytes: 1024 * 1024,
                    work: 100_000_000,
                },
            )
            .unwrap(),
        )
        .unwrap()
    }
    fn call(o: &RasterWireOwner, s: &str) -> String {
        let v: serde_json::Value =
            serde_json::from_slice(&o.command(s.as_bytes(), None).unwrap()).unwrap();
        v["handle"].as_str().unwrap().to_owned()
    }
    #[test]
    fn raw_alpha_identity_paint_order_and_retained_lifetimes() {
        use serde_json::json;
        let owner = owner();
        let baseline = owner.owner.usage_snapshot().unwrap();
        assert!(owner.ingest_alpha(2, 2, &[255], None).is_err());
        assert_eq!(owner.owner.usage_snapshot().unwrap(), baseline);
        let reply = owner.ingest_alpha(2, 1, &[255, 128], None).unwrap();
        let value: serde_json::Value = serde_json::from_slice(&reply).unwrap();
        let alpha = value["handle"].as_str().unwrap();
        assert_eq!(value["identity"]["profile"], "raw-alpha8-v1");
        assert_eq!(value["identity"]["width"], 2);
        assert_eq!(value["identity"]["height"], 1);
        assert_eq!(value["identity"]["sha256"].as_str().unwrap().len(), 64);
        assert!(owner.owner.decode_source(alpha).is_err());
        let g = json!({"x":0,"y":0,"width":3,"height":1,"stride":12});
        let layer = json!({"type":"alpha","opacity":255,"clip":null,"alpha":alpha,
            "paint":[200,40,10,128],"translation":[1,0],"destination":g});
        let command = json!({"op":"request","version":1,"profile":"straight-encoded-v1",
            "geometry":g,"layers":[layer]});
        let request = call(&owner, &command.to_string());
        owner
            .command(
                json!({"op":"release","version":1,"kind":"alpha","handle":alpha})
                    .to_string()
                    .as_bytes(),
                None,
            )
            .unwrap();
        assert!(owner.owner.decode_alpha(alpha).is_err());
        let session = call(
            &owner,
            &json!({"op":"session","version":1,"request":request}).to_string(),
        );
        let frame = call(
            &owner,
            &json!({"op":"render","version":1,"session":session,"replacement":null}).to_string(),
        );
        assert_eq!(
            owner.frame(&frame).unwrap().bytes(),
            &[0, 0, 0, 0, 200, 40, 10, 128, 200, 40, 10, 64]
        );
        let transport = call(
            &owner,
            &json!({"op":"transport","version":1,"frame":frame}).to_string(),
        );
        assert_eq!(
            owner.transport(&transport).unwrap().bytes(),
            owner.frame(&frame).unwrap().bytes()
        );
        for (kind, handle) in [
            ("request", request),
            ("session", session),
            ("frame", frame),
            ("transport", transport),
        ] {
            owner
                .command(
                    json!({"op":"release","version":1,"kind":kind,"handle":handle})
                        .to_string()
                        .as_bytes(),
                    None,
                )
                .unwrap();
        }
        assert_eq!(owner.owner.usage_snapshot().unwrap(), baseline);
        let reply = owner.ingest_alpha(1, 1, &[2], None).unwrap();
        owner.retire_unpublished_reply(&reply).unwrap();
        assert_eq!(owner.owner.usage_snapshot().unwrap(), baseline);
    }
    #[test]
    fn raw_alpha_limits_cancellation_and_owner_drain() {
        let owner = owner();
        let baseline = owner.owner.usage_snapshot().unwrap();
        assert!(owner.ingest_alpha(1, 1, &[], None).is_err());
        assert!(owner
            .ingest_alpha(4097, 1024, &vec![0; 4097 * 1024], None)
            .is_err());
        assert_eq!(owner.owner.usage_snapshot().unwrap(), baseline);
        let token = CancellationToken::new();
        token.cancel();
        assert!(owner.ingest_alpha(1, 1, &[1], Some(&token)).is_err());
        assert_eq!(owner.owner.usage_snapshot().unwrap(), baseline);
        let reply = owner.ingest_alpha(2, 1, &[1, 2], None).unwrap();
        let handle = serde_json::from_slice::<serde_json::Value>(&reply).unwrap()["handle"]
            .as_str()
            .unwrap()
            .to_owned();
        let clone = owner
            .owner
            .alpha_with_token(&owner.owner.decode_alpha(&handle).unwrap(), None)
            .unwrap();
        owner.close();
        assert_eq!(clone.raster().bytes(), &[1, 2]);
        drop(clone);
    }
    #[test]
    fn raw_alpha_layers_obey_order_and_group_opacity() {
        use serde_json::json;
        let owner = owner();
        let reply = owner.ingest_alpha(1, 1, &[255], None).unwrap();
        let alpha = serde_json::from_slice::<serde_json::Value>(&reply).unwrap()["handle"]
            .as_str()
            .unwrap()
            .to_owned();
        let g = json!({"x":0,"y":0,"width":1,"height":1,"stride":4});
        let mk = |paint| {
            json!({"type":"alpha","opacity":255,"clip":null,"alpha":alpha,
            "paint":paint,"translation":[0,0],"destination":g})
        };
        let layers = json!([mk([255,0,0,255]), {"type":"group","opacity":255,"clip":null,
            "children":[mk([0,0,255,255])]}]);
        let request = call(
            &owner,
            &json!({"op":"request","version":1,
            "profile":"straight-encoded-v1","geometry":g,"layers":layers})
            .to_string(),
        );
        let session = call(
            &owner,
            &json!({"op":"session","version":1,"request":request}).to_string(),
        );
        let frame = call(
            &owner,
            &json!({"op":"render","version":1,"session":session,
            "replacement":null})
            .to_string(),
        );
        assert_eq!(owner.frame(&frame).unwrap().bytes(), &[0, 0, 255, 255]);
    }
    #[test]
    fn unpublished_request_reply_retires_handle_without_affecting_usage() {
        let owner = owner();
        let before = owner.owner.usage_snapshot().unwrap();
        let request = br#"{"version":1,"op":"request","profile":"straight-encoded-v1","geometry":{"x":0,"y":0,"width":1,"height":1,"stride":4},"layers":[]}"#;
        let reply = owner.command(request, None).unwrap();
        let decoded: serde_json::Value = serde_json::from_slice(&reply).unwrap();
        let handle = decoded["handle"].as_str().unwrap();
        assert!(owner.owner.decode_request(handle).is_ok());
        owner.retire_unpublished_reply(&reply).unwrap();
        assert!(owner.owner.decode_request(handle).is_err());
        assert_eq!(owner.owner.usage_snapshot().unwrap(), before);
        owner
            .retire_unpublished_reply(br#"{"status":"ok"}"#)
            .unwrap();
        owner
            .retire_unpublished_reply(br#"{"status":"ok","bytes":0,"work":0}"#)
            .unwrap();
        assert_eq!(owner.owner.usage_snapshot().unwrap(), before);
    }
    #[test]
    fn positional_protocol_objects_refused_at_every_depth() {
        use serde_json::{json, Value};
        let owner = owner();
        let g = json!({"x":0,"y":0,"width":1,"height":1,"stride":4});
        let grid = json!({"logical":[1,1],"backing":[1,1],"css":["3ff0000000000000","3ff0000000000000"],"dpr":"3ff0000000000000"});
        let rect = json!({"type":"rectangle","opacity":255,"clip":null,"identity":"r","grid":grid,"edges":["0000000000000000","0000000000000000","3ff0000000000000","3ff0000000000000"],"rgba":[1,2,3,255],"destination":g});
        let group = json!({"type":"group","opacity":255,"clip":g,"children":[rect]});
        let request = json!({"version":1,"op":"request","profile":"straight-encoded-v1","geometry":g,"layers":[group]});
        let before = owner.owner.usage_snapshot().unwrap();
        let mut bad: Vec<Value> = vec![json!(["snapshot", 1])];
        let mut v = request.clone();
        v["geometry"] = json!([0, 0, 1, 1, 4]);
        bad.push(v);
        let mut v = request.clone();
        v["layers"][0] = json!(["group", 255, null, []]);
        bad.push(v);
        let mut v = request.clone();
        v["layers"][0]["clip"] = json!([0, 0, 1, 1, 4]);
        bad.push(v);
        let mut v = request.clone();
        v["layers"][0]["children"][0] = json!([
            "rectangle",
            255,
            null,
            "r",
            [
                [1, 1],
                [1, 1],
                ["3ff0000000000000", "3ff0000000000000"],
                "3ff0000000000000"
            ],
            [
                "0000000000000000",
                "0000000000000000",
                "3ff0000000000000",
                "3ff0000000000000"
            ],
            [1, 2, 3, 255],
            [0, 0, 1, 1, 4]
        ]);
        bad.push(v);
        let mut v = request.clone();
        v["layers"][0]["children"][0]["destination"] = json!([0, 0, 1, 1, 4]);
        bad.push(v);
        let mut v = request.clone();
        v["layers"][0]["children"][0]["clip"] = json!([0, 0, 1, 1, 4]);
        bad.push(v);
        let mut v = request.clone();
        v["layers"][0]["children"][0]["grid"] = json!([
            [1, 1],
            [1, 1],
            ["3ff0000000000000", "3ff0000000000000"],
            "3ff0000000000000"
        ]);
        bad.push(v);
        for value in bad {
            assert!(owner
                .command(&serde_json::to_vec(&value).unwrap(), None)
                .is_err());
        }
        assert_eq!(owner.owner.usage_snapshot().unwrap(), before);
        let response: Value = serde_json::from_slice(
            &owner
                .command(&serde_json::to_vec(&request).unwrap(), None)
                .unwrap(),
        )
        .unwrap();
        assert!(response["handle"].as_str().is_some());
        let source = owner.ingest_rgba(1, 1, &[1, 2, 3, 255], None).unwrap();
        let valid_sample = json!({"version":1,"op":"request","profile":"straight-encoded-v1","geometry":g,"layers":[{"type":"sample","opacity":255,"clip":null,"source":source,"identity":"s","translation":["0000000000000000","0000000000000000"],"destination":g}]});
        assert!(owner
            .command(&serde_json::to_vec(&valid_sample).unwrap(), None)
            .is_ok());
    }
    #[test]
    fn lifecycle_and_strict_input() {
        let o = owner();
        let token = CancellationToken::new();
        token.cancel();
        assert_eq!(
            o.command(br#"{"version":1,"op":"snapshot"}"#, Some(&token))
                .unwrap_err()
                .to_string(),
            "cancelled"
        );
        let other = owner();
        let source = o.ingest_rgba(1, 1, &[10, 20, 30, 255], None).unwrap();
        let geometry = r#"{"x":0,"y":0,"width":1,"height":1,"stride":4}"#;
        let request = call(
            &o,
            &format!(
                r#"{{"version":1,"op":"request","profile":"straight-encoded-v1","geometry":{geometry},"layers":[{{"type":"sample","opacity":255,"source":"{source}","identity":"source","translation":["0000000000000000","0000000000000000"],"destination":{geometry}}}]}}"#
            ),
        );
        let session = call(
            &o,
            &format!(r#"{{"version":1,"op":"session","request":"{request}"}}"#),
        );
        let frame = call(
            &o,
            &format!(r#"{{"version":1,"op":"render","session":"{session}","replacement":null}}"#),
        );
        assert_eq!(o.view(&frame).unwrap().bytes(), &[10, 20, 30, 255]);
        assert!(other.view(&frame).is_err());
        assert!(o
            .command(
                br#"{"version":1,"version":1,"op":"session","request":"x"}"#,
                None
            )
            .is_err());
        assert!(o
            .command(br#"{"version":2,"op":"session","request":"x"}"#, None)
            .is_err());
        assert!(o
            .command(
                br#"{"version":1,"op":"session","request":"x","extra":0}"#,
                None
            )
            .is_err());
        o.command(
            format!(r#"{{"version":1,"op":"release","kind":"frame","handle":"{frame}"}}"#)
                .as_bytes(),
            None,
        )
        .unwrap();
        assert!(o.view(&frame).is_err());
        o.close();
        assert!(o.view(&frame).is_err());
        assert!(o
            .command(br#"{"version":1,"op":"snapshot"}"#, None)
            .is_err());
        #[cfg(all(target_arch = "wasm32", feature = "owned-bridge"))]
        assert!(o.shared_owner().is_err());
    }
}
