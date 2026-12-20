"""
VitalOptima External Public Dataset Preprocessing & Causal Feature Pipeline (P5.3)
Reproducibly processes the archived CDC/HHS daily state hospitalization timeseries
(Dataset ID: 9t9r-e5a3) into a verified, leakage-free California daily inpatient
bed occupancy dataset and companion provenance manifest.

Important:
- Does NOT modify data/hospital_census_daily.csv or any synthetic-data pipelines.
- Does NOT train models or alter P1-P4 forecasting methodologies.
- Does NOT rescale inpatient_beds_used by reporting participation.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RAW_PATH = PROJECT_ROOT / "data" / "raw" / "cdc_9t9r_e5a3_raw.csv"
DEFAULT_OUTPUT_CSV = PROJECT_ROOT / "data" / "external_ca_hospital_occupancy_daily.csv"
DEFAULT_MANIFEST_JSON = PROJECT_ROOT / "data" / "external_ca_hospital_occupancy_manifest.json"

SOURCE_NAME = "CDC Respiratory Virus Response (RVR) United States Hospitalization Metrics by Jurisdiction, Timeseries - ARCHIVED"
SOURCE_DATASET_ID = "9t9r-e5a3"
SOURCE_OFFICIAL_URL = "https://data.cdc.gov/d/9t9r-e5a3"
SOURCE_DOWNLOAD_ENDPOINT = "https://data.cdc.gov/api/v3/views/9t9r-e5a3/export.csv?accessType=DOWNLOAD"

TARGET_JURISDICTION = "CA"
START_DATE = "2020-10-01"
END_DATE = "2024-04-26"
EXPECTED_OBSERVATIONS = 1304
PRIMARY_TARGET = "inpatient_beds_used"

COLUMN_MAPPING: Dict[str, str] = {
    "collection_date": "date",
    "jurisdiction": "state",
    "inpatient_beds_used": "inpatient_beds_used",
    "inpatient_beds": "inpatient_beds_total",
    "icu_beds_used": "icu_beds_used",
    "admissions_all_covid_confirmed": "covid_admissions_confirmed",
    "number_hospitals_reporting_today": "hospitals_reporting",
    "total_hospitals": "total_hospitals",
}

CANONICAL_COLUMNS: List[str] = [
    "date",
    "state",
    "inpatient_beds_used",
    "inpatient_beds_total",
    "icu_beds_used",
    "covid_admissions_confirmed",
    "hospitals_reporting",
    "total_hospitals",
    "reporting_participation_pct",
]

CORE_CAUSAL_FEATURES: List[str] = [
    "dow_sin",
    "dow_cos",
    "doy_sin",
    "doy_cos",
    "lag_1_beds_used",
    "lag_7_beds_used",
    "rolling_3_beds_used",
    "rolling_7_beds_used",
    "causal_vol_7",
]

OPTIONAL_AUXILIARY_FEATURES: List[str] = [
    "lag_1_icu_beds_used",
    "lag_1_beds_total",
    "lag_1_covid_admissions",
    "lag_1_reporting_participation_pct",
]

AUXILIARY_DELAY_DISCLOSURE = (
    "Historical lagged auxiliary values (lag_1_icu_beds_used, lag_1_beds_total, "
    "lag_1_covid_admissions, lag_1_reporting_participation_pct) reflect retrospective "
    "CDC/HHS daily snapshots and may not have been finalized in real time due to hospital "
    "reporting delays and subsequent back-revision. Use target-lag-only features for strict "
    "real-time deployment baselines."
)


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file in chunks."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _coerce_numeric_series(series: pd.Series, col_name: str) -> pd.Series:
    """Parse numeric values cleanly (supporting comma-formatted strings) and fail on non-numeric tokens."""
    if pd.api.types.is_numeric_dtype(series):
        return series.astype(float)
    cleaned = series.astype(str).str.replace(",", "", regex=False).str.strip()
    cleaned = cleaned.replace({"": np.nan, "nan": np.nan, "None": np.nan, "NA": np.nan})
    parsed = pd.to_numeric(cleaned, errors="raise")
    return parsed.astype(float)


def preprocess_cdc_dataframe(
    raw_df: pd.DataFrame,
    jurisdiction: str = TARGET_JURISDICTION,
    start_date: str = START_DATE,
    end_date: str = END_DATE,
    expected_observations: Optional[int] = EXPECTED_OBSERVATIONS,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """
    Filter, validate, and normalize the raw CDC 9t9r-e5a3 dataframe into the
    canonical daily inpatient occupancy schema. Fails explicitly on data-quality violations.
    """
    required_source_cols = list(COLUMN_MAPPING.keys())
    missing_source_cols = [c for c in required_source_cols if c not in raw_df.columns]
    if missing_source_cols:
        raise ValueError(f"Missing required source columns: {missing_source_cols}")

    state_df = raw_df[raw_df["jurisdiction"] == jurisdiction].copy()
    if state_df.empty:
        raise ValueError(f"No records found for jurisdiction '{jurisdiction}'.")

    state_df["_parsed_date"] = pd.to_datetime(state_df["collection_date"], errors="raise")
    start_ts = pd.Timestamp(start_date)
    end_ts = pd.Timestamp(end_date)

    state_df = state_df[(state_df["_parsed_date"] >= start_ts) & (state_df["_parsed_date"] <= end_ts)].copy()
    if state_df.empty:
        raise ValueError(f"No records found for '{jurisdiction}' within {start_date}..{end_date}.")

    state_df = state_df.sort_values("_parsed_date").reset_index(drop=True)

    duplicate_date_count = int(state_df["_parsed_date"].duplicated().sum())
    if duplicate_date_count > 0:
        raise ValueError(f"Detected {duplicate_date_count} duplicate date(s) for jurisdiction '{jurisdiction}'.")

    expected_calendar = pd.date_range(start_ts, end_ts, freq="D")
    observed_dates = pd.DatetimeIndex(state_df["_parsed_date"])
    missing_calendar_dates = expected_calendar.difference(observed_dates)
    if len(missing_calendar_dates) > 0:
        sample_missing = [str(d.date()) for d in missing_calendar_dates[:5]]
        raise ValueError(
            f"Missing {len(missing_calendar_dates)} calendar date(s) in {start_date}..{end_date}; "
            f"first missing: {sample_missing}"
        )

    out_df = pd.DataFrame()
    out_df["date"] = state_df["_parsed_date"].dt.strftime("%Y-%m-%d")
    out_df["state"] = state_df["jurisdiction"].astype(str).str.strip()

    numeric_source_map = {
        src: dst
        for src, dst in COLUMN_MAPPING.items()
        if src not in ("collection_date", "jurisdiction")
    }
    missing_audit: Dict[str, int] = {}
    for src_col, dst_col in numeric_source_map.items():
        parsed_col = _coerce_numeric_series(state_df[src_col], src_col)
        null_cnt = int(parsed_col.isna().sum())
        missing_audit[dst_col] = null_cnt
        out_df[dst_col] = parsed_col

    if missing_audit[PRIMARY_TARGET] > 0:
        raise ValueError(
            f"Primary target '{PRIMARY_TARGET}' contains {missing_audit[PRIMARY_TARGET]} missing values; "
            "refusing to silently zero-fill."
        )
    non_zero_nulls = {k: v for k, v in missing_audit.items() if v > 0}
    if non_zero_nulls:
        raise ValueError(f"Canonical numeric columns contain missing values: {non_zero_nulls}")

    # Physical & logical domain checks
    if bool((out_df[PRIMARY_TARGET] < 0).any()):
        raise ValueError(f"Negative values detected in '{PRIMARY_TARGET}'.")
    if bool((out_df["inpatient_beds_total"] <= 0).any()):
        raise ValueError("Non-positive values detected in 'inpatient_beds_total'.")
    if bool((out_df[PRIMARY_TARGET] > out_df["inpatient_beds_total"]).any()):
        raise ValueError("Impossible observation: 'inpatient_beds_used' exceeds 'inpatient_beds_total'.")
    if bool((out_df["icu_beds_used"] < 0).any()) or bool((out_df["covid_admissions_confirmed"] < 0).any()):
        raise ValueError("Negative values detected in auxiliary ICU or COVID admission counts.")
    if bool((out_df["hospitals_reporting"] <= 0).any()) or bool((out_df["total_hospitals"] <= 0).any()):
        raise ValueError("Non-positive hospital reporting counts detected.")
    if bool((out_df["hospitals_reporting"] > out_df["total_hospitals"]).any()):
        raise ValueError("Impossible observation: 'hospitals_reporting' exceeds 'total_hospitals'.")

    if expected_observations is not None and len(out_df) != expected_observations:
        raise ValueError(
            f"Expected {expected_observations} observations for {jurisdiction} "
            f"({start_date}..{end_date}), found {len(out_df)}."
        )

    # Reporting participation / reporting ratio (relative to hospitals reporting at least once).
    # Never used to retrospectively rescale inpatient_beds_used.
    out_df["reporting_participation_pct"] = np.round(
        100.0 * out_df["hospitals_reporting"] / out_df["total_hospitals"], 2
    )
    out_df = out_df[CANONICAL_COLUMNS].reset_index(drop=True)

    rp = out_df["reporting_participation_pct"]
    audit_details = {
        "jurisdiction": jurisdiction,
        "selected_date_range": {"start": start_date, "end": end_date},
        "number_of_records": int(len(out_df)),
        "target_column": PRIMARY_TARGET,
        "missing_value_audit": {
            "missing_calendar_dates": 0,
            "column_null_counts": missing_audit,
            "silent_zero_fill_applied": False,
        },
        "duplicate_audit": {
            "duplicate_dates": duplicate_date_count,
        },
        "target_summary": {
            "min": float(out_df[PRIMARY_TARGET].min()),
            "mean": round(float(out_df[PRIMARY_TARGET].mean()), 2),
            "std": round(float(out_df[PRIMARY_TARGET].std()), 2),
            "max": float(out_df[PRIMARY_TARGET].max()),
        },
        "reporting_participation_summary": {
            "metric_name": "reporting_participation_pct",
            "definition": "100 * hospitals_reporting / total_hospitals (hospitals reporting at least once during dataset period; not necessarily 100% of all hospitals in the state)",
            "min_pct": float(rp.min()),
            "median_pct": float(rp.median()),
            "max_pct": float(rp.max()),
            "days_below_95_pct": int((rp < 95.0).sum()),
            "days_below_90_pct": int((rp < 90.0).sum()),
            "days_below_85_pct": int((rp < 85.0).sum()),
            "target_rescaled_by_participation": False,
        },
    }
    return out_df, audit_details


def prepare_external_occupancy_features(
    clean_df: pd.DataFrame,
    include_auxiliary: bool = False,
    warmup_days: int = 7,
) -> Tuple[pd.DataFrame, List[str], Dict[str, Any]]:
    """
    Construct strictly causal features from the clean external occupancy dataset.
    All lag, rolling, and optional auxiliary features use shift(1) so no contemporaneous
    or future information enters day t predictors.
    """
    df = clean_df.copy()
    if not pd.api.types.is_datetime64_any_dtype(df["date"]):
        df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)

    # Known calendar harmonics (no lookahead)
    day_of_week = df["date"].dt.day_of_week
    day_of_year = df["date"].dt.day_of_year
    df["dow_sin"] = np.sin(2.0 * np.pi * day_of_week / 7.0)
    df["dow_cos"] = np.cos(2.0 * np.pi * day_of_week / 7.0)
    df["doy_sin"] = np.sin(2.0 * np.pi * day_of_year / 365.25)
    df["doy_cos"] = np.cos(2.0 * np.pi * day_of_year / 365.25)

    # Strictly causal target lags and rolling stats over shift(1)
    shifted_target = df[PRIMARY_TARGET].shift(1)
    df["lag_1_beds_used"] = shifted_target
    df["lag_7_beds_used"] = df[PRIMARY_TARGET].shift(7)
    df["rolling_3_beds_used"] = shifted_target.rolling(3, min_periods=1).mean()
    df["rolling_7_beds_used"] = shifted_target.rolling(7, min_periods=1).mean()
    df["causal_vol_7"] = shifted_target.rolling(7, min_periods=2).std().clip(lower=1.0)

    feature_cols = list(CORE_CAUSAL_FEATURES)

    if include_auxiliary:
        df["lag_1_icu_beds_used"] = df["icu_beds_used"].shift(1)
        df["lag_1_beds_total"] = df["inpatient_beds_total"].shift(1)
        df["lag_1_covid_admissions"] = df["covid_admissions_confirmed"].shift(1)
        df["lag_1_reporting_participation_pct"] = df["reporting_participation_pct"].shift(1)
        feature_cols.extend(OPTIONAL_AUXILIARY_FEATURES)

    if warmup_days > 0:
        df = df.iloc[warmup_days:].reset_index(drop=True)

    if df[feature_cols].isna().any().any():
        null_feats = df[feature_cols].isna().sum().to_dict()
        raise ValueError(f"Unexpected NaN values in causal features after warmup drop: {null_feats}")

    metadata = {
        "target_column": PRIMARY_TARGET,
        "include_auxiliary": bool(include_auxiliary),
        "warmup_rows_dropped": int(warmup_days),
        "effective_rows": int(len(df)),
        "feature_cols": feature_cols,
        "auxiliary_delay_disclosure": AUXILIARY_DELAY_DISCLOSURE if include_auxiliary else None,
    }
    return df, feature_cols, metadata


def run_preprocessing(
    raw_path: Path = DEFAULT_RAW_PATH,
    output_csv: Path = DEFAULT_OUTPUT_CSV,
    manifest_json: Path = DEFAULT_MANIFEST_JSON,
    download_timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute end-to-end preprocessing and write clean CSV and provenance manifest."""
    if not raw_path.exists():
        raise FileNotFoundError(f"Raw CDC CSV not found at {raw_path}")

    raw_sha256 = compute_sha256(raw_path)
    raw_mtime_utc = datetime.fromtimestamp(raw_path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    dl_ts = download_timestamp or raw_mtime_utc

    raw_df = pd.read_csv(raw_path, thousands=",", low_memory=False)
    clean_df, audit = preprocess_cdc_dataframe(raw_df)

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    clean_df.to_csv(output_csv, index=False, lineterminator="\n")
    output_sha256 = compute_sha256(output_csv)

    manifest = {
        "original_source_name": SOURCE_NAME,
        "official_url": SOURCE_OFFICIAL_URL,
        "download_endpoint": SOURCE_DOWNLOAD_ENDPOINT,
        "dataset_id": SOURCE_DATASET_ID,
        "download_timestamp": dl_ts,
        "original_file": str(raw_path.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        "original_file_size_bytes": int(raw_path.stat().st_size),
        "original_file_sha256": raw_sha256,
        "jurisdiction": audit["jurisdiction"],
        "selected_date_range": audit["selected_date_range"],
        "number_of_records": audit["number_of_records"],
        "target_column": audit["target_column"],
        "target_definition": "All-cause daily occupied staffed inpatient beds across reporting California hospitals (NOT emergency department arrivals).",
        "column_mapping": {
            **COLUMN_MAPPING,
            "derived_reporting_participation_pct": "100 * hospitals_reporting / total_hospitals",
        },
        "missing_value_audit": audit["missing_value_audit"],
        "duplicate_audit": audit["duplicate_audit"],
        "target_summary": audit["target_summary"],
        "reporting_participation_summary": audit["reporting_participation_summary"],
        "preprocessing_steps": [
            "Read raw CSV with thousands=',' to parse comma-formatted hospital and bed counts.",
            "Filter jurisdiction == 'CA' and parse collection_date as calendar date.",
            "Restrict to continuous window 2020-10-01 through 2024-04-26 (1,304 days), excluding pre-Oct 2020 ramp-up and the single 84.91% partial-reporting tail day 2024-04-27.",
            "Sort chronologically and verify zero duplicate dates and zero missing calendar dates.",
            "Validate zero missing values, zero negative values, and physical bounds (used <= total, reporting <= total_hospitals).",
            "Compute reporting_participation_pct without rescaling inpatient_beds_used.",
            "Export canonical 9-column CSV and SHA-256 provenance manifest.",
        ],
        "feature_engineering_specification": {
            "target_lag_only_features": CORE_CAUSAL_FEATURES,
            "optional_auxiliary_features": OPTIONAL_AUXILIARY_FEATURES,
            "warmup_rows_dropped": 7,
            "real_time_reporting_delay_disclosure": AUXILIARY_DELAY_DISCLOSURE,
        },
        "output_file": str(output_csv.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        "output_file_sha256": output_sha256,
    }

    manifest_json.parent.mkdir(parents=True, exist_ok=True)
    with open(manifest_json, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    return manifest


if __name__ == "__main__":
    result = run_preprocessing()
    print(f"Exported clean dataset: {result['output_file']} ({result['number_of_records']} rows)")
    print(f"Output SHA-256: {result['output_file_sha256']}")
    print(f"Manifest written to: {DEFAULT_MANIFEST_JSON}")
