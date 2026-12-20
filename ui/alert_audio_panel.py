"""
VitalOptima Browser Audio & Multilingual Voice Bridge (R5.2 Stage 2)

Connects Streamlit session state & AlertManager to the singleton browser
Web Audio + SpeechSynthesis controller (`static/js/alert_audio_controller.js`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import streamlit as st
import streamlit.components.v1 as components

from localization import get_current_language, t
from services.alert_audio import (
    detect_new_audio_alerts,
    get_audio_preferences,
    get_speech_locale,
    set_temporary_mute,
)
from services.telugu_tts import get_telugu_tts_status, synthesize_telugu_data_uri

_JS_CONTROLLER_PATH = Path(__file__).resolve().parent.parent / "static" / "js" / "alert_audio_controller.js"


def _load_controller_js() -> str:
    try:
        return _JS_CONTROLLER_PATH.read_text(encoding="utf-8")
    except Exception:
        return ""


def render_audio_bridge(
    active_alerts: List[Dict[str, Any]],
    test_action: Optional[str] = None,
) -> None:
    """
    Renders the zero-height Streamlit HTML bridge that feeds new CRITICAL/WARNING
    alerts and user preferences into the singleton parent-window audio controller.
    """
    prefs = get_audio_preferences()
    lang = get_current_language()
    locale = get_speech_locale(lang)

    pending_action = test_action or st.session_state.pop("_audio_pending_action", None)
    include_read = pending_action == "replay_active_alerts"

    if "_audio_seen_alert_ids" not in st.session_state:
        st.session_state["_audio_seen_alert_ids"] = set()
    is_baseline = not bool(st.session_state.get("_audio_baseline_set", False))
    st.session_state["_audio_baseline_set"] = True

    session_test_alerts = [
        a for a in (st.session_state.get("_vo_test_alerts") or [])
        if not a.get("is_dismissed") and not a.get("is_resolved")
    ]
    session_demo_alerts = [
        a for a in (st.session_state.get("_vo_demo_alerts") or [])
        if not a.get("is_dismissed") and not a.get("is_resolved")
    ]
    combined_alerts = session_demo_alerts + session_test_alerts + list(active_alerts or [])

    new_alerts, updated_seen = detect_new_audio_alerts(
        active_alerts=combined_alerts,
        seen_ids=st.session_state["_audio_seen_alert_ids"],
        initialize_baseline=is_baseline,
        lang=lang,
        prefs=prefs,
        include_read=include_read,
    )
    st.session_state["_audio_seen_alert_ids"] = updated_seen

    replay_snapshot, _ = detect_new_audio_alerts(
        active_alerts=combined_alerts,
        seen_ids=set(),
        initialize_baseline=False,
        lang=lang,
        prefs=prefs,
        include_read=True,
    )
    test_phrase = t("audio_test_voice_phrase", lang=lang)
    missing_voice_msg = t("audio_voice_missing", lang=lang, locale=locale)
    chrome_te_missing_msg = t("audio_chrome_te_missing", lang=lang)
    tts_status = get_telugu_tts_status()
    te_local_ready_msg = t("audio_te_local_ready", lang=lang, model=tts_status["model_name"])
    te_model_missing_msg = t("audio_te_model_missing", lang=lang, model=tts_status["model_name"])
    test_audio_data_uri = (
        synthesize_telugu_data_uri(test_phrase)
        if (pending_action == "test_voice" and lang == "te" and tts_status["available"])
        else None
    )
    js_src = _load_controller_js()
    if not js_src:
        return

    payload = {
        "config": {
            "soundEnabled": prefs["sound_enabled"],
            "voiceEnabled": prefs["voice_enabled"],
            "muted": prefs["muted"],
            "volume": prefs["volume"],
            "locale": locale,
            "localProvider": tts_status,
        },
        "alerts": new_alerts,
        "replaySnapshot": replay_snapshot,
        "action": pending_action,
        "testPhrase": test_phrase,
        "testAudioDataUri": test_audio_data_uri,
        "missingVoiceMsg": missing_voice_msg,
        "chromeTeMissingMsg": chrome_te_missing_msg,
        "teLocalReadyMsg": te_local_ready_msg,
        "teModelMissingMsg": te_model_missing_msg,
        "diagLabels": {
            "browser": t("audio_diag_browser", lang=lang),
            "locale": t("audio_diag_locale", lang=lang),
            "native": t("audio_diag_native", lang=lang),
            "provider": t("audio_diag_provider", lang=lang),
            "status": t("audio_diag_status", lang=lang),
            "nativeProvider": t("audio_diag_native_provider", lang=lang),
            "localProvider": t("audio_diag_local_provider", lang=lang),
            "unavailable": t("audio_diag_unavailable", lang=lang),
            "speechError": t("audio_diag_speech_error", lang=lang),
        },
    }
    payload_json = json.dumps(payload, ensure_ascii=False)

    html_doc = f"""
    <script>
    (function() {{
        try {{
            var targetWin = window.parent || window;
            if (!targetWin.VitalOptimaAudio) {{
                {js_src}
                if (typeof VitalOptimaAudio !== "undefined") {{
                    targetWin.VitalOptimaAudio = VitalOptimaAudio;
                }} else if (window.VitalOptimaAudio) {{
                    targetWin.VitalOptimaAudio = window.VitalOptimaAudio;
                }}
            }}
            if (!targetWin.__voAudioCtrl && targetWin.VitalOptimaAudio) {{
                targetWin.__voAudioCtrl = targetWin.VitalOptimaAudio.createController({{
                    window: targetWin,
                    localStorage: targetWin.localStorage,
                    speechSynthesis: targetWin.speechSynthesis,
                    SpeechSynthesisUtterance: targetWin.SpeechSynthesisUtterance,
                    AudioContext: targetWin.AudioContext || targetWin.webkitAudioContext,
                    Audio: targetWin.Audio
                }});
            }}
            var ctrl = targetWin.__voAudioCtrl;
            if (!ctrl) return;

            var data = {payload_json};
            ctrl.setConfig(data.config);
            targetWin.__voLatestConfig = data.config;
            targetWin.__voLatestActiveAlerts = Array.isArray(data.replaySnapshot) ? data.replaySnapshot : [];

            if (targetWin.document && !targetWin.__voDirectClickBound) {{
                targetWin.__voDirectClickBound = true;
                targetWin.document.addEventListener("click", function (ev) {{
                    try {{
                        var tgt = ev && ev.target ? ev.target : null;
                        if (!tgt || typeof tgt.closest !== "function") return;
                        var replayBtn = tgt.closest("div[class*='st-key-btn_replay_active_strip'] button");
                        var enableBtn = tgt.closest("div[class*='st-key-btn_enable_audio_strip'] button, div[class*='st-key-btn_demo_enable_voice'] button, div[class*='st-key-btn_demo_apply_scenario'] button");
                        var activeCtrl = targetWin.__voAudioCtrl;
                        if (!activeCtrl) return;
                        if (enableBtn || replayBtn) {{
                            activeCtrl.unlockAudio();
                            if (typeof activeCtrl.primeSpeech === "function") {{
                                activeCtrl.primeSpeech();
                            }}
                        }}
                        if (replayBtn) {{
                            var snap = targetWin.__voLatestActiveAlerts || [];
                            var cfg = targetWin.__voLatestConfig || data.config;
                            if (snap.length > 0 && cfg && !cfg.muted && (cfg.soundEnabled || cfg.voiceEnabled)) {{
                                targetWin.__voDirectReplayTs = Date.now();
                                if (typeof activeCtrl.clearLedger === "function") {{
                                    activeCtrl.clearLedger();
                                }}
                                activeCtrl.enqueueAlerts(snap, cfg);
                            }}
                        }}
                    }} catch (_e) {{}}
                }}, true);
            }}

            function updateVoiceBanner(diag) {{
                try {{
                    var dl = data.diagLabels || {{}};
                    var stripEl = targetWin.document && targetWin.document.getElementById("vo-audio-strip-status");
                    if (stripEl && diag) {{
                        var stText = "";
                        var stBg = "#F8FAFC", stFg = "#334155";
                        var ps = diag.playbackStatus || "idle";
                        if (ps === "playing" || ps === "starting") {{
                            stText = "🔊 " + (dl.status || "Status") + ": Playing announcement (" + diag.locale + ")";
                            stBg = "#EFF6FF"; stFg = "#1E40AF";
                        }} else if (ps === "completed") {{
                            stText = "✅ " + (dl.status || "Status") + ": Announcement completed (" + diag.locale + ")";
                            stBg = "#ECFDF5"; stFg = "#065F46";
                        }} else if (ps === "blocked") {{
                            stText = "⚠️ Browser blocked playback — click Enable Audio or Play Active Alerts" + (diag.retryPendingCount ? (" (" + diag.retryPendingCount + " retry ready)") : "");
                            stBg = "#FFFBEB"; stFg = "#92400E";
                        }} else if (ps === "missing_voice" || ps === "unavailable") {{
                            stText = "⚠️ Voice unavailable (" + diag.locale + ")";
                            stBg = "#FFFBEB"; stFg = "#92400E";
                        }} else if (ps === "error") {{
                            stText = "⚠️ Playback failed: " + (diag.lastSpeechError || "error") + (diag.retryPendingCount ? " — Retry available" : "");
                            stBg = "#FEF2F2"; stFg = "#991B1B";
                        }} else if (diag.retryPendingCount > 0) {{
                            stText = "⏳ Retry available (" + diag.retryPendingCount + " pending)";
                            stBg = "#FFFBEB"; stFg = "#92400E";
                        }} else if (diag.activeProvider !== "unavailable") {{
                            stText = "🗣️ Voice ready (" + diag.locale + ")";
                            stBg = "#ECFDF5"; stFg = "#065F46";
                        }}
                        stripEl.innerHTML = stText
                            ? ("<div style='margin-top:0.25rem;font-size:0.74rem;padding:0.24rem 0.6rem;border-radius:6px;background:" + stBg + ";color:" + stFg + ";font-weight:600;'>" + stText + "</div>")
                            : "";
                    }}
                    var el = targetWin.document && targetWin.document.getElementById("vo-voice-status-banner");
                    if (!el || !diag) return;
                    var providerLabel = diag.activeProvider === "browser_native"
                        ? ((dl.nativeProvider || "Browser Native") + " (" + (diag.matchedVoice ? diag.matchedVoice.name : diag.locale) + ")")
                        : (diag.activeProvider === "local_piper_tts" ? ((dl.localProvider || "Local Piper TTS") + " (" + (diag.localModelName || "te_IN-padmavathi-medium") + ")") : (dl.unavailable || "Unavailable"));
                    var metaLine = "<div style='font-size:0.74rem;opacity:0.9;margin-top:0.2rem;'>"
                        + (dl.browser || "Browser") + ": <b>" + (diag.browser || "Unknown") + "</b> · "
                        + (dl.locale || "Locale") + ": <b>" + diag.locale + "</b> · "
                        + (dl.native || "Native voices") + ": <b>" + (diag.localeVoiceCount || 0) + "</b> / " + (diag.totalVoices || 0) + " · "
                        + (dl.provider || "Provider") + ": <b>" + providerLabel + "</b> · "
                        + (dl.status || "Status") + ": <b>" + (diag.playbackStatus || "idle") + "</b>"
                        + "</div>";
                    if (diag.lastSpeechError) {{
                        el.innerHTML = "<div style='padding:0.5rem 0.75rem;border-radius:8px;background:#FEF2F2;color:#991B1B;border:1px solid #FECACA;'>⚠️ " + (dl.speechError || "Speech error") + " (" + diag.locale + "): " + diag.lastSpeechError + metaLine + "</div>";
                    }} else if (diag.activeProvider === "browser_native") {{
                        el.innerHTML = "<div style='padding:0.5rem 0.75rem;border-radius:8px;background:#ECFDF5;color:#065F46;border:1px solid #A7F3D0;'>🗣️ " + (diag.matchedVoice ? (diag.matchedVoice.name + " (" + diag.matchedVoice.lang + ")") : diag.locale) + metaLine + "</div>";
                    }} else if (diag.activeProvider === "local_piper_tts") {{
                        el.innerHTML = "<div style='padding:0.5rem 0.75rem;border-radius:8px;background:#ECFDF5;color:#065F46;border:1px solid #A7F3D0;'>🗣️ " + data.teLocalReadyMsg + metaLine + "</div>";
                    }} else if (diag.missingVoice && (diag.totalVoices > 0 || (diag.normalizedLocale && diag.normalizedLocale.indexOf("te") === 0))) {{
                        var warnMsg = (diag.normalizedLocale && diag.normalizedLocale.indexOf("te") === 0 && !diag.localProviderReady)
                            ? data.teModelMissingMsg
                            : ((diag.isChrome && diag.normalizedLocale && diag.normalizedLocale.indexOf("te") === 0) ? data.chromeTeMissingMsg : data.missingVoiceMsg);
                        el.innerHTML = "<div style='padding:0.5rem 0.75rem;border-radius:8px;background:#FFFBEB;color:#92400E;border:1px solid #FDE68A;'>⚠️ " + warnMsg + metaLine + "</div>";
                    }} else {{
                        el.innerHTML = "";
                    }}
                }} catch (_e) {{}}
            }}
            if (typeof ctrl.setStatusListener === "function") {{
                ctrl.setStatusListener(updateVoiceBanner);
            }}

            var skipDuplicateReplayAlerts = false;
            if (data.action === "unlock_audio") {{
                ctrl.unlockAudio();
                if (typeof ctrl.primeSpeech === "function") {{ ctrl.primeSpeech(); }}
            }} else if (data.action === "replay_active_alerts") {{
                var directRecent = targetWin.__voDirectReplayTs && (Date.now() - targetWin.__voDirectReplayTs) < 5000;
                if (directRecent) {{
                    skipDuplicateReplayAlerts = true;
                    targetWin.__voDirectReplayTs = 0;
                }} else {{
                    if (typeof ctrl.clearLedger === "function") {{
                        ctrl.clearLedger();
                    }}
                    ctrl.unlockAudio();
                    if (typeof ctrl.primeSpeech === "function") {{ ctrl.primeSpeech(); }}
                }}
            }} else if (data.action === "test_sound_critical") {{
                ctrl.unlockAudio();
                ctrl.playBuzzer("critical_buzzer", data.config.volume, {{ force: true }});
            }} else if (data.action === "test_sound_warning") {{
                ctrl.unlockAudio();
                ctrl.playBuzzer("warning_tone", data.config.volume, {{ force: true }});
            }} else if (data.action === "stop_all_audio") {{
                if (typeof ctrl.stopAllAudio === "function") {{
                    ctrl.stopAllAudio();
                }}
            }} else if (data.action === "test_voice") {{
                ctrl.unlockAudio();
                ctrl.speakText(data.testPhrase, data.config.locale, data.config.volume, null, {{
                    force: true,
                    cancelExisting: true,
                    audioDataUri: data.testAudioDataUri || null
                }});
            }}

            if (typeof ctrl.getVoiceDiagnostics === "function") {{
                updateVoiceBanner(ctrl.getVoiceDiagnostics(data.config.locale));
            }}

            if (!skipDuplicateReplayAlerts && Array.isArray(data.alerts) && data.alerts.length > 0) {{
                ctrl.enqueueAlerts(data.alerts, data.config);
                try {{
                    var tpEl = targetWin.document && targetWin.document.getElementById("vo-test-pipeline-status");
                    if (tpEl) {{
                        var testItems = data.alerts.filter(function (x) {{ return x && x.is_test; }});
                        if (testItems.length > 0 && typeof ctrl.getVoiceDiagnostics === "function") {{
                            var latest = testItems[0];
                            var d = ctrl.getVoiceDiagnostics(latest.locale || data.config.locale);
                            var pName = d.activeProvider === "browser_native"
                                ? (d.matchedVoice ? d.matchedVoice.name : "Browser Native")
                                : (d.activeProvider === "local_piper_tts" ? "Local Piper TTS (te_IN-padmavathi-medium)" : "Unavailable");
                            tpEl.innerHTML = "<div style='padding:0.55rem 0.8rem;border-radius:8px;background:#F8FAFC;border:1px solid #CBD5E1;font-size:0.78rem;color:#0F172A;'>"
                                + "✅ <b>" + latest.alert_id + "</b> (" + latest.severity + " / " + latest.locale + ") · "
                                + "Sound: <b>" + (data.config.muted ? "muted" : (data.config.soundEnabled ? latest.sound_mode : "disabled")) + "</b> · "
                                + "Provider: <b>" + pName + "</b> · "
                                + "Playback: <b>" + (d.playbackStatus || "started") + "</b>"
                                + (d.lastSpeechError ? (" · ⚠️ " + d.lastSpeechError) : "")
                                + "</div>";
                        }}
                    }}
                }} catch (_e) {{}}
            }}
        }} catch (_e) {{}}
    }})();
    </script>
    """
    components.html(html_doc, height=0, width=0)


def render_audio_status_strip() -> None:
    """
    Renders a compact, accessible audio activation & mute control strip.
    Never blocks visual alerts when audio is disabled or unactivated.
    """
    prefs = get_audio_preferences()
    unlocked = bool(st.session_state.get("_audio_user_unlocked", False))

    if prefs["muted"]:
        status_txt = t("audio_status_muted")
        pill_bg, pill_fg = "#F1F5F9", "#475569"
    elif unlocked:
        status_txt = t("audio_status_ready")
        pill_bg, pill_fg = "#ECFDF5", "#065F46"
    else:
        status_txt = t("audio_status_waiting")
        pill_bg, pill_fg = "#EFF6FF", "#1E40AF"

    c_stat, c_act, c_rep, c_mute = st.columns([2.4, 1.5, 1.5, 1.0], vertical_alignment="center")
    with c_stat:
        hint = f" — {t('audio_activate_hint')}" if (not unlocked and not prefs["muted"]) else ""
        st.html(
            f"<div role='status' aria-live='polite' style='font-size:0.76rem; background:{pill_bg}; color:{pill_fg}; padding:0.28rem 0.65rem; "
            f"border-radius:8px; font-weight:600;'>{status_txt}<span style='font-weight:400;'>{hint}</span></div>"
        )
    with c_act:
        if not unlocked:
            if st.button(t("audio_activate_btn"), key="btn_enable_audio_strip", width="stretch"):
                st.session_state["_audio_user_unlocked"] = True
                st.session_state["_audio_pending_action"] = "unlock_audio"
                st.rerun()
    with c_rep:
        if st.button(t("audio_replay_active_btn"), key="btn_replay_active_strip", width="stretch"):
            st.session_state["_audio_user_unlocked"] = True
            st.session_state["_audio_seen_alert_ids"] = set()
            st.session_state["_audio_baseline_set"] = True
            st.session_state["_audio_pending_action"] = "replay_active_alerts"
            st.rerun()
    with c_mute:
        mute_lbl = t("audio_resume_btn") if prefs["muted"] else t("audio_mute_btn")
        if st.button(mute_lbl, key="btn_toggle_mute_strip", width="stretch"):
            set_temporary_mute(not prefs["muted"])
            st.rerun()
    st.html("<div id='vo-audio-strip-status' role='status' aria-live='polite'></div>")


def render_post_view_audio_bridge() -> None:
    """
    Flushes any newly generated alerts created by page-level actions during the
    current Streamlit rerun so voice alerts are never delayed until the next rerun.
    """
    if not st.session_state.get("_audio_baseline_set", False):
        return
    try:
        from services.alert_manager import AlertManager
        cur_user = st.session_state.get("current_user") or {}
        role = cur_user.get("role", "ADMIN")
        alerts = AlertManager().get_active_alerts(user_role=role)
        demo_alerts = [
            a for a in (st.session_state.get("_vo_demo_alerts") or [])
            if not a.get("is_dismissed") and not a.get("is_resolved")
        ]
        seen = st.session_state.get("_audio_seen_alert_ids") or set()
        has_unseen = any(
            str(a.get("alert_id", "")) and str(a.get("alert_id", "")) not in seen
            for a in (demo_alerts + list(alerts or []))
        )
        if has_unseen or st.session_state.get("_audio_pending_action"):
            render_audio_bridge(alerts)
    except Exception:
        pass
