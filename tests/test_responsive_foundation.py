"""
Tests for R5.3 Commit 1: Responsive CSS foundation, global application layout, and navigation.
"""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from ui.styles import get_custom_css


def test_responsive_css_breakpoints_and_overflow_guards():
    css = get_custom_css("Light Mode")
    assert isinstance(css, str) and "<style>" in css and "</style>" in css

    # Key breakpoints covering 1440 -> 1024 -> 768 -> 390 -> 360
    for bp in ("1280px", "1100px", "1024px", "768px", "480px"):
        assert f"@media (max-width: {bp})" in css

    # Global overflow & fluid flex/grid discipline
    assert "overflow-x: clip !important;" in css
    assert "min-width: 0 !important;" in css
    assert "max-width: 100% !important;" in css

    # Internal scroll containers for wide tables, charts, and tabs
    assert '[data-testid="stDataFrame"]' in css
    assert '[data-testid="stPlotlyChart"]' in css
    assert '[data-baseweb="tab-list"]' in css

    # Mobile sidebar, navigation, dialog, and 44px touch targets
    assert '[data-testid="stSidebarCollapsedControl"]' in css
    assert "min-height: 44px !important;" in css
    assert "calc(100vw - 16px)" in css
    assert "overflow-wrap: anywhere !important;" in css


def test_app_renders_with_responsive_foundation():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=25)
    at.run()
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    assert not at.exception
    assert len(at.main) > 0
    assert len(at.sidebar) > 0


def test_dashboard_forecast_and_optimization_mobile_responsive():
    from streamlit.testing.v1 import AppTest

    dash_src = (ROOT_DIR / "ui" / "views" / "dashboard.py").read_text(encoding="utf-8")
    fc_src = (ROOT_DIR / "ui" / "views" / "demand_forecast.py").read_text(encoding="utf-8")
    opt_src = (ROOT_DIR / "ui" / "views" / "optimization.py").read_text(encoding="utf-8")

    # Verify responsive HTML/Plotly layout attributes in source
    assert "flex-wrap: wrap" in dash_src
    assert "overflow-wrap: anywhere" in dash_src
    assert "autosize=True" in fc_src
    assert "automargin=True" in fc_src
    assert '"responsive": True' in fc_src
    assert "flex-wrap:wrap" in opt_src
    assert "overflow-wrap:anywhere" in opt_src

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=30)
    at.run()
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    for page in ("Dashboard", "Demand Forecasting", "Optimization"):
        at.session_state["current_page"] = page
        at.run()
        assert not at.exception, f"Exception on {page}: {at.exception}"
        assert len(at.main) > 0


def test_operational_views_mobile_responsive():
    from streamlit.testing.v1 import AppTest

    r2_src = (ROOT_DIR / "ui" / "views" / "r2_rostering_panel.py").read_text(encoding="utf-8")
    css = get_custom_css("Light Mode")

    assert "autosize=True" in r2_src
    assert "automargin=True" in r2_src
    assert '"responsive": True' in r2_src
    assert '[data-testid="stForm"]' in css
    assert '[data-testid="stMetricValue"]' in css
    assert "-webkit-overflow-scrolling: touch;" in css

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=30)
    at.run()
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    for page in ("Resource Management", "Decision Log", "Historical Data & Records"):
        at.session_state["current_page"] = page
        at.run()
        assert not at.exception, f"Exception on {page}: {at.exception}"
        assert len(at.main) > 0


def test_r53_final_integration_all_screens_and_languages(monkeypatch):
    from streamlit.testing.v1 import AppTest

    # Streamlit v2 bidi_component (`vitaloptima_voice_control`) is not registered in bare AppTest
    monkeypatch.setattr("ui.voice_input.render_voice_query_widget", lambda **kwargs: "")

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=30)
    at.run()
    # Login page must not have a prelogin language selector
    assert all(r.key != "prelogin_language_selector" for r in at.radio)

    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    screens = [
        "Dashboard",
        "AI Insights & Agent",
        "Resource Management",
        "Demand Forecasting",
        "Optimization",
        "What-if Simulator",
        "Decision Log",
        "Historical Data & Records",
        "Settings",
    ]
    for page in screens:
        at.session_state["current_page"] = page
        at.run()
        assert not at.exception, f"Exception on {page}: {at.exception}"
        assert all(s.key != "global_language_selector" for s in at.selectbox)

    for lang in ("en", "te", "hi"):
        at.session_state["language"] = lang
        at.session_state["_lang_loaded_from_db"] = True
        at.session_state["current_page"] = "Settings"
        at.run()
        assert not at.exception
        assert any(r.key == "settings_language_radio" for r in at.radio)
