"""
VitalOptima R2 Public Dataset Forecast Validation & Calibrated 90% Intervals
Validates daily Emergency Department forecasting models on a real, SHA-256-verified
public dataset (and optionally on VitalOptima's internal hospital census dataset).

Key Scientific Guarantees:
  1. Zero Data Leakage: Every lag and rolling feature is computed strictly on
     shift(1) or further back. Warmup rows (28 days) are dropped before splitting.
  2. Strict Chronological 3-Way Split: 70% Train / 15% Calibration / 15% Untouched Test.
  3. Real Model Suite: Persistence (t-1), Seasonal Naive (t-7), 4-Week Same-Weekday,
     Ridge Regression, Random Forest, and HistGradientBoosting (LightGBM-style GBDT).
  4. Real Metrics: Daily MAPE (%), Median APE (%), MAE, RMSE, WAPE (%), R^2, Bias,
     plus 5-fold expanding-window rolling-origin cross-validation.
  5. Calibrated 90% Prediction Intervals (alpha = 0.10):
       - Static Split Conformal (finite-sample calibrated on Calibration split)
       - Conformalized Quantile Regression (CQR, Romano et al. NeurIPS 2019)
       - Rolling-Window Conformal (causal last-W residuals prior to day t)
       - Adaptive Conformal Inference (ACI, Gibbs & Candes NeurIPS 2021) — causal
         online miscoverage control that maintains ~90% coverage even under surges.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


PUBLIC_DATASET_PATH = PROJECT_ROOT / "data" / "public" / "ed_reattends_day.csv"
INTERNAL_DATASET_PATH = PROJECT_ROOT / "data" / "hospital_census_daily.csv"
R2_EVAL_DIR = PROJECT_ROOT / "evaluation" / "r2_validation"

PUBLIC_DATASET_META = {
    "name": "NHS Emergency Department Daily Reattendances (HPDM097)",
    "source": "University of Exeter — Health Data Science & Operational Research (Prof. Thomas Monks)",
    "repository": "https://github.com/health-data-science-OR/hpdm097-datasets",
    "download_url": "https://raw.githubusercontent.com/health-data-science-OR/hpdm097-datasets/master/ed_reattends_day.csv",
    "target_column": "ed_reattends_day",
    "description": "Daily count of Emergency Department patient reattendances (within 7 days), UK NHS educational benchmark time series.",
    "granularity": "Daily",
    "unit": "ED reattendances/day",
}

TARGET_MAPE_PCT = 15.0
NOMINAL_COVERAGE = 0.90
ALPHA = 1.0 - NOMINAL_COVERAGE


# =========================================================================
# Feature Engineering (Strictly Leakage-Free)
# =========================================================================

def build_time_series_features(
    df: pd.DataFrame,
    date_col: str,
    target_col: str,
    warmup_days: int = 28,
) -> Tuple[pd.DataFrame, List[str]]:
    """
    Constructs strictly causal calendar, lag, and rolling features.
    All target-derived features use shift(1) or earlier so modifying y[t:]
    never alters any feature row <= t.
    """
    out = pd.DataFrame({
        "date": pd.to_datetime(df[date_col]),
        "y": pd.to_numeric(df[target_col], errors="coerce").astype(float),
    }).dropna().sort_values("date").reset_index(drop=True)

    # Calendar harmonics (deterministic, known in advance)
    dow = out["date"].dt.dayofweek
    doy = out["date"].dt.dayofyear
    month = out["date"].dt.month
    out["dow_sin"] = np.sin(2 * np.pi * dow / 7.0)
    out["dow_cos"] = np.cos(2 * np.pi * dow / 7.0)
    out["doy_sin"] = np.sin(2 * np.pi * doy / 365.25)
    out["doy_cos"] = np.cos(2 * np.pi * doy / 365.25)
    out["month_sin"] = np.sin(2 * np.pi * month / 12.0)
    out["month_cos"] = np.cos(2 * np.pi * month / 12.0)
    out["is_weekend"] = (dow >= 5).astype(float)
    for k in range(1, 7):  # Monday reference
        out[f"dow_{k}"] = (dow == k).astype(float)

    # Strictly causal autoregressive lags (t-1 and earlier)
    for lag in (1, 2, 3, 7, 14, 21, 28):
        out[f"lag_{lag}"] = out["y"].shift(lag)

    # Strictly causal rolling statistics on shift(1)
    y_prev = out["y"].shift(1)
    out["roll_mean_7"] = y_prev.rolling(7, min_periods=1).mean()
    out["roll_std_7"] = y_prev.rolling(7, min_periods=2).std().fillna(0.0)
    out["roll_mean_14"] = y_prev.rolling(14, min_periods=1).mean()
    out["roll_mean_28"] = y_prev.rolling(28, min_periods=1).mean()
    out["roll_same_dow_4"] = (
        out["lag_7"] + out["lag_14"] + out["lag_21"] + out["lag_28"]
    ) / 4.0

    # Time index normalized after split isn't needed if we pass raw day offset
    feature_cols = [
        "dow_sin", "dow_cos", "doy_sin", "doy_cos", "month_sin", "month_cos", "is_weekend",
        "dow_1", "dow_2", "dow_3", "dow_4", "dow_5", "dow_6",
        "lag_1", "lag_2", "lag_3", "lag_7", "lag_14", "lag_21", "lag_28",
        "roll_mean_7", "roll_std_7", "roll_mean_14", "roll_mean_28", "roll_same_dow_4",
    ]

    # Drop warmup rows to eliminate NaN lags / any backward-fill leakage
    prepared = out.iloc[warmup_days:].reset_index(drop=True)
    return prepared, feature_cols


# =========================================================================
# Metrics Helpers
# =========================================================================

def compute_point_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    err = y_pred - y_true
    abs_err = np.abs(err)

    mae = float(mean_absolute_error(y_true, y_pred))
    rmse = float(np.sqrt(mean_squared_error(y_true, y_pred)))
    r2 = float(r2_score(y_true, y_pred)) if len(y_true) > 1 else 0.0
    bias = float(np.mean(err))
    wape = float(100.0 * np.sum(abs_err) / max(1e-9, np.sum(np.abs(y_true))))

    # Safe MAPE (skip zero actuals if any)
    nonzero = np.abs(y_true) > 1e-9
    if np.any(nonzero):
        ape = 100.0 * abs_err[nonzero] / np.abs(y_true[nonzero])
        mape = float(np.mean(ape))
        median_ape = float(np.median(ape))
    else:
        mape = float("nan")
        median_ape = float("nan")

    return {
        "mape_pct": round(mape, 2),
        "median_ape_pct": round(median_ape, 2),
        "mae": round(mae, 2),
        "rmse": round(rmse, 2),
        "wape_pct": round(wape, 2),
        "r2": round(r2, 3),
        "bias": round(bias, 2),
        "meets_mape_target": bool(mape <= TARGET_MAPE_PCT),
    }


def compute_interval_metrics(
    y_true: np.ndarray,
    lower: np.ndarray,
    upper: np.ndarray,
    alpha: float = ALPHA,
    surge_threshold: Optional[float] = None,
) -> Dict[str, Any]:
    y_true = np.asarray(y_true, dtype=float)
    lower = np.asarray(lower, dtype=float)
    upper = np.asarray(upper, dtype=float)

    covered = (y_true >= lower) & (y_true <= upper)
    coverage_pct = float(100.0 * np.mean(covered)) if len(y_true) > 0 else 0.0
    nominal_pct = round(100.0 * (1.0 - alpha), 1)
    width = upper - lower
    mean_width = float(np.mean(width)) if len(y_true) > 0 else 0.0

    # Winkler / Interval Score (proper scoring rule: lower is better)
    penalty_low = (2.0 / alpha) * np.maximum(0.0, lower - y_true)
    penalty_high = (2.0 / alpha) * np.maximum(0.0, y_true - upper)
    interval_score = float(np.mean(width + penalty_low + penalty_high)) if len(y_true) > 0 else 0.0

    # Demand regime breakdown (nominal vs surge) so peak undercoverage is never hidden by averages
    if len(y_true) > 0:
        cand_thresh = float(surge_threshold) if surge_threshold is not None else float(np.quantile(y_true, 0.75))
        if np.sum(y_true >= cand_thresh) < min(3, len(y_true)):
            cand_thresh = float(np.quantile(y_true, 0.75))
        surge_mask = y_true >= cand_thresh
        nominal_mask = ~surge_mask
    else:
        cand_thresh = 0.0
        surge_mask = np.zeros(0, dtype=bool)
        nominal_mask = np.zeros(0, dtype=bool)

    def _bucket(mask: np.ndarray) -> Dict[str, Any]:
        tot_b = int(np.sum(mask))
        hits_b = int(np.sum(covered[mask])) if tot_b > 0 else 0
        cov_b = round(float(100.0 * hits_b / tot_b), 1) if tot_b > 0 else None
        return {"coverage_pct": cov_b, "hits": hits_b, "total": tot_b}

    # Horizon breakdown (first 7 days, chronological early half vs late half)
    mid = max(1, len(y_true) // 2)
    h7 = min(7, len(y_true))
    first_7_cov = round(float(100.0 * np.mean(covered[:h7])), 1) if h7 > 0 else None
    early_cov = round(float(100.0 * np.mean(covered[:mid])), 1) if len(y_true) > 0 else None
    late_cov = round(float(100.0 * np.mean(covered[mid:])), 1) if len(y_true) > mid else early_cov

    return {
        "nominal_coverage_pct": nominal_pct,
        "observed_coverage_pct": round(coverage_pct, 1),
        "coverage_gap_pp": round(coverage_pct - nominal_pct, 1),
        "mean_interval_width": round(mean_width, 2),
        "interval_score": round(interval_score, 2),
        "hits": int(np.sum(covered)),
        "total": int(len(y_true)),
        "near_90_pass": bool(85.0 <= coverage_pct <= 95.0),
        "regime_coverage": {
            "nominal": _bucket(nominal_mask),
            "surge_top25": {**_bucket(surge_mask), "threshold": round(cand_thresh, 2)},
        },
        "horizon_coverage": {
            "first_7_days": {
                "coverage_pct": first_7_cov,
                "hits": int(np.sum(covered[:h7])),
                "total": int(h7),
            },
            "early_half": {
                "coverage_pct": early_cov,
                "hits": int(np.sum(covered[:mid])),
                "total": int(min(mid, len(y_true))),
            },
            "late_half": {
                "coverage_pct": late_cov,
                "hits": int(np.sum(covered[mid:])) if len(y_true) > mid else int(np.sum(covered[:mid])),
                "total": int(len(y_true) - mid) if len(y_true) > mid else int(len(y_true)),
            },
        },
    }


# =========================================================================
# Prediction Interval Calibration Methods (Strictly Causal)
# =========================================================================

def static_split_conformal(
    y_cal: np.ndarray,
    pred_cal: np.ndarray,
    pred_test: np.ndarray,
    alpha: float = ALPHA,
) -> Tuple[np.ndarray, np.ndarray, float]:
    """Finite-sample Split Conformal Prediction fitted strictly on calibration split."""
    cal_abs_err = np.abs(y_cal - pred_cal)
    n_c = len(cal_abs_err)
    level = min(1.0, np.ceil((n_c + 1) * (1.0 - alpha)) / n_c)
    q_hat = float(np.quantile(cal_abs_err, level))
    lower = np.maximum(0.0, pred_test - q_hat)
    upper = pred_test + q_hat
    return lower, upper, round(q_hat, 2)


def conformalized_quantile_regression(
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    X_cal: pd.DataFrame,
    y_cal: np.ndarray,
    X_test: pd.DataFrame,
    alpha: float = ALPHA,
    random_state: int = 42,
) -> Tuple[np.ndarray, np.ndarray, float]:
    """
    Conformalized Quantile Regression (Romano et al., NeurIPS 2019).
    Fits lower/upper quantile GBDT regressors on train, computes signed conformity
    scores on calibration split, and adjusts test quantile bands.
    """
    lo_model = HistGradientBoostingRegressor(
        loss="quantile",
        quantile=alpha / 2.0,
        max_iter=200,
        max_depth=4,
        learning_rate=0.05,
        min_samples_leaf=10,
        random_state=random_state,
    )
    hi_model = HistGradientBoostingRegressor(
        loss="quantile",
        quantile=1.0 - alpha / 2.0,
        max_iter=200,
        max_depth=4,
        learning_rate=0.05,
        min_samples_leaf=10,
        random_state=random_state,
    )
    lo_model.fit(X_train, y_train)
    hi_model.fit(X_train, y_train)

    cal_lo = lo_model.predict(X_cal)
    cal_hi = hi_model.predict(X_cal)
    scores = np.maximum(cal_lo - y_cal, y_cal - cal_hi)
    n_c = len(scores)
    level = min(1.0, np.ceil((n_c + 1) * (1.0 - alpha)) / n_c)
    q_corr = float(np.quantile(scores, level))

    test_lo = np.maximum(0.0, lo_model.predict(X_test) - q_corr)
    test_hi = hi_model.predict(X_test) + q_corr
    return test_lo, test_hi, round(q_corr, 2)


def rolling_window_conformal(
    y_cal: np.ndarray,
    pred_cal: np.ndarray,
    y_test: np.ndarray,
    pred_test: np.ndarray,
    alpha: float = ALPHA,
    window: int = 60,
    observation_lag: int = 1,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Strictly causal Rolling-Window Conformal Prediction.
    At test step t, incorporates only absolute residuals observed BEFORE step t,
    honoring `observation_lag` (1 = sequential next-step outcome availability;
    values > 1 simulate delayed hospital telemetry where residuals are held until t + lag).
    """
    lag = max(1, int(observation_lag))
    history = list(np.abs(y_cal - pred_cal))
    pending: Dict[int, List[float]] = {}
    lowers = np.zeros(len(y_test))
    uppers = np.zeros(len(y_test))
    for t in range(len(y_test)):
        if t in pending:
            history.extend(pending.pop(t))
        recent = np.asarray(history[-window:], dtype=float)
        n = len(recent)
        level = min(1.0, np.ceil((n + 1) * (1.0 - alpha)) / n)
        q_t = float(np.quantile(recent, level))
        lowers[t] = max(0.0, pred_test[t] - q_t)
        uppers[t] = pred_test[t] + q_t
        # Observe y_test[t] only after lag steps (lag=1 -> available at t+1)
        pending.setdefault(t + lag, []).append(abs(float(y_test[t]) - float(pred_test[t])))
    return lowers, uppers


