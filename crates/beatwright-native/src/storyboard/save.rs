//! Exact comparison of two saved, flat, linear osu! Sprite exports.
//! The caller supplies byte streams. Asset names are compared as text.
pub(super) mod estimate;
pub(super) mod reduce;
pub(super) mod sample;

use sha2::{Digest, Sha256};
use std::fmt::{self, Write as _};
use std::io::{self, BufRead, Read as _};
use std::ops::Range;

use super::{MAX_BYTES, MAX_COMMANDS, MAX_LINE, MAX_SPRITES, MAX_TIME};
const MAX_SPRITE_COMMANDS: usize = 65_536;
const MAX_SPRITE_COMMAND_BYTES: usize = 8 * 1024 * 1024;
const MAX_NUMBER_BYTES: usize = 128;
const MAX_EXPONENT: i32 = 10_000;
const MAX_EXCERPT_BYTES: usize = 160;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Side {
    Before,
    After,
}

#[derive(Debug)]
pub(super) enum ErrorKind {
    Io(io::Error),
    Invalid(&'static str),
}

/// Read one LF-delimited record under the shared input budgets, retaining its ending.
fn read_bounded_line(
    input: &mut impl BufRead,
    raw: &mut Vec<u8>,
    source_bytes: u64,
) -> Result<usize, ErrorKind> {
    raw.clear();
    let budget = (MAX_BYTES - source_bytes).min(MAX_LINE);
    let size = input
        .by_ref()
        .take(budget + 1)
        .read_until(b'\n', raw)
        .map_err(ErrorKind::Io)?;
    if size as u64 > budget {
        return Err(ErrorKind::Invalid("file or record byte limit exceeded"));
    }
    Ok(size)
}

#[derive(Debug)]
pub(super) struct CompareError {
    pub side: Side,
    pub line: usize,
    pub kind: ErrorKind,
}

impl fmt::Display for CompareError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{:?}, line {}: ", self.side, self.line)?;
        match &self.kind {
            ErrorKind::Io(error) => error.fmt(f),
            ErrorKind::Invalid(message) => f.write_str(message),
        }
    }
}

impl std::error::Error for CompareError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match &self.kind {
            ErrorKind::Io(error) => Some(error),
            ErrorKind::Invalid(_) => None,
        }
    }
}

#[derive(Debug, Default, PartialEq, Eq, pyo3::IntoPyObject)]
pub(super) struct SourceStats {
    pub source_bytes: u64,
    pub sha256: String,
    pub sprites: usize,
    pub commands: usize,
    pub sprite_paths_with_backslashes: usize,
    pub omitted_end_times: usize,
    pub omitted_end_values: usize,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Property {
    F,
    R,
    V,
    M,
    C,
}

impl Property {
    const ALL: [Self; 5] = [Self::F, Self::R, Self::V, Self::M, Self::C];

    fn index(self) -> usize {
        self as usize
    }

