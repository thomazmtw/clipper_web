"""Optional local translation and Indic-Speak dubbing for generated clips."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import ollama_client

MODEL_REPO = "bodhan-ai/indic-speak"
SAMPLE_RATE = 24_000

LANGUAGES: Dict[str, Dict[str, str]] = {
    "en": {"name": "English", "speaker": "Amit", "tier": "production"},
    "hi": {"name": "Hindi", "speaker": "Kavya", "tier": "production"},
    "bn": {"name": "Bengali", "speaker": "Ishita", "tier": "production"},
    "mr": {"name": "Marathi", "speaker": "Anagha", "tier": "production"},
    "te": {"name": "Telugu", "speaker": "Sravani", "tier": "production"},
    "ta": {"name": "Tamil", "speaker": "Anitha", "tier": "production"},
    "gu": {"name": "Gujarati", "speaker": "Dhara", "tier": "production"},
    "kn": {"name": "Kannada", "speaker": "Deepika", "tier": "production"},
    "ml": {"name": "Malayalam", "speaker": "Lakshmi", "tier": "production"},
    "or": {"name": "Odia", "speaker": "Itishree", "tier": "production"},
    "pa": {"name": "Punjabi", "speaker": "Kaur", "tier": "production"},
    "as": {"name": "Assamese", "speaker": "Prastuti", "tier": "production"},
    "ur": {"name": "Urdu", "speaker": "Saba", "tier": "production"},
    "brx": {"name": "Bodo", "speaker": "Sansuma", "tier": "preview"},
    "doi": {"name": "Dogri", "speaker": "Preeti", "tier": "preview"},
    "kok": {"name": "Konkani", "speaker": "Anjali", "tier": "preview"},
    "ks": {"name": "Kashmiri", "speaker": "Ishfaq", "tier": "preview"},
    "mai": {"name": "Maithili", "speaker": "Vaidehi", "tier": "preview"},
    "ne": {"name": "Nepali", "speaker": "Srijana", "tier": "preview"},
    "mni": {"name": "Manipuri", "speaker": "Thoibi", "tier": "preview"},
    "sa": {"name": "Sanskrit", "speaker": "Aryaman", "tier": "preview"},
    "sat": {"name": "Santali", "speaker": "Phulmani", "tier": "preview"},
    "sd": {"name": "Sindhi", "speaker": "Moomal", "tier": "preview"},
}

_TTS_ENGINE: Any = None
_TTS_LOCK = threading.Lock()


def validate_language(value: str) -> Optional[str]:
    language = str(value or "off").strip().lower()
    if language == "off":
        return None
    if language not in LANGUAGES:
        raise ValueError("Choose a supported voiceover language or keep original audio.")
    return language


def translate_segments(
    entries: List[Dict[str, Any]],
    target_language: str,
    model: str,
) -> List[Dict[str, Any]]:
    language = validate_language(target_language)
    if language is None:
        raise ValueError("A target language is required for translation.")

    source_texts = [str(entry.get("text", "")).strip() for entry in entries]
    if not source_texts or any(not text for text in source_texts):
        raise ValueError("Voiceover requires non-empty transcript segments.")

    language_name = LANGUAGES[language]["name"]
    schema = {
        "type": "object",
        "properties": {
            "translations": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["translations"],
    }
    translated, error = ollama_client.generate_chat_json(
        model=model,
        messages=[{
            "role": "user",
            "content": (
                f"Translate each text segment into {language_name}. Keep the original meaning, "
                "names, and numbers. Preserve the order and return exactly one translation "
                "for each input item.\n"
                f"Input segments: {source_texts!r}"
            ),
        }],
        schema=schema,
        temperature=0.1,
        system_prompt=(
            "You are a professional audiovisual translator. Return only a JSON object "
            'with a "translations" array of strings, one per input segment. Do not combine, '
            "omit, or add segments."
        ),
    )
    if error:
        raise RuntimeError(f"Ollama translation failed: {error}")
    if not isinstance(translated, dict):
        raise RuntimeError("Ollama returned no valid translation object.")

    translations = translated.get("translations")
    if (
        not isinstance(translations, list)
        or len(translations) != len(entries)
        or any(not isinstance(text, str) or not text.strip() for text in translations)
    ):
        raise RuntimeError(
            "Ollama returned an invalid translation list; expected one non-empty string "
            "per transcript segment."
        )

    return [
        {**entry, "text": text.strip()}
        for entry, text in zip(entries, translations)
    ]


def _load_tts_engine(log_fn: Callable[[str], None]) -> Any:
    global _TTS_ENGINE
    with _TTS_LOCK:
        if _TTS_ENGINE is not None:
            return _TTS_ENGINE

        log_fn("Loading Indic-Speak locally; first use downloads about 6.6 GB...")
        try:
            from huggingface_hub import snapshot_download
        except ImportError as exc:
            raise RuntimeError(
                "Indic-Speak dependencies are missing. Install the optional packages "
                "from requirements-voiceover.txt and restart the app."
            ) from exc

        try:
            model_dir = Path(snapshot_download(repo_id=MODEL_REPO))
        except Exception as exc:
            raise RuntimeError(
                f"Could not access {MODEL_REPO}. Accept its model terms on Hugging Face "
                "and sign in with `hf auth login` before enabling a voiceover. "
                f"Details: {exc}"
            ) from exc

        inference_file = model_dir / "inference.py"
        if not inference_file.is_file():
            raise RuntimeError(f"Indic-Speak files are incomplete: {inference_file} was not found.")

        spec = importlib.util.spec_from_file_location(
            "_shorts_clipper_indic_speak_inference", inference_file
        )
        if spec is None or spec.loader is None:
            raise RuntimeError("Could not load Indic-Speak's inference module.")

        model_path = str(model_dir)
        if model_path not in sys.path:
            sys.path.insert(0, model_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
            _TTS_ENGINE = module.TTS(model_path)
        except ImportError as exc:
            raise RuntimeError(
                "Indic-Speak's optional runtime packages are missing. Install "
                "requirements-voiceover.txt and restart the app."
            ) from exc
        return _TTS_ENGINE


def _tempo_filters(source_duration: float, target_duration: float) -> List[str]:
    ratio = source_duration / target_duration
    ratio = min(4.0, max(0.25, ratio))
    filters = []
    while ratio > 2.0:
        filters.append("atempo=2.0")
        ratio /= 2.0
    while ratio < 0.5:
        filters.append("atempo=0.5")
        ratio /= 0.5
    filters.append(f"atempo={ratio:.4f}")
    return filters


def _run_ffmpeg(command: List[str], operation: str) -> None:
    result = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        raise RuntimeError(f"{operation} failed: {result.stderr.strip()}")


def _render_timed_voiceover(
    engine: Any,
    entries: List[Dict[str, Any]],
    language: str,
    clip_duration: float,
    output_path: Path,
    temp_dir: Path,
) -> None:
    timed_files = []
    for index, entry in enumerate(entries):
        start = max(0.0, float(entry["start"]))
        end = min(clip_duration, float(entry["end"]))
        slot = end - start
        if slot <= 0:
            continue

        waveform = engine(str(entry["text"]), speaker=LANGUAGES[language]["speaker"])
        if waveform is None or len(waveform) == 0:
            raise RuntimeError(f"Indic-Speak returned empty audio for segment {index + 1}.")

        source_path = temp_dir / f"voice_{index:03d}.wav"
        timed_path = temp_dir / f"timed_{index:03d}.wav"
        engine.save(str(source_path), waveform)
        source_duration = len(waveform) / SAMPLE_RATE
        filters = [
            "aresample=48000",
            *_tempo_filters(source_duration, slot),
            f"apad=pad_dur={slot:.3f}",
            f"atrim=duration={slot:.3f}",
            f"adelay={round(start * 1000)}|{round(start * 1000)}",
        ]
        _run_ffmpeg(
            [
                "ffmpeg", "-y", "-loglevel", "error", "-i", str(source_path),
                "-af", ",".join(filters), "-ar", "48000", "-ac", "2",
                "-c:a", "pcm_s16le", str(timed_path),
            ],
            f"Preparing voiceover segment {index + 1}",
        )
        timed_files.append(timed_path)

    if not timed_files:
        raise RuntimeError("No transcript segments overlap this clip for voiceover.")

    command = ["ffmpeg", "-y", "-loglevel", "error"]
    for path in timed_files:
        command += ["-i", str(path)]
    inputs = "".join(f"[{index}:a]" for index in range(len(timed_files)))
    filter_graph = (
        f"{inputs}amix=inputs={len(timed_files)}:duration=longest:dropout_transition=0,"
        f"apad,atrim=duration={clip_duration:.3f}[a]"
    )
    command += [
        "-filter_complex", filter_graph, "-map", "[a]",
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(output_path),
    ]
    _run_ffmpeg(command, "Mixing translated voiceover")


def _replace_audio_track(
    clip_path: Path,
    voiceover_path: Path,
    clip_duration: float,
) -> None:
    output_path = clip_path.with_name(f"{clip_path.stem}.voiceover.tmp.mp4")
    try:
        _run_ffmpeg(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(clip_path), "-i", str(voiceover_path),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-ac", "2", "-ar", "48000", "-t", f"{clip_duration:.3f}",
                "-movflags", "+faststart", str(output_path),
            ],
            "Replacing the clip's original audio with the voiceover",
        )
        if not output_path.is_file():
            raise RuntimeError("FFmpeg completed without creating the dubbed clip.")
        output_path.replace(clip_path)
    finally:
        if output_path.exists():
            output_path.unlink()


def dub_clip(
    clip_path: Path,
    entries: List[Dict[str, Any]],
    target_language: str,
    clip_duration: float,
    log_fn: Callable[[str], None] = print,
) -> None:
    language = validate_language(target_language)
    if language is None:
        return
    if clip_duration <= 0:
        raise ValueError("Clip duration must be greater than zero for voiceover.")

    model = ollama_client.get_best_available_model()
    if not model:
        raise RuntimeError(
            "Voiceover translation requires Ollama running with a text model installed "
            "(for example, run `ollama pull llama3.2`)."
        )
    translated = translate_segments(entries, language, model)
    engine = _load_tts_engine(log_fn)

    clip_path = Path(clip_path)
    with tempfile.TemporaryDirectory(prefix="voiceover_", dir=clip_path.parent) as temp:
        temp_dir = Path(temp)
        voiceover_path = temp_dir / "voiceover.wav"
        _render_timed_voiceover(
            engine, translated, language, clip_duration, voiceover_path, temp_dir
        )
        _replace_audio_track(clip_path, voiceover_path, clip_duration)
