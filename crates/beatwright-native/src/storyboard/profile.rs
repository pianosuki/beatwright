//! Measure written commands and their sprite lifetimes without opening textures.
//! The full converter has independent limits because it materializes every key.
use super::{invalid, MAX_BYTES, MAX_COMMANDS, MAX_LINE, MAX_SPRITES, MAX_TIME};
use sha2::{Digest, Sha256};
use std::io::{self, BufRead, Read};

#[derive(Default, Debug, pyo3::IntoPyObject)]
pub(super) struct Peak {
    pub value: usize,
    pub at_ms: u32,
}

impl Peak {
    fn observe(&mut self, at_ms: u32, value: usize) {
        if value > self.value {
            *self = Self { value, at_ms };
        }
    }
}

#[derive(Default, Debug, pyo3::IntoPyObject)]
pub(super) struct Profile {
    pub source_bytes: u64,
    pub sha256: String,
    pub sprites: usize,
    pub commands: usize,
    pub segments: usize,
    pub peak_sprites: Peak,
    pub peak_live_commands: Peak,
    pub peak_command_starts: Peak,
}

struct Lifetime {
    line: usize,
    start: u32,
    end: u32,
    commands: i32,
}

#[derive(Default)]
struct Scan {
    events: bool,
    current: Option<Lifetime>,
    // A sprite adds two events regardless of the length of its tracks.
    boundaries: Vec<(u32, i32, i32)>,
    starts: Vec<u32>,
    profile: Profile,
}

fn number(s: &str) -> bool {
    s.trim().parse::<f64>().is_ok_and(f64::is_finite)
}

fn declaration(raw: &str) -> bool {
    let mut fields = raw.splitn(4, ',');
    let kind = fields.next();
    if !matches!(fields.next(), Some("Background" | "Foreground"))
        || fields.next() != Some("Centre")
    {
        return false;
    }
    let Some(rest) = fields.next() else {
        return false;
    };
    // Read from the right so a quoted asset name can contain commas.
    let mut tail = rest.rsplitn(if kind == Some("Animation") { 6 } else { 3 }, ',');
    if kind == Some("Animation") {
        if tail.next() != Some("LoopOnce") {
            return false;
        }
        for bound in [1000, 240] {
            if !tail
                .next()
                .and_then(|s| s.parse::<u32>().ok())
                .is_some_and(|v| v > 0 && v <= bound)
            {
                return false;
            }
        }
    }
    if !tail.next().is_some_and(number) || !tail.next().is_some_and(number) {
        return false;
    }
    let Some(name) = tail.next() else {
        return false;
    };
    let name = match name.strip_prefix('"').and_then(|s| s.strip_suffix('"')) {
        Some(s) => s,
        None if !name.contains(',') => name,
        None => return false,
    };
    !name.is_empty() && !name.contains('"')
}

fn command(raw: &str) -> Result<(u32, u32, usize), &'static str> {
    let mut fields = raw.split(',').map(str::trim);
    let width = match fields.next() {
        Some("M" | "V") => 2,
        Some("C") => 3,
        Some("MX" | "MY" | "R" | "F" | "S") => 1,
        _ => return Err("unsupported storyboard command"),
    };
    let integer = |field: Option<&str>| {
        field
            .and_then(|s| s.parse::<u32>().ok())
            .ok_or("expected unsigned integer")
    };
    let easing = integer(fields.next())?;
    let start = integer(fields.next())?;
    let end = match fields.next() {
        Some("") => start,
        field => integer(field)?,
    };
    if !matches!(easing, 0 | 4 | 12 | 13 | 17) || end < start || end > MAX_TIME {
        return Err("unsupported easing or command time");
    }
    let mut n: usize = 0;
    for field in fields {
        if !number(field) {
            return Err("expected finite command values");
        }
        n += 1;
    }
    if n == 0 || !n.is_multiple_of(width) || n / width > 4096 {
        return Err("invalid point count");
    }
    let segments = (n / width - 1).max(1);
    if start == end && segments > 1 {
        return Err("repeated shorthand needs a positive duration");
    }
    let last = u64::from(start) + u64::from(end - start) * segments as u64;
    if last > u64::from(MAX_TIME) {
        return Err("expanded command exceeds the time bound");
    }
    Ok((start, last as u32, segments))
}

impl Scan {
    fn finish_sprite(&mut self) -> Result<(), String> {
        if let Some(s) = self.current.take() {
            if s.commands == 0 {
                return Err(format!("Line {}: sprite has no commands", s.line));
            }
            if s.start < s.end {
                self.boundaries.push((s.start, 1, s.commands));
                self.boundaries.push((s.end, -1, -s.commands));
            }
        }
        Ok(())
    }

