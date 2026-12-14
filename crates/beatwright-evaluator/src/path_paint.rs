//! Ordered monochrome strokes. A packet holds one frame, with a separate
//! vertex chain for each visible run. These bytes are private to the author API.
#[path = "paint/depth.rs"]
mod depth;
#[path = "paint/environment.rs"]
mod environment;
#[path = "paint/exposure.rs"]
mod exposure;
#[path = "paint/face.rs"]
mod face;
#[path = "paint/layer.rs"]
mod layer;
#[path = "paint/volume.rs"]
mod volume;
#[path = "paint/water.rs"]
mod water;
use crate::{CancellationToken, EvaluationError};
pub use environment::Panorama;
pub use exposure::{Exposure, Output, Tint};
use std::mem::swap;

type Result<T> = std::result::Result<T, EvaluationError>;
const MAX_VERTICES: usize = 131_072;
const MAX_RUNS: usize = 16_384;
const MAX_BYTES: usize = 4 << 20;
const MAX_PIXELS: usize = 16_777_216;
const MAX_WORK: usize = 536_870_912;

fn invalid(message: &str) -> EvaluationError {
    EvaluationError::Request(format!("Path frame: {message}"))
}

fn poll(token: &CancellationToken) -> Result<()> {
    if token.is_cancelled() {
        Err(EvaluationError::Cancelled)
    } else {
        Ok(())
    }
}

struct Packet<'a>(&'a [u8]);

impl<'a> Packet<'a> {
    fn take(&mut self, count: usize) -> Result<&'a [u8]> {
        let (head, tail) = self
            .0
            .split_at_checked(count)
            .ok_or_else(|| invalid("truncated record"))?;
        self.0 = tail;
        Ok(head)
    }
    fn count(&mut self) -> Result<usize> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()) as usize)
    }
    fn number(&mut self, low: f64, high: f64) -> Result<f64> {
        let v = f64::from_le_bytes(self.take(8)?.try_into().unwrap());
        if !(low..=high).contains(&v) {
            return Err(invalid("invalid coordinate, size or opacity"));
        }
        Ok(v)
    }
    fn vertex(&mut self, divisor: f64) -> Result<Point> {
        let scale = divisor.recip();
        Ok(Point {
            x: coordinate(self.number(-1e7, 1e7)?, scale),
            y: coordinate(self.number(-1e7, 1e7)?, scale),
            width: self.number(0., 16_384.)? * scale,
        })
    }
    fn name(&mut self) -> Result<&'a str> {
        let len = u16::from_le_bytes(self.take(2)?.try_into().unwrap()) as usize;
        if !(1..=256).contains(&len) {
            return Err(invalid("invalid ID length"));
        }
        let name = std::str::from_utf8(self.take(len)?).map_err(|_| invalid("invalid UTF-8 ID"))?;
        if name.trim() != name || name.chars().any(char::is_control) {
            return Err(invalid("invalid path ID"));
        }
        Ok(name)
    }
}

// Integer coordinates identify sample centres. A canvas pixel centred at n
// covers [n - 0.5, n + 0.5). Keep its centre when the raster changes size.
fn coordinate(value: f64, scale: f64) -> f64 {
    value * scale + (scale - 1.) * 0.5
}

#[derive(Clone, Copy)]
struct Point {
    x: f64,
    y: f64,
    width: f64,
}

struct Frame<'a> {
    ink: Vec<f32>,
    width: usize,
    height: usize,
    remaining: usize,
    token: &'a CancellationToken,
}

