# Audition in osu!

Audition a delivered storyboard in osu! using a separate working copy of the
mapset. Keep the original mapset and export intact.

## Prepare the test folder

Extract the mapset into a fresh folder with the difficulty files, audio,
background and hitsounds. Use a copy with no previous storyboard or conflicting
sprites. Preserve every path inside `sb/`.

| Project                                                             | Export directory                     | Copy into the test folder         |
| ------------------------------------------------------------------- | ------------------------------------ | --------------------------------- |
| [Edge of the World](../../examples/edge-of-the-world/storyboard.md) | `package/` in the chosen output      | The named `.osb` and all of `sb/` |
| [The Empress](../../examples/the-empress/README.md#export)          | `build/osu/` in the prepared project | `beatwright.osb` and all of `sb/` |

Name the storyboard in the test folder `Artist - Title (Mapper).osb` using the
mapset's metadata. Edge of the World already exports that name. Rename the copy
of `beatwright.osb` for The Empress. Keep the original export directory and its
manifest for Beatwright's comparison tools.

## Check playback

1. Open the test copy in osu!, enable storyboards and turn down background dim
   and effects volume. See
   [Visual settings](https://osu.ppy.sh/wiki/en/Client/Interface/Visual_settings).
   Watch the intro, transitions and ending at 1×. For Edge of the World, check
   the bridge at 1:52.627 and the city at 2:05.330. For The Empress, check the
   first line at 0:42.643 and the transition at 3:22.643. Check beat alignment,
   layer order, opacity, color and clipping against the reference playback. Seek
   back and retry transitions.
1. Watch one full playthrough with normal dim. Check for missing sprites and
   stalls. Check framing at 16:9 and 4:3 if both aspect ratios are in scope.
1. Record the client build, archive SHA-256, settings and any failing
   timestamps. Keep the audition archive and its media out of release assets.
