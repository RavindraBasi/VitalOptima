"""
Automated Accessibility Tests for R5.3 Commit 4:
- Keyboard focus-visible indicators & prefers-reduced-motion
- Accessible names for icon-only controls (notification bell)
- ARIA landmarks and live regions (banner, contentinfo, alert, status, region, article)
- WCAG 2.1 AA colour contrast verification (>= 4.5:1 normal text)
- Multilingual AppTest rendering across English, Telugu, and Hindi
"""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from ui.styles import get_custom_css


def _srgb_channel(c: int) -> float:
    v = c / 255.0
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def _rel_lum(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.2126 * _srgb_channel(r) + 0.7152 * _srgb_channel(g) + 0.0722 * _srgb_channel(b)


def _contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = _rel_lum(fg), _rel_lum(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_keyboard_focus_and_reduced_motion_css():
    css = get_custom_css("Light Mode")
    assert ":focus-visible" in css
    assert "outline: 3px solid #1E60F2 !important;" in css
    assert "outline: 3px solid #93C5FD !important;" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    # Notification bell text must be visually hidden, never display:none (so screen readers read it)
    assert "clip: rect(0, 0, 0, 0) !important;" in css


def test_aria_landmarks_and_accessible_names():
    comp_src = (ROOT_DIR / "ui" / "components.py").read_text(encoding="utf-8")
    ac_src = (ROOT_DIR / "ui" / "alert_center.py").read_text(encoding="utf-8")
    ap_src = (ROOT_DIR / "ui" / "alert_audio_panel.py").read_text(encoding="utf-8")

    assert 'role="banner"' in comp_src
    assert 'role="contentinfo"' in comp_src
    assert "\\u200b" not in comp_src
    assert "t('notif_title')" in comp_src

    assert 'role="alert" aria-live="assertive"' in ac_src
    assert 'role="region"' in ac_src
    assert 'role="article"' in ac_src
    assert "role='status' aria-live='polite'" in ap_src


def test_wcag_aa_contrast_ratios():
    pairs = [
        ("#047857", "#E2F7F0"),  # LIVE SYSTEM badge
        ("#1D4ED8", "#FFFFFF"),  # Hospital Command Center eyebrow
        ("#475569", "#FFFFFF"),  # Alert history & footer secondary text
        ("#991B1B", "#FEE2E2"),  # CRITICAL badge
        ("#92400E", "#FEF3C7"),  # WARNING badge
        ("#1E40AF", "#DBEAFE"),  # INFO badge
        ("#065F46", "#D1FAE5"),  # SUCCESS badge
        ("#F8FAFC", "#0F172A"),  # Sidebar primary text
    ]
    for fg, bg in pairs:
        ratio = _contrast_ratio(fg, bg)
        assert ratio >= 4.5, f"Contrast {fg} on {bg} is {ratio:.2f} < 4.5"


def test_multilingual_accessibility_apptest():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=25)
    at.run()
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    for lang in ("en", "te", "hi"):
        at.session_state["language"] = lang
        at.session_state["_lang_loaded_from_db"] = True
        at.session_state["current_page"] = "Dashboard"
        at.run()
        assert not at.exception