impl Frame<'_> {
    // Charge traversal as well as covered pixels. A very long hairline
    // can spend most of its time outside the vertical bounds.
    fn charge(&mut self, amount: usize) -> Result<()> {
        poll(self.token)?;
        self.remaining = self
            .remaining
            .checked_sub(amount)
            .ok_or_else(|| invalid("paint work limit exceeded"))?;
        Ok(())
    }

    fn stroke(&mut self, mut a: Point, mut b: Point, alpha: f64, bright: bool) -> Result<()> {
        if alpha == 0.
            || (bright && alpha < 0.002)
            || a.width.max(b.width) <= 0.
            // Bright lines retain a single sample column when a lit
            // endpoint is stationary at the start of its motion.
            || (!bright && a.x == b.x && a.y == b.y)
        {
            return Ok(());
        }
        let radius = 1. + 0.5 * a.width.max(b.width);
        if a.x.min(b.x) > self.width as f64 + radius
            || a.x.max(b.x) < -radius
            || a.y.min(b.y) > self.height as f64 + radius
            || a.y.max(b.y) < -radius
        {
            return Ok(());
        }
        let steep = (b.x - a.x).abs() < (b.y - a.y).abs();
        if steep {
            swap(&mut a.x, &mut a.y);
            swap(&mut b.x, &mut b.y);
        }
        if a.x > b.x {
            swap(&mut a, &mut b);
        }
        let (cols, rows) = if steep {
            (self.height, self.width)
        } else {
            (self.width, self.height)
        };
        let extent = (b.x - a.x).max(0.0001);
        let slope = (b.y - a.y) / extent;
        let multiplier = 0.5 * (1. + slope * slope).sqrt();
        let change = (b.width - a.width) / extent;
        let first = ((a.x + 0.5) as i32).max(0);
        let last = ((b.x + 0.5) as i32).min(cols as i32 - 1);
        if first > last {
            return Ok(());
        }
        self.charge((last - first + 1) as usize)?;
        for i in first..=last {
            let at = i as f64 - a.x;
            let center = a.y + at * slope;
            let half = (a.width + change * at.clamp(0., b.x - a.x)) * multiplier;
            if center + half < -0.5 || center - half > rows as f64 {
                continue;
            }
            let cap = (2. * half).min(1.);
            let lo = ((center - half + 0.5) as i32).max(0);
            let hi = ((center + half + 0.5) as i32).min(rows as i32 - 1);
            if lo > hi {
                continue;
            }
            self.charge((hi - lo + 1) as usize)?;
            for j in lo..=hi {
                let mut value = (alpha * cap.min(half + 0.5 - (center - j as f64).abs())) as f32;
                if bright {
                    value *= 1.45 - 0.45 * value;
                }
                let index = if steep {
                    i as usize * self.width + j as usize
                } else {
                    j as usize * self.width + i as usize
                };
                self.ink[index] = self.ink[index].max(value);
            }
        }
        Ok(())
    }

    fn spot(&mut self, p: Point, alpha: f64, glow: bool) -> Result<()> {
        let (x, y, r) = (p.x, p.y, p.width);
        if r == 0. || alpha == 0. || (glow && (alpha < 0.002 || r < 0.3)) {
            return Ok(());
        }
        let (start, end) = if glow { (0., 1.) } else { (0.5, 0.5) };
        // Reject empty bounds before the unsigned cast clamps negatives to zero.
        let reach = r + start;
        if x + reach < 0.
            || y + reach < 0.
            || x - reach > (self.width - 1) as f64
            || y - reach > (self.height - 1) as f64
        {
            return Ok(());
        }
        let left = (x - r - start) as usize;
        let right = ((x + r + end) as usize).min(self.width - 1);
        let top = (y - r - start) as usize;
        let bottom = ((y + r + end) as usize).min(self.height - 1);
        if left > right || top > bottom {
            return Ok(());
        }
        let rr = if glow { 1. / (r * r) } else { 0. };
        for j in top..=bottom {
            self.charge(right - left + 1)?;
            let dy = j as f64 - y;
            let v = dy * dy * rr;
            for i in left..=right {
                let dx = i as f64 - x;
                let dest = &mut self.ink[j * self.width + i];
                if glow {
                    let q = (1. - v - dx * dx * rr).max(0.) as f32;
                    let light = ((q * q * q * q) as f64 * alpha) as f32;
                    *dest += light * (1. - *dest);
                } else {
                    let cover = (0.5 + r - (dx * dx + dy * dy).sqrt())
                        .clamp(0., 1.)
                        .min(r * 2.);
                    *dest = dest.max((alpha * cover) as f32);
                }
            }
        }
        Ok(())
    }

    fn run(
        &mut self,
        src: &mut Packet<'_>,
        kind: u8,
        vertices: usize,
        divisor: f64,
        panorama: Option<Panorama<'_>>,
    ) -> Result<()> {
        self.charge(vertices)?;
        match kind {
            0 | 3 if vertices >= 2 => {
                let mut a = src.vertex(divisor)?;
                for _ in 1..vertices {
                    let b = src.vertex(divisor)?;
                    // The bright response rises monotonically up to 1.61. Keep
                    // subpixel coverage through the glow pass and clip on output.
                    let power = src.number(0., if kind == 0 { 1.6 } else { 1. })?;
                    self.stroke(a, b, power, kind == 0)?;
                    a = b;
                }
                Ok(())
            }
            1 | 2 if vertices == 1 => self.spot(
                src.vertex(divisor)?,
                src.number(0., if kind == 1 { 1.6 } else { 1. })?,
                kind == 2,
            ),
            5 if vertices >= 3 => self.face(src, vertices, divisor),
            4 | 10 if vertices == 1 => {
                let step = if kind == 10 {
                    Some(src.take(1)?[0] as usize)
                } else {
                    None
                };
                self.panorama(
                    src,
                    divisor,
                    panorama.ok_or_else(|| invalid("missing panorama texture"))?,
                    step,
                )
            }
            _ => Err(invalid("invalid operation or vertex count")),
        }
    }
}

