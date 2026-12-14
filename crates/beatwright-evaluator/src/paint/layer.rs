//! Isolate the drawing inside a layer before mixing it with the background.
use super::{invalid, poll, Frame, Packet, Panorama, Result};

impl Frame<'_> {
    pub(super) fn overlay(
        &mut self,
        data: &[u8],
        vertices: usize,
        divisor: f64,
        panorama: Option<Panorama<'_>>,
    ) -> Result<()> {
        self.charge(self.ink.len() * 2)?;
        let backdrop = std::mem::replace(&mut self.ink, vec![0.; self.width * self.height]);
        self.draw(data, divisor, panorama, Some(vertices))?;
        for (row, bg) in self
            .ink
            .chunks_mut(self.width)
            .zip(backdrop.chunks(self.width))
        {
            poll(self.token)?;
            for (pixel, &under) in row.iter_mut().zip(bg) {
                *pixel = pixel.max(under);
            }
        }
        Ok(())
    }

    // Stamps use the nearest source pixel at the center of each output
    // footprint. At native size each sample is visited exactly once.
    pub(super) fn stamp(&mut self, data: &[u8], divisor: f64, dense: bool) -> Result<()> {
        let mut src = Packet(data);
        let density = if dense { src.count()? } else { 1 };
        let (left, top, w, h) = (src.count()?, src.count()?, src.count()?, src.count()?);
        if w == 0
            || h == 0
            || [left, top, w, h].iter().any(|&v| v > 16384)
            || !(1..=16).contains(&density)
            || w * density > 16384
            || h * density > 16384
            || src.0.len() != (w * density) * (h * density) + 8
        {
            return Err(invalid("invalid stamp dimensions"));
        }
        let (left, top, w, h) = (left * density, top * density, w * density, h * density);
        let divisor = divisor * density as f64;
        let alpha = src.number(0., 1.)?;
        let at = |v: usize| ((v as f64 / divisor - 0.5).ceil()) as usize;
        let x0 = at(left);
        let x1 = at(left + w).min(self.width);
        if x0 >= x1 {
            return Ok(());
        }
        let sample = |p: usize| ((p as f64 + 0.5) * divisor) as usize;
        for y in at(top)..at(top + h).min(self.height) {
            self.charge(x1 - x0)?;
            let v = sample(y).saturating_sub(top).min(h - 1);
            for x in x0..x1 {
                let u = sample(x).saturating_sub(left).min(w - 1);
                let ink = src.0[v * w + u] as f64 / 255. * alpha;
                let pixel = &mut self.ink[y * self.width + x];
                *pixel = pixel.max(ink as f32);
            }
        }
        Ok(())
    }
}
