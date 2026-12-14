//! Count the projected length of an unsaved linear Sprite export after osu!stable rewrites it.
//!
//! The estimate assumes osu!stable loads every record and writes one output
//! record per input record using the numeric spelling and section framing
//! observed in editor saves. The estimate does not establish save provenance.

use super::{
    parse_command, parse_header, read_bounded_line, Command, Decimal, ErrorKind, Header, Property,
    MAX_COMMANDS, MAX_SPRITES, MAX_SPRITE_COMMANDS, MAX_SPRITE_COMMAND_BYTES,
};
use std::fmt;
use std::io::{self, BufRead};

const EVENTS: &str = "[Events]";
const VIDEO: &str = "//Background and Video events";
const BACKGROUND: &str = "//Storyboard Layer 0 (Background)";
const TRAILER: [&str; 5] = [
    "//Storyboard Layer 1 (Fail)",
    "//Storyboard Layer 2 (Pass)",
    "//Storyboard Layer 3 (Foreground)",
    "//Storyboard Layer 4 (Overlay)",
    "//Storyboard Sound Samples",
];

/// Byte deltas relative to the input.
#[derive(Debug, Default, PartialEq, Eq, pyo3::IntoPyObject)]
pub(crate) struct SizeChanges {
    pub section_bytes_added: u64,
    pub line_ending_bytes_added: u64,
    pub end_time_bytes_removed: u64,
    pub end_value_bytes_removed: u64,
    pub signed_zero_bytes_removed: u64,
}

#[derive(Debug, Default, PartialEq, Eq, pyo3::IntoPyObject)]
pub(crate) struct Projection {
    pub source_bytes: u64,
    pub projected_bytes: u64,
    pub sprites: usize,
    pub commands: usize,
    pub changes: SizeChanges,
}

#[derive(Debug)]
pub(crate) enum Issue {
    Unsupported(&'static str),
    Limit(&'static str),
    Io(io::Error),
}

/// The one-based line identifies the first input record outside the model.
#[derive(Debug)]
pub(crate) struct ProjectionError {
    pub line: usize,
    pub issue: Issue,
}

impl fmt::Display for ProjectionError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "line {}: ", self.line)?;
        match &self.issue {
            Issue::Unsupported(message) => write!(f, "unsupported for projection: {message}"),
            Issue::Limit(message) => f.write_str(message),
            Issue::Io(error) => error.fmt(f),
        }
    }
}

impl std::error::Error for ProjectionError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match &self.issue {
            Issue::Io(error) => Some(error),
            Issue::Unsupported(_) | Issue::Limit(_) => None,
        }
    }
}

/// Project the raw .osb size from a single forward pass over an unsaved input.
///
/// Accepts the legacy section envelope, optionally with the video comment
/// already present, and LF or CRLF endings. Sprites are centered Background
/// PNGs. Commands are singly indented and linear with one or two complete
/// endpoint tuples. Numeric bounds are enforced before comparing endpoints.
/// Input memory is bounded by one record. No assets or editor state are read.
pub(crate) fn project(input: impl BufRead) -> Result<Projection, ProjectionError> {
    let mut lines = Lines {
        input,
        raw: Vec::new(),
        line: 0,
        bytes: 0,
        lf_only: 0,
    };
    let mut report = Projection::default();

    lines.expect(EVENTS)?;
    let section = lines.required("expected the Background layer marker")?;
    if section.text == VIDEO {
        lines.expect(BACKGROUND)?;
    } else {
        section.expect(BACKGROUND)?;
        report.changes.section_bytes_added = VIDEO.len() as u64 + 2;
    }

    let mut sprite = SpriteBudget::default();
    loop {
        let record = lines.required("expected a Sprite, command or Fail layer marker")?;
        if record.text == TRAILER[0] {
            sprite.finish()?;
            if report.sprites == 0 {
                return Err(record.unsupported("expected a nonempty Sprite export"));
            }
            break;
        }
        if record.text.starts_with("Sprite,") {
            sprite.finish()?;
            let header =
                parse_header(record.text).map_err(|message| record.unsupported(message))?;
            validate_header(&header).map_err(|message| record.unsupported(message))?;
            if report.sprites == MAX_SPRITES {
                return Err(record.limit("sprite count limit exceeded"));
            }
            report.sprites += 1;
            sprite = SpriteBudget {
                line: record.line,
                ..SpriteBudget::default()
            };
            continue;
        }

        let command = record.text.strip_prefix(' ').ok_or_else(|| {
            record.unsupported("expected a Sprite, linear command or Fail layer marker")
        })?;
        if sprite.line == 0 {
            return Err(record.unsupported("command outside a Sprite"));
        }
        if report.commands == MAX_COMMANDS
            || sprite.commands == MAX_SPRITE_COMMANDS
            || sprite.bytes + command.len() > MAX_SPRITE_COMMAND_BYTES
        {
            return Err(record.limit("file or Sprite command limit exceeded"));
        }
        let parsed = parse_command(command).map_err(|message| record.unsupported(message))?;
        report
            .changes
            .count_command(&parsed)
            .map_err(|message| record.unsupported(message))?;
        let previous = &mut sprite.tracks[parsed.property.index()];
        if previous.is_some_and(|[start, end]| parsed.time[0] == start || parsed.time[0] < end) {
            return Err(record.unsupported("overlapping or out-of-order commands in a channel"));
        }
        *previous = Some(parsed.time);
        report.commands += 1;
        sprite.commands += 1;
        sprite.bytes += command.len();
    }
    for marker in &TRAILER[1..] {
        lines.expect(marker)?;
    }
    if let Some(record) = lines.next()? {
        return Err(record.unsupported("unexpected record after the Sound Samples marker"));
    }

    report.source_bytes = lines.bytes;
    report.changes.line_ending_bytes_added = lines.lf_only;
    let change = &report.changes;
    report.projected_bytes =
        report.source_bytes + change.section_bytes_added + change.line_ending_bytes_added
            - change.end_time_bytes_removed
            - change.end_value_bytes_removed
            - change.signed_zero_bytes_removed;
    Ok(report)
}

