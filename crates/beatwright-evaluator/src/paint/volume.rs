//! Project world-space batches at paint time. Quads write depth first so
//! strokes and lights use the same nearest surface.
use super::depth::Depth;
use super::water::{self, OceanView, Water};
use super::{invalid, poll, Frame, Packet, Point, Result};

#[derive(Clone, Copy, Default)]
pub(super) struct Vertex {
    pub(super) x: f64,
    pub(super) y: f64,
    // Before projection this is camera depth. Afterwards it is reciprocal depth.
    pub(super) z: f64,
}

impl Vertex {
    pub(super) fn toward(self, b: Self, t: f64) -> Self {
        Self {
            x: self.x + t * (b.x - self.x),
            y: self.y + t * (b.y - self.y),
            z: self.z + t * (b.z - self.z),
        }
    }

    fn cut(self, end: Self, near: f64) -> Self {
        let mut p = self.toward(end, (near - self.z) / (end.z - self.z));
        // Set depth to the clip plane exactly, even for widely separated endpoints.
        p.z = near;
        p
    }
}

type Vector = [f64; 3];

fn vector(src: &mut Packet<'_>, limit: f64) -> Result<Vector> {
    Ok([
        src.number(-limit, limit)?,
        src.number(-limit, limit)?,
        src.number(-limit, limit)?,
    ])
}

fn dot(a: Vector, b: Vector) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

struct Lens {
    view: OceanView,
    near: f64,
    reference: f64,
    min: f64,
    max: f64,
    scale: f64,
    center: (f64, f64),
}

impl Lens {
    fn read(src: &mut Packet<'_>, size: (usize, usize), scale: f64) -> Result<Self> {
        let view = OceanView {
            eye: vector(src, 1e7)?,
            right: vector(src, 2.)?,
            vertical: vector(src, 2.)?,
            forward: vector(src, 2.)?,
            focal: src.number(1e-6, 1e7)?,
        };
        let axes = [view.right, view.vertical, view.forward];
        for (i, axis) in axes.iter().enumerate() {
            if (dot(*axis, *axis) - 1.).abs() > 1e-8 || dot(*axis, axes[(i + 1) % 3]).abs() > 1e-8 {
                return Err(invalid("invalid camera basis"));
            }
        }
        let near = src.number(1e-6, 1e7)?;
        let reference = src.number(1e-6, 1e7)?;
        let min = src.number(0., 16384.)?;
        let max = src.number(min.max(1e-6), 16384.)?;
        let center = (size.0 as f64 * 0.5 / scale, size.1 as f64 * 0.5 / scale);
        Ok(Self {
            view,
            near,
            reference,
            min,
            max,
            scale,
            center,
        })
    }

    fn reflect(&mut self, level: f64) {
        self.view.eye[1] = 2. * level - self.view.eye[1];
        self.view.right[1] *= -1.;
        self.view.vertical[1] *= -1.;
        self.view.forward[1] *= -1.;
    }

    fn point(&self, src: &mut Packet<'_>) -> Result<Vertex> {
        let p = vector(src, 1e7)?;
        let d = std::array::from_fn(|i| p[i] - self.view.eye[i]);
        Ok(Vertex {
            x: dot(d, self.view.right),
            y: dot(d, self.view.vertical),
            z: dot(d, self.view.forward),
        })
    }

    fn weight(&self, z: f64) -> f64 {
        (self.view.focal / (self.reference * z)).clamp(self.min, self.max)
    }

    fn screen(&self, v: Vertex) -> Vertex {
        let offset = (self.scale - 1.) * 0.5;
        Vertex {
            x: (self.center.0 + v.x * self.view.focal / v.z) * self.scale + offset,
            y: (self.center.1 - v.y * self.view.focal / v.z) * self.scale + offset,
            z: 1. / v.z,
        }
    }

