//! Replace coverage inside a polygon. Test integer sample centers on
//! half-open spans to assign shared edges consistently.
use super::{invalid, Frame, Packet, Panorama, Result};

#[derive(Clone, Copy)]
enum Fill<'a> {
    Flat(f32),
    Window { ink: &'a [f32], inverted: bool },
}

impl Frame<'_> {
    pub(super) fn face(&mut self, src: &mut Packet<'_>, count: usize, divisor: f64) -> Result<()> {
        let level = src.number(0., 1.)? as f32;
        self.polygon(src, count, divisor, Fill::Flat(level))
    }

    pub(super) fn window(
        &mut self,
        data: &[u8],
        vertices: usize,
        divisor: f64,
        panorama: Option<Panorama<'_>>,
    ) -> Result<()> {
        let mut src = Packet(data);
        let count = src.count()?;
        if count == 0 || count > vertices / 3 {
            return Err(invalid("invalid window mask count"));
        }
        let mut outlines = Vec::with_capacity(count);
        let mut left = vertices;
        for _ in 0..count {
            let inverted = match src.take(1)?[0] {
                0 => false,
                1 => true,
                _ => return Err(invalid("invalid window polarity")),
            };
            let n = src.count()?;
            if n < 3 || n > left {
                return Err(invalid("invalid window polygon"));
            }
            self.charge(n)?;
            left -= n;
            outlines.push((inverted, n, src.take(n * 16)?));
        }
        self.charge(self.ink.len())?;
        let mut view = Frame {
            ink: vec![0.; self.ink.len()],
            width: self.width,
            height: self.height,
            remaining: self.remaining,
            token: self.token,
        };
        view.draw(src.0, divisor, panorama, Some(left))?;
        self.remaining = view.remaining;
        for (inverted, n, coords) in outlines {
            self.polygon(
                &mut Packet(coords),
                n,
                divisor,
                Fill::Window {
                    ink: &view.ink,
                    inverted,
                },
            )?;
        }
        Ok(())
    }

    fn polygon(
        &mut self,
        src: &mut Packet<'_>,
        count: usize,
        divisor: f64,
        fill: Fill<'_>,
    ) -> Result<()> {
        let mut vertices = Vec::with_capacity(count);
        let mut low = self.height as f64;
        let mut high: f64 = 0.;
        for _ in 0..count {
            let x = super::coordinate(src.number(-1e7, 1e7)?, divisor.recip());
            let y = super::coordinate(src.number(-1e7, 1e7)?, divisor.recip());
            low = low.min(y);
            high = high.max(y);
            vertices.push((x, y));
        }
        let (top, bottom) = match fill {
            Fill::Flat(_) => (low.ceil() as usize, high.ceil() as usize),
            Fill::Window { .. } => (low.floor() as usize, (high.floor() + 1.) as usize),
        };
        let bottom = self.height.min(bottom);
        let mut hits = Vec::new();
        for row in top..bottom {
            self.charge(count)?;
            hits.clear();
            let y = row as f64;
            let mut b = vertices[count - 1];
            for &a in &vertices {
                if (a.1 > y) != (b.1 > y) {
                    let x = match fill {
                        Fill::Flat(_) => a.0 + (b.0 - a.0) * (y - a.1) / (b.1 - a.1),
                        Fill::Window { .. } => b.0 + (a.0 - b.0) * ((y - b.1) / (a.1 - b.1)),
                    };
                    hits.push(x);
                }
                b = a;
            }
            if hits.is_empty() {
                continue;
            }
            self.charge(hits.len() * hits.len().ilog2() as usize)?;
            hits.sort_unstable_by(f64::total_cmp);
            for &[start, end] in hits.as_chunks::<2>().0 {
                let at = row * self.width;
                match fill {
                    Fill::Flat(level) => {
                        let lo = start.ceil() as usize;
                        let hi = self.width.min(end.ceil() as usize);
                        if hi > lo {
                            self.charge(hi - lo)?;
                            self.ink[at + lo..at + hi].fill(level);
                        }
                    }
                    Fill::Window { ink, inverted } => {
                        // Each pixel owns a unit horizontal interval centered on x.
                        // Preserve partial spans on both sides of a narrow opening.
                        let lo = start.floor() as usize;
                        let hi = self.width.min((end.ceil() + 1.) as usize);
                        if hi <= lo {
                            continue;
                        }
                        self.charge(hi - lo)?;
                        for x in lo..hi {
                            let a = ((x as f64 + 0.5).min(end) - (x as f64 - 0.5).max(start))
                                .clamp(0., 1.);
                            let src = ink[at + x].clamp(0., 1.);
                            let to = if inverted { 1. - src } else { src };
                            let dest = &mut self.ink[at + x];
                            *dest = (*dest as f64 + (to - *dest) as f64 * a) as f32;
                        }
                    }
                }
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::super::{render, CancellationToken};

    fn polygon(corners: &[(f64, f64)], level: f64) -> Vec<u8> {
        let mut packet = b"BWP1\x01\0\0\0\x05\x01\0p".to_vec();
        packet.extend((corners.len() as u32).to_le_bytes());
        packet.extend(level.to_le_bytes());
        for (x, y) in corners {
            packet.extend(x.to_le_bytes());
            packet.extend(y.to_le_bytes());
        }
        packet
    }

    #[test]
    fn every_pixel_and_scanline_is_bounded() {
        let pts = [(0., 0.), (4., 0.), (4., 4.), (0., 4.)];
        let data = polygon(&pts, 0.5);
        let render = |p: &[u8], work| render(p, (4, 4), 4, work, &CancellationToken::new());
        // 16 output samples, 4 vertices, 4 rows (4 edges, 2 crossings, 4 pixels).
        assert_eq!(render(&data, 60).unwrap(), [128; 16]);
        assert!(render(&data, 59).is_err());
        for n in 0..data.len() {
            assert!(render(&data[..n], 100).is_err());
        }
        assert!(render(&polygon(&pts, f64::NAN), 100).is_err());
        assert!(render(&polygon(&pts[..2], 1.), 100).is_err());
        assert!(render(&polygon(&[(f64::INFINITY, 0.); 3], 0.), 100).is_err());
    }

    #[test]
    fn half_open_concave_and_offscreen_spans() {
        let data = polygon(
            &[
                (-1e7, -1.),
                (4., -1.),
                (4., 4.),
                (3., 4.),
                (3., 2.),
                (1., 2.),
                (1., 4.),
                (-1e7, 4.),
            ],
            1.,
        );
        let pixels = render(&data, (4, 4), 4, 256, &CancellationToken::new()).unwrap();
        assert_eq!(pixels[..8], [255; 8]);
        assert_eq!(pixels[8..], [255, 0, 0, 255, 255, 0, 0, 255]);
    }
}

#[cfg(test)]
mod masks {
    use super::super::{render, CancellationToken};

    fn packet(child: &[u8]) -> Vec<u8> {
        let mut masks = 1u32.to_le_bytes().to_vec();
        masks.push(1);
        masks.extend(4u32.to_le_bytes());
        for n in [0.0f64, 0., 4., 0., 4., 4., 0., 4.] {
            masks.extend(n.to_le_bytes());
        }
        masks.extend(child);
        let mut data = b"BWP1\x01\0\0\0\x06\x01\0w".to_vec();
        data.extend(4u32.to_le_bytes());
        data.extend((masks.len() as u32).to_le_bytes());
        data.extend(masks);
        data
    }

    #[test]
    fn child_counts_and_work_are_part_of_the_parent() {
        let data = packet(b"BWP1\0\0\0\0");
        let draw = |data: &[u8], work| render(data, (4, 4), 4, work, &CancellationToken::new());
        // Two 16-pixel planes, four vertices and four scanlines of 4+2+4 units.
        let pixels = draw(&data, 76).unwrap();
        assert_eq!(&pixels[..4], &[128, 255, 255, 255]);
        assert!(draw(&data, 75).is_err());
        let mut false_count = data.clone();
        false_count[12] = 5;
        assert!(draw(&false_count, 1024).is_err());
        let mut nested = packet(&data);
        nested[12] = 8;
        assert!(draw(&nested, 1024).is_err());
        for size in 0..data.len() {
            assert!(draw(&data[..size], 1024).is_err());
        }
        for index in [12, 16, 20, 24, 25] {
            let mut invalid = data.clone();
            invalid[index] = 255;
            assert!(draw(&invalid, 1024).is_err());
        }
    }
}
