# Preview

`beatwright preview` serves a read-only player on loopback. The browser draws
the compiled scene generation or inspects a compiled timeline. A project author
edits scenes in Python and uses the lyric editor for timing and wording.

## Generations

A generation is a complete published build identified by its digest. The
compiler runs declared Python in a child process, lowers the scenes and
publishes the complete set atomically. On failure it keeps the previous
generation available and reports the scene file and line. The page polls for the
current generation and loads it when the digest changes.

The server validates the loopback client, the Host header and the browser origin
on every request. `preview` requires `--trust` before compiling project Python,
which runs with the invoking account's permissions.

## Two players

The preview state determines what the page draws. When a compiled sprite
timeline has a verified playback track, `PlaybackProvider` plays the sampled
pages. A timeline without a playback track uses the exact native sampler for
inspection. For a scene build, `SharedSceneProvider` loads the published scene
descriptors and verifies the engine identity and browser consumer files by
digest before sampling with Wasm in a worker.

## Seeking in a compiled timeline

The native sprite inspector retains plans for up to 32 inactive pages and 40 MiB
of uncompressed page data. Active pages take precedence. The session allows up
to 192 pages and 256 MiB across both sets. Those byte limits count serialized
data. Loaded plans and working buffers use additional memory.

A seek can reuse a validated plan within the same open session. A generation
change or session close releases the plans. Export sessions usually move forward
once and drop inactive pages on each sample.

## The playback track

`beatwright build playback` samples the compiled sprite timeline at a chosen
frame rate. Pages default to two seconds. Each binary page starts with a 20-byte
header containing the magic `BWPB`, version, start time, frame rate, frame
count, drawable count and asset count. A local asset table follows. Each frame
starts with a row count. Each row stores a local asset index, the six affine
matrix values (including position), source size, opacity and RGBA.

The manifest lists every page with its SHA-256 and every asset with its digest.
The preview checks the manifest against the timeline's content digest, which
covers its version, pages, canvas and fidelity classes. If those inputs stay the
same, a recompile can keep the track valid even when the source signature
changes. The player fetches the page and textures ahead of the audio clock,
prefetches the next page and evicts pages and textures outside a one-page
window. If preparation fails, the player closes the WebGL context before a
retry.

The Python writer and browser parser test the format against the same committed
page fixture.

## Why the preview stays read-only

The player has no authoring controls or edit routes. The lyric editor changes
project data through revisioned writes while scene source stays in Python.
Timing and wording changes reach the preview through the project records that
the compiler reads.