    fn quad(&self, depth: &mut Depth, frame: &mut Frame<'_>, src: &mut Packet<'_>) -> Result<()> {
        let [a, b, c, d] = [
            self.point(src)?,
            self.point(src)?,
            self.point(src)?,
            self.point(src)?,
        ];
        let tone = src.number(0., 1.)? as f32;
        let bias = src.number(-1e4, 1e4)? as f32;
        // The two triangles need independent cuts on a twisted panel.
        for tri in [[a, b, c], [a, c, d]] {
            let mut out = [Vertex::default(); 4];
            let mut n = 0;
            let mut prev = tri[2];
            for p in tri {
                if (prev.z < self.near) != (p.z < self.near) {
                    out[n] = self.screen(prev.cut(p, self.near));
                    n += 1;
                }
                if p.z >= self.near {
                    out[n] = self.screen(p);
                    n += 1;
                }
                prev = p;
            }
            for i in 2..n {
                depth.triangle(frame, [out[0], out[i - 1], out[i]], tone, bias)?;
            }
        }
        Ok(())
    }

    fn line(
        &self,
        depth: Option<&Depth>,
        frame: &mut Frame<'_>,
        src: &mut Packet<'_>,
    ) -> Result<()> {
        let mut a = self.point(src)?;
        let mut b = self.point(src)?;
        let size = src.number(0., 16384.)?;
        let ink = src.number(0., 1.6)?;
        if a.z.max(b.z) < self.near || ink < 0.002 || size == 0. {
            return Ok(());
        }
        if a.z < self.near {
            a = a.cut(b, self.near);
        }
        if b.z < self.near {
            b = b.cut(a, self.near);
        }
        let widths = [
            size * self.weight(a.z) * self.scale,
            size * self.weight(b.z) * self.scale,
        ];
        let [a, b] = [self.screen(a), self.screen(b)];
        if let Some(depth) = depth {
            depth.stroke(frame, [a, b], widths, ink)
        } else {
            let vertex = |p: Vertex, width| Point {
                x: p.x,
                y: p.y,
                width,
            };
            frame.stroke(vertex(a, widths[0]), vertex(b, widths[1]), ink, true)
        }
    }

    fn light(
        &self,
        depth: &Depth,
        frame: &mut Frame<'_>,
        src: &mut Packet<'_>,
        star: bool,
    ) -> Result<()> {
        let a = self.point(src)?;
        let size = src.number(0., 16384.)?;
        let ink = src.number(0., 1.6)?;
        let halo = if star { 0. } else { src.number(0., 16384.)? };
        if a.z < self.near || ink < 0.002 {
            return Ok(());
        }
        let size_scale = self.weight(a.z) * self.scale;
        let r = size * size_scale;
        let at = self.screen(a);
        if star {
            for (width, light) in [(21., 0.17), (7., 0.46), (3., 0.69)] {
                depth.spot(frame, at, width * r, light * ink, true)?;
            }
            for sign in [-1., 1.] {
                let h = Vertex {
                    x: at.x + sign * 14. * r,
                    ..at
                };
                let v = Vertex {
                    y: at.y + sign * 8. * r,
                    ..at
                };
                depth.stroke(frame, [at, h], [0.55 * r, 0.06 * self.scale], 0.78 * ink)?;
                depth.stroke(frame, [at, v], [0.46 * r, 0.06 * self.scale], 0.94 * ink)?;
            }
        } else if halo > 0. {
            depth.spot(frame, at, halo * size_scale, 0.42 * ink, true)?;
        }
        depth.spot(frame, at, r, ink, false)
    }
}

