//! Bounded frame queries over the flat linear storyboard accepted by the save scanner.

use std::fmt;
use std::io::{self, BufRead};
use std::sync::Arc;

use super::Property::{C, F, M, R, V};
use super::{
    parse_command, parse_header, CommandLocation, Decimal, ErrorKind, Scanner, Side, Sprite,
};

/// Maximum number of nondecreasing timestamps in a single query.
pub const MAX_SAMPLE_TIMES: usize = 1_024;
const MAX_CANDIDATES: usize = 2_097_152;
const MAX_ROWS: usize = 262_144;
const MAX_NAME_BYTES: usize = 16 * 1024 * 1024;

/// A source digest and the requested frames, in query order.
#[derive(Debug, PartialEq)]
pub struct SampleReport {
    pub source_bytes: u64,
    /// Hex SHA-256 of the original bytes, including comments, BOM, and line endings.
    pub sha256: String,
    pub frames: Vec<FrameSample>,
}

/// Alpha-positive sprites at one millisecond, in source draw order.
#[derive(Debug, PartialEq)]
pub struct FrameSample {
    pub time_ms: i32,
    pub sprites: Vec<SpriteSample>,
}

/// A sprite in storyboard coordinates. Colour channels range nominally from 0 to 255.
#[derive(Debug, PartialEq)]
pub struct SpriteSample {
    /// One-based declaration line in the source.
    pub line: usize,
    /// Path spelling inside the declaration, including the original separators.
    pub name: Arc<str>,
    pub x: f64,
    pub y: f64,
    pub w_scale: f64,
    pub h_scale: f64,
    /// Radians.
    pub angle: f64,
    pub opacity: f64,
    pub red: f64,
    pub green: f64,
    pub blue: f64,
}

/// Queries fail as a whole. Source errors carry a one-based line.
#[derive(Debug)]
pub enum SampleError {
    Query(&'static str),
    Source { line: usize, message: &'static str },
    Io { line: usize, source: io::Error },
}

impl fmt::Display for SampleError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Query(message) => formatter.write_str(message),
            Self::Source { line, message } => write!(formatter, "line {line}: {message}"),
            Self::Io { line, source } => write!(formatter, "line {line}: {source}"),
        }
    }
}

impl std::error::Error for SampleError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Io { source, .. } => Some(source),
            _ => None,
        }
    }
}

pub fn validate_times(times: &[i32]) -> Result<(), SampleError> {
    if times.len() > MAX_SAMPLE_TIMES {
        return Err(SampleError::Query("expected at most 1024 sample times"));
    }
    if times.windows(2).any(|pair| pair[0] > pair[1]) {
        return Err(SampleError::Query("sample times must be sorted"));
    }
    Ok(())
}

/// Scan an entire export once, retaining one sprite and the bounded result.
/// Negative query times yield empty frames. A sprite's lifetime includes both endpoints
/// and spans the earliest start through the latest end across all its commands.
/// Each track uses its first start value before the first command and holds the most
/// recent end value across gaps. The greatest start time wins, with ties resolved
/// by the later line. A missing track uses its property default.
pub fn sample(input: impl BufRead, times: &[i32]) -> Result<SampleReport, SampleError> {
    validate_times(times)?;
    sample_with_budget(input, times, Budget::default())
}

struct Budget {
    candidates: usize,
    rows: usize,
    name_bytes: usize,
}

impl Default for Budget {
    fn default() -> Self {
        Self {
            candidates: MAX_CANDIDATES,
            rows: MAX_ROWS,
            name_bytes: MAX_NAME_BYTES,
        }
    }
}

fn charge(
    remaining: &mut usize,
    count: usize,
    line: usize,
    message: &'static str,
) -> Result<(), SampleError> {
    *remaining = remaining
        .checked_sub(count)
        .ok_or(SampleError::Source { line, message })?;
    Ok(())
}