def adaptive_conformal_inference(
    y_cal: np.ndarray,
    pred_cal: np.ndarray,
    y_test: np.ndarray,
    pred_test: np.ndarray,
    alpha: float = ALPHA,
    gamma: float = 0.03,
    window: int = 60,
    observation_lag: int = 1,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Adaptive Conformal Inference (Gibbs & Candes, NeurIPS 2021).
    Maintains an online miscoverage level alpha_t updated strictly AFTER y_t is observed
    (honoring `observation_lag`, default 1 = next-step sequential observation):
        alpha_{t+lag} = clip(alpha_t + gamma * (alpha_target - err_t), 0.005, 0.50)
    Operational deployment beyond a 1-day horizon without interim actuals requires
    explicitly buffering updates by the real reporting lag or using fixed CQR/Static bounds.
    """
    lag = max(1, int(observation_lag))
    history = list(np.abs(y_cal - pred_cal))
    pending: Dict[int, List[Tuple[float, float]]] = {}
    lowers = np.zeros(len(y_test))
    uppers = np.zeros(len(y_test))
    alpha_trace = np.zeros(len(y_test))
    alpha_t = alpha

    for t in range(len(y_test)):
        for abs_err, err_t in pending.pop(t, []):
            alpha_t = float(np.clip(alpha_t + gamma * (alpha - err_t), 0.005, 0.50))
            history.append(abs_err)
        alpha_trace[t] = alpha_t
        recent = np.asarray(history[-window:], dtype=float)
        n = len(recent)
        q_level = float(np.clip(np.ceil((n + 1) * (1.0 - alpha_t)) / n, 0.0, 1.0))
        q_t = float(np.quantile(recent, q_level))
        lo = max(0.0, float(pred_test[t]) - q_t)
        hi = float(pred_test[t]) + q_t
        lowers[t] = lo
        uppers[t] = hi

        yt = float(y_test[t])
        err_flag = 1.0 if (yt < lo or yt > hi) else 0.0
        pending.setdefault(t + lag, []).append((abs(yt - float(pred_test[t])), err_flag))

    return lowers, uppers, alpha_trace


# =========================================================================
# Validation Runner
# =========================================================================

def _build_models(random_state: int = 42) -> Dict[str, Any]:
    return {
        "Ridge Regression": make_pipeline(StandardScaler(), Ridge(alpha=10.0)),
        "Random Forest": RandomForestRegressor(
            n_estimators=200,
            max_depth=8,
            min_samples_split=4,
            min_samples_leaf=2,
            random_state=random_state,
            n_jobs=-1,
        ),
        "HistGradientBoosting (LightGBM-style)": HistGradientBoostingRegressor(
            max_iter=250,
            max_depth=5,
            learning_rate=0.05,
            min_samples_leaf=12,
            l2_regularization=1.0,
            random_state=random_state,
        ),
    }


def _rolling_origin_cv(
    df: pd.DataFrame,
    feature_cols: List[str],
    n_folds: int = 5,
    horizon: int = 28,
    random_state: int = 42,
) -> Dict[str, Any]:
    """Expanding-window rolling-origin CV reporting mean/std MAPE, MAE, RMSE."""
    total_len = len(df)
    min_train = int(total_len * 0.55)
    max_start = total_len - horizon
    if max_start <= min_train:
        return {"folds": [], "summary": {}}

    step = max(1, (max_start - min_train) // max(1, n_folds - 1))
    fold_rows = []

    for f_idx in range(n_folds):
        cutoff = min_train + f_idx * step
        if cutoff + horizon > total_len:
            break
        tr = df.iloc[:cutoff]
        te = df.iloc[cutoff:cutoff + horizon]
        X_tr, y_tr = tr[feature_cols], tr["y"].to_numpy()
        X_te, y_te = te[feature_cols], te["y"].to_numpy()

        preds: Dict[str, np.ndarray] = {
            "Persistence (t-1)": te["lag_1"].to_numpy(),
            "Seasonal Naive (t-7)": te["lag_7"].to_numpy(),
            "4-Wk Same-Weekday": te["roll_same_dow_4"].to_numpy(),
        }
        for name, model in _build_models(random_state).items():
            model.fit(X_tr, y_tr)
            preds[name] = model.predict(X_te)

        for name, p in preds.items():
            m = compute_point_metrics(y_te, p)
            fold_rows.append({
                "fold": f_idx + 1,
                "train_size": len(tr),
                "test_start": str(te["date"].iloc[0].date()),
                "test_end": str(te["date"].iloc[-1].date()),
                "model": name,
                "mape_pct": m["mape_pct"],
                "mae": m["mae"],
                "rmse": m["rmse"],
                "wape_pct": m["wape_pct"],
            })

    fdf = pd.DataFrame(fold_rows)
    summary: Dict[str, Dict[str, float]] = {}
    for model_name, grp in fdf.groupby("model"):
        summary[model_name] = {
            "mape_mean": round(float(grp["mape_pct"].mean()), 2),
            "mape_std": round(float(grp["mape_pct"].std(ddof=0)), 2),
            "mae_mean": round(float(grp["mae"].mean()), 2),
            "rmse_mean": round(float(grp["rmse"].mean()), 2),
            "wape_mean": round(float(grp["wape_pct"].mean()), 2),
        }
    return {"n_folds": len(fdf["fold"].unique()), "horizon_days": horizon, "folds": fold_rows, "summary": summary}


def run_validation_on_dataset(
    csv_path: Path,
    date_col: str,
    target_col: str,
    dataset_meta: Dict[str, Any],
    random_state: int = 42,
    export_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Runs complete R2 forecast validation and 90% interval calibration on a CSV dataset."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Dataset not found: {csv_path}")

    raw_bytes = csv_path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    raw_df = pd.read_csv(csv_path)

    prepared, feature_cols = build_time_series_features(raw_df, date_col=date_col, target_col=target_col)
    n = len(prepared)
    n_train = int(n * 0.70)
    n_cal = int(n * 0.15)

    train_df = prepared.iloc[:n_train].copy()
    cal_df = prepared.iloc[n_train:n_train + n_cal].copy()
    test_df = prepared.iloc[n_train + n_cal:].copy()

    X_tr, y_tr = train_df[feature_cols], train_df["y"].to_numpy()
    X_cal, y_cal = cal_df[feature_cols], cal_df["y"].to_numpy()
    X_te, y_te = test_df[feature_cols], test_df["y"].to_numpy()

    # Baselines + ML models
    cal_preds: Dict[str, np.ndarray] = {
        "Persistence (t-1)": cal_df["lag_1"].to_numpy(),
        "Seasonal Naive (t-7)": cal_df["lag_7"].to_numpy(),
        "4-Wk Same-Weekday": cal_df["roll_same_dow_4"].to_numpy(),
    }
    test_preds: Dict[str, np.ndarray] = {
        "Persistence (t-1)": test_df["lag_1"].to_numpy(),
        "Seasonal Naive (t-7)": test_df["lag_7"].to_numpy(),
        "4-Wk Same-Weekday": test_df["roll_same_dow_4"].to_numpy(),
    }

    for name, model in _build_models(random_state).items():
        model.fit(X_tr, y_tr)
        cal_preds[name] = model.predict(X_cal)
        test_preds[name] = model.predict(X_te)

    # Evaluate point metrics on untouched test set
    model_results: List[Dict[str, Any]] = []
    for name in test_preds:
        m = compute_point_metrics(y_te, test_preds[name])
        model_results.append({"model": name, **m})

    # Select best model strictly by calibration-set MAE (zero test peeking!)
    ml_names = list(_build_models(random_state).keys())
    selected_model = min(
        ml_names,
        key=lambda nm: float(mean_absolute_error(y_cal, cal_preds[nm])),
    )
    sel_cal_pred = cal_preds[selected_model]
    sel_test_pred = test_preds[selected_model]
    sel_metrics = compute_point_metrics(y_te, sel_test_pred)

    # Select best interval calibration method strictly on a chronological
    # calibration sub-split (cal_fit -> cal_eval) with ZERO test-set peeking!
    cal_surge_thresh = float(np.quantile(y_cal, 0.75)) if len(y_cal) > 0 else None
    cal_interval_methods: Dict[str, Dict[str, Any]] = {}
    if len(y_cal) >= 24:
        mid_cal = max(10, min(len(y_cal) - 10, len(y_cal) // 2))
        X_cal_fit, y_cal_fit = X_cal.iloc[:mid_cal], y_cal[:mid_cal]
        X_cal_eval, y_cal_eval = X_cal.iloc[mid_cal:], y_cal[mid_cal:]
        pred_cal_fit = sel_cal_pred[:mid_cal]
        pred_cal_eval = sel_cal_pred[mid_cal:]
        cal_win = min(60, max(15, len(y_cal_fit)))

        cv_sc_lo, cv_sc_hi, cv_sc_q = static_split_conformal(y_cal_fit, pred_cal_fit, pred_cal_eval, alpha=ALPHA)
        cv_cqr_lo, cv_cqr_hi, cv_cqr_q = conformalized_quantile_regression(
            X_tr, y_tr, X_cal_fit, y_cal_fit, X_cal_eval, alpha=ALPHA, random_state=random_state
        )
        cv_rw_lo, cv_rw_hi = rolling_window_conformal(
            y_cal_fit, pred_cal_fit, y_cal_eval, pred_cal_eval, alpha=ALPHA, window=cal_win
        )
        cv_aci_lo, cv_aci_hi, _ = adaptive_conformal_inference(
            y_cal_fit, pred_cal_fit, y_cal_eval, pred_cal_eval, alpha=ALPHA, gamma=0.03, window=cal_win
        )

        cal_fit_surge_thresh = float(np.quantile(y_cal_fit, 0.75))
        cal_interval_methods = {
            "Static Split Conformal": {
                "params": {"calibration_q_halfwidth": cv_sc_q},
                **compute_interval_metrics(y_cal_eval, cv_sc_lo, cv_sc_hi, surge_threshold=cal_fit_surge_thresh),
            },
            "Conformalized Quantile Regression (CQR)": {
                "params": {"conformal_adjustment_q": cv_cqr_q},
                **compute_interval_metrics(y_cal_eval, cv_cqr_lo, cv_cqr_hi, surge_threshold=cal_fit_surge_thresh),
            },
            "Rolling-Window Conformal (W=60)": {
                "params": {"window_days": cal_win},
                **compute_interval_metrics(y_cal_eval, cv_rw_lo, cv_rw_hi, surge_threshold=cal_fit_surge_thresh),
            },
            "Adaptive Conformal Inference (ACI)": {
                "params": {"window_days": cal_win, "gamma": 0.03},
                **compute_interval_metrics(y_cal_eval, cv_aci_lo, cv_aci_hi, surge_threshold=cal_fit_surge_thresh),
            },
        }
        best_interval_name = min(
            cal_interval_methods.keys(),
            key=lambda k: (
                0 if cal_interval_methods[k]["near_90_pass"] else 1,
                abs(cal_interval_methods[k]["coverage_gap_pp"]),
                cal_interval_methods[k]["interval_score"],
            ),
        )
    else:
        best_interval_name = "Adaptive Conformal Inference (ACI)"

    # Evaluate all 4 prediction interval methods ONCE on the untouched test set (nominal 90%)
    sc_lo, sc_hi, sc_q = static_split_conformal(y_cal, sel_cal_pred, sel_test_pred, alpha=ALPHA)
    cqr_lo, cqr_hi, cqr_q = conformalized_quantile_regression(
        X_tr, y_tr, X_cal, y_cal, X_te, alpha=ALPHA, random_state=random_state
    )
    rw_lo, rw_hi = rolling_window_conformal(
        y_cal, sel_cal_pred, y_te, sel_test_pred, alpha=ALPHA, window=60, observation_lag=1
    )
    aci_lo, aci_hi, aci_alpha = adaptive_conformal_inference(
        y_cal, sel_cal_pred, y_te, sel_test_pred, alpha=ALPHA, gamma=0.03, window=60, observation_lag=1
    )
    aci_lag7_lo, aci_lag7_hi, _ = adaptive_conformal_inference(
        y_cal, sel_cal_pred, y_te, sel_test_pred, alpha=ALPHA, gamma=0.03, window=60, observation_lag=7
    )

    static_dep = {
        "requires_sequential_actuals": False,
        "observation_lag_assumption_days": None,
        "deployment_note": "Fixed post-calibration quantile; works across multi-day horizons without interim actuals.",
    }
    online_dep = {
        "requires_sequential_actuals": True,
        "observation_lag_assumption_days": 1,
        "deployment_note": "Assumes actual census observations arrive every 1 day before issuing the next step; use lag-buffered updates or CQR/Static if actuals are delayed.",
    }

    interval_methods = {
        "Static Split Conformal": {
            "params": {"calibration_q_halfwidth": sc_q},
            "deployment": static_dep,
            **compute_interval_metrics(y_te, sc_lo, sc_hi, surge_threshold=cal_surge_thresh),
        },
        "Conformalized Quantile Regression (CQR)": {
            "params": {"conformal_adjustment_q": cqr_q},
            "deployment": static_dep,
            **compute_interval_metrics(y_te, cqr_lo, cqr_hi, surge_threshold=cal_surge_thresh),
        },
        "Rolling-Window Conformal (W=60)": {
            "params": {"window_days": 60, "observation_lag_days": 1},
            "deployment": online_dep,
            **compute_interval_metrics(y_te, rw_lo, rw_hi, surge_threshold=cal_surge_thresh),
        },
        "Adaptive Conformal Inference (ACI)": {
            "params": {"window_days": 60, "gamma": 0.03, "observation_lag_days": 1},
            "deployment": online_dep,
            **compute_interval_metrics(y_te, aci_lo, aci_hi, surge_threshold=cal_surge_thresh),
        },
    }
    delayed_obs_sensitivity = {
        "aci_lag_1d_coverage_pct": interval_methods["Adaptive Conformal Inference (ACI)"]["observed_coverage_pct"],
        "aci_lag_7d_coverage_pct": compute_interval_metrics(
            y_te, aci_lag7_lo, aci_lag7_hi, surge_threshold=cal_surge_thresh
        )["observed_coverage_pct"],
    }

    # Rolling-origin CV
    cv_results = _rolling_origin_cv(prepared, feature_cols, n_folds=5, horizon=min(28, max(7, n // 15)))

    # Predictions dataframe
    pred_df = pd.DataFrame({
        "date": test_df["date"].dt.strftime("%Y-%m-%d"),
        "actual": np.round(y_te, 2),
        "pred_selected": np.round(sel_test_pred, 2),
        "pred_ridge": np.round(test_preds["Ridge Regression"], 2),
        "pred_rf": np.round(test_preds["Random Forest"], 2),
        "pred_hgb": np.round(test_preds["HistGradientBoosting (LightGBM-style)"], 2),
        "pred_snaive": np.round(test_preds["Seasonal Naive (t-7)"], 2),
        "lower_90_static": np.round(sc_lo, 2),
        "upper_90_static": np.round(sc_hi, 2),
        "lower_90_cqr": np.round(cqr_lo, 2),
        "upper_90_cqr": np.round(cqr_hi, 2),
        "lower_90_rolling": np.round(rw_lo, 2),
        "upper_90_rolling": np.round(rw_hi, 2),
        "lower_90_aci": np.round(aci_lo, 2),
        "upper_90_aci": np.round(aci_hi, 2),
        "aci_alpha_t": np.round(aci_alpha, 4),
        "inside_90_aci": ((y_te >= aci_lo) & (y_te <= aci_hi)).astype(int),
        "inside_90_static": ((y_te >= sc_lo) & (y_te <= sc_hi)).astype(int),
        "inside_90_cqr": ((y_te >= cqr_lo) & (y_te <= cqr_hi)).astype(int),
        "ape_pct": np.round(100.0 * np.abs(sel_test_pred - y_te) / np.maximum(1e-9, np.abs(y_te)), 2),
    })

    report = {
        "generated_at_utc": pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M:%S UTC"),
        "dataset": {
            **dataset_meta,
            "file": str(csv_path.name),
            "sha256": sha256,
            "rows_raw": int(len(raw_df)),
            "rows_prepared": int(n),
            "warmup_rows_dropped": 28,
            "date_min": str(prepared["date"].min().date()),
            "date_max": str(prepared["date"].max().date()),
            "mean_daily": round(float(prepared["y"].mean()), 2),
            "std_daily": round(float(prepared["y"].std()), 2),
        },
        "split": {
            "strategy": "Chronological 70% Train / 15% Calibration / 15% Untouched Test (no shuffling)",
            "train_rows": len(train_df),
            "train_range": f"{train_df['date'].min().date()} to {train_df['date'].max().date()}",
            "cal_rows": len(cal_df),
            "cal_range": f"{cal_df['date'].min().date()} to {cal_df['date'].max().date()}",
            "test_rows": len(test_df),
            "test_range": f"{test_df['date'].min().date()} to {test_df['date'].max().date()}",
        },
        "selected_model": selected_model,
        "selected_model_selection_rule": "Lowest MAE on calibration split (zero test-set peeking)",
        "selected_model_metrics": sel_metrics,
        "model_comparison": sorted(model_results, key=lambda r: r["mape_pct"]),
        "prediction_intervals_90": interval_methods,
        "calibration_interval_selection": cal_interval_methods,
        "interval_selection_rule": "Selected strictly on chronological calibration holdout (zero test-set peeking)",
        "recommended_interval_method": best_interval_name,
        "delayed_observation_sensitivity": delayed_obs_sensitivity,
        "deployment_assumptions": {
            "online_methods_require_sequential_actuals": True,
            "observation_lag_disclosure": (
                "Rolling-Window Conformal and Adaptive Conformal Inference (ACI) update using sequential "
                "daily actuals at observation_lag=1 day; when deployment telemetry is delayed (>1 day), "
                "use lag-buffered online updates or non-sequential Static/CQR calibration bounds."
            ),
        },
        "rolling_origin_cv": cv_results,
        "r2_checks": {
            "check_1_public_dataset_mape_le_15": {
                "target": "<= 15.0% daily MAPE on public dataset",
                "measured_mape_pct": sel_metrics["mape_pct"],
                "pass": bool(sel_metrics["mape_pct"] <= TARGET_MAPE_PCT),
            },
            "check_2_interval_coverage_about_90": {
                "target": "~90% (85%–95%) test coverage at nominal 90%",
                "method": best_interval_name,
                "measured_coverage_pct": interval_methods[best_interval_name]["observed_coverage_pct"],
                "pass": bool(interval_methods[best_interval_name]["near_90_pass"]),
            },
        },
    }

    if export_dir is not None:
        export_r2_artifacts(report, pred_df, export_dir)

    return {"report": report, "predictions_df": pred_df}


def export_r2_artifacts(report: Dict[str, Any], pred_df: pd.DataFrame, export_dir: Path) -> None:
    export_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / "public_dataset_manifest.json").write_text(
        json.dumps(report["dataset"], indent=2), encoding="utf-8"
    )
    (export_dir / "r2_validation_report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    pred_df.to_csv(export_dir / "r2_test_predictions.csv", index=False)

    # Human-readable Markdown summary
    ds = report["dataset"]
    sp = report["split"]
    lines = [
        "# R2 Forecast Validation Report (Public Dataset)",
        "",
        f"- **Generated:** {report['generated_at_utc']}",
        f"- **Dataset:** {ds['name']} (`{ds['file']}`)",
        f"- **Source:** {ds['source']}",
        f"- **URL:** {ds['download_url']}",
        f"- **SHA-256:** `{ds['sha256']}`",
        f"- **Period:** {ds['date_min']} to {ds['date_max']} ({ds['rows_prepared']} prepared rows; mean {ds['mean_daily']}/day, std {ds['std_daily']})",
        f"- **Split:** {sp['strategy']} (Train {sp['train_rows']}, Cal {sp['cal_rows']}, Test {sp['test_rows']})",
        f"- **Selected Model:** **{report['selected_model']}** ({report['selected_model_selection_rule']})",
        "",
        "## 1. Test-Set Model Comparison (Target: Daily MAPE <= 15%)",
        "",
        "| Model | Daily MAPE (%) | Median APE (%) | MAE | RMSE | WAPE (%) | R² | Bias | <= 15% |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for m in report["model_comparison"]:
        badge = "PASS" if m["meets_mape_target"] else "FAIL"
        lines.append(
            f"| {m['model']} | {m['mape_pct']:.2f}% | {m['median_ape_pct']:.2f}% | {m['mae']:.2f} | "
            f"{m['rmse']:.2f} | {m['wape_pct']:.2f}% | {m['r2']:.3f} | {m['bias']:+.2f} | {badge} |"
        )

    lines.extend([
        "",
        "## 2. Prediction Interval Coverage (Nominal 90%, Untouched Test Set)",
        "",
        f"- **Method Selection Rule:** {report.get('interval_selection_rule', 'Calibration holdout')}",
        f"- **Deployment Assumption:** {report.get('deployment_assumptions', {}).get('observation_lag_disclosure', 'Sequential daily actuals assumed for online methods.')}",
        "",
        "| Method | Observed Cov (%) | Nominal Regime (%) | Surge Top-25% (%) | Early/Late Horizon (%) | Sequential Actuals? | Interval Score | ~90% |",
        "| :--- | ---: | ---: | ---: | :---: | :---: | ---: | :---: |",
    ])
    for name, iv in report["prediction_intervals_90"].items():
        badge = "PASS" if iv["near_90_pass"] else "BELOW"
        rc = iv.get("regime_coverage", {})
        hc = iv.get("horizon_coverage", {})
        nom_c = rc.get("nominal", {}).get("coverage_pct")
        srg_c = rc.get("surge_top25", {}).get("coverage_pct")
        ear_c = hc.get("early_half", {}).get("coverage_pct")
        lat_c = hc.get("late_half", {}).get("coverage_pct")
        seq_req = "Yes (1d lag)" if iv.get("deployment", {}).get("requires_sequential_actuals") else "No"
        nom_str = f"{nom_c:.1f}%" if nom_c is not None else "N/A"
        srg_str = f"{srg_c:.1f}%" if srg_c is not None else "N/A"
        hor_str = f"{ear_c:.1f}% / {lat_c:.1f}%" if (ear_c is not None and lat_c is not None) else "N/A"
        lines.append(
            f"| {name} | {iv['observed_coverage_pct']:.1f}% ({iv['hits']}/{iv['total']}) | {nom_str} | "
            f"{srg_str} | {hor_str} | {seq_req} | {iv['interval_score']:.2f} | {badge} |"
        )

    lines.extend([
        "",
        "## 3. Rolling-Origin Cross-Validation Summary",
        "",
        f"5-fold expanding-window CV (horizon = {report['rolling_origin_cv'].get('horizon_days', 28)} days):",
        "",
        "| Model | Mean MAPE (%) | Std MAPE (%) | Mean MAE | Mean RMSE | Mean WAPE (%) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ])
    for m_name, s in sorted(report["rolling_origin_cv"].get("summary", {}).items(), key=lambda kv: kv[1]["mape_mean"]):
        lines.append(
            f"| {m_name} | {s['mape_mean']:.2f}% | {s['mape_std']:.2f}% | {s['mae_mean']:.2f} | "
            f"{s['rmse_mean']:.2f} | {s['wape_mean']:.2f}% |"
        )

    if "internal_dataset_validation" in report:
        iv_int = report["internal_dataset_validation"]
        lines.extend([
            "",
            "## 4. Internal VitalOptima Census Dataset Cross-Check",
            "",
            f"- **Selected Model:** {iv_int['selected_model']}",
            f"- **Daily MAPE:** {iv_int['mape_pct']:.2f}% ({'PASS' if iv_int['mape_pct'] <= 15 else 'FAIL'})",
            f"- **Static Split Conformal 90% Coverage:** {iv_int['static_coverage_pct']:.1f}%",
            f"- **Adaptive Conformal (ACI) 90% Coverage:** {iv_int['aci_coverage_pct']:.1f}%",
        ])

    (export_dir / "r2_validation_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_full_r2_validation(export_dir: Path = R2_EVAL_DIR) -> Dict[str, Any]:
    """Runs R2 validation on the public ED dataset + cross-check on internal census CSV."""
    pub = run_validation_on_dataset(
        csv_path=PUBLIC_DATASET_PATH,
        date_col="date",
        target_col="ed_reattends_day",
        dataset_meta=PUBLIC_DATASET_META,
        export_dir=None,
    )
    report = pub["report"]
    pred_df = pub["predictions_df"]

    if INTERNAL_DATASET_PATH.exists():
        internal = run_validation_on_dataset(
            csv_path=INTERNAL_DATASET_PATH,
            date_col="date",
            target_col="emergency_arrivals",
            dataset_meta={
                "name": "VitalOptima Internal Hospital Census",
                "source": "Internal synthetic/de-identified telemetry",
                "download_url": "local:data/hospital_census_daily.csv",
                "target_column": "emergency_arrivals",
                "unit": "emergency arrivals/day",
            },
            export_dir=None,
        )
        ir = internal["report"]
        report["internal_dataset_validation"] = {
            "selected_model": ir["selected_model"],
            "mape_pct": ir["selected_model_metrics"]["mape_pct"],
            "mae": ir["selected_model_metrics"]["mae"],
            "rmse": ir["selected_model_metrics"]["rmse"],
            "static_coverage_pct": ir["prediction_intervals_90"]["Static Split Conformal"]["observed_coverage_pct"],
            "aci_coverage_pct": ir["prediction_intervals_90"]["Adaptive Conformal Inference (ACI)"]["observed_coverage_pct"],
            "rolling_coverage_pct": ir["prediction_intervals_90"]["Rolling-Window Conformal (W=60)"]["observed_coverage_pct"],
            "cqr_coverage_pct": ir["prediction_intervals_90"]["Conformalized Quantile Regression (CQR)"]["observed_coverage_pct"],
            "test_rows": ir["split"]["test_rows"],
        }

    export_r2_artifacts(report, pred_df, export_dir)
    return {"report": report, "predictions_df": pred_df}


def load_r2_validation_report(eval_dir: Path = R2_EVAL_DIR) -> Optional[Tuple[Dict[str, Any], pd.DataFrame]]:
    """Loads persisted R2 validation report and predictions CSV if available."""
    report_path = eval_dir / "r2_validation_report.json"
    preds_path = eval_dir / "r2_test_predictions.csv"
    if not report_path.exists() or not preds_path.exists():
        return None
    report = json.loads(report_path.read_text(encoding="utf-8"))
    preds_df = pd.read_csv(preds_path)
    return report, preds_df


if __name__ == "__main__":
    out = run_full_r2_validation()
    r = out["report"]
    print("=== R2 Public Dataset Validation Complete ===")
    print(f"Dataset: {r['dataset']['name']} ({r['dataset']['rows_prepared']} rows)")
    print(f"Selected Model: {r['selected_model']}")
    print(f"Check 1 (MAPE <= 15%): {r['selected_model_metrics']['mape_pct']:.2f}% -> {'PASS' if r['r2_checks']['check_1_public_dataset_mape_le_15']['pass'] else 'FAIL'}")
    print("\nModel Comparison:")
    print(pd.DataFrame(r["model_comparison"]).to_string(index=False))
    print("\n90% Prediction Interval Coverage:")
    iv_rows = [{"Method": k, **{m: v for m, v in d.items() if m != "params"}} for k, d in r["prediction_intervals_90"].items()]
    print(pd.DataFrame(iv_rows).to_string(index=False))
    print(f"\nCheck 2 (~90% Coverage): {r['recommended_interval_method']} = {r['r2_checks']['check_2_interval_coverage_about_90']['measured_coverage_pct']}% -> {'PASS' if r['r2_checks']['check_2_interval_coverage_about_90']['pass'] else 'FAIL'}")
    if "internal_dataset_validation" in r:
        print("\nInternal Dataset Cross-Check:", json.dumps(r["internal_dataset_validation"], indent=2))
    print(f"\nArtifacts written to: {R2_EVAL_DIR}")
