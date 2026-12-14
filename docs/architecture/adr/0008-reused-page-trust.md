# 0008: A reused page is trusted from its verified publication

## Context

[0004](0004-page-identity.md) identifies a page by what it draws, so a lyric
edit can rebuild just the affected pages. New captures depend on Pillow and the
render stack as well as on the scene. The same scene inputs alone give no
guarantee that a fresh compile would produce the same bytes.

## Decision

The page identity includes the renderer signature (Pillow, shaping libraries and
built-in font) and the engine identity. The publication pass checks every copied
page and capture against the recorded digests. The parent uses those checks to
admit a reused page without reproducing it.

## Consequences

- An engine, Pillow or shaping upgrade changes the producer identity and
  rebuilds every page.
- The digest chain links the inputs of a reused page to the bytes of its
  verified publication.
- A digest mismatch rules out reuse. The compiler rebuilds the affected page if
  it detects the mismatch during reuse. Publication rejects staged bytes that
  fail verification.