    fn width(self) -> usize {
        match self {
            Self::F | Self::R => 1,
            Self::V | Self::M => 2,
            Self::C => 3,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum WitnessKind {
    SpriteHeader,
    SpriteAdded,
    SpriteRemoved,
    CommandChanged,
    CommandAdded,
    CommandRemoved,
    HeaderNumericFormatting,
    CommandNumericFormatting,
}

#[derive(Debug, PartialEq, Eq, pyo3::IntoPyObject)]
pub(super) struct Excerpt {
    pub line: usize,
    /// Zero-based byte offset within the record text.
    pub byte_offset: usize,
    pub text: String,
    pub truncated: bool,
}

#[derive(Debug, PartialEq, Eq, pyo3::IntoPyObject)]
pub(super) struct Witness {
    pub kind: WitnessKind,
    /// One-based sprite position, and one-based command position within its property.
    pub sprite: usize,
    pub command: Option<usize>,
    pub property: Option<Property>,
    pub before: Option<Excerpt>,
    pub after: Option<Excerpt>,
}

#[derive(Debug, PartialEq, Eq, pyo3::IntoPyObject)]
pub(super) struct PropertyChanges {
    pub property: Property,
    pub changed: usize,
    pub added: usize,
    pub removed: usize,
}

#[derive(Debug, PartialEq, Eq, pyo3::IntoPyObject)]
pub(super) struct Changes {
    pub sprites_with_reordered_channels: usize,
    pub sprites_with_path_formatting_changes: usize,
    pub sprites_with_numeric_header_formatting: usize,
    pub commands_with_changed_end_time_omission: usize,
    pub commands_with_changed_end_value_omission: usize,
    /// Semantically equal commands with different numeric spellings after expansion.
    pub numeric_format_only: usize,
    pub changed_sprite_headers: usize,
    pub sprites_added: usize,
    pub sprites_removed: usize,
    pub by_property: [PropertyChanges; 5],
    pub first_difference: Option<Witness>,
    pub first_numeric_formatting: Option<Witness>,
}

impl Default for Changes {
    fn default() -> Self {
        Self {
            sprites_with_reordered_channels: 0,
            sprites_with_path_formatting_changes: 0,
            sprites_with_numeric_header_formatting: 0,
            commands_with_changed_end_time_omission: 0,
            commands_with_changed_end_value_omission: 0,
            numeric_format_only: 0,
            changed_sprite_headers: 0,
            sprites_added: 0,
            sprites_removed: 0,
            by_property: Property::ALL.map(|property| PropertyChanges {
                property,
                changed: 0,
                added: 0,
                removed: 0,
            }),
            first_difference: None,
            first_numeric_formatting: None,
        }
    }
}

#[derive(Debug, PartialEq, Eq, pyo3::IntoPyObject)]
pub(super) struct SaveComparison {
    pub before: SourceStats,
    pub after: SourceStats,
    pub changes: Changes,
}

impl SaveComparison {
    pub fn is_equivalent(&self) -> bool {
        self.changes.first_difference.is_none()
    }
}

/// Streams two UTF-8 exports through EOF on success, including when they differ.
/// Invalid input returns the offending side and one-based source line.
pub(super) fn compare(
    before: impl BufRead,
    after: impl BufRead,
) -> Result<SaveComparison, CompareError> {
    let mut before = Scanner::new(before, Side::Before);
    let mut after = Scanner::new(after, Side::After);
    let mut old = Sprite::default();
    let mut new = Sprite::default();
    let mut changes = Changes::default();
    for position in 1.. {
        match (before.next_sprite(&mut old)?, after.next_sprite(&mut new)?) {
            (true, true) => compare_sprites(position, &old, &new, &mut changes),
            (false, false) => break,
            (old_exists, _) => {
                let (kind, old, new) = if old_exists {
                    changes.sprites_removed += 1;
                    (WitnessKind::SpriteRemoved, Some(old.header_record()), None)
                } else {
                    changes.sprites_added += 1;
                    (WitnessKind::SpriteAdded, None, Some(new.header_record()))
                };
                remember(
                    &mut changes.first_difference,
                    kind,
                    position,
                    None,
                    old,
                    new,
                );
            }
        }
    }
    Ok(SaveComparison {
        before: before.finish(),
        after: after.finish(),
        changes,
    })
}

#[derive(Clone, Copy, Default)]
struct Decimal<'a> {
    spelling: &'a str,
    coefficient: &'a str,
    negative: bool,
    power: i32,
}

impl<'a> Decimal<'a> {
    fn parse(spelling: &'a str) -> Result<Self, &'static str> {
        const INVALID: &str = "expected a bounded decimal";
        if spelling.len() > MAX_NUMBER_BYTES {
            return Err(INVALID);
        }
        let negative = spelling.starts_with('-');
        let unsigned = spelling.strip_prefix(['+', '-']).unwrap_or(spelling);
        let (mantissa, exponent) = match unsigned.split_once(['e', 'E']) {
            Some((mantissa, exponent)) => {
                let exponent = exponent.parse::<i32>().map_err(|_| INVALID)?;
                if !(-MAX_EXPONENT..=MAX_EXPONENT).contains(&exponent) {
                    return Err(INVALID);
                }
                (mantissa, exponent)
            }
            None => (unsigned, 0),
        };
        let mut dot = None;
        let mut first = None;
        let mut last = 0;
        let mut digits = 0;
        for (index, byte) in mantissa.bytes().enumerate() {
            match byte {
                b'.' if dot.is_none() => dot = Some(index),
                b'0' => digits += 1,
                b'1'..=b'9' => {
                    digits += 1;
                    first.get_or_insert(index);
                    last = index;
                }
                _ => return Err(INVALID),
            }
        }
        if digits == 0 {
            return Err(INVALID);
        }
        let Some(first) = first else {
            return Ok(Self {
                spelling,
                ..Self::default()
            });
        };
        // Keep only significant digits. The decimal point can still lie inside
        // the borrowed slice, so equality skips it without allocating.
        let end = mantissa.len() - 1;
        let fractional_digits = dot.map_or(0, |dot| end - dot);
        let trailing_zeros = end - last - usize::from(dot.is_some_and(|dot| dot > last));
        Ok(Self {
            spelling,
            coefficient: &mantissa[first..=last],
            negative,
            power: exponent - fractional_digits as i32 + trailing_zeros as i32,
        })
    }

    fn same_value(self, other: Self) -> bool {
        self.negative == other.negative
            && self.power == other.power
            && (self.coefficient == other.coefficient
                || self
                    .coefficient
                    .bytes()
                    .filter(|&byte| byte != b'.')
                    .eq(other.coefficient.bytes().filter(|&byte| byte != b'.')))
    }
}

struct Header<'a> {
    layer: &'a str,
    origin: &'a str,
    path: &'a str,
    path_spelling: &'a str,
    position: [Decimal<'a>; 2],
}

fn parse_header(raw: &str) -> Result<Header<'_>, &'static str> {
    let (layer, rest) = raw
        .strip_prefix("Sprite,")
        .and_then(|rest| rest.split_once(','))
        .ok_or("expected a Sprite declaration")?;
    let (origin, tail) = rest.split_once(',').ok_or("missing Sprite fields")?;
    if !matches!(
        layer,
        "Background" | "Fail" | "Pass" | "Foreground" | "Overlay"
    ) {
        return Err("unsupported Sprite layer");
    }
    if !matches!(
        origin,
        "TopLeft"
            | "TopCentre"
            | "TopRight"
            | "CentreLeft"
            | "Centre"
            | "CentreRight"
            | "BottomLeft"
            | "BottomCentre"
            | "BottomRight"
    ) {
        return Err("unsupported Sprite origin");
    }
    // Read coordinates from the right so quoted paths can contain commas.
    let mut fields = tail.rsplitn(3, ',');
    let y = Decimal::parse(fields.next().unwrap_or_default())?;
    let x = Decimal::parse(fields.next().unwrap_or_default())?;
    let path_spelling = fields.next().ok_or("missing Sprite path")?;
    let path = match path_spelling
        .strip_prefix('"')
        .and_then(|path| path.strip_suffix('"'))
    {
        Some(path) => path,
        None if !path_spelling.contains(',') && path_spelling.trim() == path_spelling => {
            path_spelling
        }
        None => return Err("invalid Sprite path"),
    };
    if path.is_empty() || path.contains('"') {
        return Err("invalid Sprite path");
    }
    Ok(Header {
        layer,
        origin,
        path,
        path_spelling,
        position: [x, y],
    })
}

struct Command<'a> {
    property: Property,
    time: [u32; 2],
    time_spelling: [&'a str; 2],
    values: [Decimal<'a>; 6],
    omitted_time: bool,
    omitted_values: bool,
}

fn command_time(raw: &str) -> Result<u32, &'static str> {
    const INVALID: &str = "expected an integer millisecond time between 0 and 2147483647";
    if raw.len() > MAX_NUMBER_BYTES {
        return Err(INVALID);
    }
    match raw.parse::<u32>() {
        Ok(time) if time <= MAX_TIME => Ok(time),
        Err(_)
            if raw.strip_prefix('-').is_some_and(|digits| {
                !digits.is_empty() && digits.bytes().all(|byte| byte == b'0')
            }) =>
        {
            Ok(0)
        }
        _ => Err(INVALID),
    }
}

fn parse_command(raw: &str) -> Result<Command<'_>, &'static str> {
    let mut fields = raw.split(',');
    let property = match fields.next() {
        Some("F") => Property::F,
        Some("R") => Property::R,
        Some("V") => Property::V,
        Some("M") => Property::M,
        Some("C") => Property::C,
        _ => return Err("unsupported Sprite property; expected F, R, V, M or C"),
    };
    if fields.next() != Some("0") {
        return Err("expected linear easing (0)");
    }
    let start = fields.next().unwrap_or_default();
    let start_time = command_time(start)?;
    let end = fields.next().ok_or("missing end-time field")?;
    let omitted_time = end.is_empty();
    let (end, end_time) = if omitted_time {
        (start, start_time)
    } else {
        (end, command_time(end)?)
    };
    if end_time < start_time {
        return Err("command end precedes its start");
    }
    let mut values = [Decimal::default(); 6];
    let width = property.width();
    for value in &mut values[..width] {
        *value = Decimal::parse(fields.next().ok_or("missing start value")?)?;
    }
    let mut fields = fields.peekable();
    let omitted_values = fields.peek().is_none();
    if omitted_values {
        values.copy_within(..width, width);
    } else {
        for value in &mut values[width..2 * width] {
            *value = Decimal::parse(fields.next().ok_or("incomplete end values")?)?;
        }
        if fields.next().is_some() {
            return Err("extra command fields; repeated shorthand is unsupported");
        }
    }
    Ok(Command {
        property,
        time: [start_time, end_time],
        time_spelling: [start, end],
        values,
        omitted_time,
        omitted_values,
    })
}

struct CommandLocation {
    line: usize,
    span: Range<usize>,
}

#[derive(Clone, Copy)]
struct Record<'a> {
    line: usize,
    text: &'a str,
}

impl Record<'_> {
    fn excerpt(self, offset: usize) -> Excerpt {
        let mut start = offset;
        while !self.text.is_char_boundary(start) {
            start -= 1;
        }
        let mut end = self.text.len().min(start + MAX_EXCERPT_BYTES);
        while !self.text.is_char_boundary(end) {
            end -= 1;
        }
        Excerpt {
            line: self.line,
            byte_offset: start,
            text: self.text[start..end].to_owned(),
            truncated: start != 0 || end < self.text.len(),
        }
    }
}

#[derive(Default)]
struct Sprite {
    line: usize,
    header: String,
    channel_order: Vec<Property>,
    command_text: String,
    tracks: [Vec<CommandLocation>; 5],
}

impl Sprite {
    fn clear(&mut self) {
        self.line = 0;
        self.header.clear();
        self.channel_order.clear();
        self.command_text.clear();
        for track in &mut self.tracks {
            track.clear();
        }
    }

