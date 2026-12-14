use std::io::{BufReader, Cursor, Read};

use super::*;

const FIXTURE: &str = concat!(
    "\u{feff}[Events]\r\n",
    "// A quoted comma is part of the path.\r\n",
    "Sprite,Background,Centre,\"sb/x,y.png\",320,240\r\n",
    " F,0,0,10,0,1\r\n",
    " F,0,40,50,1,0\r\n",
    " M,0,10,20,10,20,30,40\r\n",
    " M,0,30,,50,60\r\n",
    " V,0,10,20,2,4,4,8\r\n",
    " R,0,10,20,0,2\r\n",
    " C,0,10,20,5,10,15,205,110,65\r\n",
    "Sprite,Background,Centre,\"sb\\other.png\",15,25\r\n",
    " R,0,10,30,0.5\r\n",
    "// final comment without a line break",
);

fn take(text: &str, times: &[i32]) -> SampleReport {
    // Split headers, values, UTF-8 BOM and CRLF across buffer reads.
    sample(BufReader::with_capacity(3, text.as_bytes()), times).unwrap()
}

fn values(sprite: &SpriteSample) -> [f64; 9] {
    [
        sprite.x,
        sprite.y,
        sprite.w_scale,
        sprite.h_scale,
        sprite.angle,
        sprite.opacity,
        sprite.red,
        sprite.green,
        sprite.blue,
    ]
}

#[test]
fn evaluates_channels_holds_gaps_and_preserves_draw_order() {
    let times = [i32::MIN, 0, 5, 10, 15, 20, 29, 30, 30, 31, 45, 50, i32::MAX];
    let report = take(FIXTURE, &times);
    assert_eq!(
        report
            .frames
            .iter()
            .map(|frame| frame.time_ms)
            .collect::<Vec<_>>(),
        times
    );
    let at = |time| {
        &report
            .frames
            .iter()
            .find(|frame| frame.time_ms == time)
            .unwrap()
            .sprites
    };
    for time in [i32::MIN, 0, 50, i32::MAX] {
        assert!(at(time).is_empty());
    }
    assert_eq!(values(&at(5)[0]), [10., 20., 2., 4., 0., 0.5, 5., 10., 15.]);
    assert_eq!(
        values(&at(15)[0]),
        [20., 30., 3., 6., 1., 1., 105., 60., 40.]
    );
    assert_eq!(
        values(&at(20)[0]),
        [30., 40., 4., 8., 2., 1., 205., 110., 65.]
    );
    assert_eq!(values(&at(29)[0]), values(&at(20)[0]));
    assert_eq!(
        values(&at(30)[0]),
        [50., 60., 4., 8., 2., 1., 205., 110., 65.]
    );
    assert_eq!(
        values(&at(45)[0]),
        [50., 60., 4., 8., 2., 0.5, 205., 110., 65.]
    );
    assert_eq!(
        values(&at(30)[1]),
        [15., 25., 1., 1., 0.5, 1., 255., 255., 255.]
    );
    assert_eq!(at(31).len(), 1);
    assert_eq!(
        at(10).iter().map(|sprite| sprite.line).collect::<Vec<_>>(),
        [3, 11]
    );
    assert_eq!(at(10)[0].name.as_ref(), "sb/x,y.png");
    assert_eq!(at(10)[1].name.as_ref(), "sb\\other.png");
    assert!(Arc::ptr_eq(&at(10)[0].name, &at(20)[0].name));
    assert_eq!(report.frames[7], report.frames[8]);
}

#[test]
fn resolves_greatest_start_and_later_source_order_without_resuming_overlaps() {
    let report = take(
        concat!(
            "[Events]\nSprite,Background,Centre,sb/a.png,0,0\n",
            " M,0,20,30,30,30,40,40\n",
            " M,0,5,50,5,5,50,50\n",
            " M,0,20,20,24,24,25,25\n",
            " M,0,40,,45,45\n",
            " F,0,0,50,1\n",
        ),
        &[0, 5, 19, 20, 21, 35, 40, 50],
    );
    assert_eq!(
        report
            .frames
            .iter()
            .map(|frame| frame.sprites[0].x)
            .collect::<Vec<_>>(),
        [5., 5., 19., 25., 25., 25., 45., 45.]
    );

    // A first-start tie backfills the first start value, then uses the later row.
    let report = take(
        "[Events]\nSprite,Background,Centre,sb/a.png,0,0\n F,0,0,20,1\n R,0,10,20,1,2\n R,0,10,20,3,4\n",
        &[9, 10, 20],
    );
    assert_eq!(
        report
            .frames
            .iter()
            .map(|frame| frame.sprites[0].angle)
            .collect::<Vec<_>>(),
        [1., 3., 4.]
    );
}

#[test]
fn hashes_all_raw_bytes_and_validates_empty_queries() {
    let report = take(FIXTURE, &[]);
    assert_eq!(report.source_bytes, FIXTURE.len() as u64);
    assert_eq!(
        report.sha256,
        "a66b7c7dd318e267414cbb298f0a577738b2bdcdba3f4182fd150964f0f77677"
    );
    assert!(report.frames.is_empty());
    assert_ne!(
        take(&FIXTURE.replace("\r\n", "\n"), &[]).sha256,
        report.sha256
    );
}