impl Frame<'_> {
    pub(super) fn world(&mut self, data: &[u8], vertices: usize, divisor: f64) -> Result<()> {
        let mut src = Packet(data);
        let mode = src.take(1)?[0];
        let size = (self.width, self.height);
        let mut lens = Lens::read(&mut src, size, 1. / divisor)?;
        let water = match mode {
            0 | 1 => None,
            2 => Some(Water {
                level: src.number(-1e7, 1e7)?,
                seconds: src.number(-1e7, 1e7)?,
                opacity: src.number(0., 1.)?,
            }),
            _ => return Err(invalid("unknown projection mode")),
        };
        let camera = lens.view;
        let backdrop = if let Some(params) = water {
            self.charge(self.ink.len())?;
            lens.reflect(params.level);
            let reflection = vec![0.; self.ink.len()];
            Some(std::mem::replace(&mut self.ink, reflection))
        } else {
            None
        };
        self.charge(vertices)?;
        let mut depth = if mode != 0 {
            self.charge(self.ink.len())?;
            Some(Depth::new(self.ink.len(), camera.focal))
        } else {
            None
        };
        let mut left = vertices;
        let mut details = false;
        let mut bloomed = false;
        while !src.0.is_empty() {
            poll(self.token)?;
            let tag = src.take(1)?[0];
            let n = match tag {
                0 if !details => 4,
                1 => 2,
                2 | 3 => 1,
                4 if !bloomed => 0,
                _ => return Err(invalid("invalid world operation or order")),
            };
            left = left
                .checked_sub(n)
                .ok_or_else(|| invalid("incorrect world vertex count"))?;
            details |= tag != 0;
            match (tag, depth.as_mut()) {
                (0, Some(d)) => lens.quad(d, self, &mut src)?,
                (1, d) => lens.line(d.as_deref(), self, &mut src)?,
                (2 | 3, Some(d)) => lens.light(d, self, &mut src, tag == 3)?,
                (4, Some(_)) => {
                    let strength = src.number(0., 1.)?;
                    bloomed = true;
                    let mut ink = std::mem::take(&mut self.ink);
                    water::bloom(&mut ink, size, lens.scale, strength, |n| self.charge(n))?;
                    self.ink = ink;
                }
                _ => return Err(invalid("operation requires a depth buffer")),
            }
        }
        if left != 0 {
            return Err(invalid("incorrect world vertex count"));
        }
        drop(depth);
        if let (Some(mut dst), Some(params)) = (backdrop, water) {
            let reflection = std::mem::take(&mut self.ink);
            water::surface(
                &mut dst,
                &reflection,
                size,
                lens.scale,
                camera,
                params,
                |n| self.charge(n),
            )?;
            self.ink = dst;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::super::{render, CancellationToken};

    fn record(mode: u8, vertices: u32, details: &[u8]) -> Vec<u8> {
        let mut data = b"BWP1\x01\0\0\0\x07\x01\0w".to_vec();
        data.extend(vertices.to_le_bytes());
        let mut payload = vec![mode];
        for v in [
            0_f64, 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1., 10., 1., 1., 0., 10.,
        ] {
            payload.extend(v.to_le_bytes());
        }
        payload.extend(details);
        data.extend((payload.len() as u32).to_le_bytes());
        data.extend(payload);
        data
    }
    fn draw(data: &[u8]) -> super::Result<Vec<u8>> {
        render(data, (8, 8), 8, 1024, &CancellationToken::new())
    }
    #[test]
    fn rejects_truncated_and_mislabeled_geometry() {
        let mut line = vec![1];
        for v in [-1_f64, 0., 10., 1., 0., 10., 1., 1.] {
            line.extend(v.to_le_bytes());
        }
        let packet = record(0, 2, &line);
        assert_eq!(draw(&packet).unwrap()[4 * 8 + 4], 255);
        for end in 0..line.len() {
            assert!(draw(&record(0, 2, &line[..end])).is_err());
        }
        for vertices in [1, 3, 131073] {
            assert!(draw(&record(1, vertices, &line)).is_err());
        }
        assert!(draw(&record(3, 2, &line)).is_err());
        line.extend([0; 113]);
        assert!(draw(&record(1, 6, &line)).is_err());
    }

    #[test]
    fn rejects_invalid_lens_and_effect_order() {
        let mut packet = record(1, 0, &[]);
        assert!(draw(&packet).is_ok());
        packet[21 + 3 * 8..21 + 4 * 8].fill(0);
        assert!(draw(&packet).is_err());
        assert!(draw(&record(
            1,
            0,
            &[4, 0, 0, 0, 0, 0, 0, 0, 0, 4, 0, 0, 0, 0, 0, 0, 0, 0]
        ))
        .is_err());
        assert!(draw(&record(0, 0, &[4, 0, 0, 0, 0, 0, 0, 0, 0])).is_err());
    }
}
