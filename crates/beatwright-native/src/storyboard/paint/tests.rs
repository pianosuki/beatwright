use super::{Atlas, Budget};

#[test]
fn premultiply_before_filtering_and_blend_in_paint_order() {
    let mut atlas = Atlas::default();
    atlas.upload(2, 1, &[255, 0, 0, 255, 0, 0, 255, 0]).unwrap();
    atlas.upload(1, 1, &[255; 4]).unwrap();
    let mut draw = [320., 240., 20., 20., 0., 1., 255., 255., 255.];
    let mut rgb = vec![0u8; 641 * 481 * 3];
    let mut work = Budget {
        rows: 100,
        fragments: 4096,
    };
    atlas.textures[0]
        .paint(&mut rgb, 641, 481, draw, &mut work)
        .unwrap();
    let p = (240 * 641 + 320) * 3;
    assert_eq!(&rgb[p..p + 3], [128, 0, 0]);
    draw[5..].copy_from_slice(&[0.5, 0., 255., 0.]);
    atlas.textures[1]
        .paint(&mut rgb, 641, 481, draw, &mut work)
        .unwrap();
    assert_eq!(&rgb[p..p + 3], [64, 128, 0]);
}

#[test]
fn scanlines_match_inverse_mapping_for_thin_and_clipped_rectangles() {
    let mut atlas = Atlas::default();
    atlas.upload(2, 3, &[255; 24]).unwrap();
    for (x, y) in [(320., 240.), (-54., 395.), (802., -50.)] {
        for (sx, sy) in [(9., -269.), (123., 42.), (0., 0.), (1240., 2.8)] {
            for step in 0..32 {
                let angle = std::f64::consts::TAU * step as f64 / 32.0;
                let rgb = atlas
                    .render(128, &[(0, [x, y, sx, sy, angle, 1., 255., 255., 255.])])
                    .unwrap();
                let (s, c) = angle.sin_cos();
                for j in 0..72 {
                    for i in 0..128 {
                        let d = i as f64 + 0.5 - ((x - 320.) * 0.15 + 64.);
                        let h = j as f64 + 0.5 - y * 0.15;
                        let u = (d * c + h * s) / (sx * 0.15) + 1.;
                        let v = (h * c - d * s) / (sy * 0.15) + 1.5;
                        let inside = (0.0..2.0).contains(&u) && (0.0..3.0).contains(&v);
                        assert_eq!(
                            rgb[(j * 128 + i) * 3] > 0,
                            inside,
                            "pixel {i},{j}, angle {angle}"
                        );
                    }
                }
            }
        }
    }
}

#[test]
fn reject_invalid_transforms_and_exhausted_work_budgets() {
    let mut atlas = Atlas::default();
    assert!(atlas.upload(1, 0, &[]).is_err());
    assert!(atlas.upload(usize::MAX, usize::MAX, &[]).is_err());
    assert!(atlas.upload(1, 1, &[255; 3]).is_err());
    assert!(atlas.render(0, &[]).is_err());
    assert!(atlas.render(16, &[(0, [0.; 9])]).is_err());
    atlas.upload(1, 1, &[255; 4]).unwrap();
    assert!(atlas.render(16, &[(0, [f64::NAN; 9])]).is_err());
    let draw = [320., 240., 500., 500., 0., 1., 255., 255., 255.];
    let mut rgb = vec![0; 16 * 9 * 3];
    for (rows, fragments) in [(1, 1000), (1000, 1)] {
        let mut work = Budget { rows, fragments };
        assert!(atlas.textures[0]
            .paint(&mut rgb, 16, 9, draw, &mut work)
            .is_err());
    }
}

#[test]
fn white_masks_match_full_color_sampling() {
    let mut atlas = Atlas::default();
    atlas.upload(1, 1, &[255; 4]).unwrap();
    atlas
        .upload(2, 1, &[255, 255, 255, 8, 255, 255, 255, 254])
        .unwrap();
    let rows = [
        (0, [320., 240., 900., 500., 0., 1., 245., 245., 245.]),
        (1, [320., 240., 90., 150., 2.214, 0.87, 67., 111., 255.]),
    ];
    let mask = atlas.render(128, &rows).unwrap();
    for tex in &mut atlas.textures {
        tex.white_mask = false;
        tex.solid_white = false;
    }
    assert_eq!(atlas.render(128, &rows).unwrap(), mask);
}
