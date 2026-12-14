"""CPU acoustic inference and feature file I/O."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

import numpy as np
from audio import SEPARATION_RATE, decode, resample_vocals
from records import FRAME_MS, FRAME_SAMPLES, MAX_AUDIO_MS, SAMPLE_RATE, AlignmentError, Vocab

if TYPE_CHECKING:
    import onnxruntime as ort


def load_vocab(model_root: Path, japanese: bool) -> Vocab:
    """Read the language model's label indices."""
    path = model_root / ("rom/phoneme_vocab.json" if japanese else "music/vocab.json")
    message = f"Check that the installed alignment model includes a valid {path.name}"
    try:
        vocab = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AlignmentError(message) from error
    if (
        not isinstance(vocab, dict)
        or any(type(value) is not int for value in vocab.values())
        or sorted(vocab.values()) != list(range(len(vocab)))
        or vocab.get("<blank>") != 0
        or (not japanese and not vocab.get("|"))
    ):
        raise AlignmentError(message)
    return vocab


def load_logits(path: Path, channels: int) -> np.ndarray:
    """Open a feature array for read-only slicing."""
    try:
        logits = np.load(path, mmap_mode="r", allow_pickle=False)
    except (OSError, ValueError, EOFError) as error:
        raise AlignmentError(
            f"Regenerate the acoustic features. Could not read {path.name}."
        ) from error
    if not (
        isinstance(logits, np.ndarray)
        and logits.ndim == 2
        and 0 < len(logits) <= MAX_AUDIO_MS // FRAME_MS
        and logits.shape[1] == channels
        and logits.dtype == np.dtype("float32")
    ):
        raise AlignmentError(f"Regenerate the acoustic features. Invalid array in {path.name}.")
    return logits


def cpu_session(path: Path) -> ort.InferenceSession:
    """Limit parallelism and release scratch memory between ONNX sessions."""
    import onnxruntime as ort

    if not path.is_file():
        raise AlignmentError(f"Check the installed alignment models. Missing {path.name}.")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.enable_cpu_mem_arena = False
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _report(diagnostics: TextIO, stage: str, done: int, total: int) -> None:
    print(f"progress {stage} {done * 100 // total}", file=diagnostics, flush=True)


def separate(audio: Path, model_root: Path, target: Path, diagnostics: TextIO) -> None:
    """Estimate mono vocals with the two Spleeter stems and a soft mask."""
    _report(diagnostics, "voice", 0, 1)
    wave = decode(audio, SEPARATION_RATE, 2).reshape(-1, 2)
    vocals = cpu_session(model_root / "sp/vocals.onnx")
    accompaniment = cpu_session(model_root / "sp/accompaniment.onnx")
    count = len(wave)
    block = 512 * 1024
    wave = np.pad(wave, ((2048, 2048 + block), (0, 0)))
    output = np.zeros(len(wave), "float32")
    window = np.hanning(4097)[:-1].astype("float32")
    blocks = range(0, count + 2048, block)
    for i, start in enumerate(blocks, 1):
        segment = wave[start : start + 511 * 1024 + 4096]
        frames = np.lib.stride_tricks.sliding_window_view(segment, 4096, axis=0)[::1024]
        spectrum = np.fft.rfft(frames.transpose(1, 0, 2) * window)[:, :, :1024]
        batch = np.ascontiguousarray(np.abs(spectrum)[:, None], dtype="float32")
        vocal_power = vocals.run(None, {"x": batch})[0][:, 0] ** 2
        backing_power = accompaniment.run(None, {"x": batch})[0][:, 0] ** 2
        mask = (vocal_power + 5e-11) / (vocal_power + backing_power + 1e-10)
        reconstructed = np.fft.irfft((spectrum * mask).mean(axis=0), n=4096) * window / 1.5
        for index, frame in enumerate(reconstructed):
            offset = start + index * 1024
            output[offset : offset + 4096] += frame
        _report(diagnostics, "voice", i, len(blocks))
    resample_vocals(output[2048 : 2048 + count], target)


def chunks(wave: np.ndarray, seconds: int) -> list[tuple[np.ndarray, slice]]:
    """Add one second of context to each side, then select the central logits."""
    step = SAMPLE_RATE * seconds
    result = []
    for offset in range(0, len(wave), step):
        left = max(0, offset - SAMPLE_RATE)
        audio = wave[left : offset + step + SAMPLE_RATE]
        if len(audio) < 400:
            raise AlignmentError("The recording is shorter than one acoustic frame")
        first = (offset - left) // FRAME_SAMPLES
        result.append((audio, slice(first, first + step // FRAME_SAMPLES)))
    return result


def save_logits(path: Path, outputs: list[np.ndarray]) -> None:
    """Save only finite scores. Each row represents one 20 ms frame."""
    logits = np.vstack(outputs)
    if not len(logits):
        raise AlignmentError("The recording is shorter than one acoustic frame")
    if not np.isfinite(logits).all():
        raise AlignmentError(
            "The acoustic model produced invalid values. Check the recording and model."
        )
    np.save(path, logits, allow_pickle=False)


def romaji_features(audio: Path, cache: Path, model_root: Path, diagnostics: TextIO) -> None:
    """Score the Japanese phonemes in the vocal track and the original mix."""
    voice = cache / "voice.wav"
    session = cpu_session(model_root / "rom/logits.onnx")
    for source, filename in ((voice, "rom.npy"), (audio, "mix.npy")):
        outputs = []
        stage = "phonemes" if source == voice else "mix"
        slices = chunks(decode(source), 14)
        for i, (samples, center) in enumerate(slices, 1):
            prediction = session.run(None, {"input_values": samples[None]})[0][0]
            outputs.append(prediction[center])
            _report(diagnostics, stage, i, len(slices))
        save_logits(cache / filename, outputs)


def bert_features(audio: Path, cache: Path, model_root: Path, diagnostics: TextIO) -> None:
    """Write the quantized w2v-BERT acoustic scores for the full mix."""
    _report(diagnostics, "mix", 0, 1)
    import torch
    from relative_attention import patch
    from transformers import SeamlessM4TFeatureExtractor, Wav2Vec2BertForCTC

    wave = decode(audio).copy()
    slices = chunks(wave, 9)
    model_path = model_root / "music"
    if not all(
        (model_path / filename).is_file()
        for filename in ("model.safetensors", "config.json", "preprocessor_config.json")
    ):
        raise AlignmentError(
            "Check the installed English and Portuguese alignment models in music/"
        )
    torch.set_num_threads(3)
    torch.set_num_interop_threads(1)
    extractor = SeamlessM4TFeatureExtractor.from_pretrained(model_path, local_files_only=True)
    model = Wav2Vec2BertForCTC.from_pretrained(
        model_path,
        local_files_only=True,
        use_safetensors=True,
    ).eval()
    torch.ao.quantization.quantize_dynamic(
        model,
        {torch.nn.Linear},
        dtype=torch.qint8,
        inplace=True,
    )
    patch(model)
    outputs = []
    with torch.inference_mode():
        for i, (samples, center) in enumerate(slices, 1):
            features = extractor(samples, sampling_rate=SAMPLE_RATE, return_tensors="pt")
            outputs.append(model(**features).logits[0].numpy()[center])
            _report(diagnostics, "mix", i, len(slices))
    save_logits(cache / "bert8.npy", outputs)
