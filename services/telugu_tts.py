"""
Local Offline Telugu Text-to-Speech Provider (R5.2 Stage 2)

Provides browser-independent Telugu speech synthesis using Piper TTS
(`te_IN-padmavathi-medium`) so Google Chrome and other browsers without a
native `te-IN` SpeechSynthesis voice can speak Telugu alerts reliably offline.

Privacy & Security:
- Runs 100% locally in-process; never sends hospital alert text to external APIs.
- Synthesizes WAV audio in memory (`io.BytesIO`) without exposing public files
  or unauthenticated HTTP endpoints.
- Bounded in-memory LRU cache avoids repeated synthesis and temp-file leaks.
"""
from __future__ import annotations

import base64
import hashlib
import io
import subprocess
import sys
import threading
import wave
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_MODEL_DIR = _ROOT_DIR / "models" / "tts" / "piper"
_MODEL_NAME = "te_IN-padmavathi-medium"
_MIN_MODEL_BYTES = 1_000_000  # Sanity check: valid ONNX model is ~63 MB

_MAX_CACHE_ENTRIES = 32
_MAX_CACHE_BYTES = 16 * 1024 * 1024  # 16 MB total cap

_VOICE_LOCK = threading.Lock()
_LOADED_VOICES: Dict[str, Any] = {}
_WAV_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_WAV_CACHE_BYTES = 0

_LAST_STATUS: str = "idle"
_LAST_ERROR: str = ""


def _import_piper_voice():
    try:
        from piper_tts import PiperVoice  # type: ignore
        return PiperVoice
    except ImportError:
        try:
            from piper import PiperVoice  # type: ignore
            return PiperVoice
        except ImportError:
            return None


def get_model_paths(model_dir: Optional[Path] = None) -> Dict[str, Path]:
    base = Path(model_dir) if model_dir else _DEFAULT_MODEL_DIR
    return {
        "dir": base,
        "onnx": base / f"{_MODEL_NAME}.onnx",
        "json": base / f"{_MODEL_NAME}.onnx.json",
    }


def is_model_valid(model_dir: Optional[Path] = None) -> bool:
    paths = get_model_paths(model_dir)
    onnx_p = paths["onnx"]
    json_p = paths["json"]
    if not onnx_p.is_file() or not json_p.is_file():
        return False
    try:
        return onnx_p.stat().st_size >= _MIN_MODEL_BYTES and json_p.stat().st_size >= 100
    except OSError:
        return False


def get_telugu_tts_status(model_dir: Optional[Path] = None) -> Dict[str, Any]:
    paths = get_model_paths(model_dir)
    piper_cls = _import_piper_voice()
    piper_installed = piper_cls is not None
    model_installed = paths["onnx"].is_file() and paths["json"].is_file()
    model_valid = is_model_valid(model_dir)
    size_mb = 0.0
    if paths["onnx"].is_file():
        try:
            size_mb = round(paths["onnx"].stat().st_size / 1_000_000, 2)
        except OSError:
            size_mb = 0.0

    ready = bool(piper_installed and model_valid)
    return {
        "available": ready,
        "provider": "piper_local",
        "model_name": _MODEL_NAME,
        "piper_installed": piper_installed,
        "model_installed": model_installed,
        "model_valid": model_valid,
        "model_path": str(paths["onnx"]),
        "model_size_mb": size_mb,
        "last_status": _LAST_STATUS,
        "last_error": _LAST_ERROR,
    }


def install_telugu_model(model_dir: Optional[Path] = None) -> Dict[str, Any]:
    """
    Controlled download/validation of the official Piper Telugu voice model.
    Never called automatically on page load.
    """
    global _LAST_STATUS, _LAST_ERROR
    paths = get_model_paths(model_dir)
    if is_model_valid(model_dir):
        _LAST_STATUS = "ready"
        _LAST_ERROR = ""
        return get_telugu_tts_status(model_dir)

    if _import_piper_voice() is None:
        _LAST_STATUS = "error"
        _LAST_ERROR = "piper-tts package is not installed."
        return get_telugu_tts_status(model_dir)

    try:
        paths["dir"].mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "piper.download_voices",
                "--download-dir",
                str(paths["dir"]),
                _MODEL_NAME,
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0 or not is_model_valid(model_dir):
            _LAST_STATUS = "error"
            _LAST_ERROR = (proc.stderr or proc.stdout or "Model download failed").strip()[:240]
        else:
            _LAST_STATUS = "ready"
            _LAST_ERROR = ""
    except Exception as exc:
        _LAST_STATUS = "error"
        _LAST_ERROR = str(exc)[:240]

    return get_telugu_tts_status(model_dir)


