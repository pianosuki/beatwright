"""Pinned, separately downloaded model files for the three supported languages."""

from __future__ import annotations

import os
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from beatwright.alignment.runtime import (
    Task,
    digest,
    exclusive,
    install_runtime,
    installed,
    interpreter,
    storage,
)
from beatwright.model import JsonObject


@dataclass(frozen=True)
class Asset:
    """A file supplied by a model publisher or derived locally."""

    name: str
    size: int
    sha256: str


MUSIC = "https://huggingface.co/mrfakename/w2v-bert-2.0-music-lyrics-ctc"
STEMS = "https://huggingface.co/csukuangfj/sherpa-onnx-spleeter-2stems"
ROMAJI = "https://github.com/Xiantaidu/RomajiASR"
ORIGINS = {
    "music": (
        "Music lyrics CTC",
        MUSIC,
        MUSIC + "/resolve/1be91455793f86de803ac0707303a0998e423ce1/",
    ),
    "sp": ("Spleeter 2 stems", STEMS, STEMS + "/resolve/7001ba316a615cacddb3f9ef3ec416661a277e26/"),
    "rom": ("RomajiASR", ROMAJI, ROMAJI + "/releases/download/v1.0.0/"),
}
LATIN = (
    Asset(
        "music/config.json",
        1863,
        "e6783eb91bda47dac26e32c7ed0abf8cbaf8d558b28fa3e85788030b76b11e55",
    ),
    Asset(
        "music/preprocessor_config.json",
        275,
        "8e6281aad64f97e40534135a59dcc5d33571efae376f2a25adf5551951897ab4",
    ),
    Asset(
        "music/vocab.json",
        12488,
        "2d9fa2ffb8a0b24ddc33cd30b6a7217dcda08a0a55115d50df9cd9ee23aae6ff",
    ),
    Asset(
        "music/model.safetensors",
        2325850852,
        "4293e75411c7fca47d553a0237fefe37694bf004253e9e4fe6fd7c84483d5b9d",
    ),
)
SEPARATION = (
    Asset(
        "sp/vocals.onnx",
        39318336,
        "bdc16ab6bf6117ddd4842c19e80e40e2be188fc555295064d424616b0224ac97",
    ),
    Asset(
        "sp/accompaniment.onnx",
        39318343,
        "671ace17acd3720674a2bc14de32ac6292453dec20d9eb0ba4255d4ad8e3d8c0",
    ),
)
ARCHIVE = Asset(
    "rom/model_onnx.zip",
    175792074,
    "8aa7e5c6f66cbe00018a33717531bd7f14e096fb6a7f0fcaf4e7c21623e62166",
)
JAPANESE = (
    Asset(
        "rom/phoneme_vocab.json",
        2176,
        "4e96b35f058685aa1ac63b1c9e1cc386fa75d85ede5d55997fbbac6e7ec932bb",
    ),
    Asset(
        "rom/logits.onnx",
        189312843,
        "eb051b6fc7841d8ce82e725f6e6edd917188a6842406d854651eb700cb6c365b",
    ),
)
LANGUAGES = ("en", "ja", "pt-BR")


def assets(language: str) -> tuple[Asset, ...]:
    """List required files after installation."""
    if language not in LANGUAGES:
        raise ValueError("Use en, ja or pt-BR for automatic timing.")
    if language == "ja":
        return JAPANESE + SEPARATION
    return LATIN + (SEPARATION if language == "en" else ())


def _present(root: Path, asset: Asset, *, verify: bool) -> bool:
    path = root / asset.name
    return (
        path.is_file()
        and path.stat().st_size == asset.size
        and (not verify or digest(path) == asset.sha256)
    )


def _missing(language: str, root: Path, *, verify: bool) -> list[Asset]:
    missing = []
    for asset in assets(language):
        if not _present(root, asset, verify=verify):
            if asset in JAPANESE:
                if ARCHIVE not in missing:
                    missing.append(ARCHIVE)
            else:
                missing.append(asset)
    return missing


