.PHONY: dev web native wheel audit lint format test test-unit test-integration test-slow coverage check check-python check-docs check-names check-version check-front check-rust check-browser check-history check-assets example-archive release-check check-glibc docs site agent-eval conformance bench extended check-alignment

PYTHON = 3.15.2
UV_RUN = uv run --no-sync
ENGINE = $(CURDIR)/src/beatwright/engine/bundle.json
PYTEST ?= $(UV_RUN) pytest
PYTEST_ENGINE = BEATWRIGHT_ENGINE_BUNDLE="$(ENGINE)" $(PYTEST)
RUST_PACKAGES = -p beatwright-evaluator -p beatwright-native -p beatwright-timeline-raster
BROWSER_TESTS = tools/check-shared-scene.mjs tools/check-reference-paint-boundary.mjs

web:
	npm ci
	npm run build

dev: web
	uv sync --locked --python $(PYTHON)
	$(UV_RUN) python tools/build_native.py

native:
	uv run --no-project --python $(PYTHON) python tools/build_native.py

wheel:
	$(UV_RUN) python tools/build_release.py $(REPRODUCE)

lint:
	$(UV_RUN) ruff check .

format:
	$(UV_RUN) ruff format .
	node_modules/.bin/prettier --write web src/beatwright/preview/web/preview.css src/beatwright/preview/web/preview.html src/beatwright/lyrics/web/lyrics.css src/beatwright/lyrics/web/lyrics.html tools/*.cjs tools/*.mjs package.json tsconfig*.json

test:
	BEATWRIGHT_ENGINE_BUNDLE="$(ENGINE)" $(UV_RUN) python -c 'from beatwright.runtime.engine import native_module; native_module()'
	$(PYTEST_ENGINE) -m "not slow"

test-unit:
	BEATWRIGHT_ENGINE_BUNDLE="$(ENGINE)" $(UV_RUN) python -c 'from beatwright.runtime.engine import native_module; native_module()'
	$(PYTEST_ENGINE) -m "not slow and not integration"

test-integration:
	BEATWRIGHT_ENGINE_BUNDLE="$(ENGINE)" $(UV_RUN) python -c 'from beatwright.runtime.engine import native_module; native_module()'
	$(PYTEST_ENGINE) -m "integration and not slow"

test-slow:
	BEATWRIGHT_ENGINE_BUNDLE="$(ENGINE)" $(UV_RUN) python -c 'from beatwright.runtime.engine import native_module; native_module()'
	$(PYTEST_ENGINE) -m slow

coverage:
	BEATWRIGHT_ENGINE_BUNDLE="$(ENGINE)" $(UV_RUN) python -c 'from beatwright.runtime.engine import native_module; native_module()'
	BEATWRIGHT_ENGINE_BUNDLE="$(ENGINE)" $(UV_RUN) coverage run --branch --source=beatwright -m pytest -q -m "not slow"
	$(UV_RUN) coverage report --skip-covered

check-front:
	npm run build
	node_modules/.bin/tsc -p tsconfig.shared.json
	node_modules/.bin/prettier --check web src/beatwright/web/*.css src/beatwright/preview/web/preview.css src/beatwright/preview/web/preview.html src/beatwright/lyrics/web/lyrics.css src/beatwright/lyrics/web/lyrics.html src/beatwright/preview/web/owned-client.mjs src/beatwright/preview/web/shared-scene.js tools/*.cjs tools/*.mjs package.json tsconfig*.json
	node --test $(BROWSER_TESTS)
	node tools/check-playback-format.mjs

check-alignment:
	cd packages/alignment-worker && uv run --no-project --python 3.12 --with numpy==2.5.5 --with sudachipy==0.7.0 --with sudachidict-small==20261015 python -m unittest discover -s tests

check-rust:
	cargo fmt $(RUST_PACKAGES) --check
	PYO3_PYTHON="$(CURDIR)/.venv/bin/python" cargo clippy --workspace --all-targets --locked
	PYO3_PYTHON="$(CURDIR)/.venv/bin/python" cargo test --workspace --locked

check-browser:
	npm run build
	node tools/check-code-preview.cjs
	node tools/check-lyrics-editor.cjs

check-names:
	$(UV_RUN) python tools/check_names.py

check-version:
	$(UV_RUN) python tools/check_version.py

check-history:
	uv run --no-project --python $(PYTHON) python tools/check_history.py $(HISTORY_FLAGS)

check-python: lint check-names check-version
	$(UV_RUN) ruff format --check .
	$(UV_RUN) python tools/check_python_signatures.py
	$(UV_RUN) python tools/check_typing_scope.py
	$(UV_RUN) python tools/check_imports.py
	$(UV_RUN) python tools/check_example_api.py
	$(UV_RUN) mypy
	for file in examples/*/*.py; do $(UV_RUN) mypy --strict --follow-imports=silent "$$file" || exit; done
	MYPYPATH=examples/edge-of-the-world $(UV_RUN) mypy --strict --follow-imports=silent examples/edge-of-the-world/film examples/edge-of-the-world/storyboard
	cd examples/the-empress/template && $(UV_RUN) mypy --strict --follow-imports=silent --explicit-package-bases scenes

check: check-python check-docs
	$(MAKE) test check-rust check-front check-assets agent-eval

extended: test-slow conformance bench

conformance:
	cargo build --locked -p beatwright-evaluator
	d=$$(mktemp -d) && $(UV_RUN) python tools/check_shared_evaluator.py --output "$$d/run" --binary target/debug/beatwright-evaluator && rm -rf "$$d"

bench:
	$(UV_RUN) python tools/bench.py

docs:
	$(UV_RUN) python tools/build_docs.py

agent-eval:
	BEATWRIGHT_ENGINE_BUNDLE="$(ENGINE)" $(UV_RUN) python tools/agent_eval.py

site:
	uv run --group docs mkdocs build --strict

check-docs:
	$(UV_RUN) python tools/build_docs.py --check
	$(UV_RUN) python tools/check_docs.py
	$(UV_RUN) mdformat --check docs README.md AGENTS.md CONTRIBUTING.md SECURITY.md CHANGELOG.md examples

audit:
	cargo audit
	mkdir -p build
	uv export --locked --no-dev --extra editor --extra alignment --no-emit-project --no-emit-local --no-hashes --output-file build/audit.txt
	uvx --python $(PYTHON) pip-audit --no-deps --disable-pip -r build/audit.txt

check-assets:
	$(UV_RUN) python tools/check_release_assets.py

EXAMPLE_ARCHIVES ?=
EXAMPLE_OUTPUT ?= dist

example-archive:
	$(UV_RUN) python tools/build_example_archive.py --output "$(EXAMPLE_OUTPUT)" $(foreach example,$(EXAMPLE_ARCHIVES),--example $(example))

CORE_WHEEL = $(filter-out %engine%,$(wildcard dist/beatwright-*.whl))
ENGINE_WHEEL = $(wildcard dist/beatwright_engine-*.whl)

release-check: wheel example-archive
	$(UV_RUN) python tools/release_artifacts.py
	$(UV_RUN) python tools/smoke_wheel.py "$(CORE_WHEEL)"
	$(UV_RUN) python tools/smoke_wheel.py "$(CORE_WHEEL)" --engine "$(ENGINE_WHEEL)" --browser


check-glibc:
	bash tools/check_glibc.sh
