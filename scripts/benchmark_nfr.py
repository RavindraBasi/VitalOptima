#!/usr/bin/env python3
"""
VitalOptima NFR Performance Benchmark Script.

Verifies Phase-2 Non-Functional Requirements (NFR):
1. Optimization for 200 beds completes under 10 seconds (MILP, Stochastic MILP,
   Time-Indexed MILP, and 7-day CP-SAT Nurse Roster).
2. Dashboard data refresh and UI render complete under 3 seconds.

Usage:
    python scripts/benchmark_nfr.py
    python scripts/benchmark_nfr.py --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Ensure bare-mode benchmarks work cleanly in local/CI environments
os.environ.setdefault("APP_ENV", "development")

from models.nurse_roster import NurseRosterOptimizer
from models.optimizer import ResourceOptimizer
from models.scenario_optimizer import ScenarioGenerator, StochasticResourceOptimizer
from services.admission_service import get_live_bed_metrics
from services.auth_service import (
    _compute_session_binding,
    create_server_session,
    get_sqlite_conn,
    revoke_server_session,
)
from services.bed_board_service import get_bed_board_data
from services.dashboard_summarizer import DashboardSummarizerService

OPT_BUDGET_SECONDS = 10.0
DASHBOARD_BUDGET_SECONDS = 3.0


def _benchmark_200_bed_milp() -> Dict[str, Any]:
    opt = ResourceOptimizer()
    demands = {
        "General_Medical": 90,
        "Surgery_PostOp": 45,
        "Emergency_Trauma": 35,
        "ICU_Critical": 30,
    }
    capacities = {
        "Internal Medicine": 85,
        "Surgery": 45,
        "Emergency": 40,
        "ICU": 30,
        "Pediatrics": 15,
    }
    staffing = {
        "Internal Medicine": 22,
        "Surgery": 16,
        "Emergency": 16,
        "ICU": 32,
        "Pediatrics": 6,
    }
    t0 = time.perf_counter()
    res = opt.optimize_bed_allocation(
        pending_demands=demands,
        available_capacities=capacities,
        staffing_availability=staffing,
    )
    elapsed = time.perf_counter() - t0
    passed = (
        elapsed < OPT_BUDGET_SECONDS
        and res.get("status") in ("Optimal", "Feasible")
        and int(res.get("total_allocated", 0)) == 200
    )
    return {
        "name": "200-bed Bed Allocation (OR-Tools MILP)",
        "elapsed_seconds": round(elapsed, 4),
        "threshold_seconds": OPT_BUDGET_SECONDS,
        "passed": passed,
        "details": f"status={res.get('status')}, allocated={res.get('total_allocated')}/200",
    }


def _benchmark_200_bed_stochastic() -> Dict[str, Any]:
    base_demands = {
        "General_Medical": 90,
        "Surgery_PostOp": 45,
        "Emergency_Trauma": 35,
        "ICU_Critical": 30,
    }
    capacities = {
        "Internal Medicine": 85,
        "Surgery": 45,
        "Emergency": 40,
        "ICU": 30,
        "Pediatrics": 15,
    }
    scenarios = ScenarioGenerator.generate_scenarios_from_forecast(base_demands, 10.0)
    stoch = StochasticResourceOptimizer()
    t0 = time.perf_counter()
    res = stoch.optimize_stochastic(
        scenarios=scenarios,
        available_capacities=capacities,
        total_regular_nurses=85,
    )
    elapsed = time.perf_counter() - t0
    passed = elapsed < OPT_BUDGET_SECONDS and str(res.get("status", "")).upper() in ("OPTIMAL", "FEASIBLE")
    return {
        "name": "200-bed Two-Stage Stochastic MILP",
        "elapsed_seconds": round(elapsed, 4),
        "threshold_seconds": OPT_BUDGET_SECONDS,
        "passed": passed,
        "details": f"status={res.get('status')}, scenarios={len(scenarios)}",
    }


def _benchmark_200_bed_time_indexed() -> Dict[str, Any]:
    opt = ResourceOptimizer()
    period_demand = {
        "General_Medical": 90,
        "Surgery_PostOp": 45,
        "Emergency_Trauma": 35,
        "ICU_Critical": 30,
    }
    period_cap = {
        "Internal Medicine": 95,
        "Surgery": 50,
        "Emergency": 45,
        "ICU": 35,
        "Pediatrics": 15,
    }
    t0 = time.perf_counter()
    res = opt.optimize_time_indexed(
        demands_per_period=[dict(period_demand) for _ in range(3)],
        capacities_per_period=[dict(period_cap) for _ in range(3)],
        allow_float_pool=True,
        stay_retention_rate=0.25,
    )
    elapsed = time.perf_counter() - t0
    passed = elapsed < OPT_BUDGET_SECONDS and str(res.get("status", "")).upper() in ("OPTIMAL", "FEASIBLE")
    return {
        "name": "200-bed 3-Shift Time-Indexed MILP",
        "elapsed_seconds": round(elapsed, 4),
        "threshold_seconds": OPT_BUDGET_SECONDS,
        "passed": passed,
        "details": f"status={res.get('status')}, horizon_allocated={res.get('total_horizon_allocated')}",
    }


def _benchmark_7day_nurse_roster() -> Dict[str, Any]:
    roster_opt = NurseRosterOptimizer(time_limit_seconds=8.0, num_workers=4)
    t0 = time.perf_counter()
    res = roster_opt.solve(
        staff_counts={"ICU": 24, "Emergency": 18, "General Ward": 32},
        float_nurses=6,
        num_days=7,
        use_db_staff=False,
    )
    elapsed = time.perf_counter() - t0
    audit = res.get("audit", {})
    passed = (
        elapsed < OPT_BUDGET_SECONDS
        and str(res.get("status", "")).upper() in ("OPTIMAL", "FEASIBLE")
        and int(audit.get("labor_rule_violations", 1)) == 0
    )
    return {
        "name": "7-Day Nurse Roster (OR-Tools CP-SAT)",
        "elapsed_seconds": round(elapsed, 4),
        "threshold_seconds": OPT_BUDGET_SECONDS,
        "passed": passed,
        "details": f"status={res.get('status')}, labor_violations={audit.get('labor_rule_violations', 0)}, ratio_shortfalls={audit.get('ratio_shortfall_slots', 0)}",
    }


def _benchmark_dashboard_refresh(include_ui: bool = True) -> List[Dict[str, Any]]:
    import db.database

    conn = get_sqlite_conn()
    admin_row = conn.execute(
        "SELECT id, username, full_name, role, department FROM users WHERE role='ADMIN' LIMIT 1"
    ).fetchone()
    conn.close()
    if admin_row is None:
        db.database.init_db()
        conn = get_sqlite_conn()
        admin_row = conn.execute(
            "SELECT id, username, full_name, role, department FROM users WHERE role='ADMIN' LIMIT 1"
        ).fetchone()
        conn.close()

    admin_dict = dict(admin_row) if admin_row is not None else {"username": "admin", "role": "ADMIN"}
    token = create_server_session(admin_dict["username"])
    session_user = dict(admin_dict)
    session_user["session_token"] = token
    session_user["_session_sig"] = _compute_session_binding(
        token, admin_dict["username"], admin_dict["role"]
    )

    results: List[Dict[str, Any]] = []
    try:
        t0 = time.perf_counter()
        svc = DashboardSummarizerService()
        metrics = svc.gather_dashboard_metrics()
        bed_metrics = get_live_bed_metrics()
        board = get_bed_board_data(actor_user=session_user)
        data_elapsed = time.perf_counter() - t0
        results.append({
            "name": "Dashboard Data & Bed Board Refresh",
            "elapsed_seconds": round(data_elapsed, 4),
            "threshold_seconds": DASHBOARD_BUDGET_SECONDS,
            "passed": data_elapsed < DASHBOARD_BUDGET_SECONDS and bool(metrics) and bool(bed_metrics) and isinstance(board, list) and len(board) > 0,
            "details": f"total_beds={bed_metrics.get('general_total', 0) + bed_metrics.get('icu_total', 0)}, board_entries={len(board)}",
        })

        if include_ui:
            from streamlit.testing.v1 import AppTest

            t0 = time.perf_counter()
            at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=20)
            at.session_state["authenticated_user"] = dict(session_user)
            at.session_state["current_page"] = "Dashboard"
            at.run()
            cold_elapsed = time.perf_counter() - t0
            cold_exc = list(at.exception)

            t0 = time.perf_counter()
            at.run()
            warm_elapsed = time.perf_counter() - t0
            warm_exc = list(at.exception)

            results.append({
                "name": "Dashboard UI Cold Render (Streamlit AppTest)",
                "elapsed_seconds": round(cold_elapsed, 4),
                "threshold_seconds": DASHBOARD_BUDGET_SECONDS,
                "passed": cold_elapsed < DASHBOARD_BUDGET_SECONDS and not cold_exc,
                "details": f"exceptions={len(cold_exc)}",
            })
            results.append({
                "name": "Dashboard UI Warm Refresh (Streamlit AppTest)",
                "elapsed_seconds": round(warm_elapsed, 4),
                "threshold_seconds": DASHBOARD_BUDGET_SECONDS,
                "passed": warm_elapsed < DASHBOARD_BUDGET_SECONDS and not warm_exc,
                "details": f"exceptions={len(warm_exc)}",
            })

            # Multi-view navigation latency across standard operational views (<3s) and solver view (<10s cold, <3s warm)
            std_pages = ["Resource Management", "Demand Forecasting"]
            view_timings: List[str] = []
            std_ok = True
            std_max_s = 0.0
            t_views_start = time.perf_counter()
            for page_name in std_pages:
                vt0 = time.perf_counter()
                at.session_state["current_page"] = page_name
                at.run()
                velapsed = time.perf_counter() - vt0
                std_max_s = max(std_max_s, velapsed)
                vexc = list(at.exception)
                view_timings.append(f"{page_name}={velapsed:.2f}s(exc={len(vexc)})")
                if vexc or velapsed >= DASHBOARD_BUDGET_SECONDS:
                    std_ok = False
            views_total = time.perf_counter() - t_views_start
            results.append({
                "name": "Multi-View Operational UI Latency (ResMgmt/Forecast max page)",
                "elapsed_seconds": round(std_max_s, 4),
                "threshold_seconds": DASHBOARD_BUDGET_SECONDS,
                "passed": std_ok,
                "details": f"total={views_total:.2f}s; " + ", ".join(view_timings),
            })

            ot0 = time.perf_counter()
            at.session_state["current_page"] = "Optimization"
            at.run()
            opt_cold_s = time.perf_counter() - ot0
            opt_cold_exc = list(at.exception)

            ow0 = time.perf_counter()
            at.run()
            opt_warm_s = time.perf_counter() - ow0
            opt_warm_exc = list(at.exception)
            results.append({
                "name": "Optimization View UI (Cold Solve <10s & Warm Refresh <3s)",
                "elapsed_seconds": round(opt_warm_s, 4),
                "threshold_seconds": DASHBOARD_BUDGET_SECONDS,
                "passed": (
                    opt_cold_s < OPT_BUDGET_SECONDS
                    and opt_warm_s < DASHBOARD_BUDGET_SECONDS
                    and not opt_cold_exc
                    and not opt_warm_exc
                ),
                "details": f"cold={opt_cold_s:.2f}s(exc={len(opt_cold_exc)}), warm={opt_warm_s:.2f}s(exc={len(opt_warm_exc)})",
            })

        # Concurrent simulated users (8 threads querying KPI metrics, bed board, and summarizer)
        def _sim_user_request(_idx: int) -> bool:
            m_ok = bool(get_live_bed_metrics())
            b_ok = len(get_bed_board_data(actor_user=session_user)) > 0
            s_ok = bool(DashboardSummarizerService().gather_dashboard_metrics())
            return m_ok and b_ok and s_ok

        ct0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            user_outcomes = list(pool.map(_sim_user_request, range(8)))
        conc_elapsed = time.perf_counter() - ct0
        results.append({
            "name": "Concurrent Users (8 simultaneous telemetry/board/summary)",
            "elapsed_seconds": round(conc_elapsed, 4),
            "threshold_seconds": DASHBOARD_BUDGET_SECONDS,
            "passed": conc_elapsed < DASHBOARD_BUDGET_SECONDS and all(user_outcomes),
            "details": f"ok={sum(1 for u in user_outcomes if u)}/8",
        })
    finally:
        revoke_server_session(token)

    return results


def run_benchmarks(include_ui: bool = True) -> Dict[str, Any]:
    checks = [
        _benchmark_200_bed_milp(),
        _benchmark_200_bed_stochastic(),
        _benchmark_200_bed_time_indexed(),
        _benchmark_7day_nurse_roster(),
        *_benchmark_dashboard_refresh(include_ui=include_ui),
    ]
    all_passed = all(c["passed"] for c in checks)
    return {
        "overall_passed": all_passed,
        "optimization_budget_seconds": OPT_BUDGET_SECONDS,
        "dashboard_budget_seconds": DASHBOARD_BUDGET_SECONDS,
        "checks": checks,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run VitalOptima NFR performance benchmarks.")
    parser.add_argument("--json", action="store_true", help="Print JSON report")
    parser.add_argument("--skip-ui", action="store_true", help="Skip Streamlit AppTest UI render benchmark")
    args = parser.parse_args()

    report = run_benchmarks(include_ui=not args.skip_ui)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("=== VitalOptima NFR Performance Benchmark ===")
        for item in report["checks"]:
            tag = "PASS" if item["passed"] else "FAIL"
            print(
                f"[{tag}] {item['name']}: {item['elapsed_seconds']:.4f}s "
                f"(limit < {item['threshold_seconds']:.1f}s) | {item['details']}"
            )
        print(f"Overall NFR Performance Status: {'PASS' if report['overall_passed'] else 'FAIL'}")

    sys.exit(0 if report["overall_passed"] else 1)


if __name__ == "__main__":
    main()
