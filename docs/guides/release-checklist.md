# Release checklist

Rehearse the release before creating a tag. A signed version tag on the tip of
`main` starts publication. Check the [GitHub and PyPI settings](#accounts)
first.

## Before the tag

1. Set the version once in `[workspace.package] version` in `Cargo.toml`. The
   core and engine metadata read it, and `make check-version` compares it with
   the changelog, the engine pin and the lock file.
1. Collect the changes under one `## [<version>]` heading in `CHANGELOG.md`. Add
   the release date (` - YYYY-MM-DD`) when preparing the final release commit.
1. Write `docs/releases/<version>.md` with the changes, artifact names,
   platform, limits and verification hashes for Edge of the World and The
   Empress. This is the GitHub release body. The workflow appends each built
   file's SHA-256.
1. Once the feature set and examples are final, review all first-party prose.
   Cover the README, guides, reference sources, examples, diagnostics,
   docstrings and comments. Run the examples as a new user. Verify every
   technical claim, regenerate the reference with `make docs` and inspect the
   rendered pages. Keep third-party notices and licenses intact.
1. Review release history with the maintainer after the editorial pass. Keep a
   recoverable copy of the approved tree and verify its contents and attribution
   before signing any release.
1. Run `make dev`, `make check`, `make check-alignment`, `make extended`,
   `make site`, and `make check-history`. To run the slow renders, engine
   comparisons and benchmarks on GitHub, open **Actions → Extended checks** and
   select **Run workflow**.
1. Install `cargo-audit` with `cargo install cargo-audit --locked` and run
   `make audit`. Review any warnings about withdrawn packages. The rehearsal and
   tag workflows repeat the dependency audit before building the release.
1. Start with a clean `dist/`. Run
   `make release-check REPRODUCE=--verify-reproducible`. This compares two
   builds of the wheels, dependency lists and three example ZIPs. It installs
   the wheels offline and opens the editor in Chromium.
1. Stage a fresh directory with
   `uv run --no-sync python tools/release_artifacts.py --output build/release`.
   Inspect `build/release/notes.md` and run
   `(cd build/release/assets && sha256sum --strict --check SHA256SUMS)`. The
   release contains both wheels, three archives, their five checksum files,
   `constraints.txt`, `dependencies.txt` and `SHA256SUMS`. The logs stay with
   the CI run.
1. With Docker available, run `bash tools/check_glibc.sh build/release/assets`.
   The setup downloads locked dependencies and builds an AlmaLinux 9 image. The
   test runs offline on glibc 2.34. It checks four separate pip installs,
   compares the native frame with storyboard playback and loads both editor
   pages. The `editor,alignment` install must serve the lyric editor without the
   engine and report missing models for all three languages without downloading
   them. FFmpeg runs separately on the build host.
1. Review the notices and input permissions for all three examples. Verify the
   right to distribute The Empress lyrics and Touhou fan art in the public
   repository and the ZIP. Check the cue tables and tests for copies. Leave both
   song recordings out of every download. Verify the published Geomotif wheel
   against its release record before tagging Beatwright. Both the manual
   rehearsal and the tag job check the wheel digest and run the camera examples.
   The run keeps the report and the two opening bars for review.
1. Confirm the planned tag is unused. If it already exists, check its target
   with the maintainer before proceeding.

## What to verify

### Rehearse both cameras without a song or a map

Run this in a checkout with cached dependencies and trusted local builds. Use a
new work directory. The check executes code from the two example archives and
the Geomotif wheel.

```sh
make release-check REPRODUCE=--verify-reproducible
uv run --no-sync python tools/check_examples.py \
  --geomotif /path/to/geomotif-1.4.0-py3-none-any.whl --work build/camera-review
```

`check_examples.py` checks the archive and wheel digests, including the
published Geomotif filename and metadata. It resolves both `requirements.txt`
files against the supplied wheels offline. If you change the geometry pin in
`tools/build_example_archive.py`, rerun these checks and update the installation
examples.

Review `build/camera-review/report.json` and keep the five artifact hashes.
Compare the Geomotif hash with its release record and check the imported
version.

- Edge of the World must match 209 reference frames at 720p and 72 at 2160p.
- Check the 628 Score Sync sprites and the maximum timing shift. The camera test
  halves the sweep and compares the opening and the turn at five seconds.
- Watch both camera excerpts and both note edits. Each camera draft should play
  15 frames starting at bar two (2500 ms) with half a second of matching music.
  The connected path test recompiles the edited camera, verifies the second
  attack at 625/3 ms and checks the same excerpt again.

### Edge of the World

Rebuild Edge of the World from the candidate packages. The
[example guide](../../examples/edge-of-the-world/README.md) provides the
editable native film, the submitted storyboard and its measurements. Build the
source archive with `make example-archive`. Verify the ZIP against its sidecar
and extract it outside the checkout. See the
[install guide](install.md#local-example-archives).

1. In a clean environment, install the core and engine wheels from the same
   candidate as the ZIP. Record their digests with the Geomotif artifact digest.
   Run `python -m film.check` and `python -m film.check --uhd` from the
   extracted directory to verify the reference frames.
1. Prepare the original `.osz` with the extracted `prepare.py` and keep the
   original media read-only. Follow the extracted README to render the full film
   with `python -m film`. Compare the printed raw video digest with the
   reference in `inputs.json`.
1. Set `project` to the prepared directory and run
   `python -m storyboard submission --map "$project/beatmap.osu" --verify` with
   a fresh output path. Check `report.json` for the full song clock and matching
   `.osb` and PNG digests. Measure the result with the original media using the
   [storyboard guide](../../examples/edge-of-the-world/storyboard.md#measure-the-mapset).
1. Review the moving camera, basin handoff, all 64 river attacks, first bridge
   figure, impossible triangle, final triplet and white hold at 311200 ms.
   Compare with the approved video and the independently decoded submission.
1. Run `check profile` on the new board and the submitted save. Explain any
   difference in size, peak times and command counts. Run `check save` before
   and after an editor rewrite of a linear export. Compare actual moving images
   and measure client playback separately.
1. Check the download, notices and input digests. Run
   [Score Sync](../../examples/score-sync/README.md) without either song or a
   source checkout. Change the second note from E4 to C5 and verify the sound
   and the ripple. Change the camera separately and verify the export.

### Installation and lyric reference

The release check covers the wheel installs. The public candidate needs a second
Linux installation, readback of exported video and storyboard files, and review
of bundled notices.

- `python -m pip install "beatwright[engine]"` installs both wheels and
  `beatwright doctor --json` exits 0 with `ready.render` and `ready.video` true.
- `python -m pip install beatwright` installs the Python wheel alone.
  `beatwright doctor --json` exits 0, reports `shared_engine.available` false,
  and names the install command for the engine.
- `python -m pip install -c constraints.txt "beatwright[engine]"` resolves the
  same versions the release was built with.
- An installed engine that fails its hash or ABI check makes `beatwright doctor`
  exit nonzero.

For continuous animation at 960 × 540, aim for at least 30 painted frames per
second, p95 audio/visual drift at or below 100 ms and cold seeks within 500 ms.
Record frame gaps and lag during seeks and reloads.

Build the playback track with
`beatwright build playback PROJECT --output PROJECT/playback --fps 60`. Then run
`BEATWRIGHT_BENCH_HEADED=1 node tools/bench-preview.mjs <prepared-empress> 250`.
Use a visible browser window. Headless Chromium can fall back to software WebGL
and understate performance. Check which provider the preview selected. The exact
timeline sampler is a fallback for inspecting frames. The benchmark reports
startup and seek time, painted frames, frame gaps and audio drift. It samples
five seconds after each seek.

Run `python tools/check_empress_baseline.py EMPRESS.osz --work DIR` after any
change to the lyric score or the scene modules. It rebuilds The Empress from the
original `.osz` and compares the `.osb`, the manifest, both lyric tables and
three frames with the hashes in the release record. It takes ten to fifteen
minutes and needs an empty working directory.

Audition the delivered storyboard in osu! with
[Audition in osu!](audition-in-osu.md).

## Tag

After the maintainer approves the rehearsal, create a signed annotated tag on
the tip of `main` and push it with
`git tag -s v<version> && git push origin v<version>`. The workflow checks the
SSH signature against `.github/allowed_signers`, the commit against the pushed
`main` tip and the tag name against the Cargo version.

## Accounts

### GitHub

1. For the first release, create an empty `pianosuki/beatwright` repository. Use
   `main` as the default branch. Leave the README, license and `.gitignore`
   options unchecked. Push the reviewed branch without tags.
1. Enable Issues and private vulnerability reporting. Check that **New issue**
   offers a bug report, a feature request and a link to the security policy.
1. In **Settings → Pages**, set **Source** to **GitHub Actions**. If you enabled
   Pages after pushing, open **Actions → Docs → Run workflow** and choose
   `main`. Check the [home page](https://pianosuki.github.io/beatwright/) and
   [installation guide](https://pianosuki.github.io/beatwright/guides/install/).
1. Create the `pypi` and `pypi-core` environments under **Settings →
   Environments**. Allow deployments from tags matching `v*` only. Restrict
   creation of release tags to maintainers. The manual rehearsal runs without
   publishing access.

### PyPI

After creating the GitHub repository, sign in to the PyPI account that will own
the packages. On the
[Publishing page](https://pypi.org/manage/account/publishing/), add two GitHub
publishers. Use one row per submission.

| PyPI project name   | Owner       | Repository   | Workflow name | Environment |
| ------------------- | ----------- | ------------ | ------------- | ----------- |
| `beatwright-engine` | `pianosuki` | `beatwright` | `release.yml` | `pypi`      |
| `beatwright`        | `pianosuki` | `beatwright` | `release.yml` | `pypi-core` |

PyPI requires distinct publisher settings while both projects are pending. Use
the workflow filename alone. Leave API tokens and passwords out of GitHub. Check
that both publishers appear in the pending list before tagging.
[Pending publishers](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
do not reserve names. If either name is taken, stop and check ownership.

Approve the engine upload in `pypi` first. Once it succeeds, approve the core
upload in `pypi-core`. Both jobs verify the same build before uploading. PyPI
creates each project on its first upload. For later releases, check
**Publishing** in each project's settings.

## After publication

1. Download the GitHub Release assets and compare their SHA-256 values with the
   hash table in the release notes.
1. In a clean environment, install `"beatwright[engine]==<version>"` from PyPI
   and run `beatwright doctor`.
1. Check that both public wheels matched the staged SHA-256 digests and the
   editor installed from PyPI before the draft release became public.
1. Add the platform results to `docs/releases/<version>.md` in a follow-up
   commit. The record at tag time is the release body. The hashes live in the
   notes the workflow assembles.

## Republishing

If either wheel reached PyPI, use a new version for the next attempt. PyPI
rejects a second upload of the same filename. Check the publication status and
review the failed tag and draft with the maintainer before removing either.