    fn push(&mut self, property: Property, line: usize, raw: &str) {
        let start = self.command_text.len();
        self.command_text.push_str(raw);
        self.channel_order.push(property);
        self.tracks[property.index()].push(CommandLocation {
            line,
            span: start..self.command_text.len(),
        });
    }

    fn header_record(&self) -> Record<'_> {
        Record {
            line: self.line,
            text: &self.header,
        }
    }

    fn command_record(&self, location: &CommandLocation) -> Record<'_> {
        Record {
            line: location.line,
            text: &self.command_text[location.span.clone()],
        }
    }
}

struct Scanner<R> {
    input: R,
    side: Side,
    line: usize,
    raw: Vec<u8>,
    events: bool,
    pending_header: bool,
    eof: bool,
    hash: Sha256,
    stats: SourceStats,
}

impl<R: BufRead> Scanner<R> {
    fn new(input: R, side: Side) -> Self {
        Self {
            input,
            side,
            line: 0,
            raw: Vec::new(),
            events: false,
            pending_header: false,
            eof: false,
            hash: Sha256::new(),
            stats: SourceStats::default(),
        }
    }

    fn invalid(&self, line: usize, message: &'static str) -> CompareError {
        CompareError {
            side: self.side,
            line,
            kind: ErrorKind::Invalid(message),
        }
    }

