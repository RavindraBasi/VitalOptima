"""
VitalOptima Translation Helper & Language State Manager (R5.1)
Provides `t(key, **kwargs)` with safe English fallback, session-state persistence,
and translation completeness verification.
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from localization.translations import LANGUAGE_LABELS, SUPPORTED_LANGUAGES, TRANSLATIONS

logger = logging.getLogger(__name__)
DEFAULT_LANGUAGE = "en"


def _get_st():
    try:
        import streamlit as st
        return st
    except ImportError:
        return None


def get_current_language() -> str:
    """Returns active language code ('en', 'te', or 'hi'), defaulting safely to 'en'."""
    st = _get_st()
    if st is not None:
        try:
            if "language" in st.session_state and st.session_state["language"] in SUPPORTED_LANGUAGES:
                return st.session_state["language"]
            # Attempt persisted preference load once per session
            if not st.session_state.get("_lang_loaded_from_db", False):
                st.session_state["_lang_loaded_from_db"] = True
                try:
                    from db.database import get_user_preference
                    saved = get_user_preference("ui_language", DEFAULT_LANGUAGE)
                    if saved in SUPPORTED_LANGUAGES:
                        st.session_state["language"] = saved
                        return saved
                except Exception as exc:
                    logger.debug("Could not load persisted UI language preference: %s", exc)
            st.session_state["language"] = DEFAULT_LANGUAGE
        except Exception as exc:
            logger.debug("Session language lookup fallback: %s", exc)
    return DEFAULT_LANGUAGE


def set_current_language(lang_code: str, persist: bool = True) -> str:
    """Sets active language in session state (and persists to SQLite preferences)."""
    code = lang_code if lang_code in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE
    st = _get_st()
    if st is not None:
        try:
            st.session_state["language"] = code
            st.session_state["_lang_loaded_from_db"] = True
        except Exception as exc:
            logger.debug("Session language update fallback: %s", exc)
    if persist:
        try:
            from db.database import set_user_preference
            set_user_preference("ui_language", code)
        except Exception as exc:
            logger.warning("Failed persisting UI language preference '%s': %s", code, exc)
    return code


def t(key: str, lang: str | None = None, **kwargs: Any) -> str:
    """
    Translates a localization key into the active (or specified) language.
    Falls back to English, and safely returns `key` if missing.
    """
    active = lang if (lang in SUPPORTED_LANGUAGES) else get_current_language()
    lang_dict = TRANSLATIONS.get(active, {})
    text = lang_dict.get(key)
    if not text:
        text = TRANSLATIONS.get(DEFAULT_LANGUAGE, {}).get(key, key)
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


_VALUE_KEY_MAP: Dict[str, str] = {
    "Morning": "morning_shift",
    "Evening": "evening_shift",
    "Night": "night_shift",
    "OFF": "off_day",
    "ICU": "dept_icu",
    "Emergency": "dept_emergency",
    "Emergency Department": "dept_emergency",
    "General Ward": "dept_general_ward",
    "Operating Room": "dept_operating_room",
    "Internal Medicine": "dept_internal_medicine",
    "Surgery": "dept_surgery",
    "Pediatrics": "dept_pediatrics",
    "PASS": "pass_badge",
    "FAIL": "fail_badge",
    "SHORTFALL": "shortfall_badge",
    "OK": "ok_badge",
    "Patient Care Assigned": "duty_patient_care",
    "Available / Standby": "duty_standby",
    "Active": "status_active",
    "Available": "status_available",
    "Unavailable": "status_unavailable",
    "Full-Time": "emp_full_time",
    "Part-Time": "emp_part_time",
    "Reserve": "emp_reserve",
    "Elective": "adm_elective",
    "Urgent": "adm_urgent",
    "Transfer": "adm_transfer",
}


def translate_value(value: str, lang: str | None = None) -> str:
    """Translates known domain status/department/shift labels without mutating source data."""
    k = _VALUE_KEY_MAP.get(str(value))
    return t(k, lang=lang) if k else str(value)


def get_translation_completeness_report() -> Dict[str, Dict[str, Any]]:
    """Computes key coverage percentage for each supported language against English."""
    base_keys = set(TRANSLATIONS.get(DEFAULT_LANGUAGE, {}).keys())
    total = len(base_keys)
    report: Dict[str, Dict[str, Any]] = {}
    for code in SUPPORTED_LANGUAGES:
        lang_dict = TRANSLATIONS.get(code, {})
        non_empty = {k for k in base_keys if isinstance(lang_dict.get(k), str) and lang_dict[k].strip()}
        missing = sorted(base_keys - non_empty)
        pct = round(100.0 * len(non_empty) / max(1, total), 1)
        report[code] = {
            "label": LANGUAGE_LABELS.get(code, code),
            "translated_keys": len(non_empty),
            "total_keys": total,
            "completeness_pct": pct,
            "missing_keys": missing,
        }
    return report