#[derive(Default)]
struct SpriteBudget {
    line: usize,
    commands: usize,
    bytes: usize,
    tracks: [Option<[u32; 2]>; 5],
}

impl SpriteBudget {
    fn finish(&self) -> Result<(), ProjectionError> {
        if self.line != 0 && self.commands == 0 {
            return Err(ProjectionError {
                line: self.line,
                issue: Issue::Unsupported("Sprite has no commands"),
            });
        }
        Ok(())
    }
}

#[derive(Clone, Copy)]
struct Line<'a> {
    line: usize,
    text: &'a str,
}

impl Line<'_> {
    fn unsupported(self, message: &'static str) -> ProjectionError {
        ProjectionError {
            line: self.line,
            issue: Issue::Unsupported(message),
        }
    }

    fn limit(self, message: &'static str) -> ProjectionError {
        ProjectionError {
            line: self.line,
            issue: Issue::Limit(message),
        }
    }

    fn expect(self, text: &'static str) -> Result<(), ProjectionError> {
        if self.text == text {
            Ok(())
        } else {
            Err(self.unsupported(text))
        }
    }
}

struct Lines<R> {
    input: R,
    raw: Vec<u8>,
    line: usize,
    bytes: u64,
    lf_only: u64,
}

impl<R: BufRead> Lines<R> {
    fn next(&mut self) -> Result<Option<Line<'_>>, ProjectionError> {
        let line = self.line + 1;
        let size =
            read_bounded_line(&mut self.input, &mut self.raw, self.bytes).map_err(|error| {
                ProjectionError {
                    line,
                    issue: match error {
                        ErrorKind::Io(error) => Issue::Io(error),
                        ErrorKind::Invalid(message) => Issue::Limit(message),
                    },
                }
            })?;
        if size == 0 {
            return Ok(None);
        }

        self.line = line;
        self.bytes += size as u64;
        let unsupported = |message| ProjectionError {
            line,
            issue: Issue::Unsupported(message),
        };
        let raw = self
            .raw
            .strip_suffix(b"\n")
            .ok_or_else(|| unsupported("expected an LF or CRLF line ending"))?;
        let text = match raw.strip_suffix(b"\r") {
            Some(raw) => raw,
            None => {
                self.lf_only += 1;
                raw
            }
        };
        if !text.iter().all(|byte| matches!(byte, b' '..=b'~')) {
            return Err(unsupported("expected printable ASCII (without a BOM)"));
        }
        Ok(Some(Line {
            line,
            text: std::str::from_utf8(text).expect("validated ASCII"),
        }))
    }

    fn required(&mut self, message: &'static str) -> Result<Line<'_>, ProjectionError> {
        let line = self.line + 1;
        self.next()?.ok_or(ProjectionError {
            line,
            issue: Issue::Unsupported(message),
        })
    }

    fn expect(&mut self, text: &'static str) -> Result<(), ProjectionError> {
        self.required(text)?.expect(text)
    }
}

