"""One-shot JSON worker for CPU lyric alignment."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import BinaryIO, TextIO

    from records import Proposal

MAX_REQUEST_BYTES = 128 * 1024
AUDIO_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


def _read_request(stream: BinaryIO) -> dict[str, object]:
    from records import AlignmentError

    def unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        values = dict(pairs)
        if len(values) != len(pairs):
            raise AlignmentError("Use each JSON field once")
        return values

    def invalid_constant(_: str) -> None:
        raise AlignmentError("Use finite JSON values")

    data = stream.read(MAX_REQUEST_BYTES + 1)
    if len(data) > MAX_REQUEST_BYTES:
        raise AlignmentError("Use a JSON request under 128 KiB")
    try:
        request = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=unique_keys,
            parse_constant=invalid_constant,
        )
    except AlignmentError:
        raise
    except (ValueError, RecursionError) as error:
        raise AlignmentError("Supply one UTF-8 JSON object on stdin") from error
    if not isinstance(request, dict):
        raise AlignmentError("Supply one UTF-8 JSON object on stdin")
    return request


def _path(value: object, field: str) -> Path:
    from records import AlignmentError

    if not isinstance(value, str) or "\x00" in value:
        raise AlignmentError(f"Supply an absolute {field} path")
    path = Path(value)
    if not path.is_absolute():
        raise AlignmentError(f"Supply an absolute {field} path")
    return path


def _integer(value: object, field: str) -> int:
    from records import AlignmentError

    if type(value) is not int:
        raise AlignmentError(f"Supply {field} as an integer number of milliseconds")
    return value


def _boolean(value: object, field: str) -> bool:
    from records import AlignmentError

    if not isinstance(value, bool):
        raise AlignmentError(f"Supply {field} as a boolean")
    return value


def _dispatch(
    request: dict[str, object],
    model_root: Path,
    diagnostics: TextIO,
) -> Proposal | dict[str, object]:
    from records import MAX_AUDIO_MS, MAX_TEXT, AlignmentError

    action = request.get("action")
    if action not in ("features", "predict", "passage"):
        raise AlignmentError("Choose the features, predict, or passage action")
    language = request.get("language")
    if not isinstance(language, str) or language not in ("ja", "en", "pt-BR"):
        raise AlignmentError("Choose language ja, en, or pt-BR")
    digest = request.get("audio_sha256")
    if not isinstance(digest, str) or not AUDIO_SHA256.fullmatch(digest):
        raise AlignmentError("Supply a 64-digit hexadecimal audio_sha256")
    audio = _path(request.get("audio"), "audio")
    cache = _path(request.get("cache"), "cache")
    if not audio.is_file():
        raise AlignmentError("Supply the absolute path to an existing audio file")
    if not cache.is_dir():
        raise AlignmentError("Supply the absolute path to an existing feature directory")
    if action == "features":
        if next(cache.iterdir(), None) is not None:
            raise AlignmentError("Supply an empty feature output directory")
        from acoustic_models import bert_features, romaji_features, separate

        print("Extracting acoustic features", file=diagnostics, flush=True)
        extract = romaji_features if language == "ja" else bert_features
        if language in ("en", "ja"):
            separate(audio, model_root, cache / "voice.wav", diagnostics)
        extract(audio, cache, model_root, diagnostics)
        return {}
    if action == "predict":
        text = request.get("text")
        if not isinstance(text, str):
            raise AlignmentError("Supply the full lyric sheet as text")
        text = text.removeprefix("\ufeff")
        if not text.strip() or len(text) > MAX_TEXT:
            raise AlignmentError("Supply a nonempty lyric sheet of at most 5000 characters")
        if any(
            (ord(char) < 32 and char not in "\t\n\r") or 0xD800 <= ord(char) <= 0xDFFF
            for char in text
        ):
            raise AlignmentError("Remove invalid control characters from the lyric sheet")
        duration = _integer(request.get("duration_ms"), "duration_ms")
        if not 0 < duration <= MAX_AUDIO_MS:
            raise AlignmentError(
                "Supply an audio duration greater than zero and at most eight minutes"
            )
        sustains = _boolean(request.get("sustains"), "sustains")
        recover = _boolean(request.get("recover"), "recover")
        if language == "pt-BR" and sustains:
            raise AlignmentError("Use word timing for Brazilian Portuguese")
        if language == "ja" and (sustains or recover):
            raise AlignmentError(
                "Set sustains and recover to false for Japanese. Vocal endings and marked outro loops are automatic."
            )
        from song import predict

        print("Aligning the lyric sheet", file=diagnostics, flush=True)
        return predict(
            model_root,
            cache,
            language,
            digest,
            text,
            duration,
            sustains=sustains,
            recover=recover,
        )

    from passage import realign, validate_lines

    start = _integer(request.get("start_ms"), "start_ms")
    end = _integer(request.get("end_ms"), "end_ms")
    rows = validate_lines(request.get("lines"), start, end)
    print("Aligning the selected passage", file=diagnostics, flush=True)
    return realign(model_root, cache, language, digest, rows, start, end)


def _run(output: TextIO, diagnostics: TextIO) -> int:
    from records import AlignmentError

    code = 0
    try:
        result = _dispatch(_read_request(sys.stdin.buffer), Path.cwd(), diagnostics)
        payload = json.dumps(result, ensure_ascii=True, allow_nan=False)
    except AlignmentError as error:
        payload = json.dumps({"error": str(error)})
        code = 1
    except ImportError:
        payload = json.dumps({"error": "Check the installed alignment worker dependencies"})
        code = 1
    except OSError:
        payload = json.dumps(
            {"error": "Check that the recording, models, and feature directory are accessible"}
        )
        code = 1
    except Exception as error:
        print(f"Alignment worker failed ({type(error).__name__})", file=diagnostics)
        payload = json.dumps(
            {
                "error": "Alignment failed. Check the installed models and try regenerating the acoustic features."
            }
        )
        code = 1
    print(payload, file=output, flush=True)
    return code


def main() -> int:
    """Run exactly one worker request with a dedicated result stream."""
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", OPENBLAS_NUM_THREADS="1")
    # Libraries can log from native code, so reserve the inherited streams at
    # descriptor level and emit only worker-generated messages through them.
    with (
        os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8") as output,
        os.fdopen(os.dup(sys.stderr.fileno()), "w", encoding="utf-8") as diagnostics,
        open(os.devnull, "wb") as quiet,
    ):
        os.dup2(quiet.fileno(), sys.stdout.fileno())
        os.dup2(quiet.fileno(), sys.stderr.fileno())
        return _run(output, diagnostics)


if __name__ == "__main__":
    raise SystemExit(main())
