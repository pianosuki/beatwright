//! Independent fixed/stored DEFLATE fixtures. See fixtures/png-deflate-history/generate.py.
use beatwright_evaluator::{
    png_source::PngSource, ResourceDomain, ResourceLimitsV1, SamplerLimits, SamplerUse,
};
use miniz_oxide::{
    inflate::stream::{inflate, InflateState},
    DataFormat, MZFlush, MZStatus,
};

struct Fixture {
    name: &'static str,
    png: &'static [u8],
    compressed: &'static [u8],
    filtered: &'static [u8],
    rgba: &'static [u8],
    valid: bool,
}
macro_rules! fixture {
    ($name:literal, $valid:literal) => {
        Fixture {
            name: $name,
            png: include_bytes!(concat!("fixtures/png-deflate-history/", $name, ".png")),
            compressed: include_bytes!(concat!("fixtures/png-deflate-history/", $name, ".zlib")),
            filtered: include_bytes!(concat!("fixtures/png-deflate-history/", $name, ".filtered")),
            rgba: include_bytes!(concat!("fixtures/png-deflate-history/", $name, ".rgba")),
            valid: $valid,
        }
    };
}
fn fixtures() -> [Fixture; 7] {
    [
        fixture!("before_history", false),
        fixture!("before_history_fast", false),
        fixture!("over_window", false),
        fixture!("over_window_fast", false),
        fixture!("small_window_fast", true),
        fixture!("small_window", true),
        fixture!("dictionary_wrap", true),
    ]
}
fn domain() -> ResourceDomain {
    ResourceDomain::with_sampler_limits(
        ResourceLimitsV1 {
            plans: 1,
            selections: 1,
            results: 1,
            active_calls: 1,
            plan_wire_bytes: 1,
        },
        SamplerLimits {
            bytes: 2_000_000,
            work: 20_000_000,
        },
    )
    .unwrap()
}
fn decode_stream(input: &[u8], input_step: usize, output_step: usize) -> Result<Vec<u8>, ()> {
    let mut state = InflateState::new(DataFormat::Zlib);
    decode_stream_with_state(&mut state, input, input_step, output_step)
}
fn decode_stream_with_state(
    state: &mut InflateState,
    input: &[u8],
    input_step: usize,
    output_step: usize,
) -> Result<Vec<u8>, ()> {
    let mut at = 0;
    let mut decoded = Vec::new();
    let mut output = vec![0; output_step];
    loop {
        let end = input.len().min(at + input_step);
        let result = inflate(state, &input[at..end], &mut output, MZFlush::None);
        at += result.bytes_consumed;
        decoded.extend_from_slice(&output[..result.bytes_written]);
        match result.status {
            Ok(MZStatus::StreamEnd) => {
                assert_eq!(at, input.len());
                return Ok(decoded);
            }
            Err(_) => return Err(()),
            _ if result.bytes_consumed == 0 && result.bytes_written == 0 => return Err(()),
            _ => {}
        }
    }
}
#[test]
fn strict_stream_history_for_fast_slow_and_wrapping_paths() {
    for f in fixtures() {
        for input_step in [1, 8192, usize::MAX / 2] {
            for output_step in [1, 7, 8192] {
                let result = decode_stream(f.compressed, input_step, output_step);
                if f.valid {
                    assert_eq!(
                        result.as_deref(),
                        Ok(f.filtered),
                        "{} input={input_step} output={output_step}",
                        f.name
                    );
                } else {
                    assert!(
                        result.is_err(),
                        "{} input={input_step} output={output_step}",
                        f.name
                    );
                }
            }
        }
    }
}
fn crc(bytes: &[u8]) -> u32 {
    let mut c = !0u32;
    for &b in bytes {
        c ^= b as u32;
        for _ in 0..8 {
            c = (c >> 1) ^ (0xedb88320 & 0u32.wrapping_sub(c & 1));
        }
    }
    !c
}
fn fragmented(f: &Fixture) -> Vec<u8> {
    let mut png = f.png[..33].to_vec();
    for &byte in f.compressed {
        png.extend_from_slice(&1u32.to_be_bytes());
        png.extend_from_slice(b"IDAT");
        png.push(byte);
        png.extend_from_slice(&crc(&[b'I', b'D', b'A', b'T', byte]).to_be_bytes());
    }
    png.extend_from_slice(&f.png[f.png.len() - 12..]);
    png
}
#[test]
fn png_refuses_invalid_history_and_preserves_valid_independent_pixels() {
    for f in fixtures() {
        for png in [f.png.to_vec(), fragmented(&f)] {
            let d = domain();
            let result = PngSource::decode(&d, &png, None);
            if f.valid {
                let source = result.unwrap_or_else(|e| panic!("{}: {e}", f.name));
                assert_eq!(source.source().raster().bytes(), f.rgba, "{}", f.name);
                assert_eq!(d.sampler_snapshot().unwrap().bytes, f.rgba.len() as u64);
                drop(source);
            } else {
                assert!(result.is_err(), "{}", f.name);
            }
            assert_eq!(
                d.sampler_snapshot().unwrap(),
                SamplerUse::default(),
                "{}",
                f.name
            );
        }
    }
}

#[test]
fn resetting_stream_drops_history_and_resets_declared_window() {
    let cases = fixtures();
    let small = cases.iter().find(|f| f.name == "small_window").unwrap();
    let wrap = cases.iter().find(|f| f.name == "dictionary_wrap").unwrap();
    let bad = cases.iter().find(|f| f.name == "before_history").unwrap();
    let mut state = InflateState::new(DataFormat::Zlib);
    assert_eq!(
        decode_stream_with_state(&mut state, small.compressed, 1, 7).as_deref(),
        Ok(small.filtered)
    );
    state.reset(DataFormat::Zlib);
    assert_eq!(
        decode_stream_with_state(&mut state, wrap.compressed, 8192, 8192).as_deref(),
        Ok(wrap.filtered)
    );
    state.reset(DataFormat::Zlib);
    assert!(decode_stream_with_state(&mut state, bad.compressed, 8192, 8192).is_err());
}
