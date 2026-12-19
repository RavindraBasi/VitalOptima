"""
VitalOptima — Multi-Engine Voice Input & Speech-to-Text Service
Supports Wispr Flow, OpenAI Whisper, Groq Whisper, Gemini Multimodal Audio,
and optional local offline Whisper backends with medical domain normalization.
"""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import wave
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = 25 * 1024 * 1024  # 25 MB limit aligned with Wispr Flow / Whisper APIs
TARGET_SAMPLE_RATE = 16000
DEFAULT_WISPR_API_URL = "https://platform-api.wisprflow.ai/api/v1/dash/api"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"

CLINICAL_DICTIONARY_HINTS: List[str] = [
    "VitalOptima",
    "ICU",
    "MICU",
    "SICU",
    "NICU",
    "PICU",
    "ED",
    "EVS",
    "N95",
    "O-negative",
    "O-positive",
    "AB-negative",
    "Operating Room",
    "Bed Occupancy",
]

_CLINICAL_NORMALIZATION_RULES: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:m\.\s*i\.\s*c\.\s*u\.?|m\s*i\s*c\s*u|mic\s+you)(?!\w)", re.IGNORECASE), "MICU"),
    (re.compile(r"\b(?:s\.\s*i\.\s*c\.\s*u\.?|s\s*i\s*c\s*u|sick\s+you)(?!\w)", re.IGNORECASE), "SICU"),
    (re.compile(r"\b(?:n\.\s*i\.\s*c\.\s*u\.?|n\s*i\s*c\s*u)(?!\w)", re.IGNORECASE), "NICU"),
    (re.compile(r"\b(?:p\.\s*i\.\s*c\.\s*u\.?|p\s*i\s*c\s*u)(?!\w)", re.IGNORECASE), "PICU"),
    (re.compile(r"\b(?:i\.\s*c\.\s*u\.?|i\s*c\s*u|eye\s+see\s+you)(?!\w)", re.IGNORECASE), "ICU"),
    (re.compile(r"\b(?:n[\s-]*(?:95|ninety[\s-]?five))\b", re.IGNORECASE), "N95"),
    (re.compile(r"\bo[\s-]+negative\b", re.IGNORECASE), "O-"),
    (re.compile(r"\bo[\s-]+positive\b", re.IGNORECASE), "O+"),
    (re.compile(r"\ba[\s-]+negative\b", re.IGNORECASE), "A-"),
    (re.compile(r"\ba[\s-]+positive\b", re.IGNORECASE), "A+"),
    (re.compile(r"\bb[\s-]+negative\b", re.IGNORECASE), "B-"),
    (re.compile(r"\bb[\s-]+positive\b", re.IGNORECASE), "B+"),
    (re.compile(r"\bab[\s-]+negative\b", re.IGNORECASE), "AB-"),
    (re.compile(r"\bab[\s-]+positive\b", re.IGNORECASE), "AB+"),
    (re.compile(r"\b(?:e\.\s*d\.?|e\s*d)(?!\w)", re.IGNORECASE), "ED"),
    (re.compile(r"\b(?:o\.\s*r\.?|o\s*r)(?!\w)", re.IGNORECASE), "OR"),
    (re.compile(r"\b(?:e\.\s*v\.\s*s\.?|e\s*v\s*s)(?!\w)", re.IGNORECASE), "EVS"),
]


class VoiceServiceError(Exception):
    """Raised when voice audio validation or transcription fails."""


def normalize_clinical_transcript(raw_text: str) -> str:
    """Normalize spoken hospital abbreviations and blood groups cleanly."""
    cleaned = re.sub(r"\s+", " ", (raw_text or "").strip())
    if not cleaned:
        return ""
    for pattern, replacement in _CLINICAL_NORMALIZATION_RULES:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _validate_https_endpoint(url: str) -> str:
    cleaned = (url or "").strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.netloc:
        raise VoiceServiceError(f"Unsupported non-HTTPS endpoint: {cleaned}")
    return cleaned