/// Paint one exact sample into a fresh grayscale plane. Return it only after
/// validating the full packet and painting every row.
pub fn render(
    packet: &[u8],
    canvas: (usize, usize),
    width: usize,
    work: usize,
    token: &CancellationToken,
) -> Result<Vec<u8>> {
    render_with(
        packet,
        canvas,
        width,
        work,
        token,
        None,
        Exposure::default(),
    )
}

/// Sample a shared texture in paint order and set output levels once at the end.
pub fn render_with(
    packet: &[u8],
    canvas: (usize, usize),
    width: usize,
    work: usize,
    token: &CancellationToken,
    panorama: Option<Panorama<'_>>,
    exposure: Exposure,
) -> Result<Vec<u8>> {
    poll(token)?;
    if let Some(texture) = panorama {
        texture.validate()?;
    }
    if packet.len() > MAX_BYTES || !(1..=MAX_WORK).contains(&work) {
        return Err(invalid("byte or work limit exceeded"));
    }
    if [canvas.0, canvas.1, width]
        .iter()
        .any(|n| !(1..=16_384).contains(n))
    {
        return Err(invalid("invalid canvas or output width"));
    }
    let height = (width * canvas.1 + canvas.0 / 2) / canvas.0;
    let pixels = width
        .checked_mul(height)
        .ok_or_else(|| invalid("pixel count overflow"))?;
    if !(1..=16_384).contains(&height) || pixels > MAX_PIXELS || pixels > work {
        return Err(invalid("output size or paint work limit exceeded"));
    }
    exposure.validate(width, height)?;
    let divisor = canvas.0 as f64 / width as f64;
    let mut frame = Frame {
        ink: vec![0.; pixels],
        width,
        height,
        remaining: work - pixels,
        token,
    };
    frame.draw(packet, divisor, panorama, None)?;
    frame.expose(exposure, divisor)
}

