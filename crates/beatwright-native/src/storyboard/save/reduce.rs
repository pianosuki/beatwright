//! Simplify linear position tracks in an existing export. A second bounded
//! reader copies untouched records verbatim, including comments and line ends.
use super::{
    parse_command, read_bounded_line, Command, Decimal, ErrorKind, Property, Scanner, Side, Sprite,
    MAX_SPRITES, MAX_TIME,
};
use crate::storyboard::invalid;
use sha2::{Digest, Sha256};
use std::io::{self, BufRead, Write};

const UNITS: i64 = 10_000;
const LOOKAHEAD: usize = 64;

#[derive(Default, Debug, pyo3::IntoPyObject)]
pub(crate) struct Reduction {
    pub source_sha256: String,
    // Source bytes, source commands, bytes removed, commands removed per declaration.
    pub costs: Vec<(usize, usize, usize, usize)>,
    pub white_removed: usize,
    pub rounded_points: usize,
    pub unordered_or_overlapping: usize,
    pub moves_removed: usize,
    pub max_error: f64,
    pub worst_ms: Option<u32>,
    pub worst_sprite: Option<usize>,
}

fn fixed(number: Decimal<'_>) -> Option<i64> {
    // Decline coordinates beyond four decimal places or ±100,000. This
    // also bounds every intermediate in the squared test below to i128.
    let mut digits = number.coefficient.bytes().filter(u8::is_ascii_digit);
    let value = digits.try_fold(0i64, |v, d| {
        v.checked_mul(10)?.checked_add((d - b'0') as i64)
    })?;
    if value == 0 {
        return Some(0);
    }
    let scale = 10_i64.checked_pow((number.power + 4).try_into().ok()?)?;
    let scaled = value.checked_mul(scale)?;
    (scaled <= 100_000 * UNITS).then_some(if number.negative { -scaled } else { scaled })
}

#[derive(Clone, Copy)]
struct Move {
    time: [u32; 2],
    start: [i64; 2],
    end: [i64; 2],
}

impl Move {
    fn new(c: &Command<'_>) -> Option<Self> {
        let [x, y, u, v, ..] = c.values;
        Some(Self {
            time: c.time,
            start: [fixed(x)?, fixed(y)?],
            end: [fixed(u)?, fixed(v)?],
        })
    }
}

// The difference of two linear moves is linear between adjacent knots.
// Its Euclidean norm is convex there, so the maximum lies at a knot.
// Compare before division to keep zero tolerance exact.
fn error(moves: &[Move], tolerance: u32) -> Option<(f64, u32)> {
    let a = moves.first()?;
    let b = moves.last()?;
    let duration = i128::from(b.time[1] - a.time[0]);
    let limit = (i128::from(tolerance) * duration).pow(2);
    let mut peak = (0, 0);
    for m in &moves[1..] {
        let elapsed = i128::from(m.time[0] - a.time[0]);
        let delta = |i: usize| {
            i128::from(m.start[i] - a.start[i]) * duration
                - i128::from(b.end[i] - a.start[i]) * elapsed
        };
        let squared = delta(0).pow(2) + delta(1).pow(2);
        if squared > limit {
            return None;
        }
        if squared > peak.0 {
            peak = (squared, m.time[0]);
        }
    }
    Some((
        (peak.0 as f64).sqrt() / duration as f64 / UNITS as f64,
        peak.1,
    ))
}

fn protected([start, end]: [u32; 2], windows: &[(u32, u32)]) -> bool {
    let first = windows.partition_point(|&(_, b)| b < start);
    windows.get(first).is_some_and(|&(a, _)| a <= end)
}

type Edit = (usize, Option<String>);

// The same point must be written on both sides of a join. Keep the first
// and last point of each run fixed, including the ends of implicit holds.
fn rounded_join(
    a: &Command<'_>,
    b: &Command<'_>,
    tolerance: u32,
    windows: &[(u32, u32)],
) -> Option<([String; 2], f64)> {
    if a.time[1] != b.time[0]
        || a.time[0] == a.time[1]
        || b.time[0] == b.time[1]
        || a.omitted_values
        || b.omitted_values
        || protected(a.time, windows)
        || protected(b.time, windows)
    {
        return None;
    }
    let point = Move::new(a)?.end;
    if point != Move::new(b)?.start {
        return None;
    }
    let rounded = point.map(|v| (v + v.signum() * UNITS / 2) / UNITS);
    let squares: [i64; 2] = std::array::from_fn(|i| (point[i] - rounded[i] * UNITS).pow(2));
    let limit = i64::from(tolerance).pow(2);
    let mut output = [
        a.values[2].spelling.to_owned(),
        a.values[3].spelling.to_owned(),
    ];
    let mut total = 0;
    let order = if squares[0] <= squares[1] {
        [0, 1]
    } else {
        [1, 0]
    };
    for i in order {
        if squares[i] == 0 || total + squares[i] > limit {
            continue;
        }
        let value = rounded[i].to_string();
        if value.len() < output[i].len().min(b.values[i].spelling.len()) {
            total += squares[i];
            output[i] = value;
        }
    }
    // If the two sides differ, preserve unrelated spellings.
    if total == 0 || (0..2).any(|i| output[i].len() > b.values[i].spelling.len()) {
        return None;
    }
    Some((output, (total as f64).sqrt() / UNITS as f64))
}

