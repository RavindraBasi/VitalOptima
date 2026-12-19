"""
VitalOptima R2 UI Panel — Public Dataset Forecast Validation & 90% Prediction Intervals
Displays verified public dataset provenance, daily MAPE vs <= 15% target,
prediction interval coverage vs ~90% target, rolling-origin CV, and interactive charts.
"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from models.public_forecast_validator import (
    R2_EVAL_DIR,
    load_r2_validation_report,
    run_full_r2_validation,
)


def render_r2_validation_panel() -> None:
    st.markdown("""
    <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 12px; padding: 1.1rem 1.35rem; margin-bottom: 1rem;">
        <h3 style="color: #0F172A; font-weight: 800; font-size: 1.2rem; margin: 0 0 0.25rem 0;">
            🔬 R2 Public Dataset Forecast Validation Report
        </h3>
        <p style="color: #64748B; font-size: 0.88rem; margin: 0; line-height: 1.45;">
            Independent chronological validation (70% Train / 15% Calibration / 15% Untouched Test, zero leakage)
            against a real public NHS Emergency Department daily time-series dataset.
        </p>
    </div>
    """, unsafe_allow_html=True)

    loaded = load_r2_validation_report(R2_EVAL_DIR)
    col_btn, col_info = st.columns([1.4, 3.6])
    with col_btn:
        rerun = st.button("🔄 Re-run Public Validation", key="r2_rerun_val_btn", width="stretch")

    if rerun or loaded is None:
        with st.spinner("Running chronological validation across 6 models and 4 interval calibrators..."):
            out = run_full_r2_validation(R2_EVAL_DIR)
            report = out["report"]
            preds_df = out["predictions_df"]
    else:
        report, preds_df = loaded

    ds = report["dataset"]
    sp = report["split"]
    sel_m = report["selected_model_metrics"]
    rec_iv_name = report["recommended_interval_method"]
    rec_iv = report["prediction_intervals_90"][rec_iv_name]
    c1_pass = report["r2_checks"]["check_1_public_dataset_mape_le_15"]["pass"]
    c2_pass = report["r2_checks"]["check_2_interval_coverage_about_90"]["pass"]

    with col_info:
        st.caption(
            f"**Dataset:** {ds['name']} (`{ds['file']}`, SHA-256 `{ds['sha256'][:12]}…`) · "
            f"**Period:** {ds['date_min']} → {ds['date_max']} ({ds['rows_prepared']} days) · "
            f"**Test Split:** {sp['test_rows']} days ({sp['test_range']})"
        )

    # Top KPI cards
    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.metric(
            "Daily MAPE (Test Set)",
            f"{sel_m['mape_pct']:.2f}%",
            delta="PASS (<= 15%)" if c1_pass else "ABOVE 15%",
            delta_color="normal" if c1_pass else "inverse",
        )
    with k2:
        st.metric(
            "90% PI Test Coverage",
            f"{rec_iv['observed_coverage_pct']:.1f}%",
            delta=f"{rec_iv['coverage_gap_pp']:+.1f} pp vs 90% ({'PASS' if c2_pass else 'CHECK'})",
            delta_color="normal" if c2_pass else "inverse",
        )
    with k3:
        st.metric(
            "Selected Model (Cal MAE)",
            report["selected_model"].replace(" (LightGBM-style)", ""),
            delta=f"MAE {sel_m['mae']:.2f} | R² {sel_m['r2']:.3f}",
        )
    with k4:
        st.metric(
            "Recommended Calibrator",
            rec_iv_name.split("(")[0].strip(),
            delta=f"Width {rec_iv['mean_interval_width']:.1f} | {rec_iv['hits']}/{rec_iv['total']} hits",
        )

    # Interactive Actual vs Forecast + 90% PI chart
    st.markdown("#### Untouched Test Set: Actual vs Forecast with 90% Prediction Interval")
    band_choice = st.radio(
        "Prediction Interval Method:",
        options=[
            "Adaptive Conformal Inference (ACI)",
            "Rolling-Window Conformal (W=60)",
            "Conformalized Quantile Regression (CQR)",
            "Static Split Conformal",
        ],
        horizontal=True,
        key="r2_band_method_radio",
    )
    band_col_map = {
        "Adaptive Conformal Inference (ACI)": ("lower_90_aci", "upper_90_aci"),
        "Rolling-Window Conformal (W=60)": ("lower_90_rolling", "upper_90_rolling"),
        "Conformalized Quantile Regression (CQR)": ("lower_90_cqr", "upper_90_cqr"),
        "Static Split Conformal": ("lower_90_static", "upper_90_static"),
    }
    lo_col, hi_col = band_col_map[band_choice]
    iv_stats = report["prediction_intervals_90"][band_choice]

    dates = preds_df["date"]
    actual = preds_df["actual"]
    pred = preds_df["pred_selected"]
    lo = preds_df[lo_col]
    hi = preds_df[hi_col]
    misses = (actual < lo) | (actual > hi)

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=dates, y=hi, mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip"
    ))
    fig.add_trace(go.Scatter(
        x=dates, y=lo, mode="lines", line=dict(width=0),
        fill="tonexty", fillcolor="rgba(37, 99, 235, 0.16)",
        name=f"90% PI — {band_choice} ({iv_stats['observed_coverage_pct']:.1f}% covered)",
    ))
    fig.add_trace(go.Scatter(
        x=dates, y=actual, mode="lines",
        line=dict(color="#0F172A", width=1.6),
        name="Actual ED Reattendances",
    ))
    fig.add_trace(go.Scatter(
        x=dates, y=pred, mode="lines",
        line=dict(color="#2563EB", width=2.0),
        name=f"Forecast ({report['selected_model']})",
    ))
    if misses.any():
        fig.add_trace(go.Scatter(
            x=dates[misses], y=actual[misses], mode="markers",
            marker=dict(color="#DC2626", size=6, symbol="x"),
            name=f"Outside 90% PI ({int(misses.sum())} days)",
        ))

    fig.update_layout(
        height=360,
        margin=dict(l=40, r=20, t=20, b=35),
        paper_bgcolor="#FFFFFF",
        plot_bgcolor="#FFFFFF",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1.0, font=dict(size=10)),
        xaxis=dict(title="Test Date", gridcolor="#F1F5F9"),
        yaxis=dict(title=ds.get("unit", "Daily Count"), gridcolor="#F1F5F9"),
        hovermode="x unified",
    )
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    # Tables side-by-side
    t1, t2 = st.columns(2)
    with t1:
        st.markdown("#### Model Accuracy (Check 1: MAPE <= 15%)")
        mc_df = pd.DataFrame([
            {
                "Model": m["model"],
                "MAPE (%)": m["mape_pct"],
                "Median APE (%)": m["median_ape_pct"],
                "MAE": m["mae"],
                "RMSE": m["rmse"],
                "WAPE (%)": m["wape_pct"],
                "R²": m["r2"],
                "<=15%": "PASS" if m["meets_mape_target"] else "FAIL",
            }
            for m in report["model_comparison"]
        ])
        st.dataframe(mc_df, width="stretch", hide_index=True)

    with t2:
        st.markdown("#### Interval Coverage (Check 2: ~90%)")
        iv_df = pd.DataFrame([
            {
                "Method": name,
                "Coverage (%)": iv["observed_coverage_pct"],
                "Gap (pp)": f"{iv['coverage_gap_pp']:+.1f}",
                "Mean Width": iv["mean_interval_width"],
                "Interval Score": iv["interval_score"],
                "Hits": f"{iv['hits']}/{iv['total']}",
                "~90%": "PASS" if iv["near_90_pass"] else "BELOW",
            }
            for name, iv in report["prediction_intervals_90"].items()
        ])
        st.dataframe(iv_df, width="stretch", hide_index=True)

    # Rolling-origin CV & internal cross-check
    cv_summary = report.get("rolling_origin_cv", {}).get("summary", {})
    if cv_summary:
        with st.expander("📊 5-Fold Expanding-Window Rolling-Origin Cross-Validation & Provenance", expanded=False):
            cv_df = pd.DataFrame([
                {"Model": name, **stats}
                for name, stats in sorted(cv_summary.items(), key=lambda kv: kv[1]["mape_mean"])
            ])
            st.dataframe(cv_df, width="stretch", hide_index=True)
            st.markdown(
                f"**Source:** {ds['source']}  \n"
                f"**URL:** {ds['download_url']}  \n"
                f"**SHA-256:** `{ds['sha256']}`"
            )

    if "internal_dataset_validation" in report:
        iv_int = report["internal_dataset_validation"]
        st.info(
            f"**Internal Census Cross-Check (`hospital_census_daily.csv`, {iv_int['test_rows']} test days):** "
            f"{iv_int['selected_model']} achieves **{iv_int['mape_pct']:.2f}% daily MAPE** · "
            f"Static Conformal coverage: **{iv_int['static_coverage_pct']:.1f}%** → "
            f"Adaptive Conformal (ACI) coverage: **{iv_int['aci_coverage_pct']:.1f}%**."
        )
