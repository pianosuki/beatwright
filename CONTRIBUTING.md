# Contributing to Beatwright

Use a Linux x86-64 host that meets the
[platform requirements](docs/reference/environment.md). Install uv, rustup, a C
linker, binutils, Node and npm. The checkout pins Python 3.15.2, Node in
`.node-version` and Rust in `rust-toolchain.toml`. The test suite uses the
system FriBidi library, FFmpeg, FFprobe and Chromium.

```sh
make dev
make check
make check-browser
```

Use `make dev` for a source install. It installs locked dependencies and builds
the native evaluator, WebAssembly and browser assets. Run it again after
changing dependencies. The lock targets Linux x86-64. A checkout needs compiled
preview assets before `pip install .` can assemble the Python wheel. For an
install without a build toolchain, use a published wheel.

| Task                                                                          | Command                |
| ----------------------------------------------------------------------------- | ---------------------- |
| Rebuild after a Rust change                                                   | `make native`          |
| Test the Python 3.12 timing worker on synthetic audio features without models | `make check-alignment` |
| Check browser code and generated assets                                       | `make check-front`     |
| Run the fast tests and Python, Rust, front-end and docs checks                | `make check`           |
| Run slower tests, including The Empress artwork and rig tests                 | `make test-slow`       |
| Run the slow tests, engine comparisons and benchmarks together                | `make extended`        |
| Measure fast test coverage without a minimum percentage                       | `make coverage`        |
| Check [interactive performance targets](docs/architecture/performance.md)     | `make bench`           |
| Regenerate the CLI and both Python references                                 | `make docs`            |
| Check generated pages, links and formatting                                   | `make check-docs`      |
| Build the MkDocs site for GitHub Pages                                        | `make site`            |

For a focused Python check, run `uv run --no-sync pytest tests/test_author.py`.
The native and browser checks use the local bundle that `make dev` builds. Set
`BEATWRIGHT_CHROMIUM` to select a Chromium binary, or install Chromium with
`node_modules/.bin/playwright install chromium`.

## Python style

Annotate every parameter and return type in named functions, including
constructors, fixtures, and private helpers. Use `self: Self` and
`cls: type[Self]` on methods. Use concrete value types and parameterized
containers. Accept `object` where a parser is responsible for validating
arbitrary input.

Start each module with its purpose and group imports as standard library,
third-party, then Beatwright. Ruff sorts imports and formats code at 100
columns.

Document public modules, classes, functions, and methods. Give the reader one
sentence about the behavior, then use Google-style `Args:`, `Returns:`, or
`Raises:` sections for details the signature cannot convey. Put constructor
contracts in the class docstring. Mention units, ordering, resource ownership,
or limits when callers need them.

Run `make check-python` to check formatting, docstrings, and signature
annotations across the repository. Tests and their helpers follow the same
annotation rules. Test names can describe their cases without a docstring. The
`[tool.mypy]` section of `pyproject.toml` lists the modules checked by strict
mypy.

## Commits

Keep each commit buildable and include the checks that cover its change. Use
`type(scope): summary` with a lowercase imperative summary and no final period.
Aim for 50 characters in the header and stay within 72. Wrap the body at 72
columns and explain the reason for the change. Give `docs` and `chore` commits a
body when it adds context. Follow the header rules in `tools/check_history.py`.

Sign commits with SSH and add a
[DCO sign-off](https://developercertificate.org/) with `git commit -s`. Enable
the local message check with `git config core.hooksPath .githooks`. Run
`make check` and `make check-history` before pushing. The history check inspects
the message and presence of the SSH signature. The release workflow verifies
signatures against `.github/allowed_signers` before building the tagged commit.

For your first signed contribution or a key change, include your public signing
key and commit email for review. Add each approved key to
`.github/allowed_signers` on its own line as `email key-type public-key`. Keep
previous keys needed to verify earlier commits. GitHub controls who can push
release tags separately.

Keep `main` linear and preserve signatures when landing a pull request.
Configure GitHub to require signed commits and the Checks workflow on `main`.
Disable force pushes. The release workflow builds commits from `main`.

## Test a wheel

```sh
make release-check
```

The build writes both wheels, three example ZIPs, checksums and the pinned
dependency lists to `dist/`. It compares the ZIPs with a second build, installs
the wheels outside the checkout and runs the Chromium checks. Run
`make check-glibc` with Docker to test all three installs on AlmaLinux 9. The
full publication order is in the
[release checklist](docs/guides/release-checklist.md).

## Report a bug

Include the command or browser action, the smallest scene that reproduces the
bug, and the expected and actual result. Remove private media and local paths
from reports.

[Documentation](docs/index.md) · [Architecture](docs/architecture/overview.md) ·
[Release checklist](docs/guides/release-checklist.md)
