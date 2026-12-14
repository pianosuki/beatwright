# Architecture decision records

Each record covers one decision, its context and its consequences. To change a
decision, write a new record that names the number it supersedes.

| Record                               | Decision                                                    |
| ------------------------------------ | ----------------------------------------------------------- |
| [0001](0001-read-only-preview.md)    | The preview is read-only                                    |
| [0002](0002-revision-history.md)     | History is a bounded record diff                            |
| [0003](0003-image-only-timelines.md) | Sprite timelines store images and rasterized text           |
| [0004](0004-page-identity.md)        | A page is identified by what it draws                       |
| [0005](0005-playback-track.md)       | Preview plays a paged vector track                          |
| [0006](0006-fidelity-tolerances.md)  | Authors set limits on osu! motion simplification            |
| [0007](0007-timeline-wins.md)        | A registered timeline takes priority                        |
| [0008](0008-reused-page-trust.md)    | Verify copied pages before trusting their contents          |
| [0009](0009-connected-paths.md)      | Connected paths use a separate timeline format              |
| [0010](0010-automatic-timing.md)     | The worker estimates timing and Beatwright applies the grid |
