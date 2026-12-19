"""
Comprehensive unit & integration test suite for VitalOptima R2:
  1. Public dataset forecast validation (MAPE <= 15% daily, zero future leakage)
  2. Calibrated 90% prediction intervals (~90% empirical coverage on untouched test set,
     strictly causal online updates)
  3. 7-day nurse roster optimization via OR-Tools CP-SAT (zero violations across
     all labor, rest, hours, consecutive-night, certification, and ratio rules)
  4. Independent rule auditor catches injected violations
  5. What-If staff count adjustment impacts coverage monotonically without breaking
     labor safety rules
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from models.nurse_roster import (
    DEFAULT_STAFF_COUNTS,
    NurseRosterOptimizer,
    build_nurse_pool,
    build_nurse_pool_from_records,
    build_shift_requirements,
    load_7day_forecast_demand,
    load_staff_pool_from_db,
    run_staff_what_if,
    sweep_staff_counts,
    verify_roster,
)
from models.public_forecast_validator import (
    PUBLIC_DATASET_META,
    PUBLIC_DATASET_PATH,
    adaptive_conformal_inference,
    build_time_series_features,
    run_validation_on_dataset,
)


class TestR2PublicForecastValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_validation_on_dataset(
            csv_path=PUBLIC_DATASET_PATH,
            date_col="date",
            target_col="ed_reattends_day",
            dataset_meta=PUBLIC_DATASET_META,
            export_dir=None,
        )
        cls.report = cls.result["report"]
        cls.preds_df = cls.result["predictions_df"]

    def test_public_dataset_exists_and_has_sufficient_rows(self):
        self.assertTrue(PUBLIC_DATASET_PATH.exists())
        self.assertGreaterEqual(self.report["dataset"]["rows_prepared"], 1000)
        self.assertEqual(len(self.report["dataset"]["sha256"]), 64)

    def test_no_future_leakage_in_features(self):
        raw = pd.read_csv(PUBLIC_DATASET_PATH)
        feat_orig, cols = build_time_series_features(raw, "date", "ed_reattends_day")

        raw_pert = raw.copy()
        raw_pert.loc[500:, "ed_reattends_day"] = raw_pert.loc[500:, "ed_reattends_day"] * 10.0
        feat_pert, _ = build_time_series_features(raw_pert, "date", "ed_reattends_day")

        # Rows strictly up to raw index 500 (prepared index 472) must be identical
        cutoff = 500 - 28
        for col in cols:
            np.testing.assert_allclose(
                feat_orig.loc[:cutoff, col].to_numpy(),
                feat_pert.loc[:cutoff, col].to_numpy(),
                rtol=1e-9,
                atol=1e-9,
                err_msg=f"Leakage detected in feature '{col}'",
            )

    def test_check_1_daily_mape_le_15_pct(self):
        mape = self.report["selected_model_metrics"]["mape_pct"]
        self.assertLessEqual(mape, 15.0, f"Selected model MAPE {mape:.2f}% exceeds 15% target")
        self.assertTrue(self.report["r2_checks"]["check_1_public_dataset_mape_le_15"]["pass"])

    def test_check_2_prediction_intervals_near_90_pct_coverage(self):
        rec_name = self.report["recommended_interval_method"]
        cov = self.report["prediction_intervals_90"][rec_name]["observed_coverage_pct"]
        self.assertGreaterEqual(cov, 85.0, f"Coverage {cov:.1f}% too low for ~90% target")
        self.assertLessEqual(cov, 95.0, f"Coverage {cov:.1f}% too high for ~90% target")
        self.assertTrue(self.report["r2_checks"]["check_2_interval_coverage_about_90"]["pass"])

    def test_aci_interval_is_strictly_causal(self):
        rng = np.random.default_rng(7)
        y_cal = 200 + rng.normal(0, 20, size=60)
        p_cal = np.full(60, 200.0)
        y_test = 200 + rng.normal(0, 25, size=50)
        p_test = np.full(50, 200.0)

        lo1, hi1, _ = adaptive_conformal_inference(y_cal, p_cal, y_test, p_test)
        y_test_pert = y_test.copy()
        y_test_pert[25:] = 999.0
        lo2, hi2, _ = adaptive_conformal_inference(y_cal, p_cal, y_test_pert, p_test)

        # Up through index 25 (inclusive: y[25] only affects step 26 onward)
        np.testing.assert_allclose(lo1[:26], lo2[:26])
        np.testing.assert_allclose(hi1[:26], hi2[:26])

    def test_rolling_origin_cv_present(self):
        cv = self.report["rolling_origin_cv"]
        self.assertGreaterEqual(cv["n_folds"], 3)
        self.assertIn("Ridge Regression", cv["summary"])


class TestR2NurseRosterOptimization(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.optimizer = NurseRosterOptimizer(time_limit_seconds=8.0)
        cls.baseline = cls.optimizer.solve(staff_counts=DEFAULT_STAFF_COUNTS)

    def test_check_3_baseline_roster_zero_violations_full_coverage(self):
        self.assertIn(self.baseline["status"], ("OPTIMAL", "FEASIBLE"))
        aud = self.baseline["audit"]
        self.assertEqual(aud["labor_rule_violations"], 0, aud["violation_details"])
        self.assertEqual(aud["ratio_shortfall_slots"], 0)
        self.assertEqual(aud["total_violations"], 0)
        self.assertTrue(aud["zero_violations"])
        self.assertEqual(aud["nurse_shift_coverage_pct"], 100.0)
        self.assertEqual(aud["slot_compliance_pct"], 100.0)

    def test_hard_full_coverage_infeasible_when_severely_understaffed(self):
        res = self.optimizer.solve(
            staff_counts={"ICU": 5, "Emergency": 5, "General Ward": 5},
            require_full_coverage=True,
        )
        self.assertEqual(res["status"], "INFEASIBLE")
        self.assertFalse(res["is_optimal"])

    def test_independent_auditor_detects_violations(self):
        nurses = build_nurse_pool({"ICU": 1, "Emergency": 0, "General Ward": 0})
        nid = nurses[0].nurse_id
        _, reqs = build_shift_requirements(num_days=7)
        bad_assignments = [
            # Double shift on day 0 + Night->Morning violation (day 1->2) + uncertified dept
            {"nurse_id": nid, "day_idx": 0, "shift": "Morning", "department": "ICU"},
            {"nurse_id": nid, "day_idx": 0, "shift": "Evening", "department": "ICU"},
            {"nurse_id": nid, "day_idx": 1, "shift": "Night", "department": "ICU"},
            {"nurse_id": nid, "day_idx": 2, "shift": "Morning", "department": "Emergency"},
        ]
        audit = verify_roster(bad_assignments, nurses, reqs, num_days=7)
        self.assertGreater(audit["labor_rule_violations"], 0)
        self.assertFalse(audit["zero_violations"])
        statuses = {c["rule"]: c["status"] for c in audit["rule_checks"]}
        self.assertEqual(statuses["Max 1 shift per nurse per day"], "FAIL")
        self.assertEqual(statuses["Minimum 11h rest between consecutive shifts"], "FAIL")
        self.assertEqual(statuses["Skill & department certification match"], "FAIL")

    def test_check_4_what_if_staff_reduction_shows_coverage_impact_zero_labor_violations(self):
        wi = run_staff_what_if(base_staff_counts=DEFAULT_STAFF_COUNTS, staff_delta=-20, time_limit_seconds=6.0)
        self.assertEqual(wi["delta_nurses"], -20)
        self.assertLess(wi["delta_coverage_pp"], 0.0)
        self.assertGreater(wi["delta_shortfall"], 0)
        # Crucially, labor/safety rules remain at ZERO violations even under shortage
        self.assertEqual(wi["adjusted"]["audit"]["labor_rule_violations"], 0)

    def test_sweep_is_monotonically_non_decreasing(self):
        df = sweep_staff_counts(
            base_staff_counts=DEFAULT_STAFF_COUNTS,
            deltas=(-24, -12, 0, 6),
            time_limit_seconds=6.0,
        )
        covs = df["Coverage (%)"].tolist()
        for i in range(len(covs) - 1):
            self.assertLessEqual(
                covs[i],
                covs[i + 1] + 1e-6,
                f"Expected monotonic coverage curve, got {list(zip(df['Total Nurses'], covs))}",
            )
        self.assertTrue((df["Labor Violations"] == 0).all())

    def test_ratio_math_ceiling_exact_examples(self):
        # 30 General Ward patients @ 1:5 -> 6 nurses; 31 -> 7 nurses
        # 9 Emergency patients @ 1:3 -> 3 nurses; 10 -> 4 nurses
        # 6 ICU patients @ 1:1 -> 6 nurses
        census_a = {
            "ICU": {"Morning": 6, "Evening": 6, "Night": 6},
            "Emergency": {"Morning": 9, "Evening": 9, "Night": 9},
            "General Ward": {"Morning": 30, "Evening": 30, "Night": 30},
        }
        _, reqs_a = build_shift_requirements(num_days=1, forecast_daily_arrivals=[175.0], shift_census=census_a)
        self.assertEqual(reqs_a[(0, "Morning", "General Ward")]["required_nurses"], 6)
        self.assertEqual(reqs_a[(0, "Morning", "Emergency")]["required_nurses"], 3)
        self.assertEqual(reqs_a[(0, "Morning", "ICU")]["required_nurses"], 6)

        census_b = {
            "ICU": {"Morning": 7, "Evening": 7, "Night": 7},
            "Emergency": {"Morning": 10, "Evening": 10, "Night": 10},
            "General Ward": {"Morning": 31, "Evening": 31, "Night": 31},
        }
        _, reqs_b = build_shift_requirements(num_days=1, forecast_daily_arrivals=[175.0], shift_census=census_b)
        self.assertEqual(reqs_b[(0, "Morning", "General Ward")]["required_nurses"], 7)
        self.assertEqual(reqs_b[(0, "Morning", "Emergency")]["required_nurses"], 4)
        self.assertEqual(reqs_b[(0, "Morning", "ICU")]["required_nurses"], 7)

    def test_what_if_preserves_original_forecast_demand(self):
        wi = run_staff_what_if(base_staff_counts=DEFAULT_STAFF_COUNTS, staff_delta=-22, time_limit_seconds=6.0)
        self.assertEqual(
            wi["baseline"]["audit"]["total_required_nurse_shifts"],
            wi["adjusted"]["audit"]["total_required_nurse_shifts"],
        )

    def test_db_staffing_roster_integration_and_csv_structure(self):
        db_nurses, meta = load_staff_pool_from_db()
        self.assertEqual(meta["table_used"], "staffing_roster")
        self.assertGreater(len(db_nurses), 0)
        self.assertIn("Doctor", meta["excluded_roles"])
        self.assertIn("Operating Room Staff", meta["excluded_roles"])

        fc = load_7day_forecast_demand()
        res = self.optimizer.solve(
            start_date=fc["start_date"],
            forecast_daily_arrivals=fc["daily_ed_arrivals"],
            use_db_staff=True,
        )
        self.assertIn(res["status"], ("OPTIMAL", "FEASIBLE"))
        self.assertTrue(res["audit"]["zero_violations"])

        # Every assigned staff_id must exist in db_nurses and not be duplicated on same (day, shift)
        valid_ids = {n.nurse_id for n in db_nurses}
        seen_day_shift = set()
        for a in res["assignments"]:
            self.assertIn(a["nurse_id"], valid_ids)
            key = (a["nurse_id"], a["day_idx"], a["shift"])
            self.assertNotIn(key, seen_day_shift)
            seen_day_shift.add(key)

        # CSV structure check
        rdf = res["roster_df"]
        for col in ("Staff ID", "Staff Name", "Department", "Role", "Shifts", "Nights", "Hours"):
            self.assertIn(col, rdf.columns)
        self.assertEqual(len(rdf.columns), 7 + len(res["day_labels"]))

    def test_individual_staff_records_availability_and_role_filtering(self):
        staff_df = pd.DataFrame([
            {"staff_id": "N-101", "staff_name": "Anita Rao", "department": "ICU", "role": "ICU Nurse", "is_available": True},
            {"staff_id": "N-102", "staff_name": "Dr. Vikram", "department": "ICU", "role": "Doctor", "is_available": True},
            {"staff_id": "N-103", "staff_name": "Kavita Das", "department": "ICU", "role": "ICU Nurse", "is_available": False},
            {"staff_id": "N-101", "staff_name": "Anita Rao Dup", "department": "ICU", "role": "ICU Nurse", "is_available": True},
        ])
        pool = build_nurse_pool_from_records(staff_df)
        self.assertEqual([n.nurse_id for n in pool], ["N-101"])
        self.assertEqual(pool[0].name, "Anita Rao")


if __name__ == "__main__":
    unittest.main()
