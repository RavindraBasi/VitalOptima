"""
Automated tests for R5.2 Stage 2: Buzzer & Multilingual Voice Notifications.

Covers:
1. Backend service (`services/alert_audio.py`):
   - SQLite preference persistence (`get_audio_preferences`, `save_audio_preferences`, `set_temporary_mute`)
   - Severity-to-sound-mode mapping
   - Multilingual spoken announcement formatting (`en-IN`, `te-IN`, `hi-IN`) & safe fallback
   - Baseline snapshot, mute/disable backlog suppression, priority sorting, and rerun deduplication
2. Streamlit UI (`AppTest`):
   - Settings view renders audio/voice controls & test buttons
   - Dashboard renders audio activation & mute/resume strip
3. Browser JS Controller (`static/js/alert_audio_controller.js` via Node.js):
   - Web Audio API unlock, blocked/unavailable graceful fallback, critical vs warning tones
   - SpeechSynthesis locale voice matching (`en-IN`, `te-IN`, `hi-IN`), delayed `onvoiceschanged`, missing voice handling
   - Priority queue (`CRITICAL` before `WARNING`), `localStorage` deduplication, and immediate queue purge + `cancel()` on mute
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from db.database import init_db
from localization.translator import set_current_language
from services.alert_audio import (
    SPEECH_LOCALE_MAP,
    build_spoken_announcement,
    detect_new_audio_alerts,
    get_audio_preferences,
    get_speech_locale,
    save_audio_preferences,
    set_temporary_mute,
    severity_to_sound_mode,
)


@pytest.fixture()
def temp_db(tmp_path):
    db_file = tmp_path / "test_audio.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_preferences (
            pref_key TEXT PRIMARY KEY,
            pref_value TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    conn.close()
    return str(db_file)


def test_audio_preferences_persistence(temp_db):
    defaults = get_audio_preferences(db_path=temp_db)
    assert defaults["sound_enabled"] is True
    assert defaults["voice_enabled"] is True
    assert defaults["muted"] is False
    assert 0.0 <= defaults["volume"] <= 1.0

    saved = save_audio_preferences(
        sound_enabled=False,
        voice_enabled=True,
        muted=True,
        volume=0.8,
        db_path=temp_db,
    )
    assert saved == {
        "sound_enabled": False,
        "voice_enabled": True,
        "muted": True,
        "volume": 0.8,
    }

    reloaded = get_audio_preferences(db_path=temp_db)
    assert reloaded == saved

    resumed = set_temporary_mute(False, db_path=temp_db)
    assert resumed["muted"] is False
    assert resumed["sound_enabled"] is False
    assert resumed["voice_enabled"] is True
    assert resumed["volume"] == 0.8


def test_severity_to_sound_mode():
    assert severity_to_sound_mode("CRITICAL") == "critical_buzzer"
    assert severity_to_sound_mode("critical") == "critical_buzzer"
    assert severity_to_sound_mode("WARNING") == "warning_tone"
    assert severity_to_sound_mode("INFO") == "none"
    assert severity_to_sound_mode("SUCCESS") == "none"
    assert severity_to_sound_mode(None) == "none"


def test_speech_locale_mapping():
    assert SPEECH_LOCALE_MAP == {"en": "en-IN", "te": "te-IN", "hi": "hi-IN"}
    assert get_speech_locale("en") == "en-IN"
    assert get_speech_locale("te") == "te-IN"
    assert get_speech_locale("hi") == "hi-IN"
    assert get_speech_locale("unknown") in ("en-IN", "te-IN", "hi-IN")

    # Telugu test phrase & spoken prefixes contain genuine Telugu Unicode script
    from localization.translations import TRANSLATIONS
    te_phrase = TRANSLATIONS["te"]["audio_test_voice_phrase"]
    assert any(0x0C00 <= ord(c) <= 0x0C7F for c in te_phrase)
    for k in ("spoken_critical_prefix", "spoken_warning_prefix", "spoken_info_prefix", "spoken_success_prefix"):
        assert any(0x0C00 <= ord(c) <= 0x0C7F for c in TRANSLATIONS["te"][k])


def test_build_spoken_announcement_multilingual_and_safe_fallback():
    alert = {
        "alert_id": "alt-1",
        "severity": "CRITICAL",
        "title_key": "alert_staffing_gap_title",
        "params": {"department": "ICU"},
        "title": "Critical Staff Shortage (ICU)",
    }

    en_text = build_spoken_announcement(alert, lang="en")
    te_text = build_spoken_announcement(alert, lang="te")
    hi_text = build_spoken_announcement(alert, lang="hi")

    assert "ICU" in en_text
    assert en_text != te_text
    assert en_text != hi_text
    assert any(ord(c) >= 0x0C00 and ord(c) <= 0x0C7F for c in te_text)
    assert any(ord(c) >= 0x0900 and ord(c) <= 0x097F for c in hi_text)

    # Unknown title_key when Telugu/Hindi is active must NOT speak raw English title as Telugu/Hindi
    untranslated_alert = {
        "alert_id": "alt-2",
        "severity": "CRITICAL",
        "title_key": "nonexistent_translation_key",
        "title": "Raw English Only Title",
    }
    te_safe = build_spoken_announcement(untranslated_alert, lang="te")
    hi_safe = build_spoken_announcement(untranslated_alert, lang="hi")
    assert "Raw English Only Title" not in te_safe
    assert "Raw English Only Title" not in hi_safe
    assert any(ord(c) >= 0x0C00 and ord(c) <= 0x0C7F for c in te_safe)
    assert any(ord(c) >= 0x0900 and ord(c) <= 0x097F for c in hi_safe)


def test_detect_new_audio_alerts_baseline_dedup_mute_and_priority():
    alerts = [
        {
            "alert_id": "w1",
            "severity": "WARNING",
            "title_key": "alert_low_stock_title",
            "title_params": {"item": "Masks"},
        },
        {
            "alert_id": "c1",
            "severity": "CRITICAL",
            "title_key": "alert_staff_shortage_title",
            "title_params": {"dept": "ICU"},
        },
        {
            "alert_id": "i1",
            "severity": "INFO",
            "title_key": "alert_forecast_done_title",
            "title_params": {},
        },
    ]

    # 1. Initial baseline load: records IDs without triggering audio replay
    dispatched, seen = detect_new_audio_alerts(
        alerts,
        seen_ids=set(),
        initialize_baseline=True,
        lang="en",
        prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
    )
    assert dispatched == []
    assert seen == {"w1", "c1", "i1"}

    # 2. Rerun with same alerts -> no duplicates
    dispatched_rerun, seen = detect_new_audio_alerts(
        alerts,
        seen_ids=seen,
        initialize_baseline=False,
        lang="en",
        prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
    )
    assert dispatched_rerun == []

    # 3. New WARNING + CRITICAL arrive together -> CRITICAL sorted first, INFO skipped
    new_batch = alerts + [
        {
            "alert_id": "w2",
            "severity": "WARNING",
            "title_key": "alert_low_stock_title",
            "title_params": {"item": "Gloves"},
        },
        {
            "alert_id": "c2",
            "severity": "CRITICAL",
            "title_key": "alert_staff_shortage_title",
            "title_params": {"dept": "Emergency"},
        },
        {
            "alert_id": "i2",
            "severity": "INFO",
            "title_key": "alert_forecast_done_title",
            "title_params": {},
        },
    ]
    dispatched_new, seen = detect_new_audio_alerts(
        new_batch,
        seen_ids=seen,
        initialize_baseline=False,
        lang="en",
        prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
    )
    assert [a["alert_id"] for a in dispatched_new] == ["c2", "w2"]
    assert dispatched_new[0]["sound_mode"] == "critical_buzzer"
    assert dispatched_new[1]["sound_mode"] == "warning_tone"

    # 4. While muted -> seen_ids advances so unmuting later does NOT replay stale backlog
    muted_batch = new_batch + [
        {
            "alert_id": "c3",
            "severity": "CRITICAL",
            "title_key": "alert_staff_shortage_title",
            "title_params": {"dept": "Cardiology"},
        }
    ]
    dispatched_muted, seen = detect_new_audio_alerts(
        muted_batch,
        seen_ids=seen,
        initialize_baseline=False,
        lang="en",
        prefs={"sound_enabled": True, "voice_enabled": True, "muted": True},
    )
    assert dispatched_muted == []
    assert "c3" in seen

    dispatched_unmuted, seen = detect_new_audio_alerts(
        muted_batch,
        seen_ids=seen,
        initialize_baseline=False,
        lang="en",
        prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
    )
    assert dispatched_unmuted == []


def test_js_controller_via_node():
    js_path = ROOT_DIR / "static" / "js" / "alert_audio_controller.js"
    assert js_path.exists()

    node_script = r"""
