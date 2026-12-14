# Third-party notices

Beatwright’s code uses the MIT license in `LICENSE`. Other material has
separate terms.

## Rust crates

The engine wheel ships the license text of every crate in the shipped native
graph under `beatwright_engine/notices/`, generated from `cargo metadata` by
`tools/build_native.py`. Two crates are vendored forks, documented beside the
source and in the wheel:

- `vendor/resvg` — `resvg 0.48.1+beatwright.2`, Apache-2.0 OR MIT. Adds
  `render_viewport`; see `vendor/resvg/BEATWRIGHT-PATCH.md`.
- `vendor/miniz_oxide` — `miniz_oxide 0.8.9+beatwright.1`, MIT OR Zlib OR
  Apache-2.0. Tightens DEFLATE history checks; see
  `vendor/miniz_oxide/BEATWRIGHT-PATCH.md`.

## Python packages

Beatwright installs its Python dependencies from PyPI under their own licenses.
`uv.lock` records the exact versions and the wheel metadata records the ranges.

## Automatic lyric timing

The optional alignment worker runs in a separate Python environment.
[`worker.txt`](src/beatwright/alignment/worker.txt) lists its dependencies.
Setup downloads the [models for the selected language](docs/reference/lyrics-editor.md#local-models)
from their publishers. Their terms apply separately. The wheels and example
archives contain no model weights.

## Fonts

- Cinzel Decorative and Metal Mania, used by The Empress example: SIL Open Font
  License 1.1, `examples/the-empress/template/fonts/*/OFL.txt`.
- The timed lyrics example and the typography tests use Noto Sans CJK JP under
  the SIL Open Font License 1.1 in `examples/timed-lyrics/font/LICENSE`.
- The DejaVu test font includes its license in `tests/fixtures/fonts/dejavu/`.

## Example downloads

Each ZIP includes its own credits as `THIRD-PARTY-NOTICES.md`. Paths in the
credits start at the example directory. pianosuki licenses the original artwork
and timing contributions in both flagship examples under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This excludes
third-party characters, lyrics, compositions and recordings. Both examples
read music from user-supplied files. The core wheel’s eight-second drum
loop comes from `tools/make_demo_loop.py`.

- [The Empress](examples/the-empress/credits.md)
- [Edge of the World](examples/edge-of-the-world/credits.md)
- [Score Sync](examples/score-sync/credits.md)
