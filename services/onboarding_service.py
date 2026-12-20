"""
VitalOptima Guided Onboarding Service (R5.4 Commit 1)

Manages the 5-step first-run onboarding state using existing SQLite
`user_preferences` (scoped per authenticated username) and Streamlit
session state, with zero database schema migrations.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

TOTAL_ONBOARDING_STEPS = 5

ONBOARDING_STEPS: List[Dict[str, str]] = [
    {
        "step": "1",
        "icon": "🏥",
        "title_key": "onb_step1_title",
        "modules_key": "onb_step1_modules",
        "desc_key": "onb_step1_desc",
    },
    {
        "step": "2",
        "icon": "📊",
        "title_key": "onb_step2_title",
        "modules_key": "onb_step2_modules",
        "desc_key": "onb_step2_desc",
    },
    {
        "step": "3",
        "icon": "📈",
        "title_key": "onb_step3_title",
        "modules_key": "onb_step3_modules",
        "desc_key": "onb_step3_desc",
    },
    {
        "step": "4",
        "icon": "🩺",
        "title_key": "onb_step4_title",
        "modules_key": "onb_step4_modules",
        "desc_key": "onb_step4_desc",
    },
    {
        "step": "5",
        "icon": "🔔",
        "title_key": "onb_step5_title",
        "modules_key": "onb_step5_modules",
        "desc_key": "onb_step5_desc",
    },
]


OFFICER_ONBOARDING_STEPS: List[Dict[str, str]] = [
    {
        "step": "1",
        "icon": "🏥",
        "title_key": "onb_off_step1_title",
        "modules_key": "onb_off_step1_modules",
        "desc_key": "onb_off_step1_desc",
    },
    {
        "step": "2",
        "icon": "🩺",
        "title_key": "onb_off_step2_title",
        "modules_key": "onb_off_step2_modules",
        "desc_key": "onb_off_step2_desc",
    },
    {
        "step": "3",
        "icon": "🛏️",
        "title_key": "onb_off_step3_title",
        "modules_key": "onb_off_step3_modules",
        "desc_key": "onb_off_step3_desc",
    },
    {
        "step": "4",
        "icon": "📋",
        "title_key": "onb_off_step4_title",
        "modules_key": "onb_off_step4_modules",
        "desc_key": "onb_off_step4_desc",
    },
    {
        "step": "5",
        "icon": "⚙️",
        "title_key": "onb_off_step5_title",
        "modules_key": "onb_off_step5_modules",
        "desc_key": "onb_off_step5_desc",
    },
]


def get_onboarding_steps_for_role(role: Optional[str]) -> List[Dict[str, str]]:
    """Return role-appropriate 5-step onboarding metadata without exposing restricted modules."""
    if str(role or "").strip().upper() == "ADMISSION_OFFICER":
        return OFFICER_ONBOARDING_STEPS
    return ONBOARDING_STEPS


def _get_st():
    try:
        import streamlit as st
        return st
    except Exception:
        return None


def get_onboarding_pref_key(username: str) -> str:
    clean = str(username or "").strip().lower() or "default"
    return f"onboarding_status_{clean}"


def get_persisted_onboarding_status(username: str, db_path=None) -> str:
    if not username:
        return ""
    try:
        from db.database import get_user_preference
        return str(get_user_preference(get_onboarding_pref_key(username), "", db_path=db_path) or "")
    except Exception:
        return ""


def should_show_onboarding(user: Optional[Dict[str, Any]], db_path=None) -> bool:
    """
    Returns True only for an authenticated user who has not completed or skipped
    onboarding in this session or persisted preferences, OR who requested replay.
    """
    if not user or not user.get("username"):
        return False
    username = str(user["username"]).strip().lower()
    st = _get_st()
    if st is not None:
        try:
            prev_user = st.session_state.get("_onboarding_active_user")
            if prev_user != username:
                # Reset transient walkthrough state when authenticated user changes
                st.session_state["_onboarding_active_user"] = username
                st.session_state["_onboarding_step"] = 1
                st.session_state["_onboarding_open"] = False
                st.session_state["_onboarding_replay_requested"] = False

            if st.session_state.get("_onboarding_replay_requested") is True:
                st.session_state["_onboarding_open"] = True
                return True
            if st.session_state.get("_onboarding_done_for") == username:
                return False
            if st.session_state.get("_onboarding_open") is True:
                return True
        except Exception:
            pass

    status = get_persisted_onboarding_status(username, db_path=db_path)
    if status in ("completed", "skipped"):
        if st is not None:
            try:
                st.session_state["_onboarding_done_for"] = username
            except Exception:
                pass
        return False

    if st is not None:
        try:
            st.session_state["_onboarding_open"] = True
            if "_onboarding_step" not in st.session_state:
                st.session_state["_onboarding_step"] = 1
        except Exception:
            pass
    return True


def request_onboarding_replay(username: str) -> None:
    """
    Opens the onboarding walkthrough at Step 1 for `username` without
    erasing or modifying their persisted completion status or other preferences.
    """
    clean_user = str(username or "").strip().lower()
    st = _get_st()
    if st is not None and clean_user:
        try:
            st.session_state["_onboarding_active_user"] = clean_user
            st.session_state["_onboarding_replay_requested"] = True
            st.session_state["_onboarding_open"] = True
            st.session_state["_onboarding_step"] = 1
        except Exception:
            pass


def mark_onboarding_status(username: str, status: str, db_path=None) -> str:
    """
    Persists 'completed' or 'skipped' per user and closes the walkthrough.
    """
    clean_status = "completed" if status == "completed" else "skipped"
    clean_user = str(username or "").strip().lower()
    if clean_user:
        try:
            from db.database import set_user_preference
            set_user_preference(get_onboarding_pref_key(clean_user), clean_status, db_path=db_path)
        except Exception:
            pass

    st = _get_st()
    if st is not None:
        try:
            st.session_state["_onboarding_active_user"] = clean_user
            st.session_state["_onboarding_done_for"] = clean_user
            st.session_state["_onboarding_replay_requested"] = False
            st.session_state["_onboarding_open"] = False
            st.session_state["_onboarding_step"] = 1
        except Exception:
            pass
    return clean_status