const assert = require("assert");
const path = require("path");
const { createController, LEDGER_KEY } = require(process.argv[1]);

function makeStorage() {
  const store = {};
  return {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
    _raw: store,
  };
}

function makeMockEnv(opts = {}) {
  const oscLog = [];
  const spokenLog = [];
  let cancelCount = 0;
  let voices = opts.voices || [
    { lang: "en-IN", name: "Rishi" },
    { lang: "hi-IN", name: "Lekha" },
    { lang: "te-IN", name: "Chitra" },
  ];

  function FakeAudioContext() {
    this.state = opts.initialAudioState || "suspended";
    this.currentTime = 0;
    this.destination = {};
    this.resume = () => {
      if (opts.blockAudio) return Promise.reject(new Error("NotAllowedError"));
      this.state = "running";
      return Promise.resolve();
    };
    this.createOscillator = () => {
      const osc = {
        type: "sine",
        frequency: { setValueAtTime: (f, t) => oscLog.push({ f, t }) },
        connect: () => {},
        start: () => {},
        stop: () => {},
      };
      return osc;
    };
    this.createGain = () => ({
      gain: {
        setValueAtTime: () => {},
        exponentialRampToValueAtTime: () => {},
      },
      connect: () => {},
    });
  }

  const speechSynthesis = opts.noSpeech ? null : {
    onvoiceschanged: null,
    getVoices: () => voices,
    speak: (utt) => {
      spokenLog.push({ text: utt.text, lang: utt.lang, voice: utt.voice ? utt.voice.name : null });
      if (opts.triggerError) {
        if (utt.onerror) utt.onerror({ error: opts.triggerError });
      } else if (utt.onend) {
        utt.onend();
      }
    },
    cancel: () => { cancelCount += 1; },
  };

  function FakeUtterance(text) {
    this.text = text;
    this.lang = "";
    this.voice = null;
    this.volume = 1;
    this.rate = 1;
    this.onend = null;
    this.onerror = null;
  }

  function FakeAudio(src) {
    this.src = src;
    this.volume = 1;
    this.currentTime = 0;
    this.paused = false;
    this.onended = null;
    this.onerror = null;
    this.pause = () => { this.paused = true; audioPauseCount += 1; };
    this.play = () => {
      htmlAudioLog.push({ src: this.src, volume: this.volume, instance: this });
      if (opts.blockHtmlAudio) {
        return Promise.reject(new Error("NotAllowedError"));
      }
      if (!opts.holdHtmlAudio && this.onended) {
        this.onended();
      }
      return Promise.resolve();
    };
  }
  const htmlAudioLog = [];
  let audioPauseCount = 0;

  const storage = makeStorage();
  const ctrl = createController({
    window: {
      AudioContext: opts.noAudio ? null : FakeAudioContext,
      navigator: { userAgent: opts.userAgent || "" },
    },
    localStorage: storage,
    speechSynthesis,
    SpeechSynthesisUtterance: opts.noSpeech ? null : FakeUtterance,
    AudioContext: opts.noAudio ? null : FakeAudioContext,
    Audio: opts.noHtmlAudio ? null : FakeAudio,
  });

  return {
    ctrl,
    oscLog,
    spokenLog,
    htmlAudioLog,
    storage,
    getCancelCount: () => cancelCount,
    getAudioPauseCount: () => audioPauseCount,
    setVoices: (v) => {
      voices = v;
      if (speechSynthesis && typeof speechSynthesis.onvoiceschanged === "function") {
        speechSynthesis.onvoiceschanged();
      }
    },
  };
}

