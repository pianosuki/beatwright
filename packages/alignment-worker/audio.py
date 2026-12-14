"""Bounded local audio decoding and access to cached vocal samples."""

import struct
import subprocess
from pathlib import Path

import numpy as np
from records import FRAME_SAMPLES, MAX_AUDIO_MS, SAMPLE_RATE, SAMPLES_PER_MS, AlignmentError

FFMPEG_TIMEOUT_SECONDS = 120
SEPARATION_RATE = 44_100
FLOAT_BYTES = 4
FFMPEG = (
    "ffmpeg",
    "-nostdin",
    "-hide_banner",
    "-loglevel",
    "error",
    "-max_alloc",
    str(256 * 1024**2),
    "-filter_threads",
    "1",
)


def ffmpeg(args: list[str], *, samples: bytes | None = None) -> bytes:
    """Run FFmpeg with bounded time and keep source diagnostics private."""
    try:
        return subprocess.run(
            [*FFMPEG, *args],
            input=samples,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=FFMPEG_TIMEOUT_SECONDS,
            check=True,
        ).stdout
    except FileNotFoundError:
        raise AlignmentError("Install FFmpeg and make it available on PATH") from None
    except subprocess.TimeoutExpired:
        raise AlignmentError(
            "Audio processing timed out. Try a shorter local audio file."
        ) from None
    except subprocess.CalledProcessError:
        raise AlignmentError(
            "FFmpeg could not process the audio. Try a local WAV or FLAC."
        ) from None


def decode(path: Path, rate: int = SAMPLE_RATE, channels: int = 1) -> np.ndarray:
    """Decode local audio as interleaved float PCM, up to eight minutes."""
    capacity = MAX_AUDIO_MS * rate // 1000 * channels * FLOAT_BYTES
    data = ffmpeg(
        [
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            "aac,aiff,flac,matroska,webm,mov,mp3,ogg,wav",
            "-threads",
            "2",
            "-i",
            str(path),
            "-vn",
            "-sn",
            "-dn",
            "-ar",
            str(rate),
            "-ac",
            str(channels),
            "-t",
            f"{(MAX_AUDIO_MS + 1) / 1000:.3f}",
            "-fs",
            str(capacity + channels * FLOAT_BYTES),
            "-f",
            "f32le",
            "pipe:1",
        ]
    )
    if len(data) > capacity:
        raise AlignmentError("Use a recording no longer than eight minutes")
    if not data or len(data) % (channels * FLOAT_BYTES):
        raise AlignmentError("Supply a recording with a readable audio stream")
    wave = np.frombuffer(data, dtype="<f4")
    if not np.isfinite(wave).all():
        raise AlignmentError("The recording contains invalid audio samples")
    return wave


def resample_vocals(wave: np.ndarray, target: Path) -> None:
    """Resample a mono vocal estimate to 16 kHz and write a float WAV."""
    ffmpeg(
        [
            "-n",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "f32le",
            "-ar",
            str(SEPARATION_RATE),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            "-ar",
            str(SAMPLE_RATE),
            "-c:a",
            "pcm_f32le",
            "-f",
            "wav",
            str(target),
        ],
        samples=wave.tobytes(),
    )


def vocal_slice(path: Path, start_ms: int, end_ms: int | None, frames: int) -> np.ndarray:
    """Read a sample-accurate slice of the aligner's mono 16 kHz float WAV."""
    try:
        with path.open("rb") as stream:
            header = stream.read(12)
            if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
                raise AlignmentError("Regenerate the invalid cached vocal WAV")
            size = struct.unpack_from("<I", header, 4)[0] + 8
            if size != path.stat().st_size:
                raise AlignmentError("Regenerate the truncated cached vocal WAV")
            format_ok = False
            while len(chunk := stream.read(8)) == 8:
                kind, length = struct.unpack("<4sI", chunk)
                offset = stream.tell()
                following = offset + length + length % 2
                if following > size:
                    break
                if kind == b"fmt " and length >= 16:
                    format_ok = struct.unpack("<HHIIHH", stream.read(16)) == (
                        3,
                        1,
                        SAMPLE_RATE,
                        SAMPLE_RATE * FLOAT_BYTES,
                        FLOAT_BYTES,
                        32,
                    )
                if kind == b"data" and format_ok:
                    samples = length // FLOAT_BYTES
                    if (
                        length % FLOAT_BYTES
                        or abs(samples - frames * FRAME_SAMPLES) >= 2 * FRAME_SAMPLES
                    ):
                        raise AlignmentError(
                            "Regenerate the features. Vocal and logit durations disagree."
                        )
                    start = start_ms * SAMPLES_PER_MS
                    end = samples if end_ms is None else end_ms * SAMPLES_PER_MS
                    if end > samples:
                        raise AlignmentError("Choose a range within the cached vocal audio")
                    stream.seek(offset + start * FLOAT_BYTES)
                    count = end - start
                    wave = np.frombuffer(stream.read(count * FLOAT_BYTES), dtype="<f4")
                    if wave.size != count or not np.isfinite(wave).all():
                        raise AlignmentError("Regenerate the invalid cached vocal samples")
                    return wave
                stream.seek(following)
    except OSError:
        raise AlignmentError(
            "The cached voice.wav could not be read. Regenerate the features."
        ) from None
    raise AlignmentError("Regenerate voice.wav as the worker's mono 16 kHz float WAV")
