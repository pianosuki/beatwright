# Rust extension

The optional `wake_rails` extension implements the water calculation and masonry
painter for
[Edge of the World](https://github.com/pianosuki/beatwright/blob/main/examples/edge-of-the-world/README.md).
The crate is available in the repository. Run the study without a map or
recording.

## Setup

Use the Edge of the World Python 3.15 environment with Beatwright's `engine`
extra and Geomotif 1.4.0. Install Rust, Cargo and maturin. From
`examples/rust-extension/`, build the crate into the active environment.

```sh
(cd river && maturin develop --release --locked)
cd ../edge-of-the-world
```

## Compare water geometry

Run these commands from `examples/edge-of-the-world/` in the checkout.

```sh
python -m film.water water.pgm --ms 69000
python -m film.water --compare
python -m film.water rust.pgm --rust --ms 69000
cmp water.pgm rust.pgm
```

`--compare` times 60 frames per implementation, including conversion and
projection, and checks the captured strokes. `cmp` checks the rendered pixels.

## Check the film

```sh
python -m film.check --rust
```

This checks reference frames using both Rust painters. Add `--rust` to a
`python -m film` render to use the same extension.

## Project files

- [film/water.py](https://github.com/pianosuki/beatwright/blob/main/examples/edge-of-the-world/film/water.py)
  supplies elapsed time, the river front, brightness and rail profiles. Each
  rail has 106 points and 105 edge opacities. Python builds the `WorldStroke`
  objects and projects them as a batch.
- [river/src/lib.rs](river/src/lib.rs) computes the rails with the GIL released.
- [river/src/masonry.rs](river/src/masonry.rs) clips, reflects and lights the
  stonework. Python prepares the static geometry and passes the camera and
  lighting to Rust. The film draws the returned lines with
  `WorldBatch.segments`.