impl Frame<'_> {
    // A child has an exact declared vertex count, shares the parent's work
    // and byte budgets, and may not allocate another offscreen layer.
    fn draw(
        &mut self,
        packet: &[u8],
        divisor: f64,
        panorama: Option<Panorama<'_>>,
        child: Option<usize>,
    ) -> Result<()> {
        let mut src = Packet(packet);
        if src.take(4)? != b"BWP1" {
            return Err(invalid("unknown packet version"));
        }
        let runs = src.count()?;
        if runs > MAX_RUNS {
            return Err(invalid("too many runs"));
        }
        let mut remaining = child.unwrap_or(MAX_VERTICES);
        for _ in 0..runs {
            let kind = src.take(1)?[0];
            let name = src.name()?;
            let vertices = src.count()?;
            remaining = remaining
                .checked_sub(vertices)
                .ok_or_else(|| invalid("vertex limit exceeded"))?;
            let result = if (6..=9).contains(&kind) || kind == 11 {
                let bytes = src.count()?;
                let content = src.take(bytes)?;
                match kind {
                    6 | 8 if child.is_some() => return Err(invalid("nested window or layer")),
                    6 => self.window(content, vertices, divisor, panorama),
                    7 => self.world(content, vertices, divisor),
                    8 => self.overlay(content, vertices, divisor, panorama),
                    9 | 11 if vertices == 1 => self.stamp(content, divisor, kind == 11),
                    _ => return Err(invalid("invalid operation or vertex count")),
                }
            } else {
                self.run(&mut src, kind, vertices, divisor, panorama)
            };
            result.map_err(|err| match err {
                EvaluationError::Request(message) => {
                    EvaluationError::Request(format!("{message} ({name})"))
                }
                other => other,
            })?;
        }
        if !src.0.is_empty() {
            return Err(invalid("trailing bytes"));
        }
        if child.is_some() && remaining != 0 {
            return Err(invalid("incorrect child vertex count"));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample(kind: u8, points: &[[f64; 3]]) -> Vec<u8> {
        let mut data = b"BWP1\x01\0\0\0".to_vec();
        data.extend([kind, 1, 0, b'a']);
        data.extend((points.len() as u32).to_le_bytes());
        for (i, p) in points.iter().enumerate() {
            for n in p {
                data.extend(n.to_le_bytes());
            }
            if i != 0 || !matches!(kind, 0 | 3) {
                data.extend(1f64.to_le_bytes());
            }
        }
        data
    }

    fn draw(data: &[u8]) -> Result<Vec<u8>> {
        render(data, (16, 12), 16, 4096, &CancellationToken::new())
    }

    #[test]
    fn rejects_truncation_invalid_fields_and_trailing_data() {
        let mut bytes = sample(0, &[[1., 2., 3.], [9., 4., 1.]]);
        assert!(draw(&bytes).is_ok());
        for end in 0..bytes.len() {
            assert!(draw(&bytes[..end]).is_err());
        }
        bytes.push(0);
        assert!(draw(&bytes).is_err());
        for index in [0, 4, 8, 9, 11, 12] {
            let mut data = sample(2, &[[3., 1., 4.]]);
            data[index] = 0xff;
            assert!(draw(&data).is_err());
        }
        for (kind, limit) in [(0, 1.6), (1, 1.6), (2, 1.), (3, 1.)] {
            for value in [f64::NAN, f64::INFINITY, -0.1, limit + 0.001, limit] {
                let mut data = if kind == 0 || kind == 3 {
                    sample(kind, &[[1., 2., 3.], [9., 4., 1.]])
                } else {
                    sample(kind, &[[4., 3., 8.]])
                };
                let last = data.len() - 8;
                data[last..].copy_from_slice(&value.to_le_bytes());
                assert_eq!(draw(&data).is_ok(), value == limit);
            }
        }
        assert!(draw(&sample(0, &[[0., 0., 0.]])).is_err());
        assert!(draw(&sample(2, &[[0., 0., -1.]])).is_err());
        assert!(draw(&sample(1, &[[1e8, 4., 5.]])).is_err());
    }

    #[test]
    fn horizontal_and_steep_tapers_preserve_their_wide_end() {
        for points in [[[2., 4., 5.], [12., 4., 1.]], [[6., 2., 5.], [6., 10., 1.]]] {
            let bytes = draw(&sample(0, &points)).unwrap();
            assert_eq!(bytes, draw(&sample(0, &[points[1], points[0]])).unwrap());
            let offset = if points[0][0] == 2. { 16 } else { 1 };
            let index = |v: [f64; 3]| v[1] as usize * 16 + v[0] as usize + offset;
            assert_eq!(bytes[index(points[0])], 255);
            assert_eq!(bytes[index(points[1])], 0);
        }
    }

    #[test]
    fn invisible_spots_only_cost_their_vertex() {
        let token = CancellationToken::new();
        for kind in [1, 2] {
            for center in [
                [-10., 4., 1.],
                [4., -10., 1.],
                [16.6, 4., 1.],
                [4., 12.6, 1.],
            ] {
                let data = sample(kind, &[center]);
                assert_eq!(
                    render(&data, (16, 12), 16, 193, &token).unwrap(),
                    vec![0; 192]
                );
            }
        }
    }

    #[test]
    fn work_depends_on_visible_coverage_and_is_cancellable() {
        let token = CancellationToken::new();
        let line = sample(0, &[[-1e7, 4., 7.], [1e7, 4., 7.]]);
        let offscreen = sample(0, &[[-1e7, -20., 7.], [1e7, -20., 7.]]);
        assert_eq!(
            render(&offscreen, (16, 12), 16, 194, &token).unwrap(),
            vec![0; 192]
        );
        let error = render(&line, (16, 12), 16, 225, &token).unwrap_err();
        assert!(error.to_string().contains("work limit exceeded (a)"));
        assert!(render(&sample(2, &[[5., 5., 20.]]), (16, 12), 16, 300, &token).is_err());
        for dims in [(0, 1), (1, 16384), (usize::MAX, 2)] {
            assert!(render(&line, dims, 8192, MAX_WORK, &token).is_err());
        }
        token.cancel();
        assert!(matches!(
            render(&line, (16, 12), 16, 4096, &token),
            Err(EvaluationError::Cancelled)
        ));
    }

    #[test]
    fn vertices_and_run_count_have_independent_limits() {
        let mut data = sample(1, &[[1., 1., 1.]]);
        data[4..8].copy_from_slice(&((MAX_RUNS + 1) as u32).to_le_bytes());
        assert!(draw(&data).unwrap_err().to_string().contains("runs"));
        data[4..8].copy_from_slice(&1u32.to_le_bytes());
        data[12..16].copy_from_slice(&((MAX_VERTICES + 1) as u32).to_le_bytes());
        assert!(draw(&data).unwrap_err().to_string().contains("vertex"));
        assert!(draw(&vec![0; MAX_BYTES + 1]).is_err());
    }
}