    fn read_line(&mut self) -> Result<bool, CompareError> {
        if self.eof {
            return Ok(false);
        }
        let size = read_bounded_line(&mut self.input, &mut self.raw, self.stats.source_bytes)
            .map_err(|kind| CompareError {
                side: self.side,
                line: self.line + 1,
                kind,
            })?;
        if size == 0 {
            self.eof = true;
            return Ok(false);
        }
        self.line += 1;
        self.stats.source_bytes += size as u64;
        self.hash.update(&self.raw);
        Ok(true)
    }

    fn next_sprite(&mut self, sprite: &mut Sprite) -> Result<bool, CompareError> {
        sprite.clear();
        while self.pending_header || self.read_line()? {
            let raw = std::str::from_utf8(&self.raw)
                .map_err(|_| self.invalid(self.line, "expected UTF-8"))?;
            let raw = if self.line == 1 {
                raw.strip_prefix('\u{feff}').unwrap_or(raw)
            } else {
                raw
            };
            let raw = match raw.strip_suffix('\n') {
                Some(raw) => raw.strip_suffix('\r').unwrap_or(raw),
                None => raw,
            };
            let trimmed = raw.trim_matches([' ', '\t']);
            if trimmed.is_empty() || trimmed.starts_with("//") {
                continue;
            }
            if raw.bytes().any(|byte| byte.is_ascii_control()) || raw.contains('\u{feff}') {
                return Err(self.invalid(self.line, "unexpected control character or BOM"));
            }
            if !self.events {
                if trimmed != "[Events]" {
                    return Err(self.invalid(self.line, "expected [Events]"));
                }
                self.events = true;
                continue;
            }

            let record = raw.trim_end_matches(' ');
            if record.starts_with("Sprite,") {
                if sprite.line != 0 {
                    self.pending_header = true;
                    break;
                }
                self.pending_header = false;
                let header =
                    parse_header(record).map_err(|message| self.invalid(self.line, message))?;
                if self.stats.sprites == MAX_SPRITES {
                    return Err(self.invalid(self.line, "sprite count limit exceeded"));
                }
                self.stats.sprites += 1;
                self.stats.sprite_paths_with_backslashes += usize::from(header.path.contains('\\'));
                sprite.line = self.line;
                sprite.header.push_str(record);
                continue;
            }

            let Some(command) = record.strip_prefix(' ') else {
                return Err(
                    self.invalid(self.line, "expected a Sprite or a singly indented command")
                );
            };
            if sprite.line == 0 {
                return Err(self.invalid(self.line, "command outside a Sprite"));
            }
            let parsed =
                parse_command(command).map_err(|message| self.invalid(self.line, message))?;
            if self.stats.commands == MAX_COMMANDS
                || sprite.channel_order.len() == MAX_SPRITE_COMMANDS
                || sprite.command_text.len() + command.len() > MAX_SPRITE_COMMAND_BYTES
            {
                return Err(self.invalid(self.line, "file or Sprite command limit exceeded"));
            }
            self.stats.commands += 1;
            self.stats.omitted_end_times += usize::from(parsed.omitted_time);
            self.stats.omitted_end_values += usize::from(parsed.omitted_values);
            sprite.push(parsed.property, self.line, command);
        }

        if sprite.line == 0 {
            if self.stats.sprites == 0 {
                return Err(self.invalid(self.line.max(1), "expected a nonempty Sprite export"));
            }
            return Ok(false);
        }
        if sprite.channel_order.is_empty() {
            return Err(self.invalid(sprite.line, "Sprite has no commands"));
        }
        Ok(true)
    }

    fn finish(self) -> SourceStats {
        let mut stats = self.stats;
        for byte in self.hash.finalize() {
            write!(stats.sha256, "{byte:02x}").expect("writing to a string");
        }
        stats
    }
}

fn remember(
    slot: &mut Option<Witness>,
    kind: WitnessKind,
    sprite: usize,
    command: Option<(Property, usize)>,
    before: Option<Record<'_>>,
    after: Option<Record<'_>>,
) {
    slot.get_or_insert_with(|| {
        let common_prefix = match (before, after) {
            (Some(a), Some(b)) => a
                .text
                .bytes()
                .zip(b.text.bytes())
                .take_while(|(a, b)| a == b)
                .count(),
            _ => 0,
        };
        let offset = common_prefix.saturating_sub(MAX_EXCERPT_BYTES / 2);
        Witness {
            kind,
            sprite,
            command: command.map(|(_, index)| index),
            property: command.map(|(property, _)| property),
            before: before.map(|record| record.excerpt(offset)),
            after: after.map(|record| record.excerpt(offset)),
        }
    });
}

