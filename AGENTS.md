# Working on Beatwright

Use this file when changing Beatwright. To make a storyboard with the CLI, start
with [Producing a storyboard](docs/guides/agentic-workflow.md). The
[CLI contract](docs/agents/cli-contract.md) defines machine-readable responses.

Beatwright runs on Linux x86-64 with standard CPython 3.15 and the GIL. Check
[Environment](docs/reference/environment.md) for system libraries and supported
tools.

## Repository map

| Path                       | Holds                                                 |
| -------------------------- | ----------------------------------------------------- |
| `src/beatwright/model/`    | Exact values, curves, time, records and limits        |
| `src/beatwright/author/`   | The scene API and its factories                       |
| `src/beatwright/project/`  | Project files, revisions, media and the clock         |
| `src/beatwright/compiler/` | Input capture, the scene worker, timeline compilation |
| `src/beatwright/runtime/`  | Draw-scene validation and native handles              |
| `src/beatwright/render/`   | Text shaping, image preparation, frame rendering      |
| `src/beatwright/preview/`  | The preview server and its page                       |
| `src/beatwright/lyrics/`   | The lyric editor server and its page                  |
| `src/beatwright/targets/`  | Video, playback and osu! delivery                     |
| `web/`                     | TypeScript sources for both pages                     |
| `crates/`                  | The Rust evaluator used by PyO3 and Wasm              |
| `tests/`                   | The pytest suite and its fixtures                     |
| `tools/`                   | Checks, generators, benchmarks and the agent eval     |

## Common changes

| Change                     | Files and checks                                                                                                                                |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| CLI command                | Register it with `add_parser` in `cli.py` and handle it in `main`. Run `make docs` and cover contract changes in `tests/test_cli_contract.py`.  |
| Failure class              | Update `error_response` and the [contract](docs/agents/cli-contract.md). Add a test that triggers the failure.                                  |
| Browser page or stylesheet | Edit `web/` or the CSS beside the page. Check the asset list in `src/beatwright/web_files.py`. Run `make check-front` and `make check-browser`. |
| Engine                     | After editing `crates/`, run `make native` and `make check-rust`. The wheel includes the rebuilt bundle and its SBOM.                           |
| Reference page             | Update the generator or add the new page to the index. Run `make check-docs`.                                                                   |
| Scene or export rule       | Update the model or target and add a regression fixture. Rebuild The Empress baseline after changing the lyric score or scene modules.          |

## Command contract

Start with `beatwright guide agent` for the installed instructions. Run
`make agent-eval` to test the complete workflows. For a single case, run
`uv run python tools/agent_eval.py --task guided-export --json` or substitute
`timeline-reader` to test recovery after another edit.

Preserve the [CLI contract](docs/agents/cli-contract.md) in every command.
`tests/test_cli_contract.py` exercises success and failure.

- Write summaries to stdout. With `--json`, emit a single result document on
  stdout for exits 0 and 3. Send diagnostics and failures to stderr.
- Use the contract's failure codes, including `invalid_input`, `not_found`,
  `stale_revision`, `stale_timeline`, `missing_media`, `scene_build_failed`,
  `unsupported_target` and `internal`. Return `error.code`, `error.message` and
  an optional `error.hint`. For scene failures, report the source file and line
  in the message and in `error.details` as `scene_file` and `line`.
- Read `project.revision`, `timeline.stale` and `delivery.stale` with `inspect`.
  Require `--revision` for edits to project records. Refuse stale writes.
- If a target cannot export a scene, `plan` and `estimate` return the report on
  stdout and exit 3. `build` returns an error.
- Before blocking, `preview` and `lyrics` report the bound address in
  `data.url`.

## Trust boundary

- Commands that compile, render, sample or export can run project Python. The
  worker inherits the user's permissions and environment. It limits memory, CPU
  and processes without isolating files or the network.
- `preview` requires `--trust` before it compiles project Python. `inspect`,
  `validate`, `lyrics` and `preview --timeline` never run project code.
- Media is read in place and never written. Project writes use expected
  revisions and stable IDs.
- Both servers accept only loopback clients, validate the Host header and the
  browser origin, and never accept a filesystem path from the client.
- The preview trusts any process on the same machine while it is open. See the
  [security policy](SECURITY.md).

## Authoring invariants

- Times are exact milliseconds from the project start. `at_ms(750)` is 0.75 s. A
  fractional time may be a `Fraction` or a string such as `"1000/3"`.
- The canvas origin is the top-left corner. Rectangles and images are positioned
  by their center. Text uses its baseline.
