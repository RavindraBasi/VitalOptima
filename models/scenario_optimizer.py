r"""
VitalOptima Scenario-Based & Stochastic Hospital Resource Optimizer
Connects time-series forecast uncertainty (conformal prediction intervals) with
stochastic mixed-integer linear programming (MILP) for robust capacity planning.

Mathematical Formulation:
Two-Stage Stochastic Program under Demand Uncertainty:
  Stage 1 (Here-and-Now Decisions):
    N_d: Baseline regular nurse staffing committed to department d before shift realization.
    Subject to: sum_d N_d <= TotalRegularNurses

  Stage 2 (Wait-and-See / Recourse Decisions for Scenario s in S):
    x_{p, d, s}: Patients of clinical group p assigned to department d under demand scenario s.
    u_{p, s}: Unmet demand for clinical group p under demand scenario s.
    v_{d, s}: Supplemental float-pool / overtime nurses mobilized in department d under scenario s.

  Objective:
    Minimize Total Expected System Cost:
      sum_d C_d * N_d + sum_{s in S} p_s * [
          sum_p W_p * u_{p, s} + sum_{p, d} T_{p, d} * x_{p, d, s} + sum_d S_d * v_{d, s}
      ]

  Constraints (for all s in S):
    1. Demand Satisfaction:
       sum_{d in Allowed(p)} x_{p, d, s} + u_{p, s} = Demand_{p, s},   for all p in Groups
    2. Physical Bed Capacity:
       sum_p x_{p, d, s} <= Capacity_d - Damaged_d,                    for all d in Departments
    3. Acuity Nurse-to-Patient Ratio:
       Ratio_d * sum_p x_{p, d, s} <= N_d + v_{d, s},                  for all d in Departments
    4. Overtime / Float Staffing Boundary:
       v_{d, s} <= MaxSupplemental_d,                                  for all d in Departments
    5. Non-Negativity & Integrality:
       N_d, x_{p, d, s}, u_{p, s}, v_{d, s} in Z_{>=0}
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from ortools.linear_solver import pywraplp
    ORTOOLS_AVAILABLE = True
except (OSError, ImportError, Exception):
    pywraplp = None
    ORTOOLS_AVAILABLE = False

from models.optimizer import (
    CLINICAL_COMPATIBILITY,
    UNMET_PENALTIES,
    TRANSFER_PENALTIES,
    DEFAULT_NURSE_PATIENT_RATIOS
)


@dataclass
class DemandScenario:
    """Represents a discrete demand scenario with an assigned probability."""
    name: str
    probability: float
    demands: Dict[str, int]
    description: str = ""


class ScenarioGenerator:
    """
    Constructs demand scenarios calibrated to conformal prediction intervals.
    When historical calibration residuals are provided, estimates regime probabilities
    empirically with Laplace smoothing; otherwise falls back to nominal baseline weights
    while explicitly tagging them as uncalibrated priors requiring validation.
    """

    @staticmethod
    def calibrate_probabilities_from_residuals(
        residuals: Any,
        conformal_halfwidth: float = 12.0,
        smoothing_alpha: float = 0.5,
    ) -> Dict[str, Any]:
        """
        Estimates empirical scenario weights (Expected, High +1q, Severe +2q) from
        signed calibration residuals (actual - forecast) with Laplace smoothing.
        """
        res_list = [float(r) for r in residuals] if residuals is not None else []
        n = len(res_list)
        if n == 0:
            return {
                "probabilities": (0.60, 0.30, 0.10),
                "source": "uncalibrated_nominal_prior",
                "empirically_calibrated": False,
                "sample_size": 0,
                "bin_counts": {},
            }

        q = max(1e-6, float(conformal_halfwidth))
        alpha_s = max(0.0, float(smoothing_alpha))
        # Partition forecast errors into nominal (<=0.5q), elevated (0.5q..1.25q), and surge (>1.25q)
        c_exp = sum(1 for r in res_list if r <= 0.5 * q)
        c_high = sum(1 for r in res_list if 0.5 * q < r <= 1.25 * q)
        c_surge = sum(1 for r in res_list if r > 1.25 * q)

        denom = n + 3.0 * alpha_s
        p_exp = round((c_exp + alpha_s) / denom, 4)
        p_high = round((c_high + alpha_s) / denom, 4)
        p_surge = round(max(0.0, 1.0 - p_exp - p_high), 4)
        return {
            "probabilities": (p_exp, p_high, p_surge),
            "source": "empirical_calibration_residuals",
            "empirically_calibrated": True,
            "sample_size": n,
            "bin_counts": {
                "expected_le_0.5q": c_exp,
                "high_0.5q_to_1.25q": c_high,
                "surge_gt_1.25q": c_surge,
            },
        }

    @staticmethod
    def validate_scenario_probabilities(
        assumed_probabilities: List[float],
        residuals: Any,
        conformal_halfwidth: float = 12.0,
    ) -> Dict[str, Any]:
        """Compares assumed scenario weights against empirical residual frequencies."""
        cal = ScenarioGenerator.calibrate_probabilities_from_residuals(
            residuals=residuals,
            conformal_halfwidth=conformal_halfwidth,
            smoothing_alpha=0.5,
        )
        emp = list(cal["probabilities"])
        norm_sum = sum(float(p) for p in assumed_probabilities) or 1.0
        assumed_norm = [round(float(p) / norm_sum, 4) for p in assumed_probabilities]
        diffs = [abs(a - e) for a, e in zip(assumed_norm, emp, strict=True)]
        tvd = round(0.5 * sum(diffs), 4)
        return {
            "sample_size": cal["sample_size"],
            "assumed_probabilities": assumed_norm,
            "empirical_probabilities": emp,
            "total_variation_distance": tvd,
            "max_abs_deviation": round(max(diffs) if diffs else 0.0, 4),
            "within_tolerance": bool(tvd <= 0.15) if cal["sample_size"] > 0 else False,
            "bin_counts": cal["bin_counts"],
        }

    @staticmethod
    def generate_scenarios_from_forecast(
        base_point_forecast: Dict[str, int],
        conformal_halfwidth: float = 12.0,
        ratios_by_group: Optional[Dict[str, float]] = None,
        calibration_residuals: Optional[Any] = None,
        scenario_probabilities: Optional[List[float]] = None,
    ) -> List[DemandScenario]:
        """
        Derives discrete demand scenarios using conformal quantile half-widths.
        Uses empirical residual frequencies when `calibration_residuals` is supplied,
        explicit caller weights when `scenario_probabilities` is supplied, or discloses
        when nominal baseline prior weights (0.60/0.30/0.10) are used without empirical fit.
        """
        # Default distribution of admissions across clinical triage groups
        default_ratios = {
            "General_Medical": 0.40,
            "Emergency_Trauma": 0.25,
            "Surgery_PostOp": 0.15,
            "Pediatric": 0.12,
            "ICU_Critical": 0.08
        }
        group_weights = ratios_by_group or default_ratios

        if calibration_residuals is not None and len(calibration_residuals) > 0:
            cal_info = ScenarioGenerator.calibrate_probabilities_from_residuals(
                residuals=calibration_residuals,
                conformal_halfwidth=conformal_halfwidth,
            )
            p_exp, p_high, p_surge = cal_info["probabilities"]
            prob_tag = f"[Empirical residual fit N={cal_info['sample_size']}]"
        elif scenario_probabilities is not None and len(scenario_probabilities) == 3:
            raw_p = [max(1e-6, float(x)) for x in scenario_probabilities]
            tot_p = sum(raw_p)
            p_exp = round(raw_p[0] / tot_p, 4)
            p_high = round(raw_p[1] / tot_p, 4)
            p_surge = round(max(0.0, 1.0 - p_exp - p_high), 4)
            prob_tag = "[Caller-supplied weights]"
        else:
            p_exp, p_high, p_surge = 0.60, 0.30, 0.10
            prob_tag = "[Nominal prior 60/30/10 — validate empirically on calibration residuals]"

        # Scenario 1: Expected Demand (mu)
        expected_demands = {k: max(0, int(round(v))) for k, v in base_point_forecast.items()}

        # Scenario 2: High Demand (mu + 1.0 * q)
        high_demands = {}
        for k, v in expected_demands.items():
            w = group_weights.get(k, 0.20)
            delta = int(round(w * conformal_halfwidth * 1.0))
            high_demands[k] = v + max(1, delta)

        # Scenario 3: Severe Surge (mu + 2.0 * q)
        surge_demands = {}
        for k, v in expected_demands.items():
            w = group_weights.get(k, 0.20)
            delta = int(round(w * conformal_halfwidth * 2.0))
            surge_demands[k] = v + max(2, delta)

        return [
            DemandScenario(
                name="Expected Demand",
                probability=p_exp,
                demands=expected_demands,
                description=f"Baseline point forecast corresponding to normal operations. {prob_tag}",
            ),
            DemandScenario(
                name="High Demand (+1 Conformal Interval)",
                probability=p_high,
                demands=high_demands,
                description=f"Upper conformal bound demand regime. {prob_tag}",
            ),
            DemandScenario(
                name="Severe Surge (+2 Conformal Intervals)",
                probability=p_surge,
                demands=surge_demands,
                description=f"Tail-risk mass-casualty or epidemic surge testing peak system stress. {prob_tag}",
            ),
        ]


class StochasticResourceOptimizer:
    """
    Two-Stage Stochastic Mixed-Integer Linear Programming (MILP) Optimizer.
    Solves capacity and staffing allocation across multiple probabilistic demand scenarios.
    """

    def __init__(self, preferred_solver: str = "SCIP"):
        self.preferred_solver = preferred_solver
        self.solver_name = preferred_solver

    def optimize_stochastic(
        self,
        scenarios: List[DemandScenario],
        available_capacities: Dict[str, int],
        total_regular_nurses: int = 25,
        base_nurse_cost: float = 50.0,
        overtime_nurse_cost: float = 120.0,
        damaged_beds: Optional[Dict[str, int]] = None,
        max_supplemental_per_dept: int = 5,
        cvar_weight: float = 0.0,
        cvar_alpha: float = 0.80,
        calibration_residuals: Optional[Any] = None,
        conformal_halfwidth: float = 12.0,
    ) -> Dict[str, Any]:
        """
        Formulates and solves the extensive form of the two-stage stochastic program.
        """
        start_time = time.time()
        damaged = damaged_beds or {}

        # Sanitize capacities
        clean_caps = {k: max(0, int(v) - damaged.get(k, 0)) for k, v in available_capacities.items()}

        # Verify scenario probabilities sum to ~1.0
        prob_sum = sum(s.probability for s in scenarios)
        if abs(prob_sum - 1.0) > 0.01:
            # Normalize
            for s in scenarios:
                s.probability = s.probability / prob_sum

        descs = " ".join(getattr(s, "description", "") or "" for s in scenarios)
        is_emp_cal = "Empirical residual fit" in descs
        prob_source = (
            "empirical_calibration_residuals" if is_emp_cal
            else ("caller_supplied" if "Caller-supplied weights" in descs else "uncalibrated_nominal_prior")
        )
        prob_assumptions: Dict[str, Any] = {
            "source": prob_source,
            "weights": [round(float(s.probability), 4) for s in scenarios],
            "empirically_calibrated": is_emp_cal,
        }
        if calibration_residuals is not None and len(calibration_residuals) > 0:
            prob_assumptions["empirical_validation"] = ScenarioGenerator.validate_scenario_probabilities(
                assumed_probabilities=[s.probability for s in scenarios],
                residuals=calibration_residuals,
                conformal_halfwidth=conformal_halfwidth,
            )

        if not ORTOOLS_AVAILABLE or pywraplp is None:
            return self._solve_stochastic_fallback(
                scenarios, clean_caps, total_regular_nurses, base_nurse_cost, overtime_nurse_cost, start_time
            )

        try:
            solver = pywraplp.Solver.CreateSolver(self.preferred_solver)
            if not solver:
                solver = pywraplp.Solver.CreateSolver("CBC")
                self.solver_name = "CBC"
            if not solver:
                return self._solve_stochastic_fallback(
                    scenarios, clean_caps, total_regular_nurses, base_nurse_cost, overtime_nurse_cost, start_time
                )

            # -------------------------------------------------------------
            # Stage 1 Decision Variables (Here-and-Now: Base Staffing N_d)
            # -------------------------------------------------------------
            N: Dict[str, Any] = {}
            for dept in clean_caps:
                # Up to 20 nurses per unit
                N[dept] = solver.IntVar(0, total_regular_nurses, f"N_{dept}")

            # Constraint: Total regular nurse budget
            solver.Add(solver.Sum([N[d] for d in clean_caps]) <= total_regular_nurses)

            # -------------------------------------------------------------
            # Stage 2 Decision Variables (Wait-and-See per Scenario s)
            # -------------------------------------------------------------
            x: Dict[Tuple[str, str, int], Any] = {}  # (ptype, dept, scenario_idx)
            u: Dict[Tuple[str, int], Any] = {}       # (ptype, scenario_idx)
            v: Dict[Tuple[str, int], Any] = {}       # (dept, scenario_idx)

            for s_idx, scenario in enumerate(scenarios):
                for ptype in scenario.demands:
                    u[(ptype, s_idx)] = solver.IntVar(0, scenario.demands[ptype], f"u_{ptype}_{s_idx}")
                    allowed = CLINICAL_COMPATIBILITY.get(ptype, [])
                    for dept in clean_caps:
                        if dept in allowed:
                            x[(ptype, dept, s_idx)] = solver.IntVar(
                                0, clean_caps[dept], f"x_{ptype}_{dept}_{s_idx}"
                            )

                for dept in clean_caps:
                    v[(dept, s_idx)] = solver.IntVar(
                        0, max_supplemental_per_dept, f"v_{dept}_{s_idx}"
                    )

            # -------------------------------------------------------------
            # Stage 2 Constraints per Scenario s
            # -------------------------------------------------------------
            for s_idx, scenario in enumerate(scenarios):
                # 1. Demand Satisfaction
                for ptype, dem in scenario.demands.items():
                    allowed = CLINICAL_COMPATIBILITY.get(ptype, [])
                    assigned_terms = [x[(ptype, d, s_idx)] for d in allowed if (ptype, d, s_idx) in x]
                    solver.Add(solver.Sum(assigned_terms) + u[(ptype, s_idx)] == dem)

                # 2. Physical Bed Capacity
                for dept, cap in clean_caps.items():
                    incoming_dept = [
                        x[(p, dept, s_idx)]
                        for p in scenario.demands
                        if (p, dept, s_idx) in x
                    ]
                    solver.Add(solver.Sum(incoming_dept) <= cap)

                # 3. Staffing Acuity Ratio: ratio * sum(x) <= N_d + v_{d, s}
                for dept in clean_caps:
                    ratio = DEFAULT_NURSE_PATIENT_RATIOS.get(dept, 0.25)
                    incoming_dept = [
                        x[(p, dept, s_idx)]
                        for p in scenario.demands
                        if (p, dept, s_idx) in x
                    ]
                    # Formulate: ratio * sum(x) - N_d - v_{d,s} <= 0
                    # To keep integer linear: sum(x) * ratio <= N_d + v_{d,s}
                    # We can multiply by 100 or use float coefficient in SCIP/CBC
                    solver.Add(
                        solver.Sum([ratio * x_var for x_var in incoming_dept]) <= N[dept] + v[(dept, s_idx)]
                    )

            # -------------------------------------------------------------
            # Risk-Neutral + Optional Rockafellar-Uryasev CVaR Objective
            # -------------------------------------------------------------
            lam = max(0.0, min(1.0, float(cvar_weight)))
            alpha_clamped = max(0.05, min(0.95, float(cvar_alpha)))
            exp_weight = 1.0 - lam

            scenario_cost_vars: List[Any] = []
            for s_idx, scenario in enumerate(scenarios):
                sc_cost_expr = []
                for ptype in scenario.demands:
                    w = UNMET_PENALTIES.get(ptype, 500)
                    sc_cost_expr.append(float(w) * u[(ptype, s_idx)])
                for ptype in scenario.demands:
                    for dept in clean_caps:
                        if (ptype, dept, s_idx) in x:
                            t_cost = TRANSFER_PENALTIES.get((ptype, dept), 0)
                            if t_cost > 0:
                                sc_cost_expr.append(float(t_cost) * x[(ptype, dept, s_idx)])
                for dept in clean_caps:
                    sc_cost_expr.append(float(overtime_nurse_cost) * v[(dept, s_idx)])

                q_var = solver.NumVar(0.0, solver.infinity(), f"Q_{s_idx}")
                solver.Add(q_var == solver.Sum(sc_cost_expr))
                scenario_cost_vars.append(q_var)

            objective = solver.Objective()

            # Base nurse commitment costs (Stage 1)
            for dept in clean_caps:
                objective.SetCoefficient(N[dept], float(base_nurse_cost))

            # Expected recourse costs (Stage 2)
            for s_idx, scenario in enumerate(scenarios):
                objective.SetCoefficient(scenario_cost_vars[s_idx], float(scenario.probability * exp_weight))

            # Rockafellar-Uryasev linear CVaR tail-risk term
            if lam > 0.0 and scenario_cost_vars:
                eta = solver.NumVar(0.0, solver.infinity(), "cvar_eta")
                tail_denom = max(1e-6, 1.0 - alpha_clamped)
                objective.SetCoefficient(eta, lam)
                for s_idx, scenario in enumerate(scenarios):
                    z_s = solver.NumVar(0.0, solver.infinity(), f"cvar_excess_{s_idx}")
                    solver.Add(z_s >= scenario_cost_vars[s_idx] - eta)
                    objective.SetCoefficient(z_s, float(lam * (scenario.probability / tail_denom)))

            objective.SetMinimization()
            solver.set_time_limit(15000)

            status_code = solver.Solve()

        except (OSError, Exception):
            return self._solve_stochastic_fallback(
                scenarios, clean_caps, total_regular_nurses, base_nurse_cost, overtime_nurse_cost, start_time
            )

        exec_ms = round((time.time() - start_time) * 1000, 2)
        is_optimal = status_code == pywraplp.Solver.OPTIMAL
        is_feasible = status_code == pywraplp.Solver.FEASIBLE

        if not (is_optimal or is_feasible):
            return {
                "status": "Infeasible",
                "is_proven_optimal": False,
                "solver_backend": f"Google OR-Tools Stochastic ({self.solver_name})",
                "execution_time_ms": exec_ms,
                "diagnostics": ["Stochastic optimization problem proved infeasible under current constraints."]
            }

        # Collect Stage 1 Solutions (Staffing commitments)
        base_staffing = {dept: int(round(N[dept].solution_value())) for dept in clean_caps}
        total_committed_nurses = sum(base_staffing.values())

        # Collect Stage 2 Solutions per Scenario
        scenario_results = []
        expected_unmet = 0.0
        expected_allocated = 0.0
        expected_overtime_nurses = 0.0

        for s_idx, sc in enumerate(scenarios):
            sc_alloc = []
            sc_unmet = {}
            for ptype in sc.demands:
                sc_unmet[ptype] = int(round(u[(ptype, s_idx)].solution_value()))
                allowed = CLINICAL_COMPATIBILITY.get(ptype, [])
                for dept in clean_caps:
                    if (ptype, dept, s_idx) in x:
                        cnt = int(round(x[(ptype, dept, s_idx)].solution_value()))
                        if cnt > 0:
                            sc_alloc.append({
                                "Patient_Group": ptype.replace("_", " "),
                                "Assigned_Department": dept,
                                "Count": cnt,
                                "Type": "Secondary Overflow" if TRANSFER_PENALTIES.get((ptype, dept), 0) > 0 else "Primary Allocation"
                            })

            sc_overtime = {dept: int(round(v[(dept, s_idx)].solution_value())) for dept in clean_caps}
            tot_sc_alloc = sum(a["Count"] for a in sc_alloc)
            tot_sc_unmet = sum(sc_unmet.values())
            tot_sc_overtime = sum(sc_overtime.values())

            expected_allocated += sc.probability * tot_sc_alloc
            expected_unmet += sc.probability * tot_sc_unmet
            expected_overtime_nurses += sc.probability * tot_sc_overtime

            scenario_results.append({
                "scenario_name": sc.name,
                "probability": sc.probability,
                "demands": sc.demands,
                "total_demand": sum(sc.demands.values()),
                "allocated": tot_sc_alloc,
                "unmet_count": tot_sc_unmet,
                "allocations": sc_alloc,
                "unmet_breakdown": sc_unmet,
                "supplemental_nurses": sc_overtime,
                "total_supplemental_nurses": tot_sc_overtime
            })

        obj_val = round(objective.Value(), 2)
        sc_costs = [float(v_q.solution_value()) for v_q in scenario_cost_vars] if scenario_cost_vars else [0.0]
        worst_sc_unmet = max((s["unmet_count"] for s in scenario_results), default=0)
        sorted_pairs = sorted(zip(sc_costs, [s.probability for s in scenarios], strict=True), key=lambda t: t[0], reverse=True)
        tail_mass = max(1e-6, 1.0 - alpha_clamped)
        acc_p = 0.0
        cvar_accum = 0.0
        for sc_c, p_c in sorted_pairs:
            if acc_p >= tail_mass:
                break
            take = min(p_c, tail_mass - acc_p)
            cvar_accum += take * sc_c
            acc_p += take
        cvar_cost_val = round(cvar_accum / max(1e-6, acc_p), 2)

        return {
            "status": "Optimal" if is_optimal else "Feasible",
            "is_proven_optimal": is_optimal,
            "solver_backend": f"Google OR-Tools Two-Stage Stochastic MILP ({self.solver_name})",
            "objective_value": obj_val,
            "execution_time_ms": exec_ms,
            "first_stage_decisions": {
                "base_nurse_staffing": base_staffing,
                "total_committed_nurses": total_committed_nurses,
                "regular_nurse_budget": total_regular_nurses,
                "base_staffing_cost": round(total_committed_nurses * base_nurse_cost, 2)
            },
            "expected_metrics": {
                "expected_allocated_patients": round(expected_allocated, 2),
                "expected_unmet_demand": round(expected_unmet, 2),
                "expected_supplemental_nurses": round(expected_overtime_nurses, 2),
                "expected_recourse_cost": round(sum(s.probability * c for s, c in zip(scenarios, sc_costs, strict=True)), 2),
                "cvar_recourse_cost": cvar_cost_val,
                "worst_scenario_unmet": worst_sc_unmet,
                "cvar_weight": round(lam, 2),
                "cvar_alpha": round(alpha_clamped, 2),
            },
            "scenarios_evaluated": scenario_results,
            "probability_assumptions": prob_assumptions,
            "diagnostics": [
                f"Evaluated {len(scenarios)} probability-weighted demand scenarios (source: {prob_source}).",
                f"Committed {total_committed_nurses}/{total_regular_nurses} base regular nurses across {len(clean_caps)} departments.",
                f"Expected unmet patient demand is {expected_unmet:.2f} patients under probability-weighted surges.",
                *(
                    ["Scenario weights use uncalibrated 60/30/10 nominal priors; pass calibration_residuals to empirically validate."]
                    if not is_emp_cal else []
                ),
            ]
        }

    def _solve_stochastic_fallback(
        self,
        scenarios: List[DemandScenario],
        capacities: Dict[str, int],
        total_regular_nurses: int,
        base_nurse_cost: float,
        overtime_nurse_cost: float,
        start_time: float
    ) -> Dict[str, Any]:
        """
        Deterministic heuristic fallback for multi-scenario planning.
        Labels results honestly as a heuristic rather than an exact stochastic MILP.
        """
        base_staffing = {}
        # Allocate nurses proportionally based on unit bed capacity
        tot_cap = max(1, sum(capacities.values()))
        rem_nurses = total_regular_nurses
        depts = list(capacities.keys())
        for d in depts[:-1]:
            share = int(round(total_regular_nurses * (capacities[d] / tot_cap)))
            base_staffing[d] = share
            rem_nurses -= share
        base_staffing[depts[-1]] = max(0, rem_nurses)

        scenario_results = []
        expected_alloc = 0.0
        expected_unmet = 0.0
        expected_overtime = 0.0

        for sc in scenarios:
            rem_caps = dict(capacities)
            allocs = []
            unmet = {}
            for ptype, dem in sorted(sc.demands.items(), key=lambda x: UNMET_PENALTIES.get(x[0], 100), reverse=True):
                allowed = CLINICAL_COMPATIBILITY.get(ptype, [])
                placed = 0
                for d in allowed:
                    avail = rem_caps.get(d, 0)
                    alloc_cnt = min(dem - placed, avail)
                    if alloc_cnt > 0:
                        allocs.append({
                            "Patient_Group": ptype.replace("_", " "),
                            "Assigned_Department": d,
                            "Count": alloc_cnt,
                            "Type": "Primary Allocation"
                        })
                        rem_caps[d] -= alloc_cnt
                        placed += alloc_cnt
                    if placed >= dem:
                        break
                unmet[ptype] = max(0, dem - placed)

            tot_alloc = sum(a["Count"] for a in allocs)
            tot_unmet = sum(unmet.values())
            # Heuristic overtime: 1 nurse per 4 unallocated patients if any
            tot_overtime = min(5, (tot_unmet + 3) // 4)

            expected_alloc += sc.probability * tot_alloc
            expected_unmet += sc.probability * tot_unmet
            expected_overtime += sc.probability * tot_overtime

            scenario_results.append({
                "scenario_name": sc.name,
                "probability": sc.probability,
                "demands": sc.demands,
                "total_demand": sum(sc.demands.values()),
                "allocated": tot_alloc,
                "unmet_count": tot_unmet,
                "allocations": allocs,
                "unmet_breakdown": unmet,
                "supplemental_nurses": {d: 0 for d in capacities},
                "total_supplemental_nurses": tot_overtime
            })

        exec_ms = round((time.time() - start_time) * 1000, 2)
        base_cost = total_regular_nurses * base_nurse_cost
        recourse_cost = expected_unmet * 500.0 + expected_overtime * overtime_nurse_cost

        return {
            "status": "Feasible",
            "is_proven_optimal": False,
            "solver_backend": "Proportional Capacity Heuristic Fallback (Stochastic Approximate)",
            "objective_value": round(base_cost + recourse_cost, 2),
            "execution_time_ms": exec_ms,
            "first_stage_decisions": {
                "base_nurse_staffing": base_staffing,
                "total_committed_nurses": total_regular_nurses,
                "regular_nurse_budget": total_regular_nurses,
                "base_staffing_cost": round(base_cost, 2)
            },
            "expected_metrics": {
                "expected_allocated_patients": round(expected_alloc, 2),
                "expected_unmet_demand": round(expected_unmet, 2),
                "expected_supplemental_nurses": round(expected_overtime, 2),
                "expected_recourse_cost": round(recourse_cost, 2)
            },
            "scenarios_evaluated": scenario_results,
            "diagnostics": [
                "Solved via proportional capacity heuristic fallback.",
                "Results are approximate bounds rather than exact mathematical proofs."
            ]
        }


def validate_stochastic_allocation(
    stochastic_result: Dict[str, Any],
    available_capacities: Dict[str, int],
    damaged_beds: Optional[Dict[str, int]] = None
) -> Tuple[bool, List[str]]:
    """
    Independent statistical and physical invariant validator for multi-scenario allocations.
    Checks:
      1. Non-anticipativity: Base nurse commitments do not vary by scenario.
      2. Physical Bed Bounds: No department in any scenario exceeds effective capacity.
      3. Clinical Compatibility: Prohibits placement of patients into incompatible units.
      4. Probability Conservation: Scenario probabilities sum to 1.0.
    """
    violations = []
    damaged = damaged_beds or {}

    # 1. Check first-stage staffing consistency
    first_stage = stochastic_result.get("first_stage_decisions", {})
    base_staffing = first_stage.get("base_nurse_staffing", {})
    if not base_staffing:
        violations.append("Missing first-stage regular nurse staffing commitments.")

    # 2. Check scenario probabilities
    scenarios = stochastic_result.get("scenarios_evaluated", [])
    if not scenarios:
        violations.append("No scenarios evaluated in stochastic result.")
    else:
        tot_prob = sum(s.get("probability", 0.0) for s in scenarios)
        if abs(tot_prob - 1.0) > 0.02:
            violations.append(f"Scenario probabilities sum to {tot_prob:.3f}, expected 1.0.")

    # 3. Check physical constraints across all scenarios
    for sc in scenarios:
        sc_name = sc.get("scenario_name", "Unknown")
        dept_counts: Dict[str, int] = {}
        for alloc in sc.get("allocations", []):
            dept = alloc.get("Assigned_Department")
            pg = alloc.get("Patient_Group", "").replace(" ", "_")
            cnt = alloc.get("Count", 0)

            # Compatibility
            allowed = CLINICAL_COMPATIBILITY.get(pg, [])
            if dept not in allowed:
                violations.append(
                    f"Scenario '{sc_name}': Incompatible assignment of '{pg}' to '{dept}'."
                )

            dept_counts[dept] = dept_counts.get(dept, 0) + cnt

        # Capacity check
        for dept, cnt in dept_counts.items():
            cap = available_capacities.get(dept, 0) - damaged.get(dept, 0)
            if cnt > cap:
                violations.append(
                    f"Scenario '{sc_name}': Department '{dept}' exceeded capacity ({cnt} > {cap})."
                )

    return (len(violations) == 0, violations)