fn compare_sprites(position: usize, old: &Sprite, new: &Sprite, changes: &mut Changes) {
    if old.header != new.header {
        compare_headers(position, old.header_record(), new.header_record(), changes);
    }
    if old.channel_order != new.channel_order
        && old
            .tracks
            .iter()
            .zip(&new.tracks)
            .all(|(a, b)| a.len() == b.len())
    {
        changes.sprites_with_reordered_channels += 1;
    }

    for property in Property::ALL {
        let track = &old.tracks[property.index()];
        let saved = &new.tracks[property.index()];
        for (index, (a, b)) in track.iter().zip(saved).enumerate() {
            let a = old.command_record(a);
            let b = new.command_record(b);
            if a.text != b.text {
                compare_commands(position, (property, index + 1), a, b, changes);
            }
        }
        let counts = &mut changes.by_property[property.index()];
        let shared = track.len().min(saved.len());
        counts.removed += track.len() - shared;
        counts.added += saved.len() - shared;
        if track.len() != saved.len() {
            let (kind, a, b) = match (track.get(shared), saved.get(shared)) {
                (Some(a), _) => (
                    WitnessKind::CommandRemoved,
                    Some(old.command_record(a)),
                    None,
                ),
                (_, Some(b)) => (WitnessKind::CommandAdded, None, Some(new.command_record(b))),
                (None, None) => unreachable!(),
            };
            remember(
                &mut changes.first_difference,
                kind,
                position,
                Some((property, shared + 1)),
                a,
                b,
            );
        }
    }
}

fn same_decimals(a: &[Decimal<'_>], b: &[Decimal<'_>]) -> bool {
    a.iter().zip(b).all(|(&a, &b)| a.same_value(b))
}

fn same_spellings(a: &[Decimal<'_>], b: &[Decimal<'_>]) -> bool {
    a.iter().zip(b).all(|(a, b)| a.spelling == b.spelling)
}

fn compare_headers(position: usize, old: Record<'_>, new: Record<'_>, changes: &mut Changes) {
    let a = parse_header(old.text).expect("validated Sprite header");
    let b = parse_header(new.text).expect("validated Sprite header");
    let same_path = a
        .path
        .bytes()
        .map(path_separator)
        .eq(b.path.bytes().map(path_separator));
    if a.layer != b.layer
        || a.origin != b.origin
        || !same_path
        || !same_decimals(&a.position, &b.position)
    {
        changes.changed_sprite_headers += 1;
        remember(
            &mut changes.first_difference,
            WitnessKind::SpriteHeader,
            position,
            None,
            Some(old),
            Some(new),
        );
        return;
    }
    changes.sprites_with_path_formatting_changes += usize::from(a.path_spelling != b.path_spelling);
    if !same_spellings(&a.position, &b.position) {
        changes.sprites_with_numeric_header_formatting += 1;
        remember(
            &mut changes.first_numeric_formatting,
            WitnessKind::HeaderNumericFormatting,
            position,
            None,
            Some(old),
            Some(new),
        );
    }
}

fn path_separator(byte: u8) -> u8 {
    if byte == b'\\' {
        b'/'
    } else {
        byte
    }
}

