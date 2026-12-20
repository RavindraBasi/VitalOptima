"""
VitalOptima — Clean Minimal Voice Input UI Module
Renders a compact microphone button above the Clear control:
- Click Mic -> starts voice capture immediately (browser speech recognition + PCM WAV buffer)
- Shows crisp Pause/Resume and Stop controls while active
- On Stop -> automatically transcribes via configured backend model (or live browser speech)
  and submits the normalized clinical query directly to the NLP Agent.
No API keys, model selectors, or technical clutter are exposed to end users.
"""
from __future__ import annotations

import base64
import json
import logging
from typing import Optional

import streamlit as st

from localization import t
from services.voice_service import VoiceTranscriptionService, normalize_clinical_transcript

logger = logging.getLogger(__name__)

_VOICE_HTML = """
<div class="vo-voice-wrap" data-state="idle">
  <button type="button" class="vo-btn vo-mic-btn" data-role="start" title="Start voice input" aria-label="Start voice input">
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <rect x="9" y="2" width="6" height="12" rx="3"></rect>
      <path d="M5 10v2a7 7 0 0 0 14 0v-2"></path>
      <line x1="12" y1="19" x2="12" y2="22"></line>
      <line x1="8" y1="22" x2="16" y2="22"></line>
    </svg>
  </button>

  <div class="vo-active-group" hidden>
    <button type="button" class="vo-btn vo-pause-btn" data-role="pause" title="Pause voice input" aria-label="Pause voice input">
      <svg class="vo-icon-pause" viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true">
        <rect x="6" y="5" width="4" height="14" rx="1"></rect>
        <rect x="14" y="5" width="4" height="14" rx="1"></rect>
      </svg>
      <svg class="vo-icon-resume" viewBox="0 0 24 24" width="15" height="15" fill="currentColor" style="display:none;" aria-hidden="true">
        <polygon points="7,5 19,12 7,19"></polygon>
      </svg>
    </button>
    <button type="button" class="vo-btn vo-stop-btn" data-role="stop" title="Stop & send voice query" aria-label="Stop and send voice query">
      <svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor" aria-hidden="true">
        <rect x="5" y="5" width="14" height="14" rx="2.5"></rect>
      </svg>
    </button>
  </div>
</div>
"""

_VOICE_CSS = """
* {
  box-sizing: border-box;
}
.vo-voice-wrap {
  width: 100%;
  height: 40px;
  display: flex;
  align-items: center;
  justify-content: center;
}
[hidden] {
  display: none !important;
}
.vo-btn {
  border-radius: 8px;
  border: 1px solid #CBD5E1;
  background: #F8FAFC;
  color: #1E293B;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all 0.18s ease;
  padding: 0;
  height: 40px;
}
.vo-mic-btn {
  width: 100%;
}
.vo-mic-btn:hover {
  background: #EFF6FF;
  border-color: #2563EB;
  color: #2563EB;
}
.vo-active-group {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 5px;
}
.vo-active-group[hidden] {
  display: none !important;
}
.vo-pause-btn,
.vo-stop-btn {
  flex: 1 1 0;
  min-width: 0;
  height: 40px;
}
.vo-pause-btn {
  background: #EFF6FF;
  border-color: #93C5FD;
  color: #1D4ED8;
}
.vo-pause-btn:hover {
  background: #DBEAFE;
  border-color: #3B82F6;
}
.vo-voice-wrap[data-state="paused"] .vo-pause-btn {
  background: #FEF3C7;
  border-color: #FCD34D;
  color: #B45309;
}
.vo-stop-btn {
  background: #FEF2F2;
  border-color: #FCA5A5;
  color: #DC2626;
  animation: vo-pulse-ring 1.6s infinite;
}
.vo-voice-wrap[data-state="paused"] .vo-stop-btn {
  animation: none;
}
.vo-stop-btn:hover {
  background: #FEE2E2;
  border-color: #EF4444;
  color: #B91C1C;
}
@keyframes vo-pulse-ring {
  0% { box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.35); }
  70% { box-shadow: 0 0 0 6px rgba(239, 68, 68, 0); }
  100% { box-shadow: 0 0 0 0 rgba(239, 68, 68, 0); }
}
"""

