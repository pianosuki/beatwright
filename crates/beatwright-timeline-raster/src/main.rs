use std::io::{self, Read, Write};

use resvg::{tiny_skia, usvg};

// Bind these float symbols to the x86-64 ABI used by the Linux release baseline.
#[cfg(all(target_arch = "x86_64", target_os = "linux", target_env = "gnu"))]
std::arch::global_asm!(
    ".symver beatwright_atan2f,atan2f@GLIBC_2.2.5",
    ".symver beatwright_acosf,acosf@GLIBC_2.2.5",
    ".globl __wrap_atan2f",
    ".type __wrap_atan2f,@function",
    "__wrap_atan2f:",
    "jmp beatwright_atan2f@PLT",
    ".globl __wrap_acosf",
    ".type __wrap_acosf,@function",
    "__wrap_acosf:",
    "jmp beatwright_acosf@PLT",
);

const PROFILE: &str = "beatwright.timeline_raster_viewport_v3";
const MAX_SVG_BYTES: u64 = 64 * 1024 * 1024;
const MAX_DECODED_PIXELS: u64 = 16 * 1024 * 1024;

#[derive(Default)]
struct Images {
    count: u32,
    pixels: u64,
}

fn inspect(
    group: &usvg::Group,
    isolated: bool,
    depth: usize,
    images: &mut Images,
) -> Result<(), &'static str> {
    let filters = group.filters();
    if depth > 16
        || group.clip_path().is_some()
        || group.mask().is_some()
        || group.blend_mode() != usvg::BlendMode::Normal
        || filters.len() > 1
        || filters.iter().any(|filter| {
            let primitives = filter.primitives();
            primitives.len() != 1
                || !matches!(primitives[0].kind(), usvg::filter::Kind::ColorMatrix(_))
        })
    {
        return Err("Timeline raster accepts flat images and pointwise tint only");
    }
    let layer = group.should_isolate();
    if isolated && layer {
        return Err("Timeline raster does not accept nested layers");
    }

    let before = images.count;
    for item in group.children() {
        match item {
            usvg::Node::Group(child) => inspect(child, isolated || layer, depth + 1, images)?,
            usvg::Node::Image(image) => {
                let usvg::ImageKind::PNG(data) = image.kind() else {
                    return Err("Timeline raster accepts captured PNG artwork only");
                };
                let dimensions = data.get(16..24).ok_or("Truncated PNG header")?;
                let width = u32::from_be_bytes(dimensions[..4].try_into().unwrap());
                let height = u32::from_be_bytes(dimensions[4..].try_into().unwrap());
                if !(1..=16384).contains(&width) || !(1..=16384).contains(&height) {
                    return Err("Invalid timeline image dimensions");
                }
                images.count += 1;
                images.pixels += u64::from(width) * u64::from(height);
                if images.count > 1024 || images.pixels > MAX_DECODED_PIXELS {
                    return Err("Timeline raster exceeds captured image budget");
                }
            }
            _ => return Err("Timeline raster does not accept non-image drawing nodes"),
        }
    }
    if layer && images.count != before + 1 {
        return Err("Timeline raster requires one image per isolated layer");
    }
    Ok(())
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if args.as_slice() == ["--identity"] {
        println!("{PROFILE}");
        return Ok(());
    }
    let (width, height, rgba) = match args.as_slice() {
        [w, h] => (w, h, false),
        [w, h, flag] if flag == "--rgba" => (w, h, true),
        _ => return Err("Supply the admitted pixel width and height and optional --rgba".into()),
    };
    let width: u32 = width.parse()?;
    let height: u32 = height.parse()?;
    if !(1..=4096).contains(&width) || !(1..=4096).contains(&height) {
        return Err("Invalid timeline raster dimensions".into());
    }

    let mut svg = Vec::new();
    io::stdin().take(MAX_SVG_BYTES + 1).read_to_end(&mut svg)?;
    if svg.len() as u64 > MAX_SVG_BYTES {
        return Err("Timeline raster SVG exceeds 64 MiB".into());
    }
    let mut options = usvg::Options::default();
    options.image_href_resolver.resolve_string = Box::new(|_, _| None);
    let tree = usvg::Tree::from_data(&svg, &options)?;
    let size = tree.size();
    if size.width() != width as f32 || size.height() != height as f32 {
        return Err("Timeline raster dimensions differ from the admitted viewport".into());
    }
    inspect(tree.root(), false, 0, &mut Images::default())?;

    let mut pixmap = tiny_skia::Pixmap::new(width, height).ok_or("Cannot allocate viewport")?;
    pixmap.fill(tiny_skia::Color::from_rgba8(12, 21, 32, 255));
    resvg::render_viewport(
        &tree,
        tiny_skia::Transform::identity(),
        &mut pixmap.as_mut(),
    );
    // Use the same straight-alpha conversion as encode_png before handing
    // the frame directly to FFmpeg.
    let pixels = if rgba {
        pixmap.take_demultiplied()
    } else {
        pixmap.encode_png()?
    };
    io::stdout().lock().write_all(&pixels)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    const ART: &str = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAG0lEQVR4nGP4r2DwX+TE/2kMW7j+p3w4IfcfAFQfCbb/wx9DAAAAAElFTkSuQmCC";

    fn scene(transform: &str, paint: &str) -> usvg::Tree {
        let svg = format!(
            r##"<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="64" height="48"><defs><filter id="t"><feColorMatrix type="matrix" values="0.8 0 0 0 0.1 0 0.5 0 0 0.1 0 0 1 0 0 0 0 0 1 0"/></filter></defs><g transform="{transform}" {paint}><image x="-80" y="-60" width="192" height="144" xlink:href="{ART}"/></g></svg>"##
        );
        usvg::Tree::from_data(svg.as_bytes(), &usvg::Options::default()).unwrap()
    }

    #[test]
    fn viewport_matches_normal_rendering_for_admitted_image_layers() {
        for transform in [
            "translate(16 12)",
            "translate(24 20) rotate(27)",
            "translate(15.5 11.25) scale(0.8 1.4)",
            "translate(30 10) skewX(18)",
        ] {
            for paint in [
                "",
                "opacity=\"0.63\"",
                "filter=\"url(#t)\"",
                "opacity=\"0.63\" filter=\"url(#t)\"",
            ] {
                let tree = scene(transform, paint);
                inspect(tree.root(), false, 0, &mut Images::default()).unwrap();
                let mut expected = tiny_skia::Pixmap::new(64, 48).unwrap();
                expected.fill(tiny_skia::Color::from_rgba8(12, 21, 32, 255));
                let mut actual = expected.clone();
                resvg::render(
                    &tree,
                    tiny_skia::Transform::identity(),
                    &mut expected.as_mut(),
                );
                resvg::render_viewport(
                    &tree,
                    tiny_skia::Transform::identity(),
                    &mut actual.as_mut(),
                );
                assert_eq!(actual.data(), expected.data(), "{transform}, {paint}");
            }
        }
    }

    #[test]
    fn padded_artwork_preserves_bicubic_samples() {
        use std::sync::Arc;

        for inset in [0, 2, 3, 4, 12, 32] {
            let mut art = tiny_skia::Pixmap::new(96, 64).unwrap();
            for y in inset..64 - inset {
                for x in inset..42 {
                    let a = ((x * 19 + y * 13) % 255 + 1) as u8;
                    art.pixels_mut()[y * 96 + x] =
                        tiny_skia::PremultipliedColorU8::from_rgba(a, a / 2, 0, a).unwrap();
                }
            }
            let png = Arc::new(art.encode_png().unwrap());
            let mut options = usvg::Options::default();
            options.image_href_resolver.resolve_string =
                Box::new(move |_, _| Some(usvg::ImageKind::PNG(png.clone())));
            for transform in [
                "translate(0.01 0.98) scale(1.12)",
                "translate(11.4 24.2) rotate(-12) scale(0.8 1.2)",
                "translate(96 0) scale(-1.0 1.0)",
                "translate(-14 -0.5) skewX(17)",
                "translate(8 8) scale(0.01)",
                "matrix(1.2 -0.013 0.013 1.2 -3.125 2.375)",
                "matrix(2 0 0 0 0 0)",
            ] {
                let svg = format!(
                    r#"<svg xmlns="http://www.w3.org/2000/svg" width="112" height="80"><image transform="{transform}" width="96" height="64" href="art.png"/></svg>"#
                );
                let tree = usvg::Tree::from_data(svg.as_bytes(), &options).unwrap();
                let mut expected = tiny_skia::Pixmap::new(112, 80).unwrap();
                let mut actual = expected.clone();
                let identity = tiny_skia::Transform::identity();
                resvg::render(&tree, identity, &mut expected.as_mut());
                resvg::render_viewport(&tree, identity, &mut actual.as_mut());
                if inset == 3 && transform.contains("1.12") {
                    assert!(expected.pixels().iter().any(|p| p.alpha() > 0));
                }
                assert!(
                    actual.data() == expected.data(),
                    "inset {inset}, {transform}"
                );
            }
        }
    }

    #[test]
    fn spatial_filter_is_rejected_before_viewport_rendering() {
        let svg = format!(
            r##"<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="64" height="48"><defs><filter id="b"><feGaussianBlur stdDeviation="8"/></filter></defs><g filter="url(#b)"><image width="64" height="48" xlink:href="{ART}"/></g></svg>"##
        );
        let tree = usvg::Tree::from_data(svg.as_bytes(), &usvg::Options::default()).unwrap();
        assert!(inspect(tree.root(), false, 0, &mut Images::default()).is_err());
    }
}