fn sample_with_budget(
    input: impl BufRead,
    times: &[i32],
    mut budget: Budget,
) -> Result<SampleReport, SampleError> {
    let mut scanner = Scanner::new(input, Side::Before);
    let mut sprite = Sprite::default();
    let mut tracks = Tracks::default();
    let mut frames: Vec<_> = times
        .iter()
        .map(|&time_ms| FrameSample {
            time_ms,
            sprites: Vec::new(),
        })
        .collect();

    while scanner
        .next_sprite(&mut sprite)
        .map_err(|error| match error.kind {
            ErrorKind::Io(source) => SampleError::Io {
                line: error.line,
                source,
            },
            ErrorKind::Invalid(message) => SampleError::Source {
                line: error.line,
                message,
            },
        })?
    {
        let header = parse_header(&sprite.header).map_err(|message| SampleError::Source {
            line: sprite.line,
            message,
        })?;
        if header.layer != "Background" || header.origin != "Centre" {
            return Err(SampleError::Source {
                line: sprite.line,
                message: "expected a Background,Centre Sprite",
            });
        }
        let position = numbers(&header.position, sprite.line)?;
        let [start, end] = tracks.load(&sprite)?;
        let first = times.partition_point(|&time| time < start);
        let last = times.partition_point(|&time| time <= end);
        charge(
            &mut budget.candidates,
            last - first,
            sprite.line,
            "sample candidate limit exceeded",
        )?;

        let mut name = None;
        for frame in &mut frames[first..last] {
            let time = frame.time_ms;
            let [opacity] = at(&tracks.fade, time, [1.0]);
            if opacity <= 0.0 {
                continue;
            }
            charge(
                &mut budget.rows,
                1,
                sprite.line,
                "sample row limit exceeded",
            )?;
            // Charge by output occurrence, including copies made by language bindings.
            charge(
                &mut budget.name_bytes,
                header.path.len(),
                sprite.line,
                "sample name byte limit exceeded",
            )?;
            let name = Arc::clone(name.get_or_insert_with(|| Arc::from(header.path)));
            let [x, y] = at(&tracks.move_xy, time, position);
            let [w_scale, h_scale] = at(&tracks.scale, time, [1.0, 1.0]);
            let [angle] = at(&tracks.rotate, time, [0.0]);
            let [red, green, blue] = at(&tracks.colour, time, [255.0; 3]);
            frame.sprites.push(SpriteSample {
                line: sprite.line,
                name,
                x,
                y,
                w_scale,
                h_scale,
                angle,
                opacity,
                red,
                green,
                blue,
            });
        }
    }
    let stats = scanner.finish();
    Ok(SampleReport {
        source_bytes: stats.source_bytes,
        sha256: stats.sha256,
        frames,
    })
}

#[derive(Default)]
struct Tracks {
    fade: Vec<Segment<1>>,
    rotate: Vec<Segment<1>>,
    scale: Vec<Segment<2>>,
    move_xy: Vec<Segment<2>>,
    colour: Vec<Segment<3>>,
}

impl Tracks {
    fn load(&mut self, sprite: &Sprite) -> Result<[i32; 2], SampleError> {
        let mut lifetime = [i32::MAX, 0];
        load_track(
            &mut self.fade,
            sprite,
            &sprite.tracks[F.index()],
            &mut lifetime,
        )?;
        load_track(
            &mut self.rotate,
            sprite,
            &sprite.tracks[R.index()],
            &mut lifetime,
        )?;
        load_track(
            &mut self.scale,
            sprite,
            &sprite.tracks[V.index()],
            &mut lifetime,
        )?;
        load_track(
            &mut self.move_xy,
            sprite,
            &sprite.tracks[M.index()],
            &mut lifetime,
        )?;
        load_track(
            &mut self.colour,
            sprite,
            &sprite.tracks[C.index()],
            &mut lifetime,
        )?;
        Ok(lifetime)
    }
}

struct Segment<const N: usize> {
    start: i32,
    end: i32,
    line: usize,
    first: [f64; N],
    last: [f64; N],
}

fn numbers<const N: usize>(values: &[Decimal<'_>], line: usize) -> Result<[f64; N], SampleError> {
    let mut result = [0.0; N];
    for (decimal, out) in values.iter().zip(&mut result) {
        let value = decimal
            .spelling
            .parse::<f64>()
            .ok()
            .filter(|value| value.is_finite())
            .ok_or(SampleError::Source {
                line,
                message: "expected a finite f64 value",
            })?;
        // Stable's editor can rewrite negative zero to zero.
        *out = if value == 0.0 { 0.0 } else { value };
    }
    Ok(result)
}

fn load_track<const N: usize>(
    track: &mut Vec<Segment<N>>,
    sprite: &Sprite,
    locations: &[CommandLocation],
    lifetime: &mut [i32; 2],
) -> Result<(), SampleError> {
    track.clear();
    for location in locations {
        let record = sprite.command_record(location);
        let command = parse_command(record.text).map_err(|message| SampleError::Source {
            line: record.line,
            message,
        })?;
        let [start, end] = command.time.map(|time| time as i32);
        let first = numbers(&command.values[..N], record.line)?;
        let last = if command.omitted_values {
            first
        } else {
            numbers(&command.values[N..2 * N], record.line)?
        };
        lifetime[0] = lifetime[0].min(start);
        lifetime[1] = lifetime[1].max(end);
        track.push(Segment {
            start,
            end,
            line: record.line,
            first,
            last,
        });
    }
    if !track.is_sorted_by_key(|segment| segment.start) {
        // Keep source order for equal starts even if another command is out of order.
        track.sort_unstable_by_key(|segment| (segment.start, segment.line));
    }
    Ok(())
}

fn at<const N: usize>(track: &[Segment<N>], time: i32, default: [f64; N]) -> [f64; N] {
    let eligible = track.partition_point(|segment| segment.start <= time);
    if eligible == 0 {
        return track.first().map_or(default, |segment| segment.first);
    }
    let segment = &track[eligible - 1];
    if time >= segment.end {
        return segment.last;
    }
    if time == segment.start {
        return segment.first;
    }
    let fraction = f64::from(time - segment.start) / f64::from(segment.end - segment.start);
    std::array::from_fn(|index| {
        let first = segment.first[index];
        let last = segment.last[index];
        let delta = last - first;
        if delta.is_finite() {
            first + delta * fraction
        } else {
            // Opposite-sign finite extremes can overflow on subtraction.
            first * (1.0 - fraction) + last * fraction
        }
    })
}

#[cfg(test)]
mod tests;