_VOICE_JS = """
export default function(component) {
  const { data, setTriggerValue, parentElement } = component;
  const wrap = parentElement.querySelector(".vo-voice-wrap");
  if (!wrap) return;

  // Always refresh runtime config (e.g. UI language) without duplicating listeners
  const langMap = { en: "en-IN", te: "te-IN", hi: "hi-IN" };
  const langCode = langMap[(data && data.language) || "en"] || "en-US";
  wrap.dataset.lang = langCode;

  if (wrap.dataset.voiceBound === "1") {
    return;
  }
  wrap.dataset.voiceBound = "1";

  const startBtn = wrap.querySelector('[data-role="start"]');
  const activeGroup = wrap.querySelector(".vo-active-group");
  const pauseBtn = wrap.querySelector('[data-role="pause"]');
  const stopBtn = wrap.querySelector('[data-role="stop"]');
  const iconPause = wrap.querySelector(".vo-icon-pause");
  const iconResume = wrap.querySelector(".vo-icon-resume");

  let state = "idle"; // idle | listening | paused
  let recognition = null;
  let mediaStream = null;
  let audioCtx = null;
  let processor = null;
  let sourceNode = null;
  let pcmChunks = [];
  let sourceSampleRate = 16000;
  let finalText = "";
  let interimText = "";
  let stopping = false;

  function setUiState(next) {
    state = next;
    wrap.dataset.state = next;
    if (next === "idle") {
      startBtn.hidden = false;
      startBtn.style.display = "inline-flex";
      activeGroup.hidden = true;
      activeGroup.style.display = "none";
      iconPause.style.display = "block";
      iconResume.style.display = "none";
      pauseBtn.title = "Pause voice input";
    } else if (next === "listening") {
      startBtn.hidden = true;
      startBtn.style.display = "none";
      activeGroup.hidden = false;
      activeGroup.style.display = "flex";
      iconPause.style.display = "block";
      iconResume.style.display = "none";
      pauseBtn.title = "Pause voice input";
    } else if (next === "paused") {
      startBtn.hidden = true;
      startBtn.style.display = "none";
      activeGroup.hidden = false;
      activeGroup.style.display = "flex";
      iconPause.style.display = "none";
      iconResume.style.display = "block";
      pauseBtn.title = "Resume voice input";
    }
  }

  function resampleTo16k(floatArr, srcRate) {
    if (!floatArr || !floatArr.length) return new Int16Array(0);
    const targetRate = 16000;
    let outLen = floatArr.length;
    let samples = floatArr;
    if (srcRate !== targetRate && floatArr.length > 1) {
      outLen = Math.max(1, Math.round(floatArr.length * targetRate / srcRate));
      const resampled = new Float32Array(outLen);
      const ratio = (floatArr.length - 1) / Math.max(1, outLen - 1);
      for (let i = 0; i < outLen; i++) {
        const pos = i * ratio;
        const lo = Math.floor(pos);
        const hi = Math.min(floatArr.length - 1, lo + 1);
        const frac = pos - lo;
        resampled[i] = floatArr[lo] * (1 - frac) + floatArr[hi] * frac;
      }
      samples = resampled;
    }
    const pcm16 = new Int16Array(samples.length);
    for (let i = 0; i < samples.length; i++) {
      const clamped = Math.max(-1, Math.min(1, samples[i]));
      pcm16[i] = clamped < 0 ? Math.round(clamped * 32768) : Math.round(clamped * 32767);
    }
    return pcm16;
  }

  function encodeWavBase64(chunks, sampleRate) {
    let totalLen = 0;
    for (const c of chunks) totalLen += c.length;
    if (totalLen === 0) return "";
    const merged = new Float32Array(totalLen);
    let offset = 0;
    for (const c of chunks) {
      merged.set(c, offset);
      offset += c.length;
    }
    const pcm16 = resampleTo16k(merged, sampleRate);
    if (!pcm16.length) return "";
    const wavLen = 44 + pcm16.length * 2;
    const buf = new ArrayBuffer(wavLen);
    const view = new DataView(buf);
    const writeStr = (off, s) => {
      for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + pcm16.length * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, 16000, true);
    view.setUint32(28, 32000, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, pcm16.length * 2, true);
    for (let i = 0; i < pcm16.length; i++) {
      view.setInt16(44 + i * 2, pcm16[i], true);
    }
    const bytes = new Uint8Array(buf);
    let bin = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
    }
    return btoa(bin);
  }

  function teardownAudio() {
    if (processor) {
      try { processor.disconnect(); } catch (_) {}
      processor = null;
    }
    if (sourceNode) {
      try { sourceNode.disconnect(); } catch (_) {}
      sourceNode = null;
    }
    if (audioCtx) {
      try { audioCtx.close(); } catch (_) {}
      audioCtx = null;
    }
    if (mediaStream) {
      try { mediaStream.getTracks().forEach((t) => t.stop()); } catch (_) {}
      mediaStream = null;
    }
  }

  function startRecognitionSegment() {
    const SpeechRec = globalThis.SpeechRecognition || globalThis.webkitSpeechRecognition;
    if (!SpeechRec) return;
    try {
      const rec = new SpeechRec();
      rec.lang = wrap.dataset.lang || "en-US";
      rec.continuous = true;
      rec.interimResults = true;
      rec.maxAlternatives = 1;

      rec.onresult = (event) => {
        let localFinal = "";
        let localInterim = "";
        for (let i = 0; i < event.results.length; i++) {
          const transcript = (event.results[i][0] && event.results[i][0].transcript) || "";
          if (event.results[i].isFinal) {
            localFinal += transcript + " ";
          } else {
            localInterim += transcript + " ";
          }
        }
        if (localFinal.trim()) {
          rec._segmentFinal = localFinal.trim();
        }
        interimText = localInterim.trim();
      };

      rec.onend = () => {
        if (rec._segmentFinal) {
          finalText = (finalText + " " + rec._segmentFinal).trim();
          rec._segmentFinal = "";
        }
        if (state === "listening" && !stopping) {
          startRecognitionSegment();
        }
      };

      rec.onerror = () => {};
      recognition = rec;
      rec.start();
    } catch (_) {
      recognition = null;
    }
  }

  function stopRecognitionSegment() {
    if (recognition) {
      const current = recognition;
      recognition = null;
      try { current.stop(); } catch (_) {}
    }
  }

  async function beginCapture() {
    finalText = "";
    interimText = "";
    pcmChunks = [];
    stopping = false;
    setUiState("listening");

    // 1. Live Web Speech API (must initialize inside click gesture for Safari/Chrome)
    startRecognitionSegment();

    // 2. Simultaneous PCM capture (create AudioContext inside click gesture for Safari)
    const AudioCtx = globalThis.AudioContext || globalThis.webkitAudioContext;
    if (AudioCtx) {
      try {
        audioCtx = new AudioCtx();
        if (audioCtx.state === "suspended") {
          audioCtx.resume().catch(() => {});
        }
        sourceSampleRate = audioCtx.sampleRate || 16000;
      } catch (_) {
        audioCtx = null;
      }
    }

    if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
      try {
        mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        if (audioCtx) {
          sourceNode = audioCtx.createMediaStreamSource(mediaStream);
          processor = audioCtx.createScriptProcessor(4096, 1, 1);
          processor.onaudioprocess = (e) => {
            if (state === "listening") {
              const input = e.inputBuffer.getChannelData(0);
              pcmChunks.push(new Float32Array(input));
            }
          };
          sourceNode.connect(processor);
          const muteGain = audioCtx.createGain();
          muteGain.gain.value = 0;
          processor.connect(muteGain);
          muteGain.connect(audioCtx.destination);
        }
      } catch (err) {
        if (!recognition) {
          setUiState("idle");
          teardownAudio();
          setTriggerValue("voice_payload", JSON.stringify({
            id: String(Date.now()),
            text: "",
            audio_b64: "",
            error: (err && err.name) || "mic-denied"
          }));
        }
      }
    }
  }

  startBtn.addEventListener("click", () => {
    if (state === "idle") {
      beginCapture();
    }
  });

  pauseBtn.addEventListener("click", () => {
    if (state === "listening") {
      setUiState("paused");
      stopRecognitionSegment();
      if (interimText) {
        finalText = (finalText + " " + interimText).trim();
        interimText = "";
      }
    } else if (state === "paused") {
      setUiState("listening");
      startRecognitionSegment();
    }
  });

  stopBtn.addEventListener("click", () => {
    if (state === "idle") return;
    stopping = true;
    const savedState = state;
    setUiState("idle");
    stopRecognitionSegment();

    setTimeout(() => {
      teardownAudio();
      const spoken = (finalText + " " + interimText).replace(/\\s+/g, " ").trim();
      const audioB64 = savedState !== "idle" ? encodeWavBase64(pcmChunks, sourceSampleRate) : "";
      pcmChunks = [];
      finalText = "";
      interimText = "";
      stopping = false;

      setTriggerValue("voice_payload", JSON.stringify({
        id: Date.now() + "-" + Math.random().toString(36).slice(2, 8),
        text: spoken,
        audio_b64: audioB64,
        error: ""
      }));
    }, 180);
  });

  return () => {
    stopping = true;
    stopRecognitionSegment();
    teardownAudio();
  };
}
"""

