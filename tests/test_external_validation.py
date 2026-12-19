import json
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from evaluation.external_forecast_validation import (
    EXTERNAL_EVAL_DIR,
    METHODOLOGY_DISCLOSURE,
    _evaluate_external_multiwindow_conformal,
    _run_external_10fold_cv,
)
from models.forecaster import (
    ACI_CONFIG,
    RF_CONFIG,
    RIDGE_CONFIG,
    build_ridge_model,
    compute_split_conformal_quantile,
    run_sequential_conformal_methods,
)
from scripts.preprocess_external_cdc import (
    CORE_CAUSAL_FEATURES,
    DEFAULT_OUTPUT_CSV,
    OPTIONAL_AUXILIARY_FEATURES,
    PRIMARY_TARGET,
    prepare_external_occupancy_features,
)


class TestExternalForecastValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clean_df = pd.read_csv(DEFAULT_OUTPUT_CSV)
        cls.metrics_json = json.loads(
            (EXTERNAL_EVAL_DIR / "external_evaluation_metrics.json").read_text(encoding="utf-8")
        )
        cls.conformal_json = json.loads(
            (EXTERNAL_EVAL_DIR / "external_conformal_comparison.json").read_text(encoding="utf-8")
        )
        cls.run_config_json = json.loads(
            (EXTERNAL_EVAL_DIR / "external_run_config.json").read_text(encoding="utf-8")
        )
        cls.fold_df = pd.read_csv(EXTERNAL_EVAL_DIR / "external_fold_metrics.csv")
        cls.preds_df = pd.read_csv(EXTERNAL_EVAL_DIR / "external_predictions.csv")

    def test_required_external_artifacts_exist(self):
        expected_files = [
            "external_evaluation_metrics.json",
            "external_fold_metrics.csv",
            "external_conformal_comparison.json",
            "external_predictions.csv",
            "external_run_config.json",
        ]
        for fname in expected_files:
            self.assertTrue((EXTERNAL_EVAL_DIR / fname).exists(), f"Missing artifact: {fname}")

    def test_chronological_partition_separation_and_sizes(self):
        for cfg_name in ("target_lag_only", "target_lag_plus_auxiliary_experimental"):
            parts = self.metrics_json[cfg_name]["partitions"]
            self.assertEqual(parts["raw_rows"], 1304)
            self.assertEqual(parts["warmup_rows_dropped"], 7)
            self.assertEqual(parts["effective_rows"], 1297)
            self.assertEqual(parts["train"]["n"], 907)
            self.assertEqual(parts["calibration"]["n"], 194)
            self.assertEqual(parts["test"]["n"], 196)
            self.assertEqual(
                parts["train"]["n"] + parts["calibration"]["n"] + parts["test"]["n"],
                1297,
            )

            tr_end = pd.Timestamp(parts["train"]["end_date"])
            cal_start = pd.Timestamp(parts["calibration"]["start_date"])
            cal_end = pd.Timestamp(parts["calibration"]["end_date"])
            te_start = pd.Timestamp(parts["test"]["start_date"])
            self.assertLess(tr_end, cal_start)
            self.assertLess(cal_end, te_start)

            # Verify multiwindow chronological test ranges W1..W6 are contiguous and non-overlapping
            windows = self.conformal_json[cfg_name]["multiwindow"]["per_window"]
            self.assertEqual(len(windows), 6)
            prev_end = None
            for idx, win in enumerate(windows, start=1):
                self.assertEqual(win["window_id"], f"W{idx}")
                self.assertEqual(win["calibration_size"], 90)
                self.assertEqual(win["test_size"], 120)
                start_s, end_s = win["test_date_range"].split(" to ")
                w_start, w_end = pd.Timestamp(start_s), pd.Timestamp(end_s)
                self.assertLess(w_start, w_end)
                if prev_end is not None:
                    self.assertLess(prev_end, w_start)
                prev_end = w_end

    def test_feature_configurations_and_no_synthetic_columns(self):
        self.assertEqual(len(CORE_CAUSAL_FEATURES), 9)
        self.assertEqual(len(OPTIONAL_AUXILIARY_FEATURES), 4)

        cfg_a_meta = self.metrics_json["target_lag_only"]["feature_metadata"]
        cfg_b_meta = self.metrics_json["target_lag_plus_auxiliary_experimental"]["feature_metadata"]
        self.assertEqual(cfg_a_meta["feature_cols"], CORE_CAUSAL_FEATURES)
        self.assertEqual(len(cfg_a_meta["feature_cols"]), 9)
        self.assertEqual(
            cfg_b_meta["feature_cols"],
            CORE_CAUSAL_FEATURES + OPTIONAL_AUXILIARY_FEATURES,
        )
        self.assertEqual(len(cfg_b_meta["feature_cols"]), 13)
        self.assertIsNone(self.metrics_json["target_lag_only"]["experimental_auxiliary_warning"])
        self.assertIsNotNone(
            self.metrics_json["target_lag_plus_auxiliary_experimental"]["experimental_auxiliary_warning"]
        )

        forbidden_synthetic = {
            "ed_arrivals",
            "emergency_arrivals",
            "scheduled_surgeries",
            "available_nurses",
            "occupied_beds",
        }
        for col in cfg_b_meta["feature_cols"]:
            self.assertNotIn(col, forbidden_synthetic)

    def test_zero_future_target_leakage_in_calibration_and_sequential_intervals(self):
        prepared_df, feature_cols, _ = prepare_external_occupancy_features(
            self.clean_df, include_auxiliary=False, warmup_days=7
        )
        n_train = int(len(prepared_df) * 0.70)
        n_cal = int(len(prepared_df) * 0.15)
        train_df = prepared_df.iloc[:n_train].copy()
        cal_df = prepared_df.iloc[n_train:n_train + n_cal].copy()
        test_df = prepared_df.iloc[n_train + n_cal:].copy()

        # Fit strictly on train
        ridge = build_ridge_model(random_state=42)
        ridge.fit(train_df[feature_cols], train_df[PRIMARY_TARGET].values)

        y_cal = cal_df[PRIMARY_TARGET].values
        pred_cal = ridge.predict(cal_df[feature_cols])
        vol_cal = cal_df["causal_vol_7"].values

        y_test_orig = test_df[PRIMARY_TARGET].values.copy()
        pred_test_orig = ridge.predict(test_df[feature_cols])
        vol_test_orig = test_df["causal_vol_7"].values.copy()

        hist_thresh_orig = float(
            np.percentile(np.concatenate([train_df[PRIMARY_TARGET].values, y_cal]), 85)
        )
        static_q_orig, order_idx_orig = compute_split_conformal_quantile(
            np.abs(y_cal - pred_cal), alpha=ACI_CONFIG["alpha"]
        )

        # Perturb future test targets strongly from index 50 onward (leaving raw predictors fixed for earlier rows)
        y_test_pert = y_test_orig.copy()
        y_test_pert[50:] += 25000.0

        static_q_pert, order_idx_pert = compute_split_conformal_quantile(
            np.abs(y_cal - pred_cal), alpha=ACI_CONFIG["alpha"]
        )
        self.assertAlmostEqual(static_q_orig, static_q_pert, places=9)
        self.assertEqual(order_idx_orig, order_idx_pert)

        seq_orig = run_sequential_conformal_methods(
            y_cal=y_cal,
            pred_cal=pred_cal,
            vol_cal=vol_cal,
            y_test=y_test_orig,
            pred_test=pred_test_orig,
            vol_test=vol_test_orig,
            surge_threshold=hist_thresh_orig,
            alpha=ACI_CONFIG["alpha"],
            gamma=ACI_CONFIG["gamma"],
            alpha_min=ACI_CONFIG["alpha_min"],
            alpha_max=ACI_CONFIG["alpha_max"],
            rolling_window=len(cal_df),
        )
        seq_pert = run_sequential_conformal_methods(
            y_cal=y_cal,
            pred_cal=pred_cal,
            vol_cal=vol_cal,
            y_test=y_test_pert,
            pred_test=pred_test_orig,
            vol_test=vol_test_orig,
            surge_threshold=hist_thresh_orig,
            alpha=ACI_CONFIG["alpha"],
            gamma=ACI_CONFIG["gamma"],
            alpha_min=ACI_CONFIG["alpha_min"],
            alpha_max=ACI_CONFIG["alpha_max"],
            rolling_window=len(cal_df),
        )

        # Intervals for steps 0..50 (generated before observing day 50's actual) must be identical
        for method_name in (
            "static_split",
            "normalized_conformal",
            "rolling_recalibration",
            "aci",
            "aci_rolling_hybrid",
        ):
            np.testing.assert_allclose(
                seq_orig[method_name]["halfwidths"][:51],
                seq_pert[method_name]["halfwidths"][:51],
                rtol=0.0,
                atol=1e-9,
                err_msg=f"Future leakage detected in {method_name} halfwidths",
            )

    def test_prediction_horizon_documentation_and_10fold_cv(self):
        self.assertEqual(
            self.metrics_json["methodology"]["prediction_procedure"],
            "sequential_one_day_ahead",
        )
        self.assertEqual(
            self.metrics_json["methodology"]["rolling_backtest_block_horizon_days"],
            7,
        )
        self.assertEqual(self.run_config_json["methodology"], METHODOLOGY_DISCLOSURE)

        # 2 feature configs x 10 folds x 4 models = 80 rows in external_fold_metrics.csv
        self.assertEqual(len(self.fold_df), 80)
        self.assertEqual(set(self.fold_df["model"].unique()), {
            "Persistence",
            "Seasonal_Naive",
            "Ridge",
            "Random_Forest",
        })
        self.assertTrue((self.fold_df["test_size"] == 7).all())
        self.assertEqual(len(self.preds_df), 392)

        # Check all 4 models in main_split_point_metrics
        for cfg_name in ("target_lag_only", "target_lag_plus_auxiliary_experimental"):
            main_pts = self.metrics_json[cfg_name]["main_split_point_metrics"]
            for m_key in ("ridge", "random_forest", "persistence", "seasonal_naive"):
                self.assertIn(m_key, main_pts)
                for metric_key in ("mae", "rmse", "mape", "wape", "bias", "r2"):
                    self.assertIn(metric_key, main_pts[m_key])

    def test_conformal_five_methods_and_preserved_hyperparameters(self):
        expected_methods = {
            "static_split",
            "normalized_conformal",
            "rolling_recalibration",
            "aci",
            "aci_rolling_hybrid",
        }
        expected_agg_fields = {
            "nominal_coverage_pct",
            "overall_coverage_pct",
            "normal_coverage_pct",
            "surge_coverage_pct",
            "mean_interval_width",
            "max_interval_width",
            "n_test",
            "n_normal",
            "n_surge",
        }
        for cfg_name in ("target_lag_only", "target_lag_plus_auxiliary_experimental"):
            agg = self.conformal_json[cfg_name]["multiwindow"]["aggregated_across_windows"]
            for model_key in ("ridge", "random_forest"):
                self.assertEqual(set(agg[model_key].keys()), expected_methods)
                for m_name in expected_methods:
                    m_res = agg[model_key][m_name]
                    self.assertTrue(expected_agg_fields.issubset(m_res.keys()))
                    self.assertEqual(m_res["n_test"], 720)
                    self.assertEqual(m_res["n_normal"] + m_res["n_surge"], 720)

        # Verify model configurations remain identical to P2/P4
        self.assertEqual(self.run_config_json["models"]["ridge"]["preprocessing"], RIDGE_CONFIG["preprocessing"])
        self.assertEqual(self.run_config_json["models"]["ridge"]["alpha"], RIDGE_CONFIG["alpha"])
        self.assertEqual(self.run_config_json["models"]["random_forest"], RF_CONFIG)

    def test_synthetic_pipeline_compatibility_untouched(self):
        synth_csv = PROJECT_ROOT / "data" / "hospital_census_daily.csv"
        synth_metrics = PROJECT_ROOT / "evaluation" / "forecasting" / "independent_validation_metrics.json"
        self.assertTrue(synth_csv.exists())
        self.assertTrue(synth_metrics.exists())
        synth_df = pd.read_csv(synth_csv)
        self.assertEqual(len(synth_df), 365)
        synth_json = json.loads(synth_metrics.read_text(encoding="utf-8"))
        self.assertEqual(synth_json["dataset_verification"]["total_observations"], 365)
        self.assertEqual(synth_json["model_configurations"]["ridge"]["alpha"], 10.0)
        self.assertIn("rolling_origin_10_fold_summary", synth_json)

    def test_complete_prediction_interval_exports_in_csv(self):
        interval_pairs = [
            ("ridge_static", "ridge", "static_split"),
            ("ridge_normalized", "ridge", "normalized_conformal"),
            ("ridge_rolling", "ridge", "rolling_recalibration"),
            ("ridge_aci", "ridge", "aci"),
            ("ridge_hybrid", "ridge", "aci_rolling_hybrid"),
            ("rf_static", "random_forest", "static_split"),
            ("rf_normalized", "random_forest", "normalized_conformal"),
            ("rf_rolling", "random_forest", "rolling_recalibration"),
            ("rf_aci", "random_forest", "aci"),
            ("rf_hybrid", "random_forest", "aci_rolling_hybrid"),
        ]
        for prefix, _, _ in interval_pairs:
            self.assertIn(f"{prefix}_lower", self.preds_df.columns)
            self.assertIn(f"{prefix}_upper", self.preds_df.columns)
            self.assertTrue(bool((self.preds_df[f"{prefix}_lower"] <= self.preds_df[f"{prefix}_upper"]).all()))

        for cfg_name in ("target_lag_only", "target_lag_plus_auxiliary_experimental"):
            sub = self.preds_df[self.preds_df["feature_config"] == cfg_name]
            self.assertEqual(len(sub), 196)
            y_te = sub["actual_inpatient_beds_used"].to_numpy()
            thresh = self.conformal_json[cfg_name]["main_split"]["historical_surge_threshold"]
            surge = y_te >= thresh

            for prefix, model_key, method_name in interval_pairs:
                lo = sub[f"{prefix}_lower"].to_numpy()
                hi = sub[f"{prefix}_upper"].to_numpy()
                cov = (y_te >= lo) & (y_te <= hi)
                rep = self.conformal_json[cfg_name]["main_split"][model_key][method_name]
                self.assertAlmostEqual(round(float(100.0 * np.mean(cov)), 2), rep["overall_test_coverage_pct"], places=2)
                self.assertAlmostEqual(round(float(100.0 * np.mean(cov[~surge])), 2), rep["normal_demand_coverage_pct"], places=2)
                self.assertAlmostEqual(round(float(100.0 * np.mean(cov[surge])), 2), rep["peak_surge_coverage_pct"], places=2)
                self.assertAlmostEqual(round(float(np.mean(hi - lo)), 2), rep["mean_interval_width"], places=2)

    def test_aggregation_precision_unrounded_before_rounding(self):
        # Construct deterministic 2-day folds where Persistence MAEs are 10.004, 10.004, 10.008.
        # Pre-rounded fold MAEs are [10.00, 10.00, 10.01] whose mean is 10.0033 -> 10.00,
        # whereas the exact unrounded fold mean is 10.00533 -> 10.01.
        n_rows = 16
        dates = pd.date_range("2023-01-01", periods=n_rows, freq="D")
        actuals = [100.0 + float((i % 3) * 2) for i in range(n_rows)]
        lag1 = [a - 3.0 - float(i % 2) for i, a in enumerate(actuals)]
        lag7 = [a - 5.0 - float((i + 1) % 2) for i, a in enumerate(actuals)]
        # With n_rows=16, min_train=int(16*0.4)=6, step=(16-6-2)//2=4 -> cutoffs 6, 10, 14.
        for cutoff, err in ((6, 10.004), (10, 10.004), (14, 10.008)):
            lag1[cutoff] = actuals[cutoff] - err
            lag1[cutoff + 1] = actuals[cutoff + 1] - err

        synth_df = pd.DataFrame({
            "date": dates,
            "inpatient_beds_used": actuals,
            "dow_sin": np.sin(np.arange(n_rows)),
            "dow_cos": np.cos(np.arange(n_rows)),
            "doy_sin": np.sin(np.arange(n_rows) * 0.1),
            "doy_cos": np.cos(np.arange(n_rows) * 0.1),
            "lag_1_beds_used": lag1,
            "lag_7_beds_used": lag7,
            "rolling_3_beds_used": actuals,
            "rolling_7_beds_used": actuals,
            "causal_vol_7": 1.0,
        })
        fold_records, agg_summary, _ = _run_external_10fold_cv(
            synth_df, CORE_CAUSAL_FEATURES, config_label="precision_test", n_splits=3, eval_window=2
        )
        pers_folds = [r for r in fold_records if r["model"] == "Persistence"]
        self.assertEqual([r["mae"] for r in pers_folds], [10.0, 10.0, 10.01])
        self.assertEqual(agg_summary["Persistence"]["mae_mean"], 10.01)
        pooled_err = np.array([10.004, 10.004, 10.004, 10.004, 10.008, 10.008])
        pooled_act = np.array([actuals[6], actuals[7], actuals[10], actuals[11], actuals[14], actuals[15]])
        expected_pooled_mape = round(float(np.mean(pooled_err / pooled_act) * 100.0), 2)
        self.assertEqual(agg_summary["Persistence"]["mape_pooled"], expected_pooled_mape)

    def test_statistical_significance_fields_and_decision_rule(self):
        for cfg_name in ("target_lag_only", "target_lag_plus_auxiliary_experimental"):
            sig = self.metrics_json[cfg_name]["statistical_significance_tests"]
            self.assertEqual(sig["unit_of_analysis"], "paired_fold_maes")
            self.assertEqual(sig["n_paired_folds"], 10)
            for comp_key in ("Ridge_vs_Random_Forest", "Ridge_vs_Persistence", "Ridge_vs_Seasonal_Naive"):
                comp = sig[comp_key]
                self.assertIn("paired_t_test", comp)
                self.assertIn("wilcoxon_signed_rank", comp)
                self.assertIn("statistically_significant_at_05", comp)
                self.assertEqual(
                    comp["statistically_significant_at_05"],
                    bool(comp["wilcoxon_signed_rank"]["p_value"] < 0.05),
                )
            rf_comp = sig["Ridge_vs_Random_Forest"]
            self.assertIn("n = 10", rf_comp["conclusion"])
            if not rf_comp["statistically_significant_at_05"]:
                self.assertIn("No statistically significant difference", rf_comp["conclusion"])

    def test_multiwindow_historical_surge_thresholds_no_future_leakage(self):
        prepared_df, feature_cols, _ = prepare_external_occupancy_features(
            self.clean_df, include_auxiliary=False, warmup_days=7
        )
        baseline = _evaluate_external_multiwindow_conformal(prepared_df, feature_cols)
        base_thresholds = [w["historical_surge_threshold"] for w in baseline["per_window"]]

        start_test_0 = len(prepared_df) - (6 * 120)
        for w_idx in range(6):
            pert_df = prepared_df.copy()
            pert_df.iloc[start_test_0 + (w_idx * 120):, pert_df.columns.get_loc(PRIMARY_TARGET)] += 30000.0
            pert_res = _evaluate_external_multiwindow_conformal(pert_df, feature_cols)
            for k in range(w_idx + 1):
                self.assertEqual(
                    pert_res["per_window"][k]["historical_surge_threshold"],
                    base_thresholds[k],
                    msg=f"Window W{k+1} historical surge threshold changed when perturbing W{w_idx+1}+ test rows",
                )

    def test_reporting_clarity_tracks_and_disclosures(self):
        meth = self.metrics_json["methodology"]
        self.assertIn("main_chronological_heldout_test", meth["evaluation_tracks"])
        self.assertIn("six_window_walk_forward_diagnostic", meth["evaluation_tracks"])
        self.assertIn("ten_fold_walk_forward_diagnostic", meth["evaluation_tracks"])
        self.assertIn("overlap", meth["evaluation_overlap_and_scope_disclosure"].lower())
        self.assertIn("undercoverage", meth["individual_window_coverage_caveat"].lower())

        self.assertEqual(
            self.conformal_json["evaluation_overlap_and_scope_disclosure"],
            meth["evaluation_overlap_and_scope_disclosure"],
        )
        self.assertEqual(
            self.conformal_json["individual_window_coverage_caveat"],
            meth["individual_window_coverage_caveat"],
        )

        for cfg_name in ("target_lag_only", "target_lag_plus_auxiliary_experimental"):
            cfg = self.metrics_json[cfg_name]
            self.assertEqual(cfg["partitions"]["evaluation_track_role"], "main_chronological_heldout_test")
            self.assertEqual(cfg["rolling_10fold_diagnostic"]["evaluation_track_role"], "ten_fold_walk_forward_diagnostic")
            self.assertEqual(cfg["multiwindow_diagnostic_summary"]["evaluation_track_role"], "six_window_walk_forward_diagnostic")
            self.assertEqual(len(cfg["multiwindow_diagnostic_summary"]["per_window_overview"]), 6)
            self.assertEqual(len(self.conformal_json[cfg_name]["multiwindow"]["per_window_overview"]), 6)


if __name__ == "__main__":
    unittest.main()