fn validate_header(header: &Header<'_>) -> Result<(), &'static str> {
    if header.layer != "Background" || header.origin != "Centre" {
        return Err("expected a centered Background Sprite");
    }
    if !matches!(
        header.position.map(|value| value.spelling),
        ["0", "0"] | ["320", "240"]
    ) {
        return Err("expected a Sprite position of 0,0 or 320,240");
    }
    let plain_component = |component: &str| {
        !component.is_empty()
            && component
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
    };
    if header.path.len() > 240
        || !header.path_spelling.starts_with('"')
        || !header
            .path
            .strip_suffix(".png")
            .is_some_and(|stem| stem.split('/').all(plain_component))
    {
        return Err("expected a quoted relative PNG path with forward separators");
    }
    Ok(())
}

fn canonical_unsigned(raw: &str) -> bool {
    !raw.is_empty()
        && (raw == "0" || !raw.starts_with('0'))
        && raw.bytes().all(|b| b.is_ascii_digit())
}

fn validate_value(property: Property, value: Decimal<'_>) -> Result<(), &'static str> {
    if property == Property::C {
        if canonical_unsigned(value.spelling) && value.spelling.parse::<u8>().is_ok() {
            return Ok(());
        }
        return Err("expected an integer RGB component between 0 and 255");
    }

    let unsigned = value.spelling.strip_prefix('-').unwrap_or(value.spelling);
    let (whole, fractional) = match unsigned.split_once('.') {
        Some((whole, fraction))
            if (1..=4).contains(&fraction.len()) && !fraction.ends_with('0') =>
        {
            (whole, fraction)
        }
        Some(_) => {
            return Err("expected canonical fixed-point values with up to four decimal places")
        }
        None => (unsigned, ""),
    };
    let significant = value.coefficient.len() - usize::from(value.coefficient.contains('.'));
    if whole.len() > 6
        || significant > 6
        || !canonical_unsigned(whole)
        || !fractional.bytes().all(|byte| byte.is_ascii_digit())
    {
        return Err("expected canonical fixed-point values with up to six significant digits");
    }
    match property {
        Property::F
            if !value.coefficient.is_empty()
                && (value.negative || !(whole == "0" || unsigned == "1")) =>
        {
            Err("expected fade opacity between 0 and 1")
        }
        Property::V if value.negative || value.coefficient.is_empty() => {
            Err("expected positive vector scale")
        }
        _ => Ok(()),
    }
}

impl SizeChanges {
    fn count_command(&mut self, command: &Command<'_>) -> Result<(), &'static str> {
        let [start, end] = command.time_spelling;
        if !canonical_unsigned(start) || !canonical_unsigned(end) {
            return Err("expected canonical nonnegative integer times");
        }
        let width = command.property.width();
        let (first, last) = command.values[..2 * width].split_at(width);
        let source = &command.values[..if command.omitted_values {
            width
        } else {
            2 * width
        }];
        for &value in source {
            validate_value(command.property, value)?;
        }

        let constant = first.iter().zip(last).all(|(&a, &b)| a.same_value(b));
        if command.time[0] == command.time[1] {
            if !constant {
                return Err("different endpoint tuples at the same time");
            }
            if !command.omitted_time {
                self.end_time_bytes_removed += end.len() as u64;
            }
        }
        if !command.omitted_values && constant {
            // The omitted tuple includes its leading separator. A sign in
            // that tuple is already removed and cannot count as a second cut.
            self.end_value_bytes_removed += last
                .iter()
                .map(|v| v.spelling.len() as u64 + 1)
                .sum::<u64>();
        }
        let retained = if constant { first } else { source };
        self.signed_zero_bytes_removed +=
            retained.iter().filter(|v| v.spelling == "-0").count() as u64;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read as _;

    #[test]
    fn reads_from_a_fragmented_buffer() {
        let text = format!(
            "{EVENTS}\r\n{BACKGROUND}\nSprite,Background,Centre,\"a.png\",0,0\n F,0,5,5,1,1\r\n{}\r\n",
            TRAILER.join("\r\n")
        );
        let report = project(io::BufReader::with_capacity(2, text.as_bytes())).unwrap();
        assert_eq!(report.source_bytes, text.len() as u64);
        assert_eq!((report.sprites, report.commands), (1, 1));
        assert_eq!(
            report.changes,
            SizeChanges {
                section_bytes_added: 31,
                line_ending_bytes_added: 2,
                end_time_bytes_removed: 1,
                end_value_bytes_removed: 2,
                signed_zero_bytes_removed: 0,
            }
        );
        assert_eq!(report.projected_bytes, report.source_bytes + 30);
    }

    #[test]
    fn reports_io_errors_at_the_next_line() {
        struct BrokenReader;
        impl io::Read for BrokenReader {
            fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
                Err(io::Error::other("read failed"))
            }
        }
        let input = io::BufReader::new(b"[Events]\r\n".as_slice().chain(BrokenReader));
        let error = project(input).unwrap_err();
        assert_eq!(error.line, 2);
        assert!(matches!(error.issue, Issue::Io(_)));
    }
}