fn round_moves(
    moves: &[(Command<'_>, &super::CommandLocation)],
    tolerance: u32,
    windows: &[(u32, u32)],
    stats: &mut Reduction,
    changes: &mut Vec<Edit>,
) {
    let mut start: Option<[String; 2]> = None;
    for (i, (c, location)) in moves.iter().enumerate() {
        let end = moves
            .get(i + 1)
            .and_then(|(next, _)| rounded_join(c, next, tolerance, windows))
            .map(|(point, delta)| {
                stats.rounded_points += 1;
                if delta > stats.max_error {
                    stats.max_error = delta;
                    stats.worst_ms = Some(c.time[1]);
                    stats.worst_sprite = Some(stats.costs.len());
                }
                point
            });
        if start.is_some() || end.is_some() {
            let [x, y] = start
                .as_ref()
                .map_or([c.values[0].spelling, c.values[1].spelling], |p| {
                    [p[0].as_str(), p[1].as_str()]
                });
            let [u, v] = end
                .as_ref()
                .map_or([c.values[2].spelling, c.values[3].spelling], |p| {
                    [p[0].as_str(), p[1].as_str()]
                });
            changes.push((
                location.line,
                Some(format!(
                    " M,0,{},{},{x},{y},{u},{v}",
                    c.time_spelling[0], c.time_spelling[1]
                )),
            ));
        }
        start = end;
    }
}

fn edits(
    sprite: &Sprite,
    tolerance: u32,
    round: bool,
    windows: &[(u32, u32)],
    stats: &mut Reduction,
) -> io::Result<Vec<Edit>> {
    let mut changes = Vec::new();
    let mut other = [u32::MAX, 0];
    let mut colour = [u32::MAX, 0];
    let mut white = true;
    let mut moves = Vec::new();
    let mut previous = 0;
    for property in Property::ALL {
        for location in &sprite.tracks[property.index()] {
            let c = parse_command(&sprite.command_text[location.span.clone()]).map_err(invalid)?;
            let span = if property == Property::C {
                white &=
                    !protected(c.time, windows) && c.values.iter().all(|v| v.spelling == "255");
                &mut colour
            } else {
                &mut other
            };
            span[0] = span[0].min(c.time[0]);
            span[1] = span[1].max(c.time[1]);
            if property == Property::M {
                if c.time[0] < previous {
                    // Decoders can disagree about which segment owns a
                    // shared interval. Preserve this sprite byte for byte.
                    stats.unordered_or_overlapping += 1;
                    return Ok(changes);
                }
                previous = c.time[1];
                moves.push((c, location));
            }
        }
    }
    if white && other[0] <= colour[0] && colour[1] <= other[1] {
        for location in &sprite.tracks[Property::C.index()] {
            changes.push((location.line, None));
            stats.white_removed += 1;
        }
    }

    if round {
        round_moves(&moves, tolerance, windows, stats, &mut changes);
        changes.sort_unstable_by_key(|e| e.0);
        return Ok(changes);
    }
    let mut i = 0;
    let mut chain: Vec<Move> = Vec::new();
    while i < moves.len() {
        chain.clear();
        let mut peak = (0.0, 0);
        for (c, _) in moves.iter().skip(i).take(LOOKAHEAD) {
            if c.time[0] == c.time[1] || protected(c.time, windows) {
                break;
            }
            let Some(next) = Move::new(c) else { break };
            if chain
                .last()
                .is_some_and(|prev| prev.end != next.start || prev.time[1] != next.time[0])
            {
                break;
            }
            chain.push(next);
            if let Some(found) = error(&chain, tolerance) {
                peak = found;
            } else {
                chain.pop();
                break;
            }
        }
        if chain.len() < 2 {
            i += 1;
            continue;
        }
        let j = i + chain.len();
        let (a, line) = &moves[i];
        let b = &moves[j - 1].0;
        let merged = format!(
            " M,0,{},{},{},{},{},{}",
            a.time_spelling[0],
            b.time_spelling[1],
            a.values[0].spelling,
            a.values[1].spelling,
            b.values[2].spelling,
            b.values[3].spelling
        );
        let old_bytes: usize = moves[i..j].iter().map(|(_, l)| 1 + l.span.len()).sum();
        if merged.len() < old_bytes {
            if peak.0 > stats.max_error {
                stats.max_error = peak.0;
                stats.worst_ms = Some(peak.1);
                stats.worst_sprite = Some(stats.costs.len());
            }
            changes.push((line.line, Some(merged)));
            changes.extend(moves[i + 1..j].iter().map(|(_, loc)| (loc.line, None)));
            stats.moves_removed += j - i - 1;
        }
        i = j;
    }
    changes.sort_unstable_by_key(|e| e.0);
    Ok(changes)
}

pub(crate) fn reduce(
    input: impl BufRead,
    mut copy: impl BufRead,
    mut output: impl Write,
    tolerance: u32,
    round: bool,
    locked: &[bool],
    windows: &[(u32, u32)],
) -> io::Result<Reduction> {
    if tolerance > 16 * UNITS as u32
        || locked.len() > MAX_SPRITES
        || windows.len() > 128
        || windows.iter().any(|&(a, b)| a > b || b > MAX_TIME)
        || windows.windows(2).any(|p| p[0].1 >= p[1].0)
    {
        return Err(invalid("Invalid reduction limits or protected times"));
    }
    let mut scanner = Scanner::new(input, Side::Before);
    let mut result = Reduction::default();
    let mut sprite = Sprite::default();
    let mut raw = Vec::new();
    let mut hash = Sha256::new();
    let (mut bytes, mut line) = (0, 0);
    loop {
        let present = scanner
            .next_sprite(&mut sprite)
            .map_err(|e| invalid(e.to_string()))?;
        let mut changes = if present && !locked.get(result.costs.len()).copied().unwrap_or(true) {
            edits(&sprite, tolerance, round, windows, &mut result)?
        } else {
            Vec::new()
        };
        changes.reverse();
        let (mut old, mut new, mut removed) = (0, 0, 0);
        while line < scanner.line - usize::from(scanner.pending_header) {
            let size = read_bounded_line(&mut copy, &mut raw, bytes).map_err(|e| match e {
                ErrorKind::Io(e) => e,
                ErrorKind::Invalid(e) => invalid(e),
            })?;
            if size == 0 {
                return Err(invalid("Storyboard changed during reduction"));
            }
            line += 1;
            bytes += size as u64;
            hash.update(&raw);
            let record = raw.trim_ascii();
            if line == sprite.line
                || (!record.is_empty() && !record.starts_with(b"//") && line > sprite.line)
            {
                old += size;
                new += size;
            }
            if changes.last().is_some_and(|edit| edit.0 == line) {
                new -= size;
                if let Some((_, Some(text))) = changes.pop() {
                    let ending = if raw.ends_with(b"\r\n") {
                        2
                    } else {
                        usize::from(raw.ends_with(b"\n"))
                    };
                    output.write_all(text.as_bytes())?;
                    output.write_all(&raw[size - ending..])?;
                    new += text.len() + ending;
                } else {
                    removed += 1;
                }
            } else {
                output.write_all(&raw)?;
            }
        }
        if !present {
            break;
        }
        result.costs.push((
            old,
            sprite.channel_order.len(),
            old.checked_sub(new)
                .ok_or_else(|| invalid("Unexpected size increase"))?,
            removed,
        ));
    }
    if scanner.hash.clone().finalize() != hash.finalize()
        || !copy.fill_buf()?.is_empty()
        || result.costs.len() != locked.len()
    {
        return Err(invalid(
            "Storyboard or sprite count changed during reduction",
        ));
    }
    result.source_sha256 = scanner.finish().sha256;
    output.flush()?;
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    const HEADER: &str = "[Events]\r\n// layer\r\nSprite,Background,Centre,\"sb/a.png\",0,0\r\n";
    const CORNER: &str = " M,0,0,10,0,0,1.3,0.4\r\n M,0,10,20,1.3,0.4,2,0\r\n";

    fn fit(body: &str, limit: u32, pins: &[(u32, u32)]) -> (String, Reduction) {
        let source = format!("{HEADER}{body}");
        let mut out = Vec::new();
        let stats = reduce(
            source.as_bytes(),
            source.as_bytes(),
            &mut out,
            limit,
            false,
            &[false],
            pins,
        )
        .unwrap();
        assert_eq!(stats.costs[0].2, source.len() - out.len());
        (
            String::from_utf8(out).unwrap()[HEADER.len()..].into(),
            stats,
        )
    }

    #[test]
    fn corner_needs_the_whole_euclidean_allowance() {
        assert_eq!(fit(CORNER, 4999, &[]).0, CORNER);
        let (text, report) = fit(CORNER, 5000, &[]);
        assert_eq!(text, " M,0,0,20,0,0,2,0\r\n");
        assert_eq!(report.max_error, 0.5);
        assert_eq!(report.worst_ms, Some(10));
        assert_eq!(report.worst_sprite, Some(0));
        assert_eq!(report.moves_removed, 1);
        for t in [0, 4, 10, 20] {
            assert_eq!(fit(CORNER, 5000, &[(t, t)]).0, CORNER);
        }
    }

    #[test]
    fn preserve_comments_interleaved_properties_and_endings() {
        let body = " M,0,0,1,0,0,0.1,-1\r\n// hi\n F,0,0,3,1\n M,0,1,3,1e-1,-1,0.3,-3\n C,0,0,,255,255,255\n R,0,1,,0";
        let (text, stats) = fit(body, 0, &[]);
        assert_eq!(text, " M,0,0,3,0,0,0.3,-3\r\n// hi\n F,0,0,3,1\n R,0,1,,0");
        assert_eq!(stats.costs[0].3, 2);
        assert_eq!(stats.max_error, 0.0);
        assert_eq!(stats.white_removed, 1);
    }

    #[test]
    fn do_not_bridge_a_jump_gap_short_pulse_or_unsupported_coordinate() {
        for body in [
            " M,0,0,10,0,0,1,1\n M,0,10,12,1,1.1,2,2\n",
            " M,0,0,10,0,0,1,1\n M,0,11,12,1,1,2,2\n",
            " M,0,0,10,0,0,1,1\n M,0,10,,1,1,2,2\n",
            " M,0,0,10,0,0,1,0.00001\n M,0,10,12,1,0.00001,2,2\n",
            " C,0,0,,255,255,255\n F,0,1,2,1\n",
            " C,0,0,,255,255,255\n C,0,7,,255,0,0\n F,0,0,8,1\n",
        ] {
            assert_eq!(fit(body, 160000, &[]).0, body);
        }
    }

    #[test]
    fn reject_mismatched_or_modified_sources() {
        let source = format!("{HEADER}{CORNER}");
        let input = source.as_bytes();
        let different = source.replace("1.3", "1.4");
        assert!(reduce(
            input,
            different.as_bytes(),
            Vec::new(),
            0,
            false,
            &[false],
            &[]
        )
        .is_err());
        assert!(reduce(input, input, Vec::new(), 0, false, &[], &[]).is_err());
        assert!(reduce(
            input,
            input,
            Vec::new(),
            0,
            false,
            &[true],
            &[(2, 4), (3, 5)]
        )
        .is_err());
        let mut out = Vec::new();
        reduce(input, input, &mut out, 10000, false, &[true], &[]).unwrap();
        assert_eq!(out, input);
    }

    #[test]
    fn round_both_sides_of_each_join_without_accumulating_error() {
        let body = " M,0,0,1,0,0,0.3,-0.4\n M,0,1,2,0.3,-0.4,1.1,1.9\n M,0,2,3,1.1,1.9,2.7,3.4\n";
        let source = format!("{HEADER}{body}");
        let input = source.as_bytes();
        let mut out = Vec::new();
        let result = reduce(input, input, &mut out, 4999, true, &[false], &[]).unwrap();
        assert_eq!(result.rounded_points, 2);
        assert_eq!(result.max_error, 0.3);
        assert_eq!(
            String::from_utf8(out).unwrap(),
            format!("{HEADER} M,0,0,1,0,0,0,-0.4\n M,0,1,2,0,-0.4,1,2\n M,0,2,3,1,2,2.7,3.4\n")
        );
    }

    #[test]
    fn keep_the_entire_sprite_when_position_commands_overlap() {
        let body = " M,0,0,11,0,0,1,1\n M,0,10,12,1,1,2,2\n C,0,0,,255,255,255\n";
        let (out, stats) = fit(body, 10000, &[]);
        assert_eq!(out, body);
        assert_eq!(stats.unordered_or_overlapping, 1);
    }
}
