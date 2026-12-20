"""
VitalOptima Audio & Multilingual Voice Notification Service (R5.2 Stage 2)

Manages user sound/voice preferences, temporary mute, severity-to-sound mapping,
safe localized spoken announcement generation (zero PII / zero raw IDs), and
new-alert detection built on top of Stage 1 AlertManager.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from db.database import get_user_preference, set_user_preference
from localization import TRANSLATIONS, get_current_language, t
from services.alert_classifier import (
    SEVERITY_CRITICAL,
    SEVERITY_INFO,
    SEVERITY_RANK,
    SEVERITY_SUCCESS,
    SEVERITY_WARNING,
)
from services.alert_manager import localize_alert

SEVERITY_EMERGENCY = "EMERGENCY"

SPEECH_LOCALE_MAP: Dict[str, str] = {
    "en": "en-IN",
    "te": "te-IN",
    "hi": "hi-IN",
}

AUDIO_PRIORITY_RANK: Dict[str, int] = {
    SEVERITY_EMERGENCY: -1,
    SEVERITY_CRITICAL: 0,
    SEVERITY_WARNING: 1,
    SEVERITY_INFO: 2,
    SEVERITY_SUCCESS: 3,
}

PREF_SOUND_ENABLED = "audio_sound_enabled"
PREF_VOICE_ENABLED = "audio_voice_enabled"
PREF_MUTED = "audio_muted"
PREF_VOLUME = "audio_volume"


def _parse_bool(val: str, default: bool) -> bool:
    if not val:
        return default
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def get_audio_preferences(db_path=None) -> Dict[str, Any]:
    """Loads persisted audio notification preferences from SQLite user_preferences."""
    sound_raw = get_user_preference(PREF_SOUND_ENABLED, "true", db_path=db_path)
    voice_raw = get_user_preference(PREF_VOICE_ENABLED, "true", db_path=db_path)
    muted_raw = get_user_preference(PREF_MUTED, "false", db_path=db_path)
    vol_raw = get_user_preference(PREF_VOLUME, "0.45", db_path=db_path)
    try:
        vol = max(0.0, min(1.0, float(vol_raw)))
    except Exception:
        vol = 0.45
    return {
        "sound_enabled": _parse_bool(sound_raw, True),
        "voice_enabled": _parse_bool(voice_raw, True),
        "muted": _parse_bool(muted_raw, False),
        "volume": round(vol, 2),
    }


def save_audio_preferences(
    sound_enabled: bool,
    voice_enabled: bool,
    muted: bool,
    volume: float = 0.45,
    db_path=None,
) -> Dict[str, Any]:
    """Persists sound, voice, temporary mute, and volume preferences."""
    vol = round(max(0.0, min(1.0, float(volume))), 2)
    set_user_preference(PREF_SOUND_ENABLED, "true" if sound_enabled else "false", db_path=db_path)
    set_user_preference(PREF_VOICE_ENABLED, "true" if voice_enabled else "false", db_path=db_path)
    set_user_preference(PREF_MUTED, "true" if muted else "false", db_path=db_path)
    set_user_preference(PREF_VOLUME, str(vol), db_path=db_path)
    return {
        "sound_enabled": bool(sound_enabled),
        "voice_enabled": bool(voice_enabled),
        "muted": bool(muted),
        "volume": vol,
    }


def set_temporary_mute(muted: bool, db_path=None) -> Dict[str, Any]:
    """Updates temporary mute without altering underlying sound_enabled / voice_enabled."""
    set_user_preference(PREF_MUTED, "true" if muted else "false", db_path=db_path)
    return get_audio_preferences(db_path=db_path)


def severity_to_sound_mode(severity: str) -> str:
    """Maps Stage 1 severity (including EMERGENCY) to Web Audio tone mode."""
    sev = str(severity or "").upper()
    if sev in (SEVERITY_CRITICAL, SEVERITY_EMERGENCY):
        return "critical_buzzer"
    if sev == SEVERITY_WARNING:
        return "warning_tone"
    return "none"


def get_speech_locale(lang: Optional[str] = None) -> str:
    code = lang if lang in SPEECH_LOCALE_MAP else get_current_language()
    return SPEECH_LOCALE_MAP.get(code, "en-IN")


def build_spoken_announcement(alert: Dict[str, Any], lang: Optional[str] = None) -> str:
    """
    Builds a concise, safe, localized spoken announcement for `alert`.
    Never speaks raw database IDs, fingerprints, patient names, or untranslated English as te/hi.
    """
    code = lang if lang in SPEECH_LOCALE_MAP else get_current_language()
    sev = str(alert.get("severity", SEVERITY_INFO)).upper()
    title_key = str(alert.get("title_key", ""))

    # Only use localized title if the key actually exists in the target language dictionary
    has_localized_key = title_key in TRANSLATIONS.get(code, {})
    if not has_localized_key:
        if sev == SEVERITY_CRITICAL:
            return t("spoken_generic_critical", lang=code)
        return t("spoken_generic_warning", lang=code)

    loc_title, loc_desc, _, _ = localize_alert(alert, lang=code)
    if sev in (SEVERITY_CRITICAL, SEVERITY_EMERGENCY):
        prefix_key = "spoken_emergency_prefix" if (sev == SEVERITY_EMERGENCY and "spoken_emergency_prefix" in TRANSLATIONS.get(code, {})) else "spoken_critical_prefix"
        desc_key = str(alert.get("description_key", ""))
        include_desc = (
            bool(desc_key)
            and desc_key in TRANSLATIONS.get(code, {})
            and bool(loc_desc)
            and loc_desc.strip() != loc_title.strip()
            and len(loc_desc.strip()) <= 140
        )
        body = f"{loc_title}. {loc_desc.strip().rstrip('.')}." if include_desc else f"{loc_title}."
        return f"{t(prefix_key, lang=code)} {body} {t('spoken_check_dashboard', lang=code)}"
    if sev == SEVERITY_WARNING:
        return f"{t('spoken_warning_prefix', lang=code)} {loc_title}. {t('spoken_review_alert', lang=code)}"
    if sev == SEVERITY_SUCCESS:
        return f"{t('spoken_success_prefix', lang=code)} {loc_title}."
    return f"{t('spoken_info_prefix', lang=code)} {loc_title}."


def detect_new_audio_alerts(
    active_alerts: List[Dict[str, Any]],
    seen_ids: Optional[Set[str]] = None,
    initialize_baseline: bool = False,
    lang: Optional[str] = None,
    prefs: Optional[Dict[str, Any]] = None,
    include_read: bool = False,
) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """
    Detects newly generated EMERGENCY/CRITICAL/WARNING alerts eligible for audio playback.
    - When `initialize_baseline=True`, snapshots existing active alerts without queuing them.
    - When muted or both sound & voice are disabled, marks alerts seen without queuing backlog.
    """
    updated_seen = set(seen_ids or set())
    if initialize_baseline:
        for a in active_alerts:
            if a.get("alert_id"):
                updated_seen.add(str(a["alert_id"]))
        return [], updated_seen

    active_prefs = prefs or get_audio_preferences()
    audio_off = active_prefs.get("muted", False) or (
        not active_prefs.get("sound_enabled", True) and not active_prefs.get("voice_enabled", True)
    )

    code = lang if lang in SPEECH_LOCALE_MAP else get_current_language()
    candidates: List[Dict[str, Any]] = []

    for a in active_alerts:
        aid = str(a.get("alert_id", ""))
        if not aid or aid in updated_seen:
            continue
        updated_seen.add(aid)

        if audio_off:
            continue
        if a.get("is_dismissed") or a.get("is_resolved"):
            continue
        if not include_read and a.get("is_read"):
            continue

        sev = str(a.get("severity", SEVERITY_INFO)).upper()
        if sev not in (SEVERITY_EMERGENCY, SEVERITY_CRITICAL, SEVERITY_WARNING):
            continue

        alert_lang = a.get("test_lang") if a.get("test_lang") in SPEECH_LOCALE_MAP else code
        alert_locale = get_speech_locale(alert_lang)
        spoken_text = build_spoken_announcement(a, lang=alert_lang)
        audio_data_uri = None
        if alert_lang == "te" and active_prefs.get("voice_enabled", True) and not active_prefs.get("muted", False):
            from services.telugu_tts import synthesize_telugu_data_uri
            audio_data_uri = synthesize_telugu_data_uri(spoken_text)

        candidates.append({
            "alert_id": aid,
            "severity": sev,
            "sound_mode": severity_to_sound_mode(sev),
            "spoken_text": spoken_text,
            "audio_data_uri": audio_data_uri,
            "locale": alert_locale,
            "priority_rank": AUDIO_PRIORITY_RANK.get(sev, SEVERITY_RANK.get(sev, 9)),
            "is_test": bool(a.get("is_test", False)),
        })

    candidates.sort(key=lambda item: item["priority_rank"])
    return candidates, updated_seen


def build_test_alert_event(severity: str, test_lang: str, seq: int = 1) -> Dict[str, Any]:
    """
    Constructs an isolated test AlertEvent-backed dictionary for the Multilingual
    Alert Testing panel without writing to the operational SQLite alert_events table.
    """
    from datetime import datetime, timezone
    from services.alert_classifier import AlertEvent, CATEGORY_STAFFING

    sev = str(severity or SEVERITY_WARNING).upper()
    if sev not in (SEVERITY_CRITICAL, SEVERITY_WARNING):
        sev = SEVERITY_WARNING
    lang_code = test_lang if test_lang in SPEECH_LOCALE_MAP else "en"

    title_key = "test_alert_critical_title" if sev == SEVERITY_CRITICAL else "test_alert_warning_title"
    desc_key = "test_alert_critical_desc" if sev == SEVERITY_CRITICAL else "test_alert_warning_desc"
    fp = f"test-{lang_code}-{sev.lower()}-{seq}"
    ev = AlertEvent(
        alert_id=fp,
        fingerprint=fp,
        category=CATEGORY_STAFFING,
        severity=sev,
        title_key=title_key,
        description_key=desc_key,
        fallback_title=f"TEST {sev} Alert",
        fallback_desc=f"Test {sev} notification ({lang_code}).",
        params={},
        source_module="TEST · Multilingual Alert Tester",
        resource="ICU" if sev == SEVERITY_CRITICAL else "Ward",
    )
    payload = ev.to_dict()
    payload["alert_id"] = fp
    payload["timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    payload["is_read"] = 0
    payload["is_dismissed"] = 0
    payload["is_resolved"] = 0
    payload["is_test"] = True
    payload["test_lang"] = lang_code
    return payload