def status(language: str, *, verify: bool = False) -> JsonObject:
    """Report setup requirements without starting the worker or making network requests."""
    root = storage()
    missing = _missing(language, root / "models", verify=verify)
    runtime = installed(root)
    keys = dict.fromkeys(a.name.split("/")[0] for a in assets(language))
    return {
        "language": language,
        "runtime_ready": runtime,
        "ready": runtime and not missing,
        "download_bytes": sum(a.size for a in missing),
        "missing": [a.name for a in missing],
        "sources": [{"name": ORIGINS[k][0], "url": ORIGINS[k][1]} for k in keys],
    }


def _copy(stream: BinaryIO, target: Path, asset: Asset, task: Task) -> None:
    total = 0
    with target.open("xb") as out:
        while chunk := stream.read(1024 * 1024):
            task.check()
            total += len(chunk)
            if total > asset.size:
                raise ValueError(f"Unexpected download size for {asset.name}.")
            out.write(chunk)
            if total % (32 * 1024 * 1024) == 0:
                task.report(f"{asset.name} · {total * 100 // asset.size}%")
    if total != asset.size or digest(target) != asset.sha256:
        raise ValueError(f"Checksum failed for {asset.name}. Retry setup.")


def _extract(source: Path, root: Path, temp: Path, task: Task) -> None:
    # The release returns token IDs. Keep the score for each possible token so
    # that the lyric search can compare alternative paths through the audio.
    with zipfile.ZipFile(source) as archive:
        for name in ("phoneme_vocab.json", "model.onnx"):
            (temp / name).write_bytes(archive.read(name))
    convert = """
import onnx
m=onnx.load("model.onnx",load_external_data=False)
if m.graph.node[-1].op_type!="ArgMax":
    raise ValueError("Expected a final ArgMax")
out=m.graph.node[-1].input[0]
del m.graph.node[-1]
del m.graph.output[0]
m.graph.node.append(onnx.helper.make_node("Cast",[out],["logits"],to=onnx.TensorProto.FLOAT))
m.graph.output.append(onnx.helper.make_tensor_value_info("logits",onnx.TensorProto.FLOAT,["batch_size","num_frames",161]))
onnx.save(m,"logits.onnx")
"""
    task.report("Preparing Japanese phoneme scores")
    code, _, _ = task.run([str(interpreter(root)), "-I", "-c", convert], temp)
    if code or any(digest(temp / Path(a.name).name) != a.sha256 for a in JAPANESE):
        raise ValueError("Could not verify the converted Japanese model. Retry setup.")
    for asset in JAPANESE:
        os.replace(temp / Path(asset.name).name, root / "models" / asset.name)


def _fetch(asset: Asset, root: Path, task: Task, source: Path | None) -> None:
    destination = root / "models" / asset.name
    destination.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=root) as folder:
        temp = Path(folder)
        path = temp / "download"
        task.report(f"Preparing {asset.name}")
        if source is not None:
            with (source / asset.name).open("rb") as handle:
                _copy(handle, path, asset, task)
        else:
            group, filename = asset.name.split("/")
            url = ORIGINS[group][2] + filename
            try:
                with urllib.request.urlopen(url, timeout=30) as response:
                    if not response.url.startswith("https://"):
                        raise ValueError("Model download requires HTTPS.")
                    _copy(response, path, asset, task)
            except urllib.error.URLError as error:
                raise ValueError(
                    f"Could not download {asset.name}. Check connectivity and retry setup."
                ) from error
        if asset == ARCHIVE:
            _extract(path, root, temp, task)
        else:
            os.replace(path, destination)


def prepare(
    language: str, *, source: Path | None = None, offline: bool = False, task: Task | None = None
) -> JsonObject:
    """Install the runtime and verified models after an explicit user request."""
    assets(language)
    root = storage()
    task = task or Task()
    with exclusive(root):
        task.report("Checking installed files")
        missing = _missing(language, root / "models", verify=True)
        if offline and missing and source is None:
            raise ValueError("Offline installation needs a local copy of the missing models.")
        install_runtime(root, task, offline=offline)
        for asset in missing:
            _fetch(asset, root, task, source)
        return status(language, verify=True)
