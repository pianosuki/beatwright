# beatwright-engine

Beatwright's platform wheel contains the verified native evaluator, the Wasm
kernel, the timeline raster worker and their license notices.

Install it alongside the core package with pip.

```sh
pip install "beatwright[engine]"
```

The core `beatwright` wheel is pure Python and installs without this package for
authoring, project inspection and validation. Rendering, preview and export need
the engine. Run `beatwright doctor` to check whether it is available.

In the Beatwright repository, `tools/build_release.py` stages the compiled
bundle beside the extension before Maturin packages it. Installation requires
the built wheel.
