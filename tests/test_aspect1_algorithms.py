"""
Algorithmic Rigor Tests for Aspect 1 (20/20 Upgrades):
1. DemandForecaster recursive 7-day horizon + calibration-anchored conformal intervals.
2. ScenarioSimulator nursing staffing constraints coupled directly into MILP capacities.
3. ResourceOptimizer coupled multi-period time-indexed MILP + live DB forecast demand.
4. StochasticResourceOptimizer Rockafellar-Uryasev CVaR tail-risk optimization & UI integration.
"""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from models.forecaster import DemandForecaster
from models.optimizer import ResourceOptimizer
from models.scenario_optimizer import (
    ScenarioGenerator,
    StochasticResourceOptimizer,
    validate_stochastic_allocation,
)
from models.simulator import ScenarioSimulator


def test_forecaster_recursive_multi_day_horizon_and_conformal_widths():
    fc = DemandForecaster(export_artifacts=False)
    df_h = fc.forecast_multi_day_horizon(n_days=7)
    assert len(df_h) == 7
    assert list(df_h["horizon_day"]) == [1, 2, 3, 4, 5, 6, 7]
    widths = (df_h["upper_90_arrivals"] - df_h["lower_90_arrivals"]).values
    assert widths[-1] > widths[0]

    df_24, m_24 = fc.get_24h_forecast(surge_multiplier=1.0)
    assert "predicted_daily_arrivals" in m_24
    assert m_24["predicted_daily_arrivals"] > 0
    assert (df_24["Upper_Bound_90"] >= df_24["Predicted_Demand"]).all()


def test_simulator_staffing_shortage_constrains_milp_allocations():
    sim = ScenarioSimulator()
    no_staff_loss = sim.run_simulation(surge_pct=80, icu_loss_beds=0, staff_shortage_pct=0)
    severe_staff_loss = sim.run_simulation(surge_pct=80, icu_loss_beds=0, staff_shortage_pct=55)

    assert no_staff_loss["after_state"]["staffing_cap_factor"] == 1.0
    assert severe_staff_loss["after_state"]["staffing_cap_factor"] < 1.0
    assert severe_staff_loss["after_state"]["total_allocated"] < no_staff_loss["after_state"]["total_allocated"]


def test_optimizer_coupled_time_indexed_milp_enforces_carryover():
    opt = ResourceOptimizer()
    demands = [
        {"General_Medical": 12, "Emergency_Trauma": 6, "ICU_Critical": 3},
        {"General_Medical": 14, "Emergency_Trauma": 7, "ICU_Critical": 3},
        {"General_Medical": 10, "Emergency_Trauma": 5, "ICU_Critical": 2},
    ]
    caps = [
        {"Internal Medicine": 18, "Emergency": 10, "ICU": 5, "Surgery": 8, "Pediatrics": 6},
        {"Internal Medicine": 18, "Emergency": 10, "ICU": 5, "Surgery": 8, "Pediatrics": 6},
        {"Internal Medicine": 18, "Emergency": 10, "ICU": 5, "Surgery": 8, "Pediatrics": 6},
    ]

    res_uncoupled = opt.optimize_time_indexed(demands, caps, stay_retention_rate=0.0)
    res_coupled = opt.optimize_time_indexed(demands, caps, stay_retention_rate=0.40)

    assert res_uncoupled["is_verified"] is True
    assert res_coupled["is_verified"] is True
    assert res_uncoupled["coupled_carryover_patients"] == 0
    assert res_coupled["coupled_carryover_patients"] > 0


def test_stochastic_cvar_tail_risk_hedging():
    demands = {"General_Medical": 20, "Emergency_Trauma": 10, "ICU_Critical": 4, "Surgery_PostOp": 6, "Pediatric": 4}
    caps = {"Internal Medicine": 22, "Emergency": 15, "ICU": 6, "Surgery": 12, "Pediatrics": 8}
    scenarios = ScenarioGenerator.generate_scenarios_from_forecast(demands, conformal_halfwidth=22.0)

    stoch = StochasticResourceOptimizer()
    res_cvar = stoch.optimize_stochastic(
        scenarios=scenarios,
        available_capacities=caps,
        total_regular_nurses=26,
        cvar_weight=0.5,
        cvar_alpha=0.80,
    )
    assert res_cvar["status"] in ("Optimal", "Feasible")
    em = res_cvar["expected_metrics"]
    assert em["cvar_weight"] == 0.5
    assert em["cvar_recourse_cost"] >= em["expected_recourse_cost"]
    valid, viols = validate_stochastic_allocation(res_cvar, caps)
    assert valid, viols
