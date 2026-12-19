import json
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.preprocess_external_cdc import (
    AUXILIARY_DELAY_DISCLOSURE,
    CANONICAL_COLUMNS,
    CORE_CAUSAL_FEATURES,
    DEFAULT_MANIFEST_JSON,
    DEFAULT_OUTPUT_CSV,
    END_DATE,
    EXPECTED_OBSERVATIONS,
    OPTIONAL_AUXILIARY_FEATURES,
    START_DATE,
    compute_sha256,
    prepare_external_occupancy_features,
    preprocess_cdc_dataframe,
)


class TestExternalPreprocessing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clean_df = pd.read_csv(DEFAULT_OUTPUT_CSV)
        with open(DEFAULT_MANIFEST_JSON, "r", encoding="utf-8") as f:
            cls.manifest = json.load(f)

    def test_clean_dataset_shape_jurisdiction_date_range_and_schema(self):
        """Verifies exact row count (1,304), CA-only jurisdiction, date range, and canonical columns."""
        self.assertEqual(len(self.clean_df), EXPECTED_OBSERVATIONS)
        self.assertEqual(list(self.clean_df.columns), CANONICAL_COLUMNS)
        self.assertEqual(self.clean_df["state"].unique().tolist(), ["CA"])

        dates = pd.to_datetime(self.clean_df["date"])
        self.assertEqual(str(dates.min().date()), START_DATE)
        self.assertEqual(str(dates.max().date()), END_DATE)
        self.assertTrue(dates.is_monotonic_increasing)
        self.assertEqual(int(dates.duplicated().sum()), 0)
        # Strict 1-day contiguous calendar step
        self.assertTrue((dates.diff().dropna() == pd.Timedelta(days=1)).all())

    def test_target_integrity_and_reporting_participation_unrescaled(self):
        """Verifies no missing/negative targets and exact reporting_participation_pct formula."""
        self.assertEqual(int(self.clean_df["inpatient_beds_used"].isna().sum()), 0)
        self.assertTrue((self.clean_df["inpatient_beds_used"] >= 0).all())
        self.assertTrue((self.clean_df["inpatient_beds_used"] <= self.clean_df["inpatient_beds_total"]).all())
        self.assertTrue((self.clean_df["hospitals_reporting"] <= self.clean_df["total_hospitals"]).all())

        expected_rp = np.round(
            100.0 * self.clean_df["hospitals_reporting"] / self.clean_df["total_hospitals"], 2
        )
        np.testing.assert_allclose(self.clean_df["reporting_participation_pct"], expected_rp, atol=1e-6)

    def test_manifest_fields_and_output_hash(self):
        """Verifies provenance manifest completeness, SHA-256 integrity, and delay disclosure."""
        required_keys = [
            "original_source_name",
            "official_url",
            "dataset_id",
            "download_timestamp",
            "original_file_sha256",
            "jurisdiction",
            "selected_date_range",
            "number_of_records",
            "target_column",
            "column_mapping",
            "missing_value_audit",
            "duplicate_audit",
            "reporting_participation_summary",
            "preprocessing_steps",
            "output_file_sha256",
        ]
        for k in required_keys:
            self.assertIn(k, self.manifest)

        self.assertEqual(self.manifest["dataset_id"], "9t9r-e5a3")
        self.assertEqual(self.manifest["jurisdiction"], "CA")
        self.assertEqual(self.manifest["number_of_records"], EXPECTED_OBSERVATIONS)
        self.assertEqual(self.manifest["target_column"], "inpatient_beds_used")
        self.assertFalse(self.manifest["reporting_participation_summary"]["target_rescaled_by_participation"])
        self.assertFalse(self.manifest["missing_value_audit"]["silent_zero_fill_applied"])
        self.assertEqual(self.manifest["output_file_sha256"], compute_sha256(DEFAULT_OUTPUT_CSV))

    def test_fail_explicitly_on_missing_duplicate_or_negative_values(self):
        """Verifies preprocessing fails explicitly instead of silently filling zeros."""
        sample = pd.DataFrame({
            "collection_date": ["2020-10-01", "2020-10-02", "2020-10-03"],
            "jurisdiction": ["CA", "CA", "CA"],
            "inpatient_beds_used": ["40,000", "40,500", "41,000"],
            "inpatient_beds": ["60,000", "60,000", "60,000"],
            "icu_beds_used": ["5,000", "5,100", "5,200"],
            "admissions_all_covid_confirmed": [200, 210, 220],
            "number_hospitals_reporting_today": [350, 351, 352],
            "total_hospitals": [371, 371, 371],
        })

        # Valid 3-day slice passes when expected_observations=3
        ok_df, _ = preprocess_cdc_dataframe(
            sample, start_date="2020-10-01", end_date="2020-10-03", expected_observations=3
        )
        self.assertEqual(len(ok_df), 3)
        self.assertEqual(float(ok_df.loc[0, "inpatient_beds_used"]), 40000.0)

        # Missing target must raise ValueError
        bad_null = sample.copy()
        bad_null.loc[1, "inpatient_beds_used"] = None
        with self.assertRaises(ValueError):
            preprocess_cdc_dataframe(bad_null, start_date="2020-10-01", end_date="2020-10-03", expected_observations=3)

        # Duplicate date must raise ValueError
        bad_dup = pd.concat([sample, sample.iloc[[1]]], ignore_index=True)
        with self.assertRaises(ValueError):
            preprocess_cdc_dataframe(bad_dup, start_date="2020-10-01", end_date="2020-10-03", expected_observations=3)

        # Missing calendar date must raise ValueError
        bad_gap = sample.drop(index=1)
        with self.assertRaises(ValueError):
            preprocess_cdc_dataframe(bad_gap, start_date="2020-10-01", end_date="2020-10-03", expected_observations=None)

        # Negative target must raise ValueError
        bad_neg = sample.copy()
        bad_neg.loc[0, "inpatient_beds_used"] = "-10"
        with self.assertRaises(ValueError):
            preprocess_cdc_dataframe(bad_neg, start_date="2020-10-01", end_date="2020-10-03", expected_observations=3)

    def test_causal_features_and_optional_auxiliary_isolation(self):
        """Verifies strict shift(1) lags/rolling windows, optional auxiliary toggle, and no fake fields."""
        df_core, cols_core, meta_core = prepare_external_occupancy_features(self.clean_df, include_auxiliary=False)
        self.assertEqual(cols_core, CORE_CAUSAL_FEATURES)
        self.assertEqual(len(df_core), EXPECTED_OBSERVATIONS - 7)
        self.assertFalse(meta_core["include_auxiliary"])

        df_aux, cols_aux, meta_aux = prepare_external_occupancy_features(self.clean_df, include_auxiliary=True)
        self.assertEqual(cols_aux, CORE_CAUSAL_FEATURES + OPTIONAL_AUXILIARY_FEATURES)
        self.assertEqual(meta_aux["auxiliary_delay_disclosure"], AUXILIARY_DELAY_DISCLOSURE)

        # No fake synthetic columns
        for forbidden in ("emergency_arrivals", "surgeries_lag1", "staff_ratio", "inpatient_beds_used"):
            self.assertNotIn(forbidden, cols_aux)

        # Exact lag_1 and lag_7 verification against clean_df (offset by 7 warmup rows)
        for idx in (0, 10, 100, 500):
            raw_idx = idx + 7
            self.assertEqual(df_aux.loc[idx, "lag_1_beds_used"], self.clean_df.loc[raw_idx - 1, "inpatient_beds_used"])
            self.assertEqual(df_aux.loc[idx, "lag_7_beds_used"], self.clean_df.loc[raw_idx - 7, "inpatient_beds_used"])
            self.assertEqual(df_aux.loc[idx, "lag_1_icu_beds_used"], self.clean_df.loc[raw_idx - 1, "icu_beds_used"])
            expected_r3 = self.clean_df.loc[raw_idx - 3:raw_idx - 1, "inpatient_beds_used"].mean()
            self.assertAlmostEqual(df_aux.loc[idx, "rolling_3_beds_used"], expected_r3, places=6)

    def test_future_value_perturbation_does_not_alter_earlier_features(self):
        """Leakage regression test: perturbing rows >= 600 must not alter features on rows 0..590."""
        feat_orig, cols, _ = prepare_external_occupancy_features(self.clean_df, include_auxiliary=True)

        df_pert = self.clean_df.copy()
        df_pert.loc[600:, "inpatient_beds_used"] = df_pert.loc[600:, "inpatient_beds_used"] * 5.0
        df_pert.loc[600:, "icu_beds_used"] = df_pert.loc[600:, "icu_beds_used"] * 4.0
        df_pert.loc[600:, "covid_admissions_confirmed"] = df_pert.loc[600:, "covid_admissions_confirmed"] * 3.0
        df_pert.loc[600:, "reporting_participation_pct"] = 50.0

        feat_pert, _, _ = prepare_external_occupancy_features(df_pert, include_auxiliary=True)
        for c in cols:
            np.testing.assert_allclose(
                feat_orig.loc[:590, c].values,
                feat_pert.loc[:590, c].values,
                rtol=1e-9,
                atol=1e-9,
                err_msg=f"Future perturbation leaked into earlier rows for feature '{c}'",
            )

    def test_synthetic_dataset_untouched(self):
        """Verifies existing synthetic dataset remains untouched (365 rows, expected columns)."""
        syn_df = pd.read_csv(PROJECT_ROOT / "data" / "hospital_census_daily.csv")
        self.assertEqual(len(syn_df), 365)
        self.assertIn("emergency_arrivals", syn_df.columns)


if __name__ == "__main__":
    unittest.main()