#[test]
fn admits_i32_end_and_interpolates_finite_extremes() {
    let report = take(
        "[Events]\nSprite,Background,Centre,sb/a.png,-0,0\n R,0,0,2147483647,-1e308,1e308\n",
        &[0, 1_073_741_823, i32::MAX],
    );
    let angles: Vec<_> = report
        .frames
        .iter()
        .map(|frame| frame.sprites[0].angle)
        .collect();
    assert_eq!(angles[0], -1e308);
    assert!(angles[1].is_finite());
    assert_eq!(angles[2], 1e308);
    assert_eq!(report.frames[0].sprites[0].x.to_bits(), 0.0_f64.to_bits());
}

#[test]
fn rejects_unsupported_syntax_even_away_from_the_query() {
    let cases = [
        (
            "Animation,Background,Centre,\"sb/a.png\",0,0,3,10\n",
            "line 2:",
        ),
        (
            "Sprite,Foreground,Centre,\"sb/a.png\",0,0\n F,0,10,,1\n",
            "Background,Centre",
        ),
        (
            "Sprite,Background,TopLeft,\"sb/a.png\",0,0\n F,0,10,,1\n",
            "Background,Centre",
        ),
        (
            "Sprite,Background,Centre,sb/a.png,1e999,0\n F,0,10,,1\n",
            "finite f64",
        ),
        ("Sprite,Background,Centre,sb/a.png,0,0\n", "no commands"),
        (
            "Sprite,Background,Centre,sb/a.png,0,0\n F,0,10,,1e999\n",
            "line 3:",
        ),
        (
            "Sprite,Background,Centre,sb/a.png,0,0\n F,1,10,,1\n",
            "linear easing",
        ),
        (
            "Sprite,Background,Centre,sb/a.png,0,0\n F,0,-1,,1\n",
            "integer millisecond",
        ),
        (
            "Sprite,Background,Centre,sb/a.png,0,0\n V,0,0,1,1,2,3,4,5,6\n",
            "repeated shorthand",
        ),
        (
            "Sprite,Background,Centre,sb/a.png,0,0\n S,0,10,,1\n",
            "unsupported Sprite property",
        ),
        (
            "Sprite,Background,Centre,sb/a.png,0,0\n  F,0,10,,1\n",
            "unsupported Sprite property",
        ),
    ];
    for (text, expected) in cases {
        let input = format!("[Events]\n{text}");
        let error = sample(input.as_bytes(), &[-1]).unwrap_err().to_string();
        assert!(error.contains(expected), "{error}");
    }
    assert!(sample(b"[Events]\n\xff\n".as_slice(), &[])
        .unwrap_err()
        .to_string()
        .contains("UTF-8"));
}

#[test]
fn bounds_time_count_candidates_visible_rows_and_total_utf8_name_bytes() {
    let text = "[Events]\nSprite,Background,Centre,\"é.png\",0,0\n F,0,0,3,1,0\n";
    assert!(matches!(
        sample(text.as_bytes(), &[2, 1]),
        Err(SampleError::Query(_))
    ));
    assert!(matches!(
        sample(text.as_bytes(), &[1; MAX_SAMPLE_TIMES + 1]),
        Err(SampleError::Query(_))
    ));
    // Four candidates include a fully faded endpoint. Three rows charge six name bytes each.
    for (candidates, rows, name_bytes, expected) in [
        (3, 3, 18, Some("sample candidate limit exceeded")),
        (4, 2, 18, Some("sample row limit exceeded")),
        (4, 3, 17, Some("sample name byte limit exceeded")),
        (4, 3, 18, None),
    ] {
        let result = sample_with_budget(
            text.as_bytes(),
            &[0, 1, 2, 3],
            Budget {
                candidates,
                rows,
                name_bytes,
            },
        );
        match expected {
            Some(message) => assert!(
                matches!(result, Err(SampleError::Source { line: 2, message: actual }) if actual == message)
            ),
            None => assert!(result.unwrap().frames[3].sprites.is_empty()),
        }
    }
}

#[test]
fn enforces_the_shared_per_sprite_command_limit() {
    let mut data = "[Events]\nSprite,Background,Centre,sb/a.png,0,0\n".to_owned();
    data.push_str(&" F,0,0,,1\n".repeat(super::super::MAX_SPRITE_COMMANDS + 1));
    assert!(sample(data.as_bytes(), &[0])
        .unwrap_err()
        .to_string()
        .contains("Sprite command limit"));
}

#[test]
fn io_failures_after_a_complete_sprite_cannot_return_a_partial_report() {
    struct Broken;
    impl Read for Broken {
        fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
            Err(io::Error::other("read failed"))
        }
    }
    let data = "[Events]\nSprite,Background,Centre,sb/a.png,0,0\n F,0,0,,1\n";
    let input = BufReader::new(Cursor::new(data.as_bytes()).chain(Broken));
    assert!(matches!(
        sample(input, &[0]),
        Err(SampleError::Io { line: 4, .. })
    ));
}

#[test]
fn charges_name_bytes_across_distinct_sprites() {
    let text = concat!(
        "[Events]\n",
        "Sprite,Background,Centre,sb/a.png,0,0\n F,0,0,,1\n",
        "Sprite,Background,Centre,sb/b.png,0,0\n F,0,0,,1\n",
    );
    let limits = Budget {
        name_bytes: 15,
        ..Budget::default()
    };
    let error = sample_with_budget(text.as_bytes(), &[0], limits).unwrap_err();
    assert!(matches!(
        error,
        SampleError::Source {
            line: 4,
            message: "sample name byte limit exceeded"
        }
    ));
}