def _read_wav_pcm(audio_bytes: bytes) -> Tuple[np.ndarray, int, float]:
    """Validate WAV bytes and return mono float32 samples, sample rate, and duration."""
    if not audio_bytes:
        raise VoiceServiceError("No audio data recorded.")
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise VoiceServiceError("Audio recording exceeds 25 MB maximum size.")

    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            sample_rate = wf.getframerate()
            frame_count = wf.getnframes()
            raw_frames = wf.readframes(frame_count)
    except (wave.Error, EOFError) as exc:
        raise VoiceServiceError(f"Invalid WAV audio payload: {exc}") from exc

    if sample_rate <= 0 or frame_count <= 0 or not raw_frames:
        raise VoiceServiceError("Audio recording contains no speech frames.")

    duration = round(frame_count / float(sample_rate), 2)

    if sample_width == 1:
        arr = (np.frombuffer(raw_frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sample_width == 2:
        arr = np.frombuffer(raw_frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif sample_width == 4:
        arr = np.frombuffer(raw_frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise VoiceServiceError(f"Unsupported WAV sample width: {sample_width * 8}-bit.")

    if channels > 1:
        usable = (len(arr) // channels) * channels
        arr = arr[:usable].reshape(-1, channels).mean(axis=1)

    return arr, sample_rate, duration


def normalize_audio_to_wav_16k(audio_bytes: bytes) -> Tuple[bytes, float]:
    """
    Convert valid WAV input into canonical 16kHz mono 16-bit PCM WAV bytes.
    Returns: (wav_16k_bytes, duration_seconds)
    """
    mono_samples, src_rate, duration = _read_wav_pcm(audio_bytes)
    if duration < 0.2:
        raise VoiceServiceError("Recording is too short (<0.2s). Please speak clearly and try again.")

    if src_rate != TARGET_SAMPLE_RATE and len(mono_samples) > 1:
        target_len = max(1, int(round(len(mono_samples) * TARGET_SAMPLE_RATE / float(src_rate))))
        src_idx = np.linspace(0.0, len(mono_samples) - 1, num=len(mono_samples), dtype=np.float64)
        dst_idx = np.linspace(0.0, len(mono_samples) - 1, num=target_len, dtype=np.float64)
        resampled = np.interp(dst_idx, src_idx, mono_samples.astype(np.float64))
    else:
        resampled = mono_samples

    clipped = np.clip(resampled, -1.0, 1.0)
    pcm_int16 = (clipped * 32767.0).astype("<i2")

    out_buf = io.BytesIO()
    with wave.open(out_buf, "wb") as out_wf:
        out_wf.setnchannels(1)
        out_wf.setsampwidth(2)
        out_wf.setframerate(TARGET_SAMPLE_RATE)
        out_wf.writeframes(pcm_int16.tobytes())

    return out_buf.getvalue(), duration


class BaseVoiceProvider(ABC):
    """Abstract interface for speech-to-text transcription engines."""

    engine_id: str = "base"
    display_name: str = "Base Voice Engine"
    is_offline: bool = False

    def __init__(self, api_key: Optional[str] = None):
        self.api_key_override = (api_key or "").strip() or None

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if credentials or local runtime exist for this engine."""

    @abstractmethod
    def transcribe(
        self,
        wav_16k_bytes: bytes,
        language: str = "en",
    ) -> str:
        """Transcribe 16kHz PCM WAV audio bytes into plain text."""


class WisprFlowVoiceProvider(BaseVoiceProvider):
    """Wispr Flow REST transcription provider with hospital context hints."""

    engine_id = "wispr_flow"
    display_name = "Wispr Flow"

    def _resolve_key(self) -> Optional[str]:
        return (
            self.api_key_override
            or (os.getenv("WISPR_API_KEY") or "").strip()
            or (os.getenv("WISPR_FLOW_API_KEY") or "").strip()
            or None
        )

    def is_available(self) -> bool:
        return bool(self._resolve_key())

    def transcribe(self, wav_16k_bytes: bytes, language: str = "en") -> str:
        api_key = self._resolve_key()
        if not api_key:
            raise VoiceServiceError("Wispr Flow API key is not configured (set WISPR_API_KEY).")

        endpoint = _validate_https_endpoint(os.getenv("WISPR_API_URL", DEFAULT_WISPR_API_URL))
        lang_code = (language or "en").split("-")[0].lower()

        payload = {
            "audio": base64.b64encode(wav_16k_bytes).decode("ascii"),
            "language": [lang_code],
            "context": {
                "app": {"type": "other", "name": "VitalOptima Hospital Operations"},
                "dictionary_context": CLINICAL_DICTIONARY_HINTS,
                "textbox_contents": {
                    "before_text": "",
                    "selected_text": "",
                    "after_text": "",
                },
            },
        }
        req = urllib.request.Request(
            url=endpoint,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - scheme validated as https
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise VoiceServiceError(f"Wispr Flow HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise VoiceServiceError(f"Wispr Flow connection error: {exc.reason}") from exc

        text = (
            data.get("text")
            or data.get("transcript")
            or data.get("pipeline_text")
            or ""
        )
        return str(text).strip()


class OpenAIWhisperVoiceProvider(BaseVoiceProvider):
    """OpenAI Whisper / GPT-4o Transcribe provider using installed openai SDK."""

    engine_id = "openai_whisper"
    display_name = "OpenAI Whisper"

    def _resolve_key(self) -> Optional[str]:
        return self.api_key_override or (os.getenv("OPENAI_API_KEY") or "").strip() or None

    def is_available(self) -> bool:
        return bool(self._resolve_key()) and importlib.util.find_spec("openai") is not None

    def transcribe(self, wav_16k_bytes: bytes, language: str = "en") -> str:
        api_key = self._resolve_key()
        if not api_key:
            raise VoiceServiceError("OpenAI API key is not configured (set OPENAI_API_KEY).")
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise VoiceServiceError("openai SDK is not installed.") from exc

        model_name = os.getenv("OPENAI_VOICE_MODEL", "whisper-1")
        audio_file = io.BytesIO(wav_16k_bytes)
        audio_file.name = "query.wav"

        client = OpenAI(api_key=api_key, timeout=20.0)
        try:
            resp = client.audio.transcriptions.create(
                model=model_name,
                file=audio_file,
                language=(language or "en").split("-")[0].lower(),
                prompt="VitalOptima hospital operations query: ICU, MICU, SICU, ED, OR, N95, blood bank.",
            )
        except Exception as exc:
            raise VoiceServiceError(f"OpenAI Whisper error: {type(exc).__name__}") from exc

        text = getattr(resp, "text", None) or (resp.get("text") if isinstance(resp, dict) else "")
        return str(text or "").strip()


class GroqWhisperVoiceProvider(BaseVoiceProvider):
    """Groq Whisper Turbo provider via OpenAI-compatible audio endpoint."""

    engine_id = "groq_whisper"
    display_name = "Groq Whisper (Turbo)"

    def _resolve_key(self) -> Optional[str]:
        return self.api_key_override or (os.getenv("GROQ_API_KEY") or "").strip() or None

    def is_available(self) -> bool:
        return bool(self._resolve_key()) and importlib.util.find_spec("openai") is not None

    def transcribe(self, wav_16k_bytes: bytes, language: str = "en") -> str:
        api_key = self._resolve_key()
        if not api_key:
            raise VoiceServiceError("Groq API key is not configured (set GROQ_API_KEY).")
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise VoiceServiceError("openai SDK is not installed.") from exc

        model_name = os.getenv("GROQ_VOICE_MODEL", "whisper-large-v3-turbo")
        base_url = _validate_https_endpoint(os.getenv("GROQ_BASE_URL", DEFAULT_GROQ_BASE_URL))
        audio_file = io.BytesIO(wav_16k_bytes)
        audio_file.name = "query.wav"

        client = OpenAI(api_key=api_key, base_url=base_url, timeout=20.0)
        try:
            resp = client.audio.transcriptions.create(
                model=model_name,
                file=audio_file,
                language=(language or "en").split("-")[0].lower(),
                prompt="Hospital clinical operations: ICU, MICU, SICU, N95, blood bank, ED, OR.",
            )
        except Exception as exc:
            raise VoiceServiceError(f"Groq Whisper error: {type(exc).__name__}") from exc

        text = getattr(resp, "text", None) or (resp.get("text") if isinstance(resp, dict) else "")
        return str(text or "").strip()


class GeminiAudioVoiceProvider(BaseVoiceProvider):
    """Google Gemini multimodal audio-to-text transcription using GEMINI_API_KEY."""

    engine_id = "gemini_audio"
    display_name = "Gemini Multimodal Audio"

    def _resolve_key(self) -> Optional[str]:
        return (
            self.api_key_override
            or (os.getenv("GEMINI_API_KEY") or "").strip()
            or (os.getenv("GOOGLE_API_KEY") or "").strip()
            or None
        )

    def is_available(self) -> bool:
        return bool(self._resolve_key())

    def transcribe(self, wav_16k_bytes: bytes, language: str = "en") -> str:
        api_key = self._resolve_key()
        if not api_key:
            raise VoiceServiceError("Gemini API key is not configured (set GEMINI_API_KEY).")

        model_name = os.getenv("GEMINI_VOICE_MODEL", "gemini-2.5-flash").strip()
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model_name)}:generateContent"
        )
        _validate_https_endpoint(endpoint)

        payload = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                f"Transcribe the spoken hospital operations question verbatim in language '{language}'. "
                                "Preserve abbreviations like ICU, MICU, SICU, ED, OR, and N95. "
                                "Return ONLY the transcription text with no markdown or commentary."
                            )
                        },
                        {
                            "inline_data": {
                                "mime_type": "audio/wav",
                                "data": base64.b64encode(wav_16k_bytes).decode("ascii"),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 256},
        }
        req = urllib.request.Request(
            url=endpoint,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - scheme validated as https
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise VoiceServiceError(f"Gemini audio HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise VoiceServiceError(f"Gemini audio connection error: {exc.reason}") from exc

        candidates = data.get("candidates") or []
        parts = (((candidates[0] if candidates else {}).get("content") or {}).get("parts") or [])
        text = " ".join(str(p.get("text", "")).strip() for p in parts if isinstance(p, dict))
        return text.strip()


class LocalWhisperVoiceProvider(BaseVoiceProvider):
    """Offline local Whisper provider using faster-whisper or openai-whisper when installed."""

    engine_id = "local_whisper"
    display_name = "Local Offline Whisper"
    is_offline = True

    def is_available(self) -> bool:
        return (
            importlib.util.find_spec("faster_whisper") is not None
            or importlib.util.find_spec("whisper") is not None
        )

    def transcribe(self, wav_16k_bytes: bytes, language: str = "en") -> str:
        import tempfile

        lang_code = (language or "en").split("-")[0].lower()
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as tmp:
            tmp.write(wav_16k_bytes)
            tmp.flush()

            if importlib.util.find_spec("faster_whisper") is not None:
                from faster_whisper import WhisperModel

                model_size = os.getenv("LOCAL_WHISPER_MODEL", "tiny")
                model = WhisperModel(model_size, device="cpu", compute_type="int8")
                segments, _ = model.transcribe(tmp.name, language=lang_code)
                return " ".join(seg.text.strip() for seg in segments).strip()

            if importlib.util.find_spec("whisper") is not None:
                import whisper

                model_size = os.getenv("LOCAL_WHISPER_MODEL", "tiny")
                model = whisper.load_model(model_size)
                res = model.transcribe(tmp.name, language=lang_code)
                return str(res.get("text", "")).strip()

        raise VoiceServiceError(
            "Local Whisper runtime is not installed (install faster-whisper for offline voice)."
        )


VOICE_ENGINE_REGISTRY = {
    "wispr_flow": WisprFlowVoiceProvider,
    "openai_whisper": OpenAIWhisperVoiceProvider,
    "groq_whisper": GroqWhisperVoiceProvider,
    "gemini_audio": GeminiAudioVoiceProvider,
    "local_whisper": LocalWhisperVoiceProvider,
}

AUTO_ENGINE_ORDER = [
    "wispr_flow",
    "openai_whisper",
    "groq_whisper",
    "gemini_audio",
    "local_whisper",
]


class VoiceTranscriptionService:
    """Orchestrates engine selection, WAV normalization, fallback, and clinical formatting."""

    def list_engines(self, api_key_override: Optional[str] = None) -> List[Dict[str, Any]]:
        """Describe supported voice engines and whether they are currently configured."""
        engines: List[Dict[str, Any]] = []
        for engine_id in AUTO_ENGINE_ORDER:
            cls = VOICE_ENGINE_REGISTRY[engine_id]
            provider = cls(api_key=api_key_override)
            engines.append({
                "id": engine_id,
                "label": provider.display_name,
                "configured": provider.is_available(),
                "offline": provider.is_offline,
            })
        return engines

    def transcribe_audio(
        self,
        audio_bytes: bytes,
        engine: str = "auto",
        language: str = "en",
        api_key_override: Optional[str] = None,
        allow_fallback: bool = True,
    ) -> Dict[str, Any]:
        """
        Validate, normalize to 16kHz PCM WAV, and transcribe speech audio.
        Returns a structured dictionary without exposing secrets.
        """
        try:
            wav_16k, duration = normalize_audio_to_wav_16k(audio_bytes)
        except VoiceServiceError as exc:
            return {
                "status": "error",
                "text": "",
                "raw_text": "",
                "engine": engine,
                "duration_seconds": 0.0,
                "fallback_used": False,
                "error": str(exc),
            }

        selected = (engine or os.getenv("VOICE_ENGINE", "auto")).strip().lower()
        if selected != "auto" and selected not in VOICE_ENGINE_REGISTRY:
            return {
                "status": "error",
                "text": "",
                "raw_text": "",
                "engine": selected,
                "duration_seconds": duration,
                "fallback_used": False,
                "error": f"Unknown voice engine '{selected}'.",
            }

        if selected == "auto":
            candidate_ids = [
                eid
                for eid in AUTO_ENGINE_ORDER
                if VOICE_ENGINE_REGISTRY[eid](api_key=api_key_override).is_available()
            ]
        else:
            candidate_ids = [selected]
            if allow_fallback:
                for eid in AUTO_ENGINE_ORDER:
                    if eid != selected and VOICE_ENGINE_REGISTRY[eid](api_key=None).is_available():
                        candidate_ids.append(eid)

        if not candidate_ids:
            return {
                "status": "unconfigured",
                "text": "",
                "raw_text": "",
                "engine": selected,
                "duration_seconds": duration,
                "fallback_used": False,
                "error": (
                    "No server voice engine key is configured. Enter a Wispr Flow, OpenAI Whisper, "
                    "Groq Whisper, or Gemini key in Voice Settings, or use Wispr Flow desktop dictation "
                    "directly in the text box."
                ),
            }

        errors: List[str] = []
        for idx, eid in enumerate(candidate_ids):
            override = api_key_override if (selected == eid or idx == 0) else None
            provider = VOICE_ENGINE_REGISTRY[eid](api_key=override)
            try:
                raw_text = provider.transcribe(wav_16k, language=language)
                normalized = normalize_clinical_transcript(raw_text)
                if not normalized:
                    errors.append(f"{provider.display_name}: empty transcript")
                    continue
                return {
                    "status": "ok",
                    "text": normalized,
                    "raw_text": raw_text,
                    "engine": provider.engine_id,
                    "engine_label": provider.display_name,
                    "duration_seconds": duration,
                    "fallback_used": idx > 0 or (selected != "auto" and eid != selected),
                    "error": None,
                }
            except Exception as exc:
                logger.warning("Voice engine '%s' failed: %s", eid, exc)
                errors.append(f"{provider.display_name}: {exc}")

        return {
            "status": "error",
            "text": "",
            "raw_text": "",
            "engine": selected,
            "duration_seconds": duration,
            "fallback_used": len(candidate_ids) > 1,
            "error": " | ".join(errors) or "Speech transcription failed.",
        }


def transcribe_voice_query(
    audio_bytes: bytes,
    engine: str = "auto",
    language: str = "en",
    api_key_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Convenience entry point for UI voice input components."""
    return VoiceTranscriptionService().transcribe_audio(
        audio_bytes=audio_bytes,
        engine=engine,
        language=language,
        api_key_override=api_key_override,
    )