(async () => {
  // 1. Unlock + critical vs warning tones + voice locale matching
  const env1 = makeMockEnv();
  const unlocked = await env1.ctrl.unlockAudio();
  assert.strictEqual(unlocked.ok, true);
  assert.strictEqual(env1.ctrl.getState().audioStatus, "enabled");

  assert.strictEqual(env1.ctrl.selectVoiceForLocale(env1.ctrl.getState().voices, "te-IN").name, "Chitra");
  assert.strictEqual(env1.ctrl.selectVoiceForLocale(env1.ctrl.getState().voices, "hi-IN").name, "Lekha");
  assert.strictEqual(env1.ctrl.selectVoiceForLocale(env1.ctrl.getState().voices, "en-IN").name, "Rishi");

  // 2. Priority queue (CRITICAL ahead of WARNING) + deduplication + 3-pulse 590ms critical buzzer
  env1.ctrl.enqueueAlerts(
    [
      { alert_id: "w-1", severity: "WARNING", sound_mode: "warning_tone", spoken_text: "Warn 1", locale: "en-IN" },
      { alert_id: "c-1", severity: "CRITICAL", sound_mode: "critical_buzzer", spoken_text: "Crit 1", locale: "te-IN" },
    ],
    { soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "te-IN" }
  );

  assert.strictEqual(env1.spokenLog.length, 2);
  assert.strictEqual(env1.spokenLog[0].text, "Crit 1");
  assert.strictEqual(env1.spokenLog[0].voice, "Chitra");
  assert.strictEqual(env1.spokenLog[1].text, "Warn 1");
  // Critical 3-pulse pattern: 1046.5Hz at 0.00s, 1046.5Hz at 0.22s, 1318.5Hz at 0.44s (590ms total)
  assert.strictEqual(env1.oscLog.length, 3);
  assert.strictEqual(env1.oscLog[0].f, 1046.5);
  assert.strictEqual(env1.oscLog[0].t, 0.00);
  assert.strictEqual(env1.oscLog[1].f, 1046.5);
  assert.ok(Math.abs(env1.oscLog[1].t - 0.22) < 1e-6);
  assert.strictEqual(env1.oscLog[2].f, 1318.5);
  assert.ok(Math.abs(env1.oscLog[2].t - 0.44) < 1e-6);

  // Explicit warning test tone: 2-tone 340ms chime (587.33Hz at 0.00s, 783.99Hz at 0.16s)
  env1.ctrl.playBuzzer("warning_tone", 0.5, { force: true });
  assert.ok(env1.oscLog.some((x) => x.f === 587.33 && x.t === 0.00));
  assert.ok(env1.oscLog.some((x) => x.f === 783.99 && Math.abs(x.t - 0.16) < 1e-6));

  // Duplicate IDs skipped on subsequent rerun/refresh
  env1.ctrl.enqueueAlerts(
    [{ alert_id: "c-1", severity: "CRITICAL", sound_mode: "critical_buzzer", spoken_text: "Crit 1", locale: "te-IN" }],
    { soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "te-IN" }
  );
  assert.strictEqual(env1.spokenLog.length, 2);
  assert.strictEqual(env1.ctrl.isDelivered("c-1"), true);

  // 3. Delayed onvoiceschanged + missing Telugu voice sets missingVoiceForLocale
  const env2 = makeMockEnv({ voices: [] });
  await env2.ctrl.unlockAudio();
  env2.setVoices([{ lang: "en-IN", name: "Rishi" }]);
  env2.ctrl.enqueueAlerts(
    [{ alert_id: "c-te", severity: "CRITICAL", sound_mode: "critical_buzzer", spoken_text: "తెలుగు హెచ్చరిక", locale: "te-IN" }],
    { soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "te-IN" }
  );
  assert.strictEqual(env2.ctrl.getState().missingVoiceForLocale, "te-IN");
  // Sound still played, speech did NOT speak Telugu text using English voice
  assert.strictEqual(env2.spokenLog.length, 0);
  assert.ok(env2.oscLog.length > 0);

  // 4. Mute purges queue & cancels speechSynthesis
  env1.ctrl.setConfig({ soundEnabled: true, voiceEnabled: true, muted: true, volume: 0.5, locale: "en-IN" });
  assert.ok(env1.getCancelCount() >= 1);
  assert.strictEqual(env1.ctrl.getState().queue.length, 0);

  // 5. Blocked/unavailable AudioContext & SpeechSynthesis never throws
  const env3 = makeMockEnv({ noAudio: true, noSpeech: true });
  const unlocked3 = await env3.ctrl.unlockAudio();
  assert.strictEqual(unlocked3.ok, false);
  env3.ctrl.enqueueAlerts(
    [{ alert_id: "c-3", severity: "CRITICAL", sound_mode: "critical_buzzer", spoken_text: "Test", locale: "en-IN" }],
    { soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "en-IN" }
  );
  // 6. Sound responsiveness: critical sound plays immediately & preempts ongoing warning voice
  const asyncOsc = [];
  const asyncSpoken = [];
  let asyncCancel = 0;
  function AsyncAudioCtx() {
    this.state = "running";
    this.currentTime = 0;
    this.destination = {};
    this.resume = () => Promise.resolve();
    this.createOscillator = () => ({
      type: "sine",
      frequency: { setValueAtTime: (f, t) => asyncOsc.push({ f, t }) },
      connect: () => {},
      start: () => {},
      stop: () => {},
    });
    this.createGain = () => ({
      gain: { setValueAtTime: () => {}, exponentialRampToValueAtTime: () => {} },
      connect: () => {},
    });
  }
  const asyncSpeech = {
    onvoiceschanged: null,
    getVoices: () => [{ lang: "en-IN", name: "Rishi" }],
    speak: (utt) => { asyncSpoken.push({ text: utt.text, rate: utt.rate }); }, // does NOT auto-fire onend
    cancel: () => { asyncCancel += 1; },
  };
  function AsyncUtt(t) { this.text = t; this.lang = ""; this.voice = null; this.volume = 1; this.rate = 1; this.pitch = 1; this.onend = null; this.onerror = null; }
  const envAsync = createController({
    window: { AudioContext: AsyncAudioCtx },
    localStorage: makeStorage(),
    speechSynthesis: asyncSpeech,
    SpeechSynthesisUtterance: AsyncUtt,
    AudioContext: AsyncAudioCtx,
  });
  await envAsync.unlockAudio();
  envAsync.enqueueAlerts(
    [{ alert_id: "w-slow", severity: "WARNING", sound_mode: "warning_tone", spoken_text: "Long warning", locale: "en-IN" }],
    { soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "en-IN" }
  );
  assert.strictEqual(asyncSpoken.length, 1);
  assert.strictEqual(asyncSpoken[0].rate, 1.05);
  // Now CRITICAL arrives while warning voice is still speaking (isProcessing === true)
  envAsync.enqueueAlerts(
    [{ alert_id: "c-fast", severity: "CRITICAL", sound_mode: "critical_buzzer", spoken_text: "Critical now", locale: "en-IN" }],
    { soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "en-IN" }
  );
  // Critical buzzer played immediately & cancelled ongoing warning speech to speak critical right away
  assert.ok(asyncOsc.some((x) => x.f === 1046.5));
  assert.ok(asyncCancel >= 1);
  assert.strictEqual(asyncSpoken[1].text, "Critical now");
  // 7. Telugu locale normalization (te_IN, te, tel), async voiceschanged retry, and no-restart recovery
  const envTe = makeMockEnv({ voices: [] });
  await envTe.ctrl.unlockAudio();
  let lastDiag = null;
  envTe.ctrl.setStatusListener((d) => { lastDiag = d; });
  envTe.ctrl.setConfig({ soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "te-IN" });

  // Attempt Telugu test speech while voices[] is still empty (async loading)
  const spokeBeforeLoad = envTe.ctrl.speakText("తెలుగు పరీక్ష", "te-IN", 0.5, null, { force: true, cancelExisting: true });
  assert.strictEqual(spokeBeforeLoad, false);
  assert.strictEqual(envTe.ctrl.getState().missingVoiceForLocale, "te-IN");

  // Browser finishes loading voices with te_IN (underscore variant) -> auto-retries without restart
  envTe.setVoices([
    { lang: "en-IN", name: "Rishi" },
    { lang: "hi-IN", name: "Lekha" },
    { lang: "te_IN", name: "Google తెలుగు" },
  ]);
  assert.strictEqual(envTe.ctrl.getState().missingVoiceForLocale, null);
  assert.strictEqual(envTe.spokenLog.length, 1);
  assert.strictEqual(envTe.spokenLog[0].voice, "Google తెలుగు");
  assert.strictEqual(envTe.spokenLog[0].text, "తెలుగు పరీక్ష");
  assert.strictEqual(lastDiag.missingVoice, false);
  assert.strictEqual(lastDiag.matchedVoice.name, "Google తెలుగు");

  // Base 'te' and ISO 'tel' matching work without matching 'en'/'hi'
  assert.strictEqual(envTe.ctrl.selectVoiceForLocale([{ lang: "te", name: "TeBase" }], "te-IN").name, "TeBase");
  assert.strictEqual(envTe.ctrl.selectVoiceForLocale([{ lang: "tel", name: "TeISO" }], "te-IN").name, "TeISO");
  assert.strictEqual(envTe.ctrl.selectVoiceForLocale([{ lang: "en-IN", name: "Rishi" }, { lang: "hi-IN", name: "Lekha" }], "te-IN"), null);

  // 8. Chrome vs Edge diagnostics, utterance error capture, generic 'te', and missing Chrome Telugu voice
  const chromeUA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
  const edgeUA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0";

  // 8a. Chrome with no Telugu voice -> missingVoice=true, isChrome=true, zero fallback to en/hi
  const envChromeNoTe = makeMockEnv({
    userAgent: chromeUA,
    voices: [{ lang: "en-US", name: "Google US English" }, { lang: "hi-IN", name: "Google हिन्दी" }],
  });
  const diagNoTe = envChromeNoTe.ctrl.getVoiceDiagnostics("te-IN");
  assert.strictEqual(diagNoTe.isChrome, true);
  assert.strictEqual(diagNoTe.isEdge, false);
  assert.strictEqual(diagNoTe.missingVoice, true);
  assert.strictEqual(diagNoTe.localeVoiceCount, 0);
  assert.strictEqual(diagNoTe.totalVoices, 2);
  assert.strictEqual(envChromeNoTe.ctrl.speakText("తెలుగు", "te-IN", 0.5, null, { force: true }), false);
  assert.strictEqual(envChromeNoTe.spokenLog.length, 0);

  // 8b. Chrome with generic 'te' voice -> works
  const envChromeGenTe = makeMockEnv({
    userAgent: chromeUA,
    voices: [{ lang: "te", name: "Chrome Telugu" }],
  });
  const diagGenTe = envChromeGenTe.ctrl.getVoiceDiagnostics("te-IN");
  assert.strictEqual(diagGenTe.isChrome, true);
  assert.strictEqual(diagGenTe.missingVoice, false);
  assert.strictEqual(diagGenTe.localeVoiceCount, 1);
  assert.strictEqual(envChromeGenTe.ctrl.speakText("తెలుగు", "te-IN", 0.5, null, { force: true }), true);
  assert.strictEqual(envChromeGenTe.spokenLog[0].voice, "Chrome Telugu");

  // 8c. Chrome utterance error -> captured in lastSpeechError & playbackStatus='error'
  const envChromeErr = makeMockEnv({
    userAgent: chromeUA,
    voices: [{ lang: "te-IN", name: "Chrome Te-IN" }],
    triggerError: "synthesis-failed",
  });
  envChromeErr.ctrl.speakText("తెలుగు", "te-IN", 0.5, null, { force: true });
  const diagErr = envChromeErr.ctrl.getVoiceDiagnostics("te-IN");
  assert.strictEqual(diagErr.lastSpeechError, "synthesis-failed");
  assert.strictEqual(diagErr.playbackStatus, "error");

  // 8d. Edge with Microsoft Shruti Online Telugu -> isEdge=true, works cleanly
  const envEdge = makeMockEnv({
    userAgent: edgeUA,
    voices: [{ lang: "te-IN", name: "Microsoft Shruti Online (Natural) - Telugu (India)" }],
  });
  const diagEdge = envEdge.ctrl.getVoiceDiagnostics("te-IN");
  assert.strictEqual(diagEdge.isEdge, true);
  assert.strictEqual(diagEdge.isChrome, false);
  assert.strictEqual(diagEdge.missingVoice, false);
  assert.strictEqual(envEdge.ctrl.speakText("తెలుగు", "te-IN", 0.5, null, { force: true }), true);
  assert.strictEqual(envEdge.spokenLog[0].voice, "Microsoft Shruti Online (Natural) - Telugu (India)");

  // 9. Chrome local Piper HTMLAudioElement fallback, Edge native preference, preemption, mute & error capture
  const envChromeLocal = makeMockEnv({
    userAgent: chromeUA,
    voices: [{ lang: "en-US", name: "Google US English" }, { lang: "hi-IN", name: "Google हिन्दी" }],
    holdHtmlAudio: true,
  });
  envChromeLocal.ctrl.setConfig({
    soundEnabled: true,
    voiceEnabled: true,
    muted: false,
    volume: 0.6,
    locale: "te-IN",
    localProvider: { available: true, provider: "piper_local", model_name: "te_IN-padmavathi-medium" },
  });
  const diagLocal = envChromeLocal.ctrl.getVoiceDiagnostics("te-IN");
  assert.strictEqual(diagLocal.activeProvider, "local_piper_tts");
  assert.strictEqual(diagLocal.missingVoice, false);

  // WARNING local audio starts playing and is held open
  envChromeLocal.ctrl.enqueueAlerts(
    [{ alert_id: "te-w1", severity: "WARNING", sound_mode: "warning_tone", spoken_text: "హెచ్చరిక", audio_data_uri: "data:audio/wav;base64,AAAA", locale: "te-IN" }],
    null
  );
  assert.strictEqual(envChromeLocal.htmlAudioLog.length, 1);
  assert.strictEqual(envChromeLocal.htmlAudioLog[0].volume, 0.6);

  // CRITICAL arrives -> preempts & pauses active WARNING HTMLAudioElement, then plays CRITICAL
  envChromeLocal.ctrl.enqueueAlerts(
    [{ alert_id: "te-c1", severity: "CRITICAL", sound_mode: "critical_buzzer", spoken_text: "క్లిష్టం", audio_data_uri: "data:audio/wav;base64,BBBB", locale: "te-IN" }],
    null
  );
  assert.ok(envChromeLocal.getAudioPauseCount() >= 1);
  assert.strictEqual(envChromeLocal.htmlAudioLog.length, 2);
  assert.strictEqual(envChromeLocal.htmlAudioLog[1].src, "data:audio/wav;base64,BBBB");

  // Mute stops active HTMLAudioElement & clears queue
  envChromeLocal.ctrl.setConfig({ muted: true });
  assert.ok(envChromeLocal.getAudioPauseCount() >= 2);
  assert.strictEqual(envChromeLocal.ctrl.getState().queue.length, 0);

  // Edge prefers native Telugu voice even when audio_data_uri is provided
  const envEdgePref = makeMockEnv({
    userAgent: edgeUA,
    voices: [{ lang: "te-IN", name: "Microsoft Shruti Online (Natural) - Telugu (India)" }],
  });
  envEdgePref.ctrl.enqueueAlerts(
    [{ alert_id: "te-edge", severity: "CRITICAL", sound_mode: "critical_buzzer", spoken_text: "క్లిష్టం", audio_data_uri: "data:audio/wav;base64,BBBB", locale: "te-IN" }],
    { soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "te-IN" }
  );
  assert.strictEqual(envEdgePref.spokenLog.length, 1);
  assert.strictEqual(envEdgePref.htmlAudioLog.length, 0);

  // Blocked HTMLAudioElement play() promise rejection captured cleanly
  const envBlockedHtml = makeMockEnv({
    userAgent: chromeUA,
    voices: [{ lang: "en-US", name: "Google US English" }],
    blockHtmlAudio: true,
  });
  envBlockedHtml.ctrl.speakText("హెచ్చరిక", "te-IN", 0.5, null, { force: true, audioDataUri: "data:audio/wav;base64,AAAA" });
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(envBlockedHtml.ctrl.getVoiceDiagnostics("te-IN").playbackStatus, "error");

  // 10. stopAllAudio immediately stops SpeechSynthesis + HTMLAudioElement + queue
  envChromeLocal.ctrl.setConfig({ muted: false });
  envChromeLocal.ctrl.enqueueAlerts(
    [{ alert_id: "te-stop", severity: "WARNING", sound_mode: "warning_tone", spoken_text: "హెచ్చరిక", audio_data_uri: "data:audio/wav;base64,AAAA", locale: "te-IN" }],
    null
  );
  envChromeLocal.ctrl.stopAllAudio();
  assert.strictEqual(envChromeLocal.ctrl.getState().queue.length, 0);
  assert.strictEqual(envChromeLocal.ctrl.getVoiceDiagnostics("te-IN").playbackStatus, "stopped");

  console.log("JS_CONTROLLER_OK");
})();
"""
    res = subprocess.run(
        ["node", "-e", node_script, str(js_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node test failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}"
    assert "JS_CONTROLLER_OK" in res.stdout


def test_apptest_settings_and_dashboard_audio_controls():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=20)
    at.run()

    # Click Get Started on landing page if present
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()

    # Authenticate as admin via quick_admin_btn if login screen appears
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    # Dashboard should render the audio status strip button
    btn_keys = [b.key for b in at.button if b.key]
    assert "btn_enable_audio_strip" in btn_keys or "btn_toggle_mute_strip" in btn_keys

    # Navigate to Settings
    at.session_state["current_page"] = "Settings"
    at.run()

    chk_keys = [c.key for c in at.checkbox if c.key]
    assert "set_audio_sound_chk" in chk_keys
    assert "set_audio_voice_chk" in chk_keys
    assert "set_audio_mute_chk" in chk_keys

    slider_keys = [s.key for s in at.slider if s.key]
    assert "set_audio_vol_slider" in slider_keys

    settings_btn_keys = [b.key for b in at.button if b.key]
    assert "btn_test_audio_sound" in settings_btn_keys
    assert "btn_test_audio_warning" in settings_btn_keys
    assert "btn_test_audio_voice" in settings_btn_keys
    assert "btn_save_audio_prefs" in settings_btn_keys
    assert "btn_trigger_test_warn" in settings_btn_keys
    assert "btn_trigger_test_crit" in settings_btn_keys
    assert "btn_stop_test_audio" in settings_btn_keys
    assert "btn_clear_test_alerts" in settings_btn_keys
    assert any(s.key == "test_panel_lang_sel" for s in at.selectbox)


def test_telugu_local_tts_backend(tmp_path):
    from services.telugu_tts import (
        get_telugu_tts_status,
        synthesize_telugu_data_uri,
        synthesize_telugu_wav,
    )

    # 1. Missing model dir handled gracefully
    missing_status = get_telugu_tts_status(model_dir=tmp_path)
    assert missing_status["available"] is False
    assert synthesize_telugu_wav("క్లిష్టమైన హెచ్చరిక", model_dir=tmp_path) is None

    # 2. Empty text rejected safely
    assert synthesize_telugu_wav("") is None
    assert synthesize_telugu_wav("   ") is None

    # 3. Real Piper model synthesis (if installed in project models/tts/piper)
    real_status = get_telugu_tts_status()
    if real_status["available"]:
        wav1 = synthesize_telugu_wav("క్లిష్టమైన ఆసుపత్రి హెచ్చరిక. దయచేసి డాష్‌బోర్డ్‌ను తనిఖీ చేయండి.")
        assert wav1 is not None
        assert wav1[:4] == b"RIFF"
        assert len(wav1) > 1000

        # Repeated request hits cache
        wav2 = synthesize_telugu_wav("క్లిష్టమైన ఆసుపత్రి హెచ్చరిక. దయచేసి డాష్‌బోర్డ్‌ను తనిఖీ చేయండి.")
        assert wav2 == wav1
        assert get_telugu_tts_status()["last_status"] == "synthesized_cached"

        data_uri = synthesize_telugu_data_uri("తెలుగు పరీక్ష")
        assert data_uri is not None and data_uri.startswith("data:audio/wav;base64,")

        # Integration with detect_new_audio_alerts: attached for te + voice_enabled, omitted when voice_enabled=False
        sample = [{"alert_id": "te-1", "severity": "CRITICAL", "title_key": "alert_staffing_gap_title", "params": {"department": "ICU"}}]
        res_on, _ = detect_new_audio_alerts(sample, seen_ids=set(), lang="te", prefs={"sound_enabled": True, "voice_enabled": True, "muted": False})
        assert len(res_on) == 1
        assert res_on[0]["audio_data_uri"].startswith("data:audio/wav;base64,")

        res_sound_only, _ = detect_new_audio_alerts(sample, seen_ids=set(), lang="te", prefs={"sound_enabled": True, "voice_enabled": False, "muted": False})
        assert len(res_sound_only) == 1
        assert res_sound_only[0]["audio_data_uri"] is None


def test_stage3_failure_recovery_and_accessibility(tmp_path):
    from services.alert_classifier import classify_staffing_gap
    from services.alert_manager import AlertManager
    from services.telugu_tts import get_telugu_tts_status, synthesize_telugu_wav

    # 1. Corrupted Piper ONNX file (too small / invalid) fails gracefully
    corrupt_dir = tmp_path / "corrupt_piper"
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    (corrupt_dir / "te_IN-padmavathi-medium.onnx").write_bytes(b"corrupt")
    (corrupt_dir / "te_IN-padmavathi-medium.onnx.json").write_text("{}", encoding="utf-8")
    st_corrupt = get_telugu_tts_status(model_dir=corrupt_dir)
    assert st_corrupt["available"] is False
    assert synthesize_telugu_wav("క్లిష్టమైన హెచ్చరిక", model_dir=corrupt_dir) is None

    # 2. Temporary DB failure during AlertManager persistence/reads fails gracefully
    bad_db = str(tmp_path / "nonexistent_dir" / "missing.db")
    mgr = AlertManager(db_path=bad_db)
    ev = classify_staffing_gap("ICU", available=1, required=3, source_module="Test")
    created, aid = mgr.emit(ev)
    assert created is False and aid == ""
    assert mgr.get_active_alerts() == []
    assert mgr.get_alert_history() == []
    mgr.mark_read("any-id")
    mgr.dismiss("any-id")
    mgr.resolve("fp-test-db-fail")

    # 3. Accessibility ARIA roles present in alert_center.py & alert_audio_panel.py
    ac_src = (ROOT_DIR / "ui" / "alert_center.py").read_text(encoding="utf-8")
    ap_src = (ROOT_DIR / "ui" / "alert_audio_panel.py").read_text(encoding="utf-8")
    assert 'role="alert" aria-live="assertive"' in ac_src
    assert 'role="region"' in ac_src
    assert "role='status' aria-live='polite'" in ap_src


def test_multilingual_alert_testing_six_combinations_and_isolation(tmp_path, monkeypatch):
    import db.database as db_mod
    from db.database import get_alert_events, init_db
    from services.alert_audio import build_test_alert_event
    from services.alert_manager import localize_alert

    db_file = tmp_path / "iso_test.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    init_db()

    combos = [
        ("en", "WARNING", "warning_tone", "en-IN"),
        ("en", "CRITICAL", "critical_buzzer", "en-IN"),
        ("te", "WARNING", "warning_tone", "te-IN"),
        ("te", "CRITICAL", "critical_buzzer", "te-IN"),
        ("hi", "WARNING", "warning_tone", "hi-IN"),
        ("hi", "CRITICAL", "critical_buzzer", "hi-IN"),
    ]
    seen = set()
    for idx, (lang_code, sev, expected_sound, expected_loc) in enumerate(combos, start=1):
        ev = build_test_alert_event(sev, lang_code, seq=idx)
        assert ev["is_test"] is True
        assert ev["test_lang"] == lang_code
        title, desc, sev_lbl, _ = localize_alert(ev)
        assert title and desc and sev_lbl
        if lang_code == "te":
            assert any(0x0C00 <= ord(c) <= 0x0C7F for c in title)
            assert any(0x0C00 <= ord(c) <= 0x0C7F for c in desc)
        elif lang_code == "hi":
            assert any(0x0900 <= ord(c) <= 0x097F for c in title)
            assert any(0x0900 <= ord(c) <= 0x097F for c in desc)

        dispatched, seen = detect_new_audio_alerts(
            [ev],
            seen_ids=seen,
            initialize_baseline=False,
            lang="en",  # App lang stays 'en', test alert uses its own test_lang
            prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
        )
        assert len(dispatched) == 1
        assert dispatched[0]["sound_mode"] == expected_sound
        assert dispatched[0]["locale"] == expected_loc
        assert dispatched[0]["is_test"] is True
        if lang_code == "te":
            assert dispatched[0]["audio_data_uri"] is None or dispatched[0]["audio_data_uri"].startswith("data:audio/wav;base64,")

        # Duplicate check: re-running same test alert does not re-dispatch
        dup, seen = detect_new_audio_alerts([ev], seen_ids=seen, lang="en", prefs={"sound_enabled": True, "voice_enabled": True, "muted": False})
        assert dup == []

    # Operational alert_events table must remain completely untouched
    assert get_alert_events(include_dismissed=True, include_resolved=True, db_path=str(db_file)) == []


def test_emergency_severity_and_include_read_replay():
    assert severity_to_sound_mode("EMERGENCY") == "critical_buzzer"
    assert severity_to_sound_mode("emergency") == "critical_buzzer"

    alerts = [
        {
            "alert_id": "warn-1",
            "severity": "WARNING",
            "title_key": "alert_staffing_gap_title",
            "params": {"department": "Ward"},
            "is_read": 0,
            "is_dismissed": 0,
            "is_resolved": 0,
        },
        {
            "alert_id": "crit-read-1",
            "severity": "CRITICAL",
            "title_key": "alert_staffing_gap_title",
            "description_key": "alert_staffing_gap_desc",
            "params": {"department": "ICU", "shortfall": 3, "available": 5, "required": 8},
            "is_read": 1,
            "is_dismissed": 0,
            "is_resolved": 0,
        },
        {
            "alert_id": "emerg-1",
            "severity": "EMERGENCY",
            "title_key": "alert_staffing_gap_title",
            "description_key": "alert_staffing_gap_desc",
            "params": {"department": "Emergency", "shortfall": 4, "available": 4, "required": 8},
            "is_read": 0,
            "is_dismissed": 0,
            "is_resolved": 0,
        },
    ]

    # Normal detection skips is_read=1 and prioritizes EMERGENCY before WARNING
    dispatched, seen = detect_new_audio_alerts(
        alerts,
        seen_ids=set(),
        initialize_baseline=False,
        lang="en",
        prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
    )
    assert [d["alert_id"] for d in dispatched] == ["emerg-1", "warn-1"]
    assert dispatched[0]["sound_mode"] == "critical_buzzer"
    assert "Emergency" in dispatched[0]["spoken_text"]
    assert "emerg-1" not in dispatched[0]["spoken_text"]

    # Manual replay with include_read=True includes active read CRITICAL alert
    replayed, _ = detect_new_audio_alerts(
        alerts,
        seen_ids=set(),
        initialize_baseline=False,
        lang="en",
        prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
        include_read=True,
    )
    assert [d["alert_id"] for d in replayed] == ["emerg-1", "crit-read-1", "warn-1"]


def test_js_controller_retry_onstart_and_emergency_preemption():
    js_path = ROOT_DIR / "static" / "js" / "alert_audio_controller.js"
    node_script = r"""
    const assert = require("assert");
    const ctrlMod = require(process.argv[1]);

    function makeStorage() {
        const map = {};
        return {
            getItem: (k) => (k in map ? map[k] : null),
            setItem: (k, v) => { map[k] = String(v); },
            removeItem: (k) => { delete map[k]; },
        };
    }

    function makeUtteranceCtor() {
        return function MockUtterance(text) {
            this.text = text;
            this.lang = "";
            this.voice = null;
            this.volume = 1;
            this.rate = 1;
            this.pitch = 1;
            this.onstart = null;
            this.onend = null;
            this.onerror = null;
        };
    }

    // 1. Autoplay block ('not-allowed') must NOT mark delivered; unlockAudio() retries and succeeds
    {
        const storage = makeStorage();
        let allowPlayback = false;
        const spokenLog = [];
        const speech = {
            speaking: false,
            pending: false,
            paused: false,
            getVoices: () => [{ name: "English India", lang: "en-IN" }],
            speak: (utt) => {
                if (!allowPlayback) {
                    if (utt.onerror) utt.onerror({ error: "not-allowed" });
                    return;
                }
                speech.speaking = true;
                spokenLog.push(utt.text);
                if (utt.onstart) utt.onstart();
                speech.speaking = false;
                if (utt.onend) utt.onend();
            },
            cancel: () => { speech.speaking = false; },
        };
        function MockAudioCtx() {
            this.state = "running";
            this.currentTime = 0;
            this.destination = {};
            this.resume = () => {};
            this.createOscillator = () => ({ type: "sine", frequency: { setValueAtTime: () => {} }, connect: () => {}, start: () => {}, stop: () => {} });
            this.createGain = () => ({ gain: { setValueAtTime: () => {}, exponentialRampToValueAtTime: () => {} }, connect: () => {} });
        }
        const ctrl = ctrlMod.createController({
            localStorage: storage,
            speechSynthesis: speech,
            SpeechSynthesisUtterance: makeUtteranceCtor(),
            AudioContext: MockAudioCtx,
        });
        ctrl.enqueueAlerts([{
            alert_id: "crit-blocked-1",
            severity: "CRITICAL",
            sound_mode: "critical_buzzer",
            spoken_text: "Critical alert in ICU.",
            locale: "en-IN",
        }], { soundEnabled: true, voiceEnabled: true, muted: false, volume: 0.5, locale: "en-IN" });

        assert.strictEqual(ctrl.isDelivered("crit-blocked-1"), false, "Blocked alert must NOT be marked delivered");
        assert.strictEqual(ctrl.getState().lastPlaybackStatus, "blocked");
        assert.strictEqual(ctrl.getState().retryItems.length, 1);

        // User clicks Enable Audio -> unlockAudio() retries and completes
        allowPlayback = true;
        ctrl.unlockAudio();
        assert.strictEqual(spokenLog.length, 1);
        assert.strictEqual(ctrl.isDelivered("crit-blocked-1"), true);
        assert.strictEqual(ctrl.getState().lastPlaybackStatus, "completed");
        assert.strictEqual(ctrl.getState().retryItems.length, 0);
    }

    // 2. EMERGENCY preempts active WARNING without cancelled onerror corrupting status
    {
        const storage = makeStorage();
        let activeUtt = null;
        const spokenLog = [];
        const speech = {
            speaking: false,
            pending: false,
            paused: false,
            getVoices: () => [{ name: "English India", lang: "en-IN" }],
            speak: (utt) => {
                activeUtt = utt;
                speech.speaking = true;
                spokenLog.push(utt.text);
                if (utt.onstart) utt.onstart();
            },
            cancel: () => {
                const prev = activeUtt;
                speech.speaking = false;
                if (prev && prev.onerror) {
                    prev.onerror({ error: "interrupted" });
                }
            },
        };
        const ctrl = ctrlMod.createController({
            localStorage: storage,
            speechSynthesis: speech,
            SpeechSynthesisUtterance: makeUtteranceCtor(),
        });
        ctrl.enqueueAlerts([{
            alert_id: "warn-bg",
            severity: "WARNING",
            sound_mode: "warning_tone",
            spoken_text: "Warning alert in Ward.",
            locale: "en-IN",
        }], { soundEnabled: false, voiceEnabled: true, muted: false, volume: 0.5, locale: "en-IN" });

        assert.strictEqual(ctrl.getState().lastPlaybackStatus, "playing");

        ctrl.enqueueAlerts([{
            alert_id: "emerg-urgent",
            severity: "EMERGENCY",
            sound_mode: "critical_buzzer",
            spoken_text: "Emergency alert in ED.",
            locale: "en-IN",
        }]);

        assert.strictEqual(spokenLog[1], "Emergency alert in ED.");
        assert.strictEqual(ctrl.getState().lastSpeechError, "", "Cancelled warning must not set lastSpeechError");
        assert.strictEqual(ctrl.getState().lastPlaybackStatus, "playing");

        activeUtt.onend();
        assert.strictEqual(ctrl.getState().lastPlaybackStatus, "completed");
        assert.strictEqual(ctrl.isDelivered("emerg-urgent"), true);
    }
    console.log("NODE_RETRY_PREEMPT_OK");
    """
    proc = subprocess.run(
        ["node", "-e", node_script, str(js_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "NODE_RETRY_PREEMPT_OK" in proc.stdout


def test_dashboard_direct_click_replay_bridge_and_prime_speech():
    panel_src = (ROOT_DIR / "ui" / "alert_audio_panel.py").read_text(encoding="utf-8")
    comp_src = (ROOT_DIR / "ui" / "components.py").read_text(encoding="utf-8")
    js_path = ROOT_DIR / "static" / "js" / "alert_audio_controller.js"

    # Dashboard bridge must use AlertManager().get_active_alerts(), NOT summary alerts without alert_id
    assert "AlertManager().get_active_alerts" in comp_src
    assert "AlertManager().get_active_alerts" in panel_src
    # Direct browser-gesture replay listener & snapshot must be wired for btn_replay_active_strip
    assert "replaySnapshot" in panel_src
    assert "st-key-btn_replay_active_strip" in panel_src
    assert "__voDirectReplayTs" in panel_src
    assert "primeSpeech" in panel_src

    node_script = r"""
    const assert = require("assert");
    const ctrlMod = require(process.argv[1]);
    let resumed = false;
    const ctrl = ctrlMod.createController({
        speechSynthesis: {
            paused: true,
            getVoices: () => [{ name: "Microsoft David", lang: "en-US" }],
            resume: () => { resumed = true; },
            speak: () => {},
            cancel: () => {},
        },
        SpeechSynthesisUtterance: function (t) { this.text = t; },
    });
    assert.strictEqual(ctrl.primeSpeech(), true);
    assert.strictEqual(resumed, true);
    """
    proc = subprocess.run(
        ["node", "-e", node_script, str(js_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.returncode == 0
