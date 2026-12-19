"""
VitalOptima External Public Dataset Forecast & Conformal Validation Pipeline (P5.4)
Evaluates existing VitalOptima point-forecasting models and causal conformal interval
methods on the preprocessed California CDC/HHS inpatient bed occupancy dataset
(data/external_ca_hospital_occupancy_daily.csv, Dataset ID: 9t9r-e5a3).

Important:
- Completely separate from synthetic-data evaluation (never modifies data/hospital_census_daily.csv
  or evaluation/forecasting/ outputs).
- Preserves existing Ridge and Random Forest model configurations and ACI_CONFIG without test tuning.
- Evaluates direct sequential 1-day-ahead predictions (using strictly shift(1) features) both
  on chronological held-out splits and in 7-day rolling-origin evaluation blocks.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd
from scipy import stats
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from evaluation.independent_forecast_validation import build_ridge_vs_rf_conclusion, durbin_watson
from models.forecaster import (
    ACI_CONFIG,
    RF_CONFIG,
    RIDGE_CONFIG,
    _round_opt,
    build_rf_model,
    build_ridge_model,
    compute_mape,
    compute_split_conformal_quantile,
    run_sequential_conformal_methods,
)
from scripts.preprocess_external_cdc import (
    AUXILIARY_DELAY_DISCLOSURE,
    DEFAULT_MANIFEST_JSON,
    DEFAULT_OUTPUT_CSV,
    PRIMARY_TARGET,
    compute_sha256,
    prepare_external_occupancy_features,
)


EXTERNAL_EVAL_DIR = PROJECT_ROOT / "evaluation" / "external_forecasting"

METHODOLOGY_DISCLOSURE: Dict[str, Any] = {
    "prediction_procedure": "sequential_one_day_ahead",
    "rolling_backtest_block_horizon_days": 7,
    "horizon_explanation": (
        "Preserves the existing P1-P4 methodology: each row's predictors use strictly prior "
        "shift(1) observations (lag_1, lag_7, rolling_3, rolling_7, causal_vol_7), so rolling-origin "
        "7-day folds and held-out test splits evaluate sequential 1-day-ahead forecasts without "
        "using any contemporaneous or future target values."
    ),
    "split_strategy": "Chronological 70% Train / 15% Calibration / 15% Untouched Test (no shuffling)",
    "target_definition": "inpatient_beds_used (all-cause daily occupied inpatient beds in CA; NOT ED arrivals)",
    "evaluation_tracks": {
        "main_chronological_heldout_test": (
            "Primary held-out evaluation (70% train / 15% calibration / 15% untouched test: "
            "2023-10-14 to 2024-04-26, n=196)."
        ),
        "six_window_walk_forward_diagnostic": (
            "Diagnostic multi-window conformal evaluation across 6 non-overlapping 120-day test windows "
            "(W1-W6, n=720) with strictly prior 90-day calibration pools and cumulative expanding training."
        ),
        "ten_fold_walk_forward_diagnostic": (
            "Diagnostic expanding-window backtest over 10 7-day sequential 1-day-ahead blocks "
            "(2022-03-10 to 2024-04-19, n=70 total observations)."
        ),
    },
    "evaluation_overlap_and_scope_disclosure": (
        "Both the 6-window walk-forward diagnostic and the 10-fold walk-forward diagnostic use cumulative "
        "expanding training histories (sharing overlapping prior training data across folds/windows) and cover "
        "2022-2024 calendar ranges that overlap the main 70/15/15 calibration and held-out test periods "
        "(2023-04-03 to 2024-04-26). Treat them as parallel walk-forward diagnostics rather than mutually "
        "independent out-of-sample test sets."
    ),
    "individual_window_coverage_caveat": (
        "Aggregate ~90% conformal coverage across W1-W6 averages opposing seasonal regimes (e.g., calm-calibrated "
        "undercoverage in winter-onset windows W2/W5 vs. winter-calibrated overcoverage in spring/summer W3/W4, "
        "with zero surge days in W1/W4) and must NOT be presented as evidence of uniform 90% coverage in every period."
    ),
}


def _compute_point_metrics_raw(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, Any]:
    """Compute unrounded MAE, RMSE, zero-safe MAPE, WAPE, Bias (pred - actual), and R2."""
    y_t = np.asarray(y_true, dtype=float)
    y_p = np.asarray(y_pred, dtype=float)
    abs_err = np.abs(y_t - y_p)
    mae = float(mean_absolute_error(y_t, y_p))
    rmse = float(np.sqrt(mean_squared_error(y_t, y_p)))
    mape = compute_mape(y_t, y_p)
    wape = float(100.0 * np.sum(abs_err) / max(1e-6, np.sum(y_t)))
    bias = float(np.mean(y_p - y_t))
    r2 = float(r2_score(y_t, y_p))
    return {
        "mae": mae,
        "rmse": rmse,
        "mape": mape,
        "wape": wape,
        "bias": bias,
        "r2": r2,
        "mape_eligible_observations": int(np.sum(y_t != 0)),
    }


def _round_point_metrics(raw_metrics: Dict[str, Any]) -> Dict[str, Any]:
    """Round unrounded point-forecast metrics only for final JSON/CSV serialization."""
    return {
        "mae": round(float(raw_metrics["mae"]), 2),
        "rmse": round(float(raw_metrics["rmse"]), 2),
        "mape": _round_opt(raw_metrics["mape"]),
        "wape": round(float(raw_metrics["wape"]), 2),
        "bias": round(float(raw_metrics["bias"]), 2),
        "r2": round(float(raw_metrics["r2"]), 3),
        "mape_eligible_observations": int(raw_metrics["mape_eligible_observations"]),
    }


def _compute_point_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, Any]:
    """Compute rounded MAE, RMSE, zero-safe MAPE, WAPE, Bias, and R2 for serialization."""
    return _round_point_metrics(_compute_point_metrics_raw(y_true, y_pred))


def _run_external_10fold_cv(
    prepared_df: pd.DataFrame,
    feature_cols: List[str],
    config_label: str,
    n_splits: int = 10,
    eval_window: int = 7,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], Dict[str, Any]]:
    """Run 10-fold expanding-window evaluation over 7-day blocks with fold-level significance tests."""
    total_len = len(prepared_df)
    min_train = int(total_len * 0.40)
    step = max(1, (total_len - min_train - eval_window) // (n_splits - 1)) if n_splits > 1 else 1

    all_models = ["Persistence", "Seasonal_Naive", "Ridge", "Random_Forest"]
    fold_records: List[Dict[str, Any]] = []
    raw_fold_records: List[Dict[str, Any]] = []
    pooled_actuals: List[float] = []
    pooled_preds: Dict[str, List[float]] = {m: [] for m in all_models}
    daily_abs_errors: Dict[str, List[float]] = {m: [] for m in all_models}

    for fold_idx in range(n_splits):
        cutoff = min_train + (fold_idx * step)
        if cutoff + eval_window > total_len:
            break

        train_fold = prepared_df.iloc[:cutoff]
        test_fold = prepared_df.iloc[cutoff:cutoff + eval_window]

        X_tr = train_fold[feature_cols]
        y_tr = train_fold[PRIMARY_TARGET].values
        X_te = test_fold[feature_cols]
        y_te = test_fold[PRIMARY_TARGET].values
        pooled_actuals.extend(y_te.tolist())

        ridge = build_ridge_model(random_state=42)
        ridge.fit(X_tr, y_tr)
        pred_ridge = ridge.predict(X_te)

        rf = build_rf_model(random_state=42)
        rf.fit(X_tr, y_tr)
        pred_rf = rf.predict(X_te)

        pred_pers = test_fold["lag_1_beds_used"].values
        pred_snaive = test_fold["lag_7_beds_used"].values

        preds = {
            "Persistence": pred_pers,
            "Seasonal_Naive": pred_snaive,
            "Ridge": pred_ridge,
            "Random_Forest": pred_rf,
        }

        for m_name in all_models:
            m_pred = np.asarray(preds[m_name], dtype=float)
            pooled_preds[m_name].extend(m_pred.tolist())
            abs_err = np.abs(y_te - m_pred)
            daily_abs_errors[m_name].extend(abs_err.tolist())
            raw_metrics = _compute_point_metrics_raw(y_te, m_pred)
            rounded_metrics = _round_point_metrics(raw_metrics)
            raw_fold_records.append({
                "fold": fold_idx + 1,
                "model": m_name,
                "mae": raw_metrics["mae"],
                "rmse": raw_metrics["rmse"],
                "mape": raw_metrics["mape"],
                "wape": raw_metrics["wape"],
                "bias": raw_metrics["bias"],
            })
            fold_records.append({
                "feature_config": config_label,
                "fold": fold_idx + 1,
                "train_size": int(len(train_fold)),
                "test_size": int(len(test_fold)),
                "start_date": str(test_fold["date"].iloc[0].date()),
                "end_date": str(test_fold["date"].iloc[-1].date()),
                "model": m_name,
                "mae": rounded_metrics["mae"],
                "rmse": rounded_metrics["rmse"],
                "mape": rounded_metrics["mape"],
                "wape": rounded_metrics["wape"],
                "bias": rounded_metrics["bias"],
            })

    raw_fold_df = pd.DataFrame(raw_fold_records)
    pooled_actual_arr = np.asarray(pooled_actuals, dtype=float)
    eligible_obs = int(np.sum(pooled_actual_arr != 0))

    agg_summary: Dict[str, Any] = {}
    for m_name in all_models:
        m_df = raw_fold_df[raw_fold_df["model"] == m_name]
        m_mapes = m_df["mape"].dropna()
        agg_summary[m_name] = {
            "mae_mean": round(float(m_df["mae"].mean()), 2),
            "mae_std": round(float(m_df["mae"].std()), 2),
            "rmse_mean": round(float(m_df["rmse"].mean()), 2),
            "rmse_std": round(float(m_df["rmse"].std()), 2),
            "mape_fold_mean": round(float(m_mapes.mean()), 2) if not m_mapes.empty else None,
            "mape_fold_std": round(float(m_mapes.std()), 2) if len(m_mapes) > 1 else None,
            "mape_pooled": _round_opt(compute_mape(pooled_actual_arr, pooled_preds[m_name])),
            "mape_eligible_observations": eligible_obs,
            "wape_mean": round(float(m_df["wape"].mean()), 2),
            "bias_mean": round(float(m_df["bias"].mean()), 2),
        }

    # Fold-level paired significance tests over unrounded fold MAEs (P1 methodology: n = number of folds)
    ridge_fold_mae = raw_fold_df[raw_fold_df["model"] == "Ridge"].sort_values("fold")["mae"].to_numpy()
    rf_fold_mae = raw_fold_df[raw_fold_df["model"] == "Random_Forest"].sort_values("fold")["mae"].to_numpy()
    pers_fold_mae = raw_fold_df[raw_fold_df["model"] == "Persistence"].sort_values("fold")["mae"].to_numpy()
    snaive_fold_mae = raw_fold_df[raw_fold_df["model"] == "Seasonal_Naive"].sort_values("fold")["mae"].to_numpy()
    n_folds = int(len(ridge_fold_mae))

    t_rf, p_rf_t = stats.ttest_rel(ridge_fold_mae, rf_fold_mae)
    w_rf, p_rf_w = stats.wilcoxon(ridge_fold_mae, rf_fold_mae)
    t_pers, p_pers_t = stats.ttest_rel(ridge_fold_mae, pers_fold_mae)
    w_pers, p_pers_w = stats.wilcoxon(ridge_fold_mae, pers_fold_mae)
    t_sn, p_sn_t = stats.ttest_rel(ridge_fold_mae, snaive_fold_mae)
    w_sn, p_sn_w = stats.wilcoxon(ridge_fold_mae, snaive_fold_mae)

    mean_diff = float(np.mean(ridge_fold_mae - rf_fold_mae))
    ridge_daily = np.asarray(daily_abs_errors["Ridge"], dtype=float)
    pers_daily = np.asarray(daily_abs_errors["Persistence"], dtype=float)
    snaive_daily = np.asarray(daily_abs_errors["Seasonal_Naive"], dtype=float)

    sig_tests = {
        "unit_of_analysis": "paired_fold_maes",
        "n_paired_folds": n_folds,
        "Ridge_vs_Random_Forest": {
            "mean_error_difference": round(mean_diff, 3),
            "paired_t_test": {"statistic": round(float(t_rf), 4), "p_value": round(float(p_rf_t), 4)},
            "wilcoxon_signed_rank": {"statistic": round(float(w_rf), 4), "p_value": round(float(p_rf_w), 4)},
            "statistically_significant_at_05": bool(p_rf_w < 0.05),
            "conclusion": build_ridge_vs_rf_conclusion(
                p_wilcoxon=float(p_rf_w),
                p_ttest=float(p_rf_t),
                n_folds=n_folds,
                mean_mae_diff=mean_diff,
                alpha=0.05,
            ),
        },
        "Ridge_vs_Persistence": {
            "mae_reduction_pct": round(float((np.mean(pers_daily) - np.mean(ridge_daily)) / np.mean(pers_daily) * 100.0), 2),
            "paired_t_test": {"statistic": round(float(t_pers), 4), "p_value": round(float(p_pers_t), 6)},
            "wilcoxon_signed_rank": {"statistic": round(float(w_pers), 4), "p_value": round(float(p_pers_w), 6)},
            "statistically_significant_at_05": bool(p_pers_w < 0.05),
        },
        "Ridge_vs_Seasonal_Naive": {
            "mae_reduction_pct": round(float((np.mean(snaive_daily) - np.mean(ridge_daily)) / np.mean(snaive_daily) * 100.0), 2),
            "paired_t_test": {"statistic": round(float(t_sn), 4), "p_value": round(float(p_sn_t), 6)},
            "wilcoxon_signed_rank": {"statistic": round(float(w_sn), 4), "p_value": round(float(p_sn_w), 6)},
            "statistically_significant_at_05": bool(p_sn_w < 0.05),
        },
    }

    return fold_records, agg_summary, sig_tests


def _evaluate_external_multiwindow_conformal(
    prepared_df: pd.DataFrame,
    feature_cols: List[str],
    n_windows: int = 6,
    cal_len: int = 90,
    test_len: int = 120,
) -> Dict[str, Any]:
    """
    Evaluate all five causal conformal methods across non-overlapping 120-day chronological
    test windows using strictly historical (train + cal) 85th-percentile surge thresholds.
    """
    total_len = len(prepared_df)
    start_test_0 = total_len - (n_windows * test_len)
    if start_test_0 <= cal_len + 100:
        raise ValueError("Insufficient history for requested chronological multi-window configuration.")

    method_names = [
        "static_split",
        "normalized_conformal",
        "rolling_recalibration",
        "aci",
        "aci_rolling_hybrid",
    ]
    agg_collectors = {
        model_key: {
            m_name: {"covered": [], "normal": [], "surge": [], "widths": []}
            for m_name in method_names
        }
        for model_key in ("ridge", "random_forest")
    }
    per_window_results: List[Dict[str, Any]] = []

    for w_idx in range(n_windows):
        te_start = start_test_0 + (w_idx * test_len)
        te_end = te_start + test_len
        cal_start = te_start - cal_len

        train_w = prepared_df.iloc[:cal_start].copy()
        cal_w = prepared_df.iloc[cal_start:te_start].copy()
        test_w = prepared_df.iloc[te_start:te_end].copy()

        X_tr, y_tr = train_w[feature_cols], train_w[PRIMARY_TARGET].values
        X_cal, y_cal = cal_w[feature_cols], cal_w[PRIMARY_TARGET].values
        X_te, y_te = test_w[feature_cols], test_w[PRIMARY_TARGET].values
        vol_cal = cal_w["causal_vol_7"].values
        vol_te = test_w["causal_vol_7"].values

        hist_surge_threshold = float(np.percentile(np.concatenate([y_tr, y_cal]), 85))
        surge_mask = y_te >= hist_surge_threshold

        ridge_w = build_ridge_model(random_state=42)
        ridge_w.fit(X_tr, y_tr)
        rf_w = build_rf_model(random_state=42)
        rf_w.fit(X_tr, y_tr)

        ridge_seq = run_sequential_conformal_methods(
            y_cal=y_cal,
            pred_cal=ridge_w.predict(X_cal),
            vol_cal=vol_cal,
            y_test=y_te,
            pred_test=ridge_w.predict(X_te),
            vol_test=vol_te,
            surge_threshold=hist_surge_threshold,
            alpha=ACI_CONFIG["alpha"],
            gamma=ACI_CONFIG["gamma"],
            alpha_min=ACI_CONFIG["alpha_min"],
            alpha_max=ACI_CONFIG["alpha_max"],
            rolling_window=len(cal_w),
        )
        rf_seq = run_sequential_conformal_methods(
            y_cal=y_cal,
            pred_cal=rf_w.predict(X_cal),
            vol_cal=vol_cal,
            y_test=y_te,
            pred_test=rf_w.predict(X_te),
            vol_test=vol_te,
            surge_threshold=hist_surge_threshold,
            alpha=ACI_CONFIG["alpha"],
            gamma=ACI_CONFIG["gamma"],
            alpha_min=ACI_CONFIG["alpha_min"],
            alpha_max=ACI_CONFIG["alpha_max"],
            rolling_window=len(cal_w),
        )

        w_entry: Dict[str, Any] = {
            "window_id": f"W{w_idx + 1}",
            "train_size": int(len(train_w)),
            "calibration_size": int(len(cal_w)),
            "test_size": int(len(test_w)),
            "test_date_range": f"{test_w['date'].min().date()} to {test_w['date'].max().date()}",
            "historical_surge_threshold": round(hist_surge_threshold, 2),
            "n_surge": int(np.sum(surge_mask)),
            "n_normal": int(np.sum(~surge_mask)),
            "ridge": {},
            "random_forest": {},
        }

        for model_key, seq_res in (("ridge", ridge_seq), ("random_forest", rf_seq)):
            for m_name in method_names:
                m_res = seq_res[m_name]
                w_entry[model_key][m_name] = {
                    k: v
                    for k, v in m_res.items()
                    if k not in ("lower_bounds", "upper_bounds", "halfwidths", "covered_flags", "alpha_trace")
                }
                flags = m_res["covered_flags"]
                widths = 2.0 * m_res["halfwidths"]
                agg_collectors[model_key][m_name]["covered"].extend(flags.tolist())
                agg_collectors[model_key][m_name]["normal"].extend([bool(flags[i]) for i in range(len(y_te)) if not surge_mask[i]])
                agg_collectors[model_key][m_name]["surge"].extend([bool(flags[i]) for i in range(len(y_te)) if surge_mask[i]])
                agg_collectors[model_key][m_name]["widths"].extend(widths.tolist())

        per_window_results.append(w_entry)

    aggregated: Dict[str, Dict[str, Any]] = {"ridge": {}, "random_forest": {}}
    for model_key in ("ridge", "random_forest"):
        for m_name in method_names:
            c_data = agg_collectors[model_key][m_name]
            aggregated[model_key][m_name] = {
                "nominal_coverage_pct": round((1.0 - ACI_CONFIG["alpha"]) * 100.0, 1),
                "overall_coverage_pct": round(float(100.0 * np.mean(c_data["covered"])), 2),
                "normal_coverage_pct": round(float(100.0 * np.mean(c_data["normal"])), 2) if c_data["normal"] else None,
                "surge_coverage_pct": round(float(100.0 * np.mean(c_data["surge"])), 2) if c_data["surge"] else None,
                "mean_interval_width": round(float(np.mean(c_data["widths"])), 2),
                "max_interval_width": round(float(np.max(c_data["widths"])), 2),
                "n_test": int(len(c_data["covered"])),
                "n_normal": int(len(c_data["normal"])),
                "n_surge": int(len(c_data["surge"])),
            }

    per_window_overview = [
        {
            "window_id": w["window_id"],
            "test_date_range": w["test_date_range"],
            "n_test": w["test_size"],
            "n_surge": w["n_surge"],
            "ridge_static_overall_pct": w["ridge"]["static_split"]["overall_test_coverage_pct"],
            "ridge_static_surge_pct": w["ridge"]["static_split"]["peak_surge_coverage_pct"],
            "ridge_aci_overall_pct": w["ridge"]["aci"]["overall_test_coverage_pct"],
            "ridge_aci_surge_pct": w["ridge"]["aci"]["peak_surge_coverage_pct"],
            "rf_static_overall_pct": w["random_forest"]["static_split"]["overall_test_coverage_pct"],
            "rf_static_surge_pct": w["random_forest"]["static_split"]["peak_surge_coverage_pct"],
            "rf_aci_overall_pct": w["random_forest"]["aci"]["overall_test_coverage_pct"],
            "rf_aci_surge_pct": w["random_forest"]["aci"]["peak_surge_coverage_pct"],
        }
        for w in per_window_results
    ]

    return {
        "evaluation_design": {
            "evaluation_track_role": "walk_forward_diagnostic",
            "n_windows": n_windows,
            "calibration_size_per_window": cal_len,
            "test_size_per_window": test_len,
            "surge_threshold_definition": "85th percentile of strictly prior (train + calibration) occupancy per window",
            "overlap_and_independence_note": (
                "Each window W_k trains and calibrates strictly prior to its own test window, but cumulative "
                "expanding training histories overlap across W1-W6 and later windows (W3-W6) overlap the main "
                "70/15/15 calibration and held-out test dates."
            ),
            "regime_heterogeneity_note": (
                "Aggregate coverage across all 720 days averages calm-calibrated undercoverage in winter-onset "
                "windows (W2, W5) with winter-calibrated overcoverage in spring/summer windows (W3, W4), and "
                "W1/W4 have n_surge = 0. Inspect per-window results alongside the aggregate."
            ),
            "aci_config": ACI_CONFIG,
        },
        "aggregated_across_windows": aggregated,
        "per_window_overview": per_window_overview,
        "per_window": per_window_results,
    }


def _evaluate_feature_configuration(
    clean_df: pd.DataFrame,
    include_auxiliary: bool,
    config_label: str,
) -> Dict[str, Any]:
    """Evaluate one causal feature configuration across main 70/15/15 split, 10-fold CV, and 6 windows."""
    prepared_df, feature_cols, feat_meta = prepare_external_occupancy_features(
        clean_df, include_auxiliary=include_auxiliary, warmup_days=7
    )

    total_rows = len(prepared_df)
    n_train = int(total_rows * 0.70)
    n_cal = int(total_rows * 0.15)
    train_df = prepared_df.iloc[:n_train].copy()
    cal_df = prepared_df.iloc[n_train:n_train + n_cal].copy()
    test_df = prepared_df.iloc[n_train + n_cal:].copy()

    X_train, y_train = train_df[feature_cols], train_df[PRIMARY_TARGET].values
    X_cal, y_cal = cal_df[feature_cols], cal_df[PRIMARY_TARGET].values
    X_test, y_test = test_df[feature_cols], test_df[PRIMARY_TARGET].values

    ridge_model = build_ridge_model(random_state=42)
    ridge_model.fit(X_train, y_train)
    rf_model = build_rf_model(random_state=42)
    rf_model.fit(X_train, y_train)

    pred_cal_ridge = ridge_model.predict(X_cal)
    pred_cal_rf = rf_model.predict(X_cal)

    pred_test_ridge = ridge_model.predict(X_test)
    pred_test_rf = rf_model.predict(X_test)
    pred_test_pers = test_df["lag_1_beds_used"].values
    pred_test_snaive = test_df["lag_7_beds_used"].values

    point_metrics = {
        "ridge": _compute_point_metrics(y_test, pred_test_ridge),
        "random_forest": _compute_point_metrics(y_test, pred_test_rf),
        "persistence": _compute_point_metrics(y_test, pred_test_pers),
        "seasonal_naive": _compute_point_metrics(y_test, pred_test_snaive),
    }

    # Main split conformal evaluation (5 methods per model, historical train+cal p85 surge threshold)
    hist_surge_threshold = float(np.percentile(np.concatenate([y_train, y_cal]), 85))
    q_ridge_static, k_ridge = compute_split_conformal_quantile(np.abs(y_cal - pred_cal_ridge), alpha=ACI_CONFIG["alpha"])
    q_rf_static, k_rf = compute_split_conformal_quantile(np.abs(y_cal - pred_cal_rf), alpha=ACI_CONFIG["alpha"])

    ridge_seq_main = run_sequential_conformal_methods(
        y_cal=y_cal,
        pred_cal=pred_cal_ridge,
        vol_cal=cal_df["causal_vol_7"].values,
        y_test=y_test,
        pred_test=pred_test_ridge,
        vol_test=test_df["causal_vol_7"].values,
        surge_threshold=hist_surge_threshold,
        alpha=ACI_CONFIG["alpha"],
        gamma=ACI_CONFIG["gamma"],
        alpha_min=ACI_CONFIG["alpha_min"],
        alpha_max=ACI_CONFIG["alpha_max"],
        rolling_window=len(cal_df),
    )
    rf_seq_main = run_sequential_conformal_methods(
        y_cal=y_cal,
        pred_cal=pred_cal_rf,
        vol_cal=cal_df["causal_vol_7"].values,
        y_test=y_test,
        pred_test=pred_test_rf,
        vol_test=test_df["causal_vol_7"].values,
        surge_threshold=hist_surge_threshold,
        alpha=ACI_CONFIG["alpha"],
        gamma=ACI_CONFIG["gamma"],
        alpha_min=ACI_CONFIG["alpha_min"],
        alpha_max=ACI_CONFIG["alpha_max"],
        rolling_window=len(cal_df),
    )

    main_conformal = {
        "historical_surge_threshold": round(hist_surge_threshold, 2),
        "static_calibration_order_stats": {
            "calibration_size": int(len(y_cal)),
            "ridge": {"halfwidth": round(q_ridge_static, 2), "order_statistic_index_1based": int(k_ridge)},
            "random_forest": {"halfwidth": round(q_rf_static, 2), "order_statistic_index_1based": int(k_rf)},
        },
        "ridge": {
            m_name: {
                k: v
                for k, v in m_res.items()
                if k not in ("lower_bounds", "upper_bounds", "halfwidths", "covered_flags", "alpha_trace")
            }
            for m_name, m_res in ridge_seq_main.items()
        },
        "random_forest": {
            m_name: {
                k: v
                for k, v in m_res.items()
                if k not in ("lower_bounds", "upper_bounds", "halfwidths", "covered_flags", "alpha_trace")
            }
            for m_name, m_res in rf_seq_main.items()
        },
    }

    fold_records, agg_10fold, sig_tests = _run_external_10fold_cv(prepared_df, feature_cols, config_label=config_label)
    multiwindow_conf = _evaluate_external_multiwindow_conformal(prepared_df, feature_cols)

    residuals_ridge = y_test - pred_test_ridge
    residuals_rf = y_test - pred_test_rf

    interval_export_map = [
        ("ridge_static", ridge_seq_main, "static_split"),
        ("ridge_normalized", ridge_seq_main, "normalized_conformal"),
        ("ridge_rolling", ridge_seq_main, "rolling_recalibration"),
        ("ridge_aci", ridge_seq_main, "aci"),
        ("ridge_hybrid", ridge_seq_main, "aci_rolling_hybrid"),
        ("rf_static", rf_seq_main, "static_split"),
        ("rf_normalized", rf_seq_main, "normalized_conformal"),
        ("rf_rolling", rf_seq_main, "rolling_recalibration"),
        ("rf_aci", rf_seq_main, "aci"),
        ("rf_hybrid", rf_seq_main, "aci_rolling_hybrid"),
    ]
    preds_payload: Dict[str, Any] = {
        "date": test_df["date"].dt.strftime("%Y-%m-%d"),
        "feature_config": config_label,
        "actual_inpatient_beds_used": y_test,
        "pred_ridge": np.round(pred_test_ridge, 2),
        "pred_random_forest": np.round(pred_test_rf, 2),
        "pred_persistence": pred_test_pers,
        "pred_seasonal_naive": pred_test_snaive,
    }
    for prefix, seq_dict, method_name in interval_export_map:
        preds_payload[f"{prefix}_lower"] = np.round(seq_dict[method_name]["lower_bounds"], 2)
        preds_payload[f"{prefix}_upper"] = np.round(seq_dict[method_name]["upper_bounds"], 2)

    preds_df = pd.DataFrame(preds_payload)

    return {
        "feature_config": config_label,
        "experimental_auxiliary_warning": AUXILIARY_DELAY_DISCLOSURE if include_auxiliary else None,
        "feature_metadata": feat_meta,
        "partitions": {
            "evaluation_track_role": "main_chronological_heldout_test",
            "raw_rows": int(len(clean_df)),
            "effective_rows": int(total_rows),
            "warmup_rows_dropped": 7,
            "train": {
                "n": int(len(train_df)),
                "start_date": str(train_df["date"].min().date()),
                "end_date": str(train_df["date"].max().date()),
            },
            "calibration": {
                "n": int(len(cal_df)),
                "start_date": str(cal_df["date"].min().date()),
                "end_date": str(cal_df["date"].max().date()),
            },
            "test": {
                "n": int(len(test_df)),
                "start_date": str(test_df["date"].min().date()),
                "end_date": str(test_df["date"].max().date()),
            },
        },
        "main_split_point_metrics": point_metrics,
        "residual_diagnostics": {
            "ridge_durbin_watson": round(durbin_watson(residuals_ridge), 3),
            "rf_durbin_watson": round(durbin_watson(residuals_rf), 3),
        },
        "rolling_10fold_diagnostic": {
            "evaluation_track_role": "ten_fold_walk_forward_diagnostic",
            "overlap_note": METHODOLOGY_DISCLOSURE["evaluation_overlap_and_scope_disclosure"],
            "date_range": f"{fold_records[0]['start_date']} to {fold_records[-1]['end_date']}" if fold_records else None,
            "summary": agg_10fold,
        },
        "rolling_10fold_summary": agg_10fold,
        "statistical_significance_tests": sig_tests,
        "main_split_conformal": main_conformal,
        "multiwindow_conformal": multiwindow_conf,
        "multiwindow_diagnostic_summary": {
            "evaluation_track_role": "six_window_walk_forward_diagnostic",
            "evaluation_design": multiwindow_conf["evaluation_design"],
            "aggregated_across_windows": multiwindow_conf["aggregated_across_windows"],
            "per_window_overview": multiwindow_conf["per_window_overview"],
        },
        "_fold_records": fold_records,
        "_predictions_df": preds_df,
    }


def run_external_validation(
    clean_csv_path: Path = DEFAULT_OUTPUT_CSV,
    manifest_path: Path = DEFAULT_MANIFEST_JSON,
    output_dir: Path = EXTERNAL_EVAL_DIR,
) -> Dict[str, Any]:
    """Execute end-to-end external validation on California CDC occupancy data and export artifacts."""
    if not clean_csv_path.exists():
        raise FileNotFoundError(f"Clean external CSV not found at {clean_csv_path}")

    clean_df = pd.read_csv(clean_csv_path)
    provenance_manifest = {}
    if manifest_path.exists():
        with open(manifest_path, "r", encoding="utf-8") as f:
            provenance_manifest = json.load(f)

    res_core = _evaluate_feature_configuration(
        clean_df, include_auxiliary=False, config_label="target_lag_only"
    )
    res_aux = _evaluate_feature_configuration(
        clean_df, include_auxiliary=True, config_label="target_lag_plus_auxiliary_experimental"
    )

    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. Combined fold metrics CSV
    fold_df = pd.DataFrame(res_core["_fold_records"] + res_aux["_fold_records"])
    fold_csv_path = output_dir / "external_fold_metrics.csv"
    fold_df.to_csv(fold_csv_path, index=False)

    # 2. Combined predictions CSV (main held-out split)
    preds_df = pd.concat([res_core["_predictions_df"], res_aux["_predictions_df"]], ignore_index=True)
    preds_csv_path = output_dir / "external_predictions.csv"
    preds_df.to_csv(preds_csv_path, index=False)

    # Strip internal DataFrames/lists before JSON serialization
    core_clean = {k: v for k, v in res_core.items() if not k.startswith("_")}
    aux_clean = {k: v for k, v in res_aux.items() if not k.startswith("_")}

    provenance_ref = {
        "dataset_csv": str(clean_csv_path.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        "dataset_csv_sha256": compute_sha256(clean_csv_path),
        "dataset_id": provenance_manifest.get("dataset_id", "9t9r-e5a3"),
        "official_url": provenance_manifest.get("official_url", "https://data.cdc.gov/d/9t9r-e5a3"),
        "jurisdiction": provenance_manifest.get("jurisdiction", "CA"),
        "date_range": provenance_manifest.get("selected_date_range", {"start": "2020-10-01", "end": "2024-04-26"}),
        "number_of_records": int(len(clean_df)),
        "target_column": PRIMARY_TARGET,
    }

    # 3. Evaluation configuration JSON
    run_config = {
        "evaluation_timestamp_utc": pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC"),
        "methodology": METHODOLOGY_DISCLOSURE,
        "models": {"ridge": RIDGE_CONFIG, "random_forest": RF_CONFIG},
        "aci_configuration": ACI_CONFIG,
        "provenance": provenance_ref,
        "feature_configurations": {
            "target_lag_only": core_clean["feature_metadata"],
            "target_lag_plus_auxiliary_experimental": aux_clean["feature_metadata"],
        },
    }
    with open(output_dir / "external_run_config.json", "w", encoding="utf-8") as f:
        json.dump(run_config, f, indent=2)

    # 4. Conformal coverage comparison JSON
    conformal_comparison = {
        "nominal_target_coverage_pct": 90.0,
        "aci_configuration": ACI_CONFIG,
        "evaluation_overlap_and_scope_disclosure": METHODOLOGY_DISCLOSURE["evaluation_overlap_and_scope_disclosure"],
        "individual_window_coverage_caveat": METHODOLOGY_DISCLOSURE["individual_window_coverage_caveat"],
        "theoretical_assumptions_and_limitations": {
            "static_split": "Assumes exchangeability between calibration and test residuals; degrades when spring/autumn calibration variance is lower than winter surge variance.",
            "normalized_conformal": "Scales residuals by causal 7-day rolling occupancy std (shift(1)).",
            "rolling_recalibration": "Updates finite-sample order statistic from a sliding window of realized past residuals.",
            "aci": "Updates alpha_t sequentially on a fixed initial calibration residual pool; max width is bounded by the largest initial calibration residual.",
            "aci_rolling_hybrid": "Heuristic combining ACI alpha_t updates with a rolling residual buffer; standard fixed-pool ACI theoretical guarantees do not automatically apply.",
        },
        "target_lag_only": {
            "main_split": core_clean["main_split_conformal"],
            "multiwindow": core_clean["multiwindow_conformal"],
        },
        "target_lag_plus_auxiliary_experimental": {
            "experimental_warning": AUXILIARY_DELAY_DISCLOSURE,
            "main_split": aux_clean["main_split_conformal"],
            "multiwindow": aux_clean["multiwindow_conformal"],
        },
    }
    with open(output_dir / "external_conformal_comparison.json", "w", encoding="utf-8") as f:
        json.dump(conformal_comparison, f, indent=2)

    # 5. Master external evaluation metrics JSON
    metrics_payload = {
        "provenance": provenance_ref,
        "methodology": METHODOLOGY_DISCLOSURE,
        "scale_comparison_caveat": (
            "Raw MAE/RMSE/MAPE metrics on California statewide inpatient occupancy (~47,063 beds/day) "
            "must NOT be compared directly against single-hospital synthetic ED arrivals (~174 patients/day) "
            "as if they shared identical scale or operational definitions."
        ),
        "target_lag_only": {
            k: v for k, v in core_clean.items() if k != "multiwindow_conformal"
        },
        "target_lag_plus_auxiliary_experimental": {
            k: v for k, v in aux_clean.items() if k != "multiwindow_conformal"
        },
    }
    with open(output_dir / "external_evaluation_metrics.json", "w", encoding="utf-8") as f:
        json.dump(metrics_payload, f, indent=2)

    print("=== External California CDC Forecast Validation (P5.4 / P5.6) ===")
    print(f"Dataset: {provenance_ref['dataset_csv']} ({provenance_ref['number_of_records']} rows)")
    print("Note: Walk-forward diagnostics (6-window and 10-fold) use expanding training histories and overlap the main split dates.")
    for cfg_name, cfg_res in (("target_lag_only", core_clean), ("target_lag_plus_auxiliary_experimental", aux_clean)):
        p = cfg_res["partitions"]
        print(f"\n[{cfg_name}]")
        print(f"  [Track 1: Main Chronological Held-Out Split] Train={p['train']['n']}, Cal={p['calibration']['n']}, Test={p['test']['n']} ({p['test']['start_date']}..{p['test']['end_date']})")
        for m_k in ("ridge", "random_forest", "persistence", "seasonal_naive"):
            mm = cfg_res["main_split_point_metrics"][m_k]
            print(f"    Main {m_k:15s}: MAE={mm['mae']:7.2f}, RMSE={mm['rmse']:7.2f}, MAPE={mm['mape']}%, WAPE={mm['wape']}%, Bias={mm['bias']:+7.2f}")
        print("  [Track 2: 10-Fold Walk-Forward Diagnostic (n=10 7-day blocks, overlapping dates)]")
        for m_k in ("Ridge", "Random_Forest", "Persistence", "Seasonal_Naive"):
            fm = cfg_res["rolling_10fold_summary"][m_k]
            print(f"    10-Fold {m_k:14s}: MAE={fm['mae_mean']:7.2f}+/-{fm['mae_std']:5.2f}, FoldMAPE={fm['mape_fold_mean']}%, PooledMAPE={fm['mape_pooled']}%")
        mw = cfg_res["multiwindow_conformal"]
        agg_mw = mw["aggregated_across_windows"]
        print("  [Track 3: 6-Window Walk-Forward Conformal Diagnostic (Aggregate + Individual Windows W1-W6)]")
        for m_k in ("ridge", "random_forest"):
            print(
                f"    Aggregate {m_k:13s}: "
                f"Static={agg_mw[m_k]['static_split']['overall_coverage_pct']}% (Surge {agg_mw[m_k]['static_split']['surge_coverage_pct']}%) | "
                f"ACI={agg_mw[m_k]['aci']['overall_coverage_pct']}% (Surge {agg_mw[m_k]['aci']['surge_coverage_pct']}%) | "
                f"Hybrid={agg_mw[m_k]['aci_rolling_hybrid']['overall_coverage_pct']}% (Surge {agg_mw[m_k]['aci_rolling_hybrid']['surge_coverage_pct']}%)"
            )
        for wo in mw["per_window_overview"]:
            print(
                f"      {wo['window_id']} ({wo['test_date_range']}, surge={wo['n_surge']}): "
                f"Ridge Static={wo['ridge_static_overall_pct']}% (S:{wo['ridge_static_surge_pct']}) / ACI={wo['ridge_aci_overall_pct']}% (S:{wo['ridge_aci_surge_pct']}) | "
                f"RF Static={wo['rf_static_overall_pct']}% (S:{wo['rf_static_surge_pct']}) / ACI={wo['rf_aci_overall_pct']}% (S:{wo['rf_aci_surge_pct']})"
            )

    return {
        "metrics": metrics_payload,
        "conformal": conformal_comparison,
        "config": run_config,
    }


if __name__ == "__main__":
    run_external_validation()
