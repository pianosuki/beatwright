"""Publication identities and the verified producer relations they carry."""

from __future__ import annotations

import hashlib

from beatwright.model.scene import ImageAsset, ValidatedDrawScene

type SceneIdentity = tuple[str, str, str, str]
type ProducerRelation = tuple[*SceneIdentity, str, str, str, str]
type PngRelation = tuple[*SceneIdentity, str, ImageAsset]


def scene_identity(name: str, checked: ValidatedDrawScene) -> SceneIdentity:
    """Return the publication identity of one validated scene."""
    return (
        name,
        hashlib.sha256(checked.raw.encode("utf-8")).hexdigest(),
        checked.digest,
        checked.plan_sha256,
    )