# Register component once at module import time (per Streamlit v2 contract)
_VOICE_BUTTON_COMPONENT = st.components.v2.component(
    "vitaloptima_voice_control",
    html=_VOICE_HTML,
    css=_VOICE_CSS,
    js=_VOICE_JS,
)


def _resolve_spoken_query(payload: dict, language: str = "en") -> tuple[str, str]:
    """
    Resolve captured browser voice payload into a clean normalized query string.
    Silently uses configured backend speech models (Wispr Flow / Whisper / Gemini Audio)
    when active in environment, seamlessly falling back to live browser speech transcript.
    Returns: (query_text, user_friendly_error)
    """
    err_code = str(payload.get("error") or "").strip()
    if err_code:
        if "denied" in err_code.lower() or "notallowed" in err_code.lower():
            return "", t("voice_mic_denied")
        return "", t("voice_no_speech_warn")

    browser_text = normalize_clinical_transcript(str(payload.get("text") or ""))
    audio_b64 = str(payload.get("audio_b64") or "").strip()

    # Use server speech backend automatically if any backend model is configured
    if audio_b64:
        try:
            svc = VoiceTranscriptionService()
            if any(e["configured"] for e in svc.list_engines()):
                wav_bytes = base64.b64decode(audio_b64)
                res = svc.transcribe_audio(wav_bytes, engine="auto", language=language)
                if res.get("status") == "ok" and (res.get("text") or "").strip():
                    return res["text"].strip(), ""
        except Exception as exc:
            logger.debug("Server voice fallback to live transcript: %s", exc)

    if browser_text:
        return browser_text, ""

    return "", t("voice_no_speech_warn")