def _get_loaded_voice(model_dir: Optional[Path] = None) -> Any:
    global _LAST_STATUS, _LAST_ERROR
    paths = get_model_paths(model_dir)
    key = str(paths["onnx"].resolve())
    with _VOICE_LOCK:
        if key in _LOADED_VOICES:
            return _LOADED_VOICES[key]
        piper_cls = _import_piper_voice()
        if piper_cls is None:
            _LAST_STATUS = "error"
            _LAST_ERROR = "piper-tts package is not installed."
            return None
        if not is_model_valid(model_dir):
            _LAST_STATUS = "missing_model"
            _LAST_ERROR = f"Telugu voice model not found at {paths['onnx']}"
            return None
        try:
            voice = piper_cls.load(str(paths["onnx"]), config_path=str(paths["json"]))
            _LOADED_VOICES[key] = voice
            _LAST_STATUS = "ready"
            _LAST_ERROR = ""
            return voice
        except Exception as exc:
            _LAST_STATUS = "error"
            _LAST_ERROR = f"Failed to load Telugu model: {exc}"
            return None


def _cache_get(cache_key: str) -> Optional[bytes]:
    with _VOICE_LOCK:
        if cache_key in _WAV_CACHE:
            _WAV_CACHE.move_to_end(cache_key)
            return _WAV_CACHE[cache_key]
    return None


def _cache_put(cache_key: str, wav_bytes: bytes) -> None:
    global _WAV_CACHE_BYTES
    size = len(wav_bytes)
    if size > _MAX_CACHE_BYTES:
        return
    with _VOICE_LOCK:
        if cache_key in _WAV_CACHE:
            _WAV_CACHE_BYTES -= len(_WAV_CACHE.pop(cache_key))
        _WAV_CACHE[cache_key] = wav_bytes
        _WAV_CACHE_BYTES += size
        while len(_WAV_CACHE) > _MAX_CACHE_ENTRIES or _WAV_CACHE_BYTES > _MAX_CACHE_BYTES:
            _, removed = _WAV_CACHE.popitem(last=False)
            _WAV_CACHE_BYTES -= len(removed)


def clear_telugu_tts_cache() -> None:
    global _WAV_CACHE_BYTES
    with _VOICE_LOCK:
        _WAV_CACHE.clear()
        _WAV_CACHE_BYTES = 0
        _LOADED_VOICES.clear()


def synthesize_telugu_wav(text: str, model_dir: Optional[Path] = None) -> Optional[bytes]:
    """
    Synthesizes Telugu Unicode text into an in-memory WAV byte buffer.
    Returns None if text is empty, model is missing, or synthesis fails.
    """
    global _LAST_STATUS, _LAST_ERROR
    cleaned = str(text or "").strip()
    if not cleaned:
        _LAST_STATUS = "error"
        _LAST_ERROR = "Empty text cannot be synthesized."
        return None

    paths = get_model_paths(model_dir)
    cache_key = hashlib.sha256(f"{paths['onnx']}|{cleaned}".encode("utf-8")).hexdigest()
    cached = _cache_get(cache_key)
    if cached is not None:
        _LAST_STATUS = "synthesized_cached"
        _LAST_ERROR = ""
        return cached

    voice = _get_loaded_voice(model_dir)
    if voice is None:
        return None

    try:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav_file:
            voice.synthesize_wav(cleaned, wav_file)
        wav_bytes = buf.getvalue()
        if len(wav_bytes) <= 44 or wav_bytes[:4] != b"RIFF":
            _LAST_STATUS = "error"
            _LAST_ERROR = "Generated audio is not a valid WAV stream."
            return None
        _cache_put(cache_key, wav_bytes)
        _LAST_STATUS = "synthesized"
        _LAST_ERROR = ""
        return wav_bytes
    except Exception as exc:
        _LAST_STATUS = "error"
        _LAST_ERROR = f"Telugu synthesis failed: {exc}"
        return None


def synthesize_telugu_data_uri(text: str, model_dir: Optional[Path] = None) -> Optional[str]:
    wav_bytes = synthesize_telugu_wav(text, model_dir=model_dir)
    if not wav_bytes:
        return None
    b64 = base64.b64encode(wav_bytes).decode("ascii")
    return f"data:audio/wav;base64,{b64}"