    fn record(&mut self, line: usize, raw: &str) -> Result<(), String> {
        if raw.trim().is_empty() || raw.starts_with("//") {
            return Ok(());
        }
        if !self.events && raw == "[Events]" {
            self.events = true;
            return Ok(());
        }
        let error = |message: &str| format!("Line {line}: {message}");
        if !self.events {
            return Err(error("expected [Events]"));
        }
        if raw.starts_with("Sprite,") || raw.starts_with("Animation,") {
            if !declaration(raw) {
                return Err(error("unsupported declaration"));
            }
            self.finish_sprite()?;
            if self.profile.sprites == MAX_SPRITES {
                return Err(error("sprite budget exceeded"));
            }
            self.profile.sprites += 1;
            self.current = Some(Lifetime {
                line,
                start: MAX_TIME,
                end: 0,
                commands: 0,
            });
            return Ok(());
        }
        let Some(sprite) = self.current.as_mut() else {
            return Err(error("expected a sprite"));
        };
        let body = raw.trim_start_matches([' ', '\t', '_']);
        if body.len() == raw.len() {
            return Err(error("expected indented command"));
        }
        let (start, end, segments) = command(body).map_err(error)?;
        if self.profile.commands == MAX_COMMANDS {
            return Err(error("command budget exceeded"));
        }
        self.profile.commands += 1;
        self.profile.segments += segments;
        sprite.start = sprite.start.min(start);
        sprite.end = sprite.end.max(end);
        sprite.commands += 1;
        // Even the largest admissible timestamp needs under 9 MiB of bins.
        let second = (start / 1000) as usize;
        if self.starts.len() <= second {
            self.starts.resize(second + 1, 0);
        }
        self.starts[second] += 1;
        Ok(())
    }

    fn finish(mut self) -> Result<Profile, String> {
        self.finish_sprite()?;
        if self.profile.sprites == 0 {
            return Err("Storyboard requires an Events section and sprites".into());
        }
        // Half-open lifetimes. Tuple order processes all departures before arrivals.
        self.boundaries.sort_unstable();
        let (mut live, mut commands) = (0, 0);
        for (ms, ds, dc) in self.boundaries {
            live += ds;
            commands += dc;
            self.profile.peak_sprites.observe(ms, live as usize);
            self.profile
                .peak_live_commands
                .observe(ms, commands as usize);
        }
        for (second, count) in self.starts.into_iter().enumerate() {
            self.profile
                .peak_command_starts
                .observe(second as u32 * 1000, count as usize);
        }
        Ok(self.profile)
    }
}

pub(super) fn scan(mut reader: impl BufRead) -> io::Result<Profile> {
    let mut state = Scan::default();
    let mut hash = Sha256::new();
    let mut bytes = Vec::new();
    for line in 1.. {
        bytes.clear();
        let size = reader
            .by_ref()
            .take(MAX_LINE + 1)
            .read_until(b'\n', &mut bytes)?;
        if size == 0 {
            break;
        }
        state.profile.source_bytes += size as u64;
        if state.profile.source_bytes > MAX_BYTES || size as u64 > MAX_LINE {
            return Err(invalid(format!(
                "Line {line}: file or record byte limit exceeded"
            )));
        }
        hash.update(&bytes);
        let text = std::str::from_utf8(&bytes)
            .map_err(|_| invalid(format!("Line {line}: expected UTF-8")))?;
        let text = if line == 1 {
            text.trim_start_matches('\u{feff}')
        } else {
            text
        };
        state
            .record(line, text.trim_end_matches(['\r', '\n']))
            .map_err(invalid)?;
    }
    use std::fmt::Write;
    for byte in hash.finalize() {
        write!(state.profile.sha256, "{byte:02x}").expect("writing to a string");
    }
    state.finish().map_err(invalid)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clipped_runs_can_have_different_busiest_moments() {
        let source = concat!(
            "[Events]\n",
            "Sprite,Background,Centre,\"a.png\",0,0\n F,0,50,70,1\n",
            "Sprite,Background,Centre,\"b.png\",0,0\n F,0,60,70,1\n",
            "Animation,Foreground,Centre,\"a,b.png\",0,0,3,100,LoopOnce\n",
            " R,0,2700,,0\n V,0,2200,2400,1,2\n M,0,2400,2600,0,0,1,2\n"
        );
        let p = scan(source.as_bytes()).unwrap();
        assert_eq!(p.peak_sprites.at_ms, 60);
        assert_eq!(p.peak_live_commands.at_ms, 2200);
        assert_eq!(p.peak_command_starts.at_ms, 2000);
        assert_eq!(p.peak_live_commands.value, 3);
    }

    #[test]
    fn malformed_and_unbounded_input_fails_closed() {
        for raw in [
            "M,0,0,1,1",
            "F,0,0,0,1,0,1",
            "V,0,1,2,1,nan",
            "F,0,0,2147483647,1,2,3",
            "S,0,5,4,0",
            "T,Fail",
        ] {
            assert!(command(raw).is_err(), "{raw}");
        }
        assert!(scan(&b"[Events]\nSprite,Background,Centre,1,2\n"[..]).is_err());
        assert!(scan(&b"[Events]\nSprite,Background,Centre,a,1,2\n"[..]).is_err());
        assert!(scan(&vec![b' '; MAX_LINE as usize + 1][..]).is_err());
    }
}