def render_voice_query_widget(
    key_prefix: str,
    language: str = "en",
    compact: bool = True,
) -> Optional[str]:
    """
    Render the compact microphone/pause/stop control and return a transcribed query
    only when a new Stop trigger fires cleanly.
    """
    _ = compact  # kept for clean call-site parity
    last_id_key = f"{key_prefix}_voice_last_id"
    err_key = f"{key_prefix}_voice_msg"

    if last_id_key not in st.session_state:
        st.session_state[last_id_key] = ""
    if err_key not in st.session_state:
        st.session_state[err_key] = ""

    try:
        result = _VOICE_BUTTON_COMPONENT(
            key=f"{key_prefix}_voice_ctrl",
            data={"language": (language or "en").lower()},
            on_voice_payload_change=lambda: None,
        )
    except Exception:
        result = None

    raw_payload = getattr(result, "voice_payload", None)
    if raw_payload:
        try:
            payload = json.loads(raw_payload) if isinstance(raw_payload, str) else dict(raw_payload)
        except Exception:
            payload = {}

        clip_id = str(payload.get("id") or "")
        if clip_id and clip_id != st.session_state[last_id_key]:
            st.session_state[last_id_key] = clip_id
            query_text, friendly_err = _resolve_spoken_query(payload, language=language)
            st.session_state[err_key] = friendly_err
            if query_text:
                st.session_state[err_key] = ""
                return query_text

    return None