fn compare_commands(
    position: usize,
    command: (Property, usize),
    old: Record<'_>,
    new: Record<'_>,
    changes: &mut Changes,
) {
    let a = parse_command(old.text).expect("validated Sprite command");
    let b = parse_command(new.text).expect("validated Sprite command");
    if a.time != b.time || !same_decimals(&a.values, &b.values) {
        changes.by_property[command.0.index()].changed += 1;
        remember(
            &mut changes.first_difference,
            WitnessKind::CommandChanged,
            position,
            Some(command),
            Some(old),
            Some(new),
        );
        return;
    }
    changes.commands_with_changed_end_time_omission +=
        usize::from(a.omitted_time != b.omitted_time);
    changes.commands_with_changed_end_value_omission +=
        usize::from(a.omitted_values != b.omitted_values);
    if a.time_spelling != b.time_spelling || !same_spellings(&a.values, &b.values) {
        changes.numeric_format_only += 1;
        remember(
            &mut changes.first_numeric_formatting,
            WitnessKind::CommandNumericFormatting,
            position,
            Some(command),
            Some(old),
            Some(new),
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::BufReader;

    const HEADER: &str = "Sprite,Background,Centre,\"art/one.png\",320,240";
    const ONE: &str = "[Events]\nSprite,Background,Centre,\"art/one.png\",320,240\n F,0,0,,1\n";

    fn with_commands(commands: &str) -> String {
        format!("[Events]\n{HEADER}\n{commands}")
    }

    fn compare_text(before: &str, after: &str) -> SaveComparison {
        // Small buffers exercise BOMs, CRLF and UTF-8 split across reads.
        compare(
            BufReader::with_capacity(2, before.as_bytes()),
            BufReader::with_capacity(7, after.as_bytes()),
        )
        .unwrap()
    }

    #[test]
    fn stable_save_reorders_only_independent_properties() {
        let before = concat!(
            "\u{feff}// Before\r\n[Events]\r\n",
            "Sprite,Background,Centre,\"art/ação,1.png\",0320,-0.00\r\n",
            " M,0,005,005,1.2300,-0,1.2300,-0\r\n",
            " F,0,5,5,1,1\r\n",
            " M,0,5,9,1.23,0,2,3\r\n",
            " C,0,0,1,1,2,3,1,2,3\r\n",
            " R,0,0,,0\r\n",
            " V,0,0,4,2,3,4,5\r\n",
            "// Footer\r\n",
        );
        let after = concat!(
            "[Events]\n\n  // After\n",
            "Sprite,Background,Centre,\"art\\ação,1.png\",3.2e2,+0\n",
            " C,0,0,1,1,2,3\n",
            " V,0,0,4,2,3,4,5\n",
            " F,0,5,,1\n",
            " M,0,+5,,123e-2,0\n",
            " R,0,0,,0\n",
            " M,0,5,9,1.23,0,2,3",
        );
        let report = compare_text(before, after);
        assert!(report.is_equivalent());
        assert_eq!(report.before.source_bytes, before.len() as u64);
        assert_eq!(report.after.source_bytes, after.len() as u64);
        assert_eq!(report.before.commands, 6);
        assert_eq!(report.after.commands, 6);
        assert_eq!(report.before.omitted_end_times, 1);
        assert_eq!(report.after.omitted_end_times, 3);
        assert_eq!(report.before.omitted_end_values, 1);
        assert_eq!(report.after.omitted_end_values, 4);
        assert_eq!(report.after.sprite_paths_with_backslashes, 1);
        assert_eq!(report.changes.sprites_with_reordered_channels, 1);
        assert_eq!(report.changes.sprites_with_path_formatting_changes, 1);
        assert_eq!(report.changes.sprites_with_numeric_header_formatting, 1);
        assert_eq!(report.changes.commands_with_changed_end_time_omission, 2);
        assert_eq!(report.changes.commands_with_changed_end_value_omission, 3);
        assert_eq!(report.changes.numeric_format_only, 1);
        let witness = report.changes.first_numeric_formatting.unwrap();
        assert_eq!(witness.kind, WitnessKind::HeaderNumericFormatting);
        assert_eq!(witness.before.unwrap().line, 3);
        assert_eq!(witness.after.unwrap().line, 4);
    }

    #[test]
    fn hashes_include_comments_line_endings_bom_and_final_bytes() {
        const BEFORE_HASH: &str =
            "37d9e2b5e7075cdce3a924627894355c7d20bd9c7e4b763cf51ae22ebe289701";
        let before = "\u{feff}[Events]\r\n// Before\r\nSprite,Background,Centre,\"a.png\",0,0\r\n F,0,0,,1\r\n// Tail";
        let after = "[Events]\nSprite,Background,Centre,a.png,0,0\n F,0,0,,1\n";
        let report = compare_text(before, after);
        assert!(report.is_equivalent());
        assert_eq!(report.before.sha256, BEFORE_HASH);
        assert_eq!(
            report.after.sha256,
            "90a7289a757051d9cd5ee96d5f479cfd7b57a71ee654b3fe9a535e7d2fa9d77d"
        );
        assert_ne!(report.before.sha256, report.after.sha256);
        assert_eq!(report.changes.sprites_with_path_formatting_changes, 1);

        let changed = after.replace(",,1", ",,2");
        let report = compare_text(before, &changed);
        assert!(!report.is_equivalent());
        assert_eq!(report.before.sha256, BEFORE_HASH);
        assert_eq!(
            report.after.sha256,
            "7685f023e3521f8cf8e94a50c218d957a40db4cbc9fa8c49a56942cd906bc878"
        );
    }

    #[test]
    fn decimals_are_exact_across_scale_sign_and_scientific_notation() {
        for (a, b) in [
            ("-0", "+000.00e-9999"),
            ("00120.", "1.2e2"),
            (".00012", "12e-5"),
            ("+12.0300", "12030E-3"),
            ("-01.20", "-12e-1"),
            ("1e-9999", "0.01e-9997"),
            ("100e9998", "1e10000"),
        ] {
            assert!(
                Decimal::parse(a)
                    .unwrap()
                    .same_value(Decimal::parse(b).unwrap()),
                "{a} and {b}"
            );
        }

        let before = with_commands(" M,0,0,,9007199254740992,1e-9999\n R,0,0,,1.000");
        let after = with_commands(" M,0,0,,9007199254740993,2e-9999\n R,0,0,,1e0");
        let report = compare_text(&before, &after);
        assert!(!report.is_equivalent());
        assert_eq!(report.changes.by_property[Property::M.index()].changed, 1);
        assert_eq!(report.changes.numeric_format_only, 1);
        assert_eq!(
            report.changes.first_difference.unwrap().property,
            Some(Property::M)
        );
        assert_eq!(
            report.changes.first_numeric_formatting.unwrap().property,
            Some(Property::R)
        );

        let report = compare_text(&with_commands(" F,0,-0,,1"), &with_commands(" F,0,+0,00,1"));
        assert!(report.is_equivalent());
        assert_eq!(report.changes.numeric_format_only, 1);
    }

    #[test]
    fn same_track_order_time_and_endpoints_remain_significant() {
        let report = compare_text(
            &with_commands(" F,0,7,7,1,0\n M,0,2,,0,1\n F,0,7,8,0,1\n V,0,1,2,1,2\n"),
            &with_commands(" F,0,7,8,0,1\n F,0,7,7,1,0\n M,0,3,,0,1\n V,0,1,2,1,2,2,2\n"),
        );
        assert!(!report.is_equivalent());
        assert_eq!(report.changes.sprites_with_reordered_channels, 1);
        assert_eq!(report.changes.by_property[Property::F.index()].changed, 2);
        assert_eq!(report.changes.by_property[Property::M.index()].changed, 1);
        assert_eq!(report.changes.by_property[Property::V.index()].changed, 1);
        assert_eq!(report.changes.numeric_format_only, 0);
        let witness = report.changes.first_difference.unwrap();
        assert_eq!(witness.kind, WitnessKind::CommandChanged);
        assert_eq!(witness.sprite, 1);
        assert_eq!(witness.property, Some(Property::F));
        assert_eq!(witness.command, Some(1));
        assert_eq!(witness.after.unwrap().line, 3);
    }

    #[test]
    fn compares_sprite_headers_in_draw_order() {
        let other = "Sprite,Foreground,BottomLeft,\"Art/two.png\",320,240";
        let before = format!("{ONE}{other}\n F,0,0,,1\n");
        let after = format!("[Events]\n{other}\n F,0,0,,1\n{HEADER}\n F,0,0,,1\n");
        let report = compare_text(&before, &after);
        assert_eq!(report.changes.changed_sprite_headers, 2);
        assert_eq!(
            report.changes.first_difference.unwrap().kind,
            WitnessKind::SpriteHeader
        );
        for changed in [
            ONE.replace("Background", "Foreground"),
            ONE.replace("Centre", "TopLeft"),
            ONE.replace("art/", "Art/"),
            ONE.replace("art/", "art/./"),
            ONE.replace("320,240", "320.00000000000000001,240"),
        ] {
            assert_eq!(
                compare_text(ONE, &changed).changes.changed_sprite_headers,
                1
            );
        }
    }

    #[test]
    fn reports_track_and_sprite_tails_and_consumes_the_longer_input() {
        let before = with_commands(" F,0,0,,1\n R,0,0,,0\n R,0,2,,1\n");
        let after = format!("{ONE} M,0,0,,0,0\n{HEADER}\n F,0,10,,1\n// End\n");
        let report = compare_text(&before, &after);
        assert_eq!(report.changes.by_property[Property::R.index()].removed, 2);
        assert_eq!(report.changes.by_property[Property::M.index()].added, 1);
        assert_eq!(report.changes.sprites_added, 1);
        assert_eq!(report.changes.sprites_with_reordered_channels, 0);
        assert_eq!(report.after.sprites, 2);
        assert_eq!(report.after.commands, 3);
        assert_eq!(report.after.source_bytes, after.len() as u64);
        let witness = report.changes.first_difference.unwrap();
        assert_eq!(witness.kind, WitnessKind::CommandRemoved);
        assert!(witness.after.is_none());

        let report = compare_text(&after, &format!("{ONE} M,0,0,,0,0\n"));
        assert_eq!(report.changes.sprites_removed, 1);
        let witness = report.changes.first_difference.unwrap();
        assert_eq!(witness.kind, WitnessKind::SpriteRemoved);
        assert_eq!(witness.sprite, 2);

        let report = compare_text(ONE, &format!("{ONE} F,0,1,,1\n"));
        let witness = report.changes.first_difference.unwrap();
        assert_eq!(witness.kind, WitnessKind::CommandAdded);
        assert_eq!(witness.command, Some(2));
    }

    #[test]
    fn witness_excerpts_are_bounded_and_utf8_safe() {
        let prefix = "界".repeat(MAX_EXCERPT_BYTES);
        let before = ONE.replace("art/one.png", &format!("{prefix}x.png"));
        let after = ONE.replace("art/one.png", &format!("{prefix}y.png"));
        let witness = compare_text(&before, &after)
            .changes
            .first_difference
            .unwrap();
        for (excerpt, suffix) in [
            (witness.before.unwrap(), "x.png"),
            (witness.after.unwrap(), "y.png"),
        ] {
            assert!(excerpt.truncated);
            assert!(excerpt.byte_offset > 0);
            assert!(excerpt.text.len() <= MAX_EXCERPT_BYTES);
            assert!(excerpt.text.contains(suffix));
        }
    }

    #[test]
    fn rejects_unsupported_or_malformed_commands() {
        for command in [
            " MX,0,0,,1",
            " MY,0,0,,1",
            " S,0,0,,1",
            " P,0,0,,A",
            " L,0,1",
            " T,HitSound,0,1",
            "  F,0,0,,1",
            "\tF,0,0,,1",
            "_F,0,0,,1",
            "F,0,0,,1",
            " F,1,0,,1",
            " F,00,0,,1",
            " F,0,-1,,1",
            " F,0,2147483648,,1",
            " F,0,0.0,,1",
            " F,0,1,0,1",
            " F,0,0",
            " F,0,0,,",
            " F,0,0,1,1,1,1",
            " M,0,0,,1",
            " M,0,0,,1,2,3",
            " C,0,0,,1,2,3,4,5",
            " F,0,0,,1,",
            " F,0,0,,NaN",
            " F,0,0,,Inf",
            " F,0,0,,1_0",
            " F,0,0,,.",
            " F,0,0,,1e",
            " F,0,0,,1e10001",
            " F,0,0,,1e-10001",
            " F,0,0,,1.2.3",
            " F,0,0,,1 // inline",
        ] {
            let input = with_commands(command);
            let error = compare(ONE.as_bytes(), input.as_bytes()).unwrap_err();
            assert_eq!((error.side, error.line), (Side::After, 3), "{command}");
            assert!(matches!(error.kind, ErrorKind::Invalid(_)), "{command}");
        }
        for command in [" MX,0,0,,1", " MY,0,0,,1", " S,0,0,,1"] {
            let input = format!("{ONE} M,0,0,,0,0\n V,0,0,,1,1\n{command}\n");
            assert_eq!(
                compare(input.as_bytes(), ONE.as_bytes()).unwrap_err().line,
                6
            );
        }
    }

    #[test]
    fn rejects_unsupported_sections_headers_and_empty_exports() {
        for (input, line) in [
            ("", 1),
            ("[Events]\n// No items", 2),
            ("// no header\n F,0,0,,1", 2),
            ("[Events]\n F,0,0,,1", 2),
            ("[Events]\n[Events]", 2),
            ("[Events]\n[Variables]\n$a=path", 2),
            ("[Events]\nSample,0,0,\"a.wav\",50", 2),
            ("[Events]\n0,0,\"bg.png\",0,0", 2),
            (
                "[Events]\nAnimation,Background,Centre,\"a.png\",0,0,4,30,LoopOnce",
                2,
            ),
            ("[Events]\nSprite,Unknown,Centre,\"x\",0,0", 2),
            ("[Events]\nSprite,Background,Unknown,\"x\",0,0", 2),
            ("[Events]\nSprite,Background,Centre,\"x,0,0", 2),
            ("[Events]\nSprite,Background,Centre,x,y,0,0", 2),
            ("[Events]\nSprite,Background,Centre,\"\",0,0", 2),
            ("[Events]\nSprite,Background,Centre,\"x\",0,", 2),
            ("[Events]\nSprite,Background,Centre,\"x\",0,0", 2),
            ("[Events]\n\u{feff}Sprite,Background,Centre,x,0,0", 2),
            ("[Events]\nSprite,Background,Centre,x\0,0,0", 2),
        ] {
            let error = compare(input.as_bytes(), ONE.as_bytes()).unwrap_err();
            assert_eq!((error.side, error.line), (Side::Before, line), "{input}");
        }
        let error = compare(ONE.as_bytes(), &b"[Events]\n// \xff"[..]).unwrap_err();
        assert_eq!((error.side, error.line), (Side::After, 2));
    }

    #[test]
    fn catches_invalid_tail_after_an_earlier_difference() {
        let after = format!(
            "{}\n{HEADER}\n F,0,1,,1\n[Variables]\n",
            ONE.replace(",,1", ",,0")
        );
        let error = compare(ONE.as_bytes(), after.as_bytes()).unwrap_err();
        assert_eq!((error.side, error.line), (Side::After, 7));
    }

    #[test]
    fn rejects_over_budget_reads_and_sprites() {
        let line = vec![b' '; MAX_LINE as usize + 1];
        let error = compare(line.as_slice(), ONE.as_bytes()).unwrap_err();
        assert_eq!((error.side, error.line), (Side::Before, 1));
        let mut scanner = Scanner::new(&b"\n\n"[..], Side::After);
        scanner.stats.source_bytes = MAX_BYTES - 1;
        assert!(scanner.read_line().unwrap());
        assert_eq!(scanner.stats.source_bytes, MAX_BYTES);
        assert_eq!(scanner.read_line().unwrap_err().line, 2);

        let mut scanner = Scanner::new(ONE.as_bytes(), Side::Before);
        scanner.stats.sprites = MAX_SPRITES;
        assert_eq!(
            scanner
                .next_sprite(&mut Sprite::default())
                .unwrap_err()
                .line,
            2
        );
        let mut scanner = Scanner::new(ONE.as_bytes(), Side::Before);
        scanner.stats.commands = MAX_COMMANDS;
        assert_eq!(
            scanner
                .next_sprite(&mut Sprite::default())
                .unwrap_err()
                .line,
            3
        );

        let input = with_commands(&" F,0,0,,1\n".repeat(MAX_SPRITE_COMMANDS + 1));
        let error = compare(input.as_bytes(), ONE.as_bytes()).unwrap_err();
        assert_eq!(error.line, MAX_SPRITE_COMMANDS + 3);

        let number = "1".repeat(MAX_NUMBER_BYTES);
        let command = format!(" C,0,0,0,{number},{number},{number},{number},{number},{number}\n");
        let rows = MAX_SPRITE_COMMAND_BYTES / (command.len() - 2) + 1;
        let input = with_commands(&command.repeat(rows));
        let error = compare(input.as_bytes(), ONE.as_bytes()).unwrap_err();
        assert_eq!(error.line, rows + 2);
        assert!(Decimal::parse(&"1".repeat(MAX_NUMBER_BYTES + 1)).is_err());
    }

    #[test]
    fn reports_read_errors_with_side_and_line() {
        struct BrokenReader;
        impl io::Read for BrokenReader {
            fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
                Err(io::Error::other("read failed"))
            }
        }
        let input = BufReader::new(ONE.as_bytes().chain(BrokenReader));
        let error = compare(ONE.as_bytes(), input).unwrap_err();
        assert_eq!((error.side, error.line), (Side::After, 4));
        assert!(matches!(error.kind, ErrorKind::Io(_)));
    }
}