- Every drawable needs a `during=(start, end)` window and appears at `start`.
- Draw siblings by ascending `order`, breaking ties by tuple position.
- Preview, video and osu! export use the compiled timeline when one is
  registered.
- Image timelines use rasterized glyphs for text. Each drawn pixel spans 9/8
  logical units. Connected path timelines support native preview and video.
- A lyric edit makes a registered timeline stale until `timeline compile` runs
  again. The editor reports the stale timeline.

## Architecture

- Keep the authoring API in `beatwright.author`. The project model and scene
  compiler use format-neutral concepts. Keep osu! file handling and export rules
  in their adapters.
- Use the shared Rust evaluator for native and Wasm consumers. Preserve exact
  musical anchors, draw order, and font selection across a complete text run.
- Keep the browser preview read-only. Preserve its osu!-inspired transport,
  timeline snapping, scrubbing, and keyboard controls. Scene authoring stays in
  Python.
- The model sits below every package and imports nothing back, so it can never
  take part in a cycle. `tools/imports-baseline.txt` records the edges the tree
  allows. A new edge fails `make check`.

See [Architecture](docs/architecture/overview.md) for the package table and
[Decisions](docs/architecture/adr/) for the choices behind them.

## Implementation

Use names that carry the meaning. Comments explain constraints a reader could
miss, such as units, ownership, or the reason for a bound. Describe the behavior
present in the code. Put recurring checks in the existing tools when they can
enforce a rule reliably.

Annotate every named Python function's parameters and return type, including
helpers and tests. Use `Self` for method receivers and `type[Self]` for class
methods. Validate raw data at the boundary and pass typed values inward. Keep
public docstrings concise and use Google-style sections when they add contract
details. See [Python style](CONTRIBUTING.md#python-style).

Keep original media read-only. A failed reload keeps the last successful
generation available. Respect cancellation and release resources when their
owner closes.

Native output preserves the scene's supported semantics. The osu! exporter
reports approximations and refuses exports beyond the selected fidelity or
resource budget.

## Verification

Use the locked dependencies and pinned toolchains. Install them with `make dev`.
See [Contributor setup](CONTRIBUTING.md).

- Run focused checks while developing and `make check` before handing off code
  changes. Use `make check-front` for browser changes and `make check-browser`
  to exercise the preview in Chromium.
- Test the public behavior and the failure that motivated the change. For
  ownership or publication changes, cover the relevant failure or cancellation
  path alongside success.
- Run `make release-check` for wheel candidates. It builds and installs both
  wheels. Follow the order in the
  [release checklist](docs/guides/release-checklist.md).
- `make check` rejects stale generated pages, broken links, unreachable pages
  and unformatted prose.
- When changing a command, flag or failure code, update the
  [guide](docs/guides/agentic-workflow.md) and the
  [contract](docs/agents/cli-contract.md), and keep the eval prompts runnable.

Apply configurable resource limits to large builds and renders. Run heavy jobs
in sequence and reuse caches that match their inputs. Keep build outputs out of
source control and retain any evidence needed to diagnose a failure.

## Documentation

Use `docs/guides/` for tasks, `docs/reference/` for API and file details,
`docs/architecture/` for design and `docs/agents/` for the machine contract.
Record decisions in `docs/architecture/adr/`. Link from `README.md` and
`docs/index.md` to the page that defines each fact. Resolve discrepancies there
first. The code determines actual behavior.

`tools/build_docs.py` generates `docs/reference/cli.md`, `author-api.md` and
`build-api.md` from the parser and public exports. Edit their sources, run
`make docs` and commit the updated pages with the change.

Write for someone arriving with a drawing, a song or a failing test. Start a
guide with what the reader can make or fix. Give the command, its inputs and a
way to tell whether it worked. Report performance with the workload, measurement
and units. Keep the limits next to the result.

Use comments to explain constraints, such as why an angle crosses the seam or
which clock owns an index. Rename unclear code before describing it in prose.
Keep implementation history in commits and tradeoffs in the architecture pages.
When reviewing a docstring, check what happens with empty input, what can raise
and which values remain exact.

Keep the introductory examples self-contained, list the inputs an example needs,
and ship the required license notices with redistributed fonts and third-party
assets.

## Git and releases

Keep `main` linear and buildable, one purpose per commit, with the tests and
docs that go with the change. Commit messages, signatures and DCO sign-offs
follow [Commit conventions](CONTRIBUTING.md#commits). Run `make check` and
`make check-history` before handing off. The maintainer handles remote pushes
and publication.
