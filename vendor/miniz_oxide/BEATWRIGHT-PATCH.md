# Beatwright strict history patch

This directory vendors crates.io `miniz_oxide` 0.8.9, crate checksum
`1fa76a2c86f704bdb222d66965fb3d63269ce38518b83cb0575fca855ebb6316`.
`UPSTREAM-SHA256.json` records the original bytes of every retained upstream file.
The upstream license files are retained. No Cargo registry cache is changed.

Local version: `0.8.9+beatwright.1`. The evaluator's native and Wasm builds use
this same path dependency with default features disabled. Dependencies and their
versions are unchanged. `Cargo.toml.orig` remains the upstream reference; the
normalized `Cargo.toml` changes only the package version.

The only source changes are in `src/inflate/core.rs`:

- Track available decoded history across calls, saturating at 32,768 bytes.
  Add output written during the current call before checking each new match.
  A wrapping dictionary position alone does not establish available history.
- Track the zlib header's advertised window, defaulting to 32,768 for raw
  DEFLATE. Every match must fit both history and the advertised window, in
  addition to the existing physical buffer and nonwrapping position checks.
- Share those checks between the fast and slow match paths. A match split at
  the circular buffer end has already passed validation before continuation.
- Reset the two fields for each new stream and retain them in optional block
  boundary state. The counter cannot overflow on arbitrarily long streams.

The patch adds two `u32` state fields and no heap allocation. The PNG decoder
continues to admit the actual `InflateState` size, use two scanlines and poll
between bounded inflate calls. No input, output, or resource limit is raised.
The patch does not enable preset dictionaries.

`tests/png-deflate-history.rs` in the evaluator uses checked-in PNG/zlib and
filtered/RGBA fixtures from an independent RFC 1951 bit writer. The generator and
manifest are beside the fixtures. Coverage includes unavailable initial history,
a distance of 257 with a 256-byte advertised window and 300 produced bytes,
a valid distance of 256 under that same window, and a valid distance of 32,768
after a stored block fills the circular dictionary. Byte-at-a-time compressed
input and larger chunks exercise both match paths and continuation. PNG checks
also split each compressed byte into its own IDAT and verify lease drainage.
