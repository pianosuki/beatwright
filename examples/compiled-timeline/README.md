# Compiled timeline

[timeline.py](timeline.py) defines a square that fades in and out over two
seconds. From the repository root, run the script with Python and Beatwright
installed. Choose a new project directory. The script generates the PNG,
compiles the timeline and samples two frames.

```sh
python examples/compiled-timeline/run.py timeline-demo
```

```text
250 ms  opacity 0.5
1000 ms  opacity 1.0
```

[run.py](run.py) opens the timeline once and reuses the reader. See
[Build from Python](../../docs/guides/python-builds.md) to export the result.

## Run the same steps with the CLI

Run these commands from the repository root. They create a separate project, so
you can follow them after running the Python example.

```sh
beatwright init timeline-cli
cp examples/compiled-timeline/timeline.py timeline-cli/scenes/timeline.py
python -c 'from PIL import Image; Image.new("RGBA", (128, 128), "orange").save("timeline-cli/square.png")'
beatwright import art timeline-cli square timeline-cli/square.png --revision current
beatwright project timeline timeline-cli scenes.timeline --revision current
beatwright timeline compile timeline-cli --revision current
beatwright timeline frame timeline-cli/timeline 250 --json
beatwright timeline frame timeline-cli/timeline 1000 --json
```

The compiler writes one page with one drawable. In the sampled JSON,
`data.drawables[0].opacity` is `0.5` at 250 ms and `1.0` at 1000 ms.

## Slow down the fade

In `timeline-cli/scenes/timeline.py`, change `at_ms(500)` to `at_ms(1000)`.
Recompile the existing project and sample the same two frames.

```sh
beatwright timeline compile timeline-cli --revision current
beatwright timeline frame timeline-cli/timeline 250 --json
beatwright timeline frame timeline-cli/timeline 1000 --json
```

At 250 ms the square now has opacity `0.25`. It still reaches `1.0` at 1000 ms
and starts fading out at 1500 ms.
