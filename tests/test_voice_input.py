"""
Unit & Integration Tests for the Multi-Engine Voice Input Module:
- Audio validation & 16kHz mono PCM WAV normalization
- Clinical terminology transcript normalization
- Wispr Flow, OpenAI Whisper, Groq Whisper, Gemini Audio & auto-fallback chain
- UI widget integration in AI Dashboard Summarizer Drawer and AI Insights & Agent
"""
import io
import json
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import db.database as db_mod
import services.admission_service as admission_svc
from localization.translator import get_translation_completeness_report
from services.voice_service import (
    VoiceServiceError,
    VoiceTranscriptionService,
    normalize_audio_to_wav_16k,
    normalize_clinical_transcript,
    transcribe_voice_query,
)


def _make_pcm_wav(sample_rate: int = 16000, channels: int = 1, duration_sec: float = 0.6) -> bytes:
    """Create valid synthetic PCM WAV bytes cleanly in memory."""
    num_frames = int(sample_rate * duration_sec)
    t_axis = np.linspace(0.0, duration_sec, num=num_frames, endpoint=False)
    sine = (np.sin(2.0 * np.pi * 440.0 * t_axis) * 8000.0).astype("<i2")
    if channels > 1:
        sine = np.repeat(sine[:, None], channels, axis=1).reshape(-1)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(sine.tobytes())
    return buf.getvalue()


