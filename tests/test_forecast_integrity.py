import unittest
import sys
import tempfile
from unittest import mock
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from models.forecaster import (
    ACI_CONFIG,
    DemandForecaster,
    aci_step_alpha,
    compute_mape,
    compute_split_conformal_quantile,
    evaluate_conformal_interval,
    run_sequential_conformal_methods,
)
from config import DATA_DIR


class TestForecastIntegrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.forecaster = DemandForecaster()
        cls.raw_df = pd.read_csv(DATA_DIR / "hospital_census_daily.csv")

    def test_no_future_leakage_in_features(self):
        """
        Leakage Regression Test:
        Modifying future target observations must NOT alter past feature values.
        """
        df_orig = self.raw_df.copy()
        features_orig, cols = self.forecaster._prepare_features(df_orig)

        # Perturb future observations at day 200 through end of dataset
        df_perturbed = self.raw_df.copy()
        df_perturbed.loc[200:, "emergency_arrivals"] = df_perturbed.loc[200:, "emergency_arrivals"] * 5.0
        df_perturbed.loc[200:, "admissions"] = df_perturbed.loc[200:, "admissions"] * 3.0

        features_perturbed, _ = self.forecaster._prepare_features(df_perturbed)

        # Inspect rows 0 to 190 (strictly prior to perturbation)
        # Any difference would prove target leakage across time
        for col in cols:
            orig_vals = features_orig.loc[:190, col].values
            pert_vals = features_perturbed.loc[:190, col].values
            np.testing.assert_allclose(
                orig_vals, pert_vals, rtol=1e-5, atol=1e-5,
                err_msg=f"Data leakage detected in feature '{col}': past values altered by future targets!"
            )

    def test_lag_definition_correctness(self):
        """
        Verifies that lag_1 and lag_7 strictly match t-1 and t-7 shifted values
        with zero unobserved lookahead.
        """
        df, cols = self.forecaster._prepare_features(self.raw_df)
        
        # In prepared features, first 7 rows were dropped to prevent unobserved backfill
        # So row 10 in prepared df corresponds to row 17 in raw sorted df
        sorted_raw = self.raw_df.sort_values("date").reset_index(drop=True)
        
        for idx in [5, 10, 20, 50, 100]:
            raw_idx = idx + 7  # offset by 7 warmup rows
            expected_lag1 = sorted_raw.loc[raw_idx - 1, "emergency_arrivals"]
            expected_lag7 = sorted_raw.loc[raw_idx - 7, "emergency_arrivals"]
            
            actual_lag1 = df.loc[idx, "lag_1_arrivals"]
            actual_lag7 = df.loc[idx, "lag_7_arrivals"]
            
            self.assertEqual(actual_lag1, expected_lag1)
            self.assertEqual(actual_lag7, expected_lag7)

    def test_three_way_chronological_split(self):
        """
        Verifies 3-way chronological split sizing and separation:
        Train (70%), Calibration (15%), Untouched Test (15%).
        """
        metrics = self.forecaster.metrics
        n_train = metrics["train_sample_size"]
        n_cal = metrics["cal_sample_size"]
        n_test = metrics["test_sample_size"]
        total = metrics["effective_rows"]

        self.assertEqual(n_train + n_cal + n_test, total)
        self.assertAlmostEqual(n_train / total, 0.70, delta=0.02)
        self.assertAlmostEqual(n_cal / total, 0.15, delta=0.02)
        self.assertAlmostEqual(n_test / total, 0.15, delta=0.02)

    def test_prediction_interval_calibrated_independently(self):
        """
        Verifies that prediction intervals are calibrated on calibration data
        and evaluated on held-out test data without forcing artificial 100% coverage.
        """
        metrics = self.forecaster.metrics
        self.assertIn("nominal_coverage_pct", metrics)
        self.assertIn("observed_test_coverage_pct", metrics)
        self.assertIn("cal_q05", metrics)
        self.assertIn("cal_q95", metrics)
        self.assertIn("cal_interval_width", metrics)

        self.assertEqual(metrics["nominal_coverage_pct"], 90.0)
        # Empirical observed test coverage must be recorded honestly (not mocked to 90%)
        self.assertGreater(metrics["observed_test_coverage_pct"], 50.0)
        self.assertLess(metrics["observed_test_coverage_pct"], 95.0)
        self.assertGreater(metrics["cal_interval_width"], 0)

    def test_benchmarks_cover_all_models(self):
        """Verifies multi-model benchmark comparisons on identical test rows."""
        benchmarks = self.forecaster.get_benchmark_metrics()
        self.assertFalse(benchmarks.empty)
        model_names = benchmarks["Model"].tolist()
        self.assertIn("Persistence (t-1)", model_names)
        self.assertIn("Seasonal Naive (t-7)", model_names)
        self.assertIn("Ridge Regression", model_names)
        self.assertIn("Random Forest (VitalOptima)", model_names)

        # Both ML models should outperform naive baselines
        rf_row = benchmarks[benchmarks["Model"] == "Random Forest (VitalOptima)"].iloc[0]
        pers_row = benchmarks[benchmarks["Model"] == "Persistence (t-1)"].iloc[0]
        self.assertLess(rf_row["MAE"], pers_row["MAE"])

    def test_hourly_demand_labeling(self):
        """
        Verifies that 24-hour demand projection is labeled honestly
        as an illustrative distribution derived from daily forecast rather than genuine hourly telemetry.
        """
        df_24, m_24 = self.forecaster.get_24h_forecast(surge_multiplier=1.0)
        self.assertEqual(len(df_24), 25)
        self.assertIn("forecast_nature", m_24)
        self.assertIn("diurnal", m_24["forecast_nature"].lower())
        self.assertIn("circadian", m_24["forecast_nature"].lower())

    def test_target_taxonomy_integrity(self):
        """Verifies that all 5 clinical forecasting targets have documented metadata."""
        taxonomy = self.forecaster.get_target_taxonomy()
        required_targets = [
            "emergency_arrivals", "admissions", "icu_admissions", "bed_occupancy", "supply_consumption"
        ]
        for t in required_targets:
            self.assertIn(t, taxonomy)
            meta = taxonomy[t]
            self.assertIn("display_name", meta)
            self.assertIn("frequency", meta)
            self.assertIn("unit", meta)
            self.assertIn("prediction_horizon", meta)
            self.assertIn("missing_data_handling", meta)

    def test_rolling_origin_backtest(self):
        """Verifies 5-fold expanding window cross-validation and metric records."""
        bt = self.forecaster.backtest_results
        self.assertIn("folds", bt)
        self.assertIn("aggregate", bt)
        self.assertGreaterEqual(len(bt["folds"]), 20)  # 5 folds * 4 models = 20 records
        models_in_agg = list(bt["aggregate"].keys())
        self.assertIn("Ridge", models_in_agg)
        self.assertIn("Random_Forest", models_in_agg)
        self.assertIn("Persistence", models_in_agg)

        # Confirm Ridge and RF achieve lower mean MAE than Naive Persistence
        ridge_mae = bt["aggregate"]["Ridge"]["mae_mean"]
        pers_mae = bt["aggregate"]["Persistence"]["mae_mean"]
        self.assertLess(ridge_mae, pers_mae)

    def test_split_conformal_prediction_intervals(self):
        """Verifies split conformal intervals with finite-sample correction for both models."""
        metrics = self.forecaster.metrics
        self.assertIn("conformal_test_coverage_pct", metrics)
        self.assertIn("conformal_interval_halfwidth", metrics)
        self.assertGreater(metrics["conformal_interval_halfwidth"], 0)
        self.assertGreaterEqual(metrics["conformal_test_coverage_pct"], 50.0)

        self.assertIn("conformal_by_model", metrics)
        by_model = metrics["conformal_by_model"]
        for model_key in ("random_forest", "ridge"):
            self.assertIn(model_key, by_model)
            entry = by_model[model_key]
            self.assertEqual(entry["nominal_coverage_pct"], 90.0)
            self.assertGreater(entry["conformal_interval_halfwidth"], 0)
            self.assertGreater(entry["overall_test_coverage_pct"], 0)

        # Each model must be calibrated on its own calibration residuals
        df, cols = self.forecaster._prepare_features(self.raw_df)
        n_train = int(len(df) * 0.70)
        n_cal = int(len(df) * 0.15)
        cal_df = df.iloc[n_train:n_train + n_cal]
        y_cal = cal_df["emergency_arrivals"].values
        X_cal = cal_df[cols]

        rf_q, rf_k = compute_split_conformal_quantile(
            np.abs(y_cal - self.forecaster.model_arrivals.predict(X_cal)), alpha=0.10
        )
        ridge_q, ridge_k = compute_split_conformal_quantile(
            np.abs(y_cal - self.forecaster.model_arrivals_ridge.predict(X_cal)), alpha=0.10
        )
        self.assertAlmostEqual(
            by_model["random_forest"]["conformal_interval_halfwidth"], round(rf_q, 2), places=2
        )
        self.assertAlmostEqual(
            by_model["ridge"]["conformal_interval_halfwidth"], round(ridge_q, 2), places=2
        )
        self.assertEqual(by_model["random_forest"]["order_statistic_index_1based"], rf_k)
        self.assertEqual(by_model["ridge"]["order_statistic_index_1based"], ridge_k)
        self.assertNotEqual(
            by_model["random_forest"]["conformal_interval_halfwidth"],
            by_model["ridge"]["conformal_interval_halfwidth"],
        )

    def test_test_label_perturbation_does_not_change_calibration_width(self):
        """Verifies untouched test labels never influence conformal calibration widths."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            orig_csv = tmp_path / "orig.csv"
            pert_csv = tmp_path / "pert.csv"

            self.raw_df.to_csv(orig_csv, index=False)
            df_pert = self.raw_df.copy()
            # Perturb strictly the last 55 untouched test rows (rows 310:)
            df_pert.loc[310:, "emergency_arrivals"] = df_pert.loc[310:, "emergency_arrivals"] * 5.0
            df_pert.to_csv(pert_csv, index=False)

            with (
                mock.patch("models.forecaster.HAS_POSTGRES_LOADER", False),
                mock.patch.object(DemandForecaster, "_export_reproducible_evaluation", return_value=None),
            ):
                fc_orig = DemandForecaster(data_path=orig_csv)
                fc_pert = DemandForecaster(data_path=pert_csv)

            self.assertEqual(fc_orig._conformal_q, fc_pert._conformal_q)
            self.assertEqual(fc_orig._conformal_q_ridge, fc_pert._conformal_q_ridge)

    def test_conformal_order_statistic_bounds_and_coverage(self):
        """Verifies finite-sample order statistic selection, interval bounds, and observed coverage."""
        # For n=9, alpha=0.10: ceil((9 + 1) * 0.90) = 9 -> 9th sorted residual (not interpolated)
        abs_res = np.array([9.0, 1.0, 5.0, 3.0, 7.0, 2.0, 8.0, 4.0, 6.0, 10.0][:9])
        q, k = compute_split_conformal_quantile(abs_res, alpha=0.10)
        self.assertEqual(k, 9)
        self.assertEqual(q, 9.0)

        y_pred = np.array([100.0, 100.0, 100.0, 100.0, 100.0, 100.0, 200.0])
        y_true = np.array([105.0, 95.0, 109.0, 110.0, 90.0, 100.0, 220.0])
        res = evaluate_conformal_interval(y_true, y_pred, halfwidth=q, alpha=0.10)

        np.testing.assert_allclose(res["lower_bounds"], y_pred - 9.0)
        np.testing.assert_allclose(res["upper_bounds"], y_pred + 9.0)
        # Covered: 105, 95, 109, 100 (4 of 7 = 57.14%)
        self.assertAlmostEqual(res["overall_test_coverage_pct"], round(4.0 / 7.0 * 100.0, 2), places=2)
        self.assertEqual(res["nominal_coverage_pct"], 90.0)

        # Also verify exported predictions.csv bounds match model-specific conformal halfwidths
        preds_df = pd.read_csv(PROJECT_ROOT / "evaluation" / "forecasting" / "predictions.csv")
        rf_q = self.forecaster.metrics["conformal_by_model"]["random_forest"]["conformal_interval_halfwidth"]
        ridge_q = self.forecaster.metrics["conformal_by_model"]["ridge"]["conformal_interval_halfwidth"]
        np.testing.assert_allclose(
            preds_df["upper_bound_90_conf"] - preds_df["lower_bound_90_conf"],
            2.0 * rf_q,
            atol=0.05,
        )
        np.testing.assert_allclose(
            preds_df["upper_bound_90_conf_ridge"] - preds_df["lower_bound_90_conf_ridge"],
            2.0 * ridge_q,
            atol=0.05,
        )

    def test_reproducible_evaluation_artifacts_exist(self):
        """Verifies that machine-readable reproducibility artifacts are created."""
        eval_dir = PROJECT_ROOT / "evaluation" / "forecasting"
        self.assertTrue((eval_dir / "dataset_manifest.json").exists())
        self.assertTrue((eval_dir / "run_config.json").exists())
        self.assertTrue((eval_dir / "predictions.csv").exists())
        self.assertTrue((eval_dir / "fold_metrics.csv").exists())
        self.assertTrue((eval_dir / "aggregate_metrics.json").exists())
        self.assertTrue((eval_dir / "interval_coverage.json").exists())

    def test_independent_validation_metrics_and_durbin_watson(self):
        """Verifies independent validation metrics, Durbin-Watson bounds, and paired significance."""
        import json
        metrics_file = PROJECT_ROOT / "evaluation" / "forecasting" / "independent_validation_metrics.json"
        self.assertTrue(metrics_file.exists(), "independent_validation_metrics.json missing")
        with open(metrics_file, "r") as f:
            data = json.load(f)

        # Durbin-Watson statistic near 2.0
        dw = data["residual_and_conformal_diagnostics"]["durbin_watson_statistic"]
        self.assertTrue(1.2 <= dw <= 2.8, f"Durbin-Watson {dw} outside expected bounds")

        # Ridge vs Persistence MAE reduction
        pers_red = data["statistical_significance_tests"]["Ridge_vs_Persistence"]["mae_reduction_pct"]
        self.assertGreaterEqual(pers_red, 20.0)

        # Paired p-value
        p_val = data["statistical_significance_tests"]["Ridge_vs_Persistence"]["paired_t_test"]["p_value"]
        self.assertLess(p_val, 0.01)

        # Per-model conformal diagnostics in independent validation
        diag = data["residual_and_conformal_diagnostics"]
        self.assertIn("conformal_by_model", diag)
        for model_key in ("ridge", "random_forest"):
            self.assertIn(model_key, diag["conformal_by_model"])
            self.assertEqual(diag["conformal_by_model"][model_key]["nominal_coverage_pct"], 90.0)
            self.assertGreater(diag["conformal_by_model"][model_key]["conformal_interval_halfwidth"], 0)
            self.assertGreater(diag["conformal_by_model"][model_key]["overall_test_coverage_pct"], 0)

    def test_regime_shift_mathematical_consistency(self):
        """Verifies mathematical explanation of Seasonal Naive degradation under winter surge."""
        import json
        metrics_file = PROJECT_ROOT / "evaluation" / "forecasting" / "independent_validation_metrics.json"
        with open(metrics_file, "r") as f:
            data = json.load(f)

        inv = data["benchmark_inconsistency_investigation"]
        # Test period variance must be higher than train variance (winter surge)
        self.assertGreater(inv["test_variance"], inv["train_variance"])
        # Lag-7 autocorrelation in test period must be lower than train period
        self.assertLess(inv["test_lag7_autocorr"], inv["train_lag7_autocorr"])
        # In single split, Seasonal Naive MAE is higher than Persistence
        self.assertGreater(inv["seasonal_naive_single_mae"], inv["persistence_single_mae"])

    def test_compute_mape_edge_cases_and_formula(self):
        """Verifies zero-safe MAPE calculation on known values, zero actuals, all-zeros, and empty inputs."""
        # Known small example: |100 - 110|/100 = 10%, |200 - 240|/200 = 20% -> mean = 15.0%
        self.assertAlmostEqual(compute_mape([100.0, 200.0], [110.0, 240.0]), 15.0, places=6)

        # Zero actual values must be ignored (not raise ZeroDivisionError or skew denominator)
        self.assertAlmostEqual(compute_mape([100.0, 0.0, 200.0], [110.0, 999.0, 240.0]), 15.0, places=6)

        # All-zero actual values must return None (undefined), never 0%
        self.assertIsNone(compute_mape([0.0, 0.0, 0.0], [10.0, 20.0, 0.0]))

        # Empty arrays must safely return None
        self.assertIsNone(compute_mape([], []))
        self.assertIsNone(compute_mape(np.array([]), np.array([])))

    def test_mape_present_for_all_models_and_artifacts(self):
        """Verifies MAPE is computed for all 4 models and exported to all expected evaluation artifacts."""
        import json

        metrics = self.forecaster.metrics
        self.assertIsNotNone(metrics.get("mape_pct"))
        self.assertGreater(metrics["mape_pct"], 0.0)

        # Benchmarks DataFrame must include MAPE (%) for all 4 models
        benchmarks = self.forecaster.get_benchmark_metrics()
        self.assertIn("MAPE (%)", benchmarks.columns)
        self.assertEqual(len(benchmarks), 4)
        self.assertFalse(benchmarks["MAPE (%)"].isna().any())

        # architectures_compared must include mape for all 4 models
        arch = metrics["architectures_compared"]
        for m_key in ("ridge", "random_forest", "persistence", "seasonal_naive"):
            self.assertIn("mape", arch[m_key])
            self.assertIsNotNone(arch[m_key]["mape"])
            self.assertGreater(arch[m_key]["mape"], 0.0)

        # Rolling-origin backtest fold_metrics.csv and aggregate_metrics.json
        eval_dir = PROJECT_ROOT / "evaluation" / "forecasting"
        fold_df = pd.read_csv(eval_dir / "fold_metrics.csv")
        self.assertIn("mape", fold_df.columns)
        self.assertFalse(fold_df["mape"].isna().any())

        with open(eval_dir / "aggregate_metrics.json", "r") as f:
            agg = json.load(f)
        for m_key in ("Ridge", "Random_Forest", "Persistence", "Seasonal_Naive"):
            self.assertIn("mape_fold_mean", agg[m_key])
            self.assertIn("mape_fold_std", agg[m_key])
            self.assertIn("mape_pooled", agg[m_key])
            self.assertIn("mape_eligible_observations", agg[m_key])
            self.assertIsNotNone(agg[m_key]["mape_pooled"])

        # ml_outputs/forecast_evaluation.json
        with open(PROJECT_ROOT / "ml_outputs" / "forecast_evaluation.json", "r") as f:
            ml_eval = json.load(f)
        self.assertIn("mape_pct", ml_eval["metrics"])
        for row in ml_eval["benchmarks"]:
            self.assertIn("MAPE (%)", row)

        # Independent validation JSON
        with open(eval_dir / "independent_validation_metrics.json", "r") as f:
            ind_val = json.load(f)
        for m_key in ("Ridge", "Random_Forest", "Persistence", "Seasonal_Naive"):
            m_summary = ind_val["rolling_origin_10_fold_summary"][m_key]
            self.assertIn("mape_fold_mean", m_summary)
            self.assertIn("mape_pooled", m_summary)
            self.assertIsNotNone(m_summary["mape_pooled"])

        ss_diag = ind_val["residual_and_conformal_diagnostics"]["single_split_diagnostics"]
        for m_key in ("ridge", "random_forest", "persistence", "seasonal_naive"):
            self.assertIn("mape", ss_diag[m_key])
            self.assertIsNotNone(ss_diag[m_key]["mape"])

    def test_aci_step_updates_and_bounds(self):
        """Verifies ACI decreases alpha after a miss, increases after coverage, and respects bounds."""
        # Miss (err_t = 1): alpha decreases by gamma * (1 - alpha) = 0.05 * 0.90 = 0.045
        alpha_after_miss = aci_step_alpha(0.10, err_t=1.0, target_alpha=0.10, gamma=0.05, alpha_min=0.01, alpha_max=0.50)
        self.assertAlmostEqual(alpha_after_miss, 0.055, places=6)

        # Covered (err_t = 0): alpha increases by gamma * alpha = 0.05 * 0.10 = 0.005
        alpha_after_cov = aci_step_alpha(0.10, err_t=0.0, target_alpha=0.10, gamma=0.05, alpha_min=0.01, alpha_max=0.50)
        self.assertAlmostEqual(alpha_after_cov, 0.105, places=6)

        # Lower and upper clipping bounds
        self.assertEqual(
            aci_step_alpha(0.02, err_t=1.0, target_alpha=0.10, gamma=0.05, alpha_min=0.01, alpha_max=0.50),
            0.01,
        )
        self.assertEqual(
            aci_step_alpha(0.499, err_t=0.0, target_alpha=0.10, gamma=0.05, alpha_min=0.01, alpha_max=0.50),
            0.50,
        )

        # Verify a miss produces a wider (or equal) quantile on calibration residuals
        cal_abs = np.arange(1.0, 54.0)
        q_base, _ = compute_split_conformal_quantile(cal_abs, alpha=0.10)
        q_miss, _ = compute_split_conformal_quantile(cal_abs, alpha=alpha_after_miss)
        q_cov, _ = compute_split_conformal_quantile(cal_abs, alpha=alpha_after_cov)
        self.assertGreaterEqual(q_miss, q_base)
        self.assertLessEqual(q_cov, q_base)

    def test_sequential_conformal_rolling_and_future_causality(self):
        """
        Verifies rolling buffer uses strictly past observations and future test observations
        cannot change earlier intervals across all 5 conformal methods.
        """
        y_cal = np.full(9, 100.0)
        pred_cal = np.full(9, 90.0) + np.linspace(-5.0, 5.0, 9)
        vol_cal = np.full(9, 10.0)

        y_test_orig = np.array([100.0, 140.0, 105.0, 102.0, 101.0, 99.0])
        pred_test = np.full(6, 100.0)
        vol_test = np.array([10.0, 12.0, 15.0, 11.0, 10.0, 10.0])

        # Perturb future observations from index k_split=2 onward
        y_test_pert = y_test_orig.copy()
        y_test_pert[2:] = np.array([500.0, 600.0, 700.0, 800.0])

        res_orig = run_sequential_conformal_methods(
            y_cal, pred_cal, vol_cal, y_test_orig, pred_test, vol_test, surge_threshold=130.0
        )
        res_pert = run_sequential_conformal_methods(
            y_cal, pred_cal, vol_cal, y_test_pert, pred_test, vol_test, surge_threshold=130.0
        )

        # Intervals at t=0, 1, 2 (before observing y_test[2]) must be identical
        for method_name in ("static_split", "normalized_conformal", "rolling_recalibration", "aci", "aci_rolling_hybrid"):
            np.testing.assert_allclose(
                res_orig[method_name]["halfwidths"][:3],
                res_pert[method_name]["halfwidths"][:3],
                err_msg=f"Future test values leaked into earlier halfwidth for {method_name}",
            )

        # Verify rolling buffer only adds y_test[1] (residual=40.0) AFTER step 1 -> visible at step 2, not step 1
        self.assertLess(res_orig["rolling_recalibration"]["halfwidths"][1], 40.0)
        self.assertEqual(res_orig["rolling_recalibration"]["halfwidths"][2], 40.0)

    def test_24h_uncertainty_uses_calibration_not_test_residuals(self):
        """Verifies get_24h_forecast() and demand_forecast.py do not use test residuals."""
        df_24, m_24 = self.forecaster.get_24h_forecast(surge_multiplier=1.0)
        self.assertEqual(m_24.get("uncertainty_source"), "calibration_residuals_std")
        self.assertIn("Lower_Bound_90", df_24.columns)
        self.assertIn("Upper_Bound_90", df_24.columns)

        # Demand forecast UI view must reference _cal_residuals_std, not _test_residuals_std
        ui_src = (PROJECT_ROOT / "ui" / "views" / "demand_forecast.py").read_text(encoding="utf-8")
        self.assertNotIn("_test_residuals_std", ui_src)
        self.assertIn("_cal_residuals_std", ui_src)

        # Perturbing test targets (keeping last 7 feature-row inputs untouched) must not change 24h uncertainty
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            orig_csv = tmp_path / "orig.csv"
            pert_csv = tmp_path / "pert.csv"

            self.raw_df.to_csv(orig_csv, index=False)
            df_pert = self.raw_df.copy()
            # Test rows start at raw index 310; perturb 310:355 so test residuals explode while final row lags stay intact
            df_pert.loc[310:354, "emergency_arrivals"] = df_pert.loc[310:354, "emergency_arrivals"] * 4.0
            df_pert.to_csv(pert_csv, index=False)

            with (
                mock.patch("models.forecaster.HAS_POSTGRES_LOADER", False),
                mock.patch.object(DemandForecaster, "_export_reproducible_evaluation", return_value=None),
            ):
                fc_orig = DemandForecaster(data_path=orig_csv)
                fc_pert = DemandForecaster(data_path=pert_csv)

            self.assertEqual(fc_orig._cal_residuals_std, fc_pert._cal_residuals_std)
            self.assertNotEqual(fc_orig._test_residuals_std, fc_pert._test_residuals_std)
            df_orig_24, m_orig_24 = fc_orig.get_24h_forecast()
            df_pert_24, m_pert_24 = fc_pert.get_24h_forecast()
            self.assertEqual(m_orig_24["calibration_residuals_std"], m_pert_24["calibration_residuals_std"])
            np.testing.assert_array_equal(df_orig_24["Lower_Bound_90"].values, df_pert_24["Lower_Bound_90"].values)
            np.testing.assert_array_equal(df_orig_24["Upper_Bound_90"].values, df_pert_24["Upper_Bound_90"].values)

    def test_p4_multiwindow_comparison_and_p1_p3_compatibility(self):
        """Verifies P4 comparison artifacts exist with required metrics while preserving P1-P3 fields."""
        import json

        eval_dir = PROJECT_ROOT / "evaluation" / "forecasting"
        comp_file = eval_dir / "conformal_coverage_comparison.json"
        self.assertTrue(comp_file.exists(), "conformal_coverage_comparison.json missing")
        with open(comp_file, "r", encoding="utf-8") as f:
            comp = json.load(f)

        self.assertEqual(comp["nominal_target_coverage_pct"], 90.0)
        self.assertEqual(comp["aci_configuration"]["gamma"], ACI_CONFIG["gamma"])
        mw = comp["multiwindow_chronological_comparison"]
        self.assertEqual(mw["evaluation_design"]["n_windows"], 4)
        self.assertEqual(len(mw["per_window"]), 4)

        required_methods = ("static_split", "normalized_conformal", "rolling_recalibration", "aci", "aci_rolling_hybrid")
        required_keys = (
            "overall_coverage_pct",
            "normal_coverage_pct",
            "surge_coverage_pct",
            "mean_interval_width",
            "max_interval_width",
            "n_test",
            "n_surge",
        )
        for model_key in ("ridge", "random_forest"):
            for m_name in required_methods:
                entry = mw["aggregated_across_windows"][model_key][m_name]
                for req_k in required_keys:
                    self.assertIn(req_k, entry)
                self.assertEqual(entry["n_test"], 160)
                self.assertGreater(entry["n_surge"], 0)

    def test_ml_forecast_metrics_csv_includes_mape_pct(self):
        """Verifies ml_forecast.metrics and ml_outputs/metrics.csv include zero-safe MAPE_pct."""
        import math
        from src.ml_forecast import metrics as ml_metrics

        res = ml_metrics([100.0, 0.0, 200.0], [110.0, 5.0, 180.0])
        self.assertAlmostEqual(res["MAPE_pct"], 10.0, places=6)
        all_zero = ml_metrics([0.0, 0.0], [1.0, 2.0])
        self.assertTrue(math.isnan(all_zero["MAPE_pct"]))

        metrics_csv = PROJECT_ROOT / "ml_outputs" / "metrics.csv"
        self.assertTrue(metrics_csv.exists(), "ml_outputs/metrics.csv missing")
        df = pd.read_csv(metrics_csv)
        self.assertIn("MAPE_pct", df.columns)
        self.assertEqual(len(df), 12)
        self.assertTrue(df["MAPE_pct"].notna().all())


if __name__ == "__main__":
    unittest.main()
