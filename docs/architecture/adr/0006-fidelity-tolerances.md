# 0006: Authors set limits on osu! motion simplification

## Context

osu! supports a subset of scene operations. Simplifying motion or dropping
commands changes the result, so the adapter needs an authored allowance.

## Decision

`Fidelity` sets the error allowed when simplifying an image or text drawable.
The defaults are 1.15 logical pixels for motion and 0.002 for opacity. Anchors
preserve specific instants. Locked records keep every command.

Translation, scale and rotation can all move the same corner. By default,
`motion_budget="combined"` divides the pixel allowance among the moving tracks.
With `motion_budget="per_track"`, each track gets its own allowance, so the
corner can move farther than the specified tolerance.

## Consequences

- The Empress uses per-track tolerances of 0.4 pixels for hero sprites, 1.15 for
  general motion and 2.0 for particles. These are choices for that storyboard.
- Locked records can exceed the asset budget. The plan reports expected costs,
  and `estimate` checks a supplied budget against a disposable export.
- A scene can preview and export to video even if the osu! adapter refuses it.
  The plan names the unsupported operation.