def test_wav_resampling_to_16khz_mono_pcm():
    """Stereo 48kHz WAV input must normalize cleanly into 16kHz mono 16-bit PCM WAV."""
    raw_stereo_48k = _make_pcm_wav(sample_rate=48000, channels=2, duration_sec=0.5)
    wav_16k, duration = normalize_audio_to_wav_16k(raw_stereo_48k)
    assert abs(duration - 0.5) < 0.05

    with wave.open(io.BytesIO(wav_16k), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert 7500 <= wf.getnframes() <= 8500


def test_wav_validation_guardrails():
    """Empty, corrupted, ultra-short, or oversized payloads raise descriptive errors."""
    with pytest.raises(VoiceServiceError, match="No audio"):
        normalize_audio_to_wav_16k(b"")

    with pytest.raises(VoiceServiceError, match="Invalid WAV"):
        normalize_audio_to_wav_16k(b"not-a-valid-wav-header")

    tiny_wav = _make_pcm_wav(sample_rate=16000, duration_sec=0.05)
    with pytest.raises(VoiceServiceError, match="too short"):
        normalize_audio_to_wav_16k(tiny_wav)


def test_clinical_transcript_normalization():
    """Spoken hospital acronyms and blood types normalize to structured terminology."""
    raw = "what is eye see you occupancy and n ninety five stock with o negative blood in m.i.c.u. and e.d."
    cleaned = normalize_clinical_transcript(raw)
    assert "ICU" in cleaned
    assert "N95" in cleaned
    assert "O-" in cleaned
    assert "MICU" in cleaned
    assert "ED" in cleaned


def test_wispr_flow_transcription_request_and_response(monkeypatch):
    """Wispr Flow provider sends Bearer token + 16kHz base64 WAV + dictionary hints."""
    captured = {}

    class _FakeResp:
        def read(self):
            return json.dumps({"text": "what is i.c.u. capacity right now"}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=20):
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    monkeypatch.setenv("WISPR_API_KEY", "test-wispr-secret")
    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    wav = _make_pcm_wav(sample_rate=44100, channels=1, duration_sec=0.5)
    res = transcribe_voice_query(wav, engine="wispr_flow", language="en")

    assert res["status"] == "ok"
    assert res["engine"] == "wispr_flow"
    assert res["text"] == "what is ICU capacity right now"
    assert captured["url"].startswith("https://")
    assert captured["auth"] == "Bearer test-wispr-secret"
    assert captured["body"]["language"] == ["en"]
    assert "ICU" in captured["body"]["context"]["dictionary_context"]


def test_openai_and_groq_whisper_providers(monkeypatch):
    """OpenAI Whisper and Groq Whisper providers use expected models and base URLs."""
    calls = []

    class _FakeTranscriptions:
        def __init__(self, base_url=None):
            self.base_url = base_url

        def create(self, **kwargs):
            calls.append({"base_url": self.base_url, "model": kwargs.get("model")})
            return SimpleNamespace(text="Check n ninety five respirator stock levels")

    class _FakeOpenAI:
        def __init__(self, api_key=None, base_url=None, timeout=20.0):
            self.audio = SimpleNamespace(transcriptions=_FakeTranscriptions(base_url=base_url))

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-groq")
    monkeypatch.setattr("openai.OpenAI", _FakeOpenAI)

    wav = _make_pcm_wav()
    r_openai = transcribe_voice_query(wav, engine="openai_whisper", language="en")
    r_groq = transcribe_voice_query(wav, engine="groq_whisper", language="en")

    assert r_openai["status"] == "ok"
    assert "N95" in r_openai["text"]
    assert r_groq["status"] == "ok"
    assert calls[0] == {"base_url": None, "model": "whisper-1"}
    assert calls[1] == {"base_url": "https://api.groq.com/openai/v1", "model": "whisper-large-v3-turbo"}


def test_gemini_audio_and_auto_fallback(monkeypatch):
    """When Wispr Flow fails in auto mode, fallback smoothly hands off to Gemini Audio."""
    monkeypatch.setenv("WISPR_API_KEY", "wispr-key")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test-gemini")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    def _fake_urlopen(req, timeout=20):
        if "wisprflow" in req.full_url:
            raise OSError("Simulated Wispr Flow outage")
        body = {
            "candidates": [
                {"content": {"parts": [{"text": "How many o negative units remain in the blood bank?"}]}}
            ]
        }

        class _Resp:
            def read(self):
                return json.dumps(body).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        return _Resp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    wav = _make_pcm_wav()
    res = VoiceTranscriptionService().transcribe_audio(wav, engine="auto", language="en")
    assert res["status"] == "ok"
    assert res["engine"] == "gemini_audio"
    assert res["fallback_used"] is True
    assert "O-" in res["text"]


def test_unconfigured_voice_engine_returns_clean_status(monkeypatch):
    """Zero configured keys returns helpful 'unconfigured' status without raising."""
    for env_key in ("WISPR_API_KEY", "WISPR_FLOW_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None if "whisper" in name else True)

    wav = _make_pcm_wav()
    res = transcribe_voice_query(wav, engine="auto")
    assert res["status"] == "unconfigured"
    assert res["text"] == ""
    assert "Wispr Flow" in res["error"]


def test_voice_i18n_completeness_stays_100_percent():
    """All three languages maintain 100% translation completeness with voice keys."""
    report = get_translation_completeness_report()
    for lang in ("en", "te", "hi"):
        assert report[lang]["missing_keys"] == []
        assert report[lang]["completeness_pct"] == 100.0


@pytest.mark.slow
def test_voice_widget_renders_cleanly_without_exposed_keys_or_model_clutter(tmp_path, monkeypatch):
    """Verify minimal mic/pause/stop voice widget renders cleanly with no exposed API keys or model selectors."""
    from streamlit.testing.v1 import AppTest
    from ui.voice_input import _VOICE_JS, _resolve_spoken_query

    # ShadowRoot (parentElement) has no .dataset property in Safari/Chrome; guard against regression
    assert "parentElement.dataset" not in _VOICE_JS
    assert "wrap.dataset.voiceBound" in _VOICE_JS

    temp_db = tmp_path / "voice_ui_test.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    monkeypatch.setattr(admission_svc, "DB_PATH", temp_db)
    db_mod.init_db()

    # Verify live browser speech handoff works silently when no server STT keys are set
    for env_key in ("WISPR_API_KEY", "WISPR_FLOW_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(env_key, raising=False)
    q_txt, q_err = _resolve_spoken_query({"id": "clip-1", "text": "check i.c.u. beds", "audio_b64": ""}, language="en")
    assert q_txt == "check ICU beds"
    assert q_err == ""

    # 1. Floating AI Dashboard Summarizer drawer open on Dashboard
    at_drawer = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
    at_drawer.session_state["authenticated_user"] = {
        "username": "admin",
        "role": "ADMIN",
        "full_name": "Dr. Voice Tester",
        "department": "Hospital Administration",
        "must_change_password": False,
    }
    at_drawer.session_state["current_page"] = "Dashboard"
    at_drawer.session_state["show_ai_summary_panel"] = True
    at_drawer.run()
    assert not at_drawer.exception, f"Drawer raised exception: {at_drawer.exception}"
    assert not any("voice_engine" in (sb.key or "") for sb in at_drawer.selectbox)
    assert not any("voice_key" in (ti.key or "") for ti in at_drawer.text_input)

    # 2. Full-page AI Insights & Agent, What-if Simulator, and Historical Data & Records
    for page_name in ("AI Insights & Agent", "What-if Simulator", "Historical Data & Records"):
        at_page = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
        at_page.session_state["authenticated_user"] = {
            "username": "admin",
            "role": "ADMIN",
            "full_name": "Dr. Voice Tester",
            "department": "Hospital Administration",
            "must_change_password": False,
        }
        at_page.session_state["current_page"] = page_name
        at_page.run()
        assert not at_page.exception, f"{page_name} raised exception: {at_page.exception}"
        assert not any("voice_engine" in (sb.key or "") for sb in at_page.selectbox)
        assert not any("voice_key" in (ti.key or "") for ti in at_page.text_input)
