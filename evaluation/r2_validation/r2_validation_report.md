# R2 Forecast Validation Report (Public Dataset)

- **Generated:** 2026-12-18 17:10:44 UTC
- **Dataset:** NHS Emergency Department Daily Reattendances (HPDM097) (`ed_reattends_day.csv`)
- **Source:** University of Exeter — Health Data Science & Operational Research (Prof. Thomas Monks)
- **URL:** https://raw.githubusercontent.com/health-data-science-OR/hpdm097-datasets/master/ed_reattends_day.csv
- **SHA-256:** `6ce9f240fdd7de6628aa2e186050215d5b6855409aa9f7e8183deed9233a2f10`
- **Period:** 2014-05-01 to 2018-06-30 (1522 prepared rows; mean 205.2/day, std 28.54)
- **Split:** Chronological 70% Train / 15% Calibration / 15% Untouched Test (no shuffling) (Train 1065, Cal 228, Test 229)
- **Selected Model:** **Ridge Regression** (Lowest MAE on calibration split (zero test-set peeking))

## 1. Test-Set Model Comparison (Target: Daily MAPE <= 15%)

| Model | Daily MAPE (%) | Median APE (%) | MAE | RMSE | WAPE (%) | R² | Bias | <= 15% |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| Ridge Regression | 10.07% | 8.16% | 18.02 | 23.06 | 9.51% | 0.358 | +4.59 | PASS |
| Random Forest | 10.10% | 8.13% | 18.09 | 22.73 | 9.55% | 0.376 | +4.45 | PASS |
| HistGradientBoosting (LightGBM-style) | 10.34% | 8.28% | 18.57 | 23.44 | 9.80% | 0.337 | +5.42 | PASS |
| 4-Wk Same-Weekday | 11.29% | 8.77% | 20.73 | 26.75 | 10.94% | 0.136 | -1.51 | PASS |
| Persistence (t-1) | 12.38% | 10.47% | 23.09 | 28.98 | 12.19% | -0.014 | -0.07 | PASS |
| Seasonal Naive (t-7) | 13.03% | 10.16% | 24.23 | 31.03 | 12.79% | -0.163 | -0.83 | PASS |

## 2. Prediction Interval Coverage (Nominal 90%, Untouched Test Set)

| Method | Observed Coverage (%) | Gap vs 90% | Mean Width | Interval Score | Hits/Total | ~90% |
| :--- | ---: | ---: | ---: | ---: | :---: | :---: |
| Static Split Conformal | 86.5% | -3.5 pp | 66.00 | 101.38 | 198/229 | PASS |
| Conformalized Quantile Regression (CQR) | 86.5% | -3.5 pp | 72.43 | 98.81 | 198/229 | PASS |
| Rolling-Window Conformal (W=60) | 90.0% | -0.0 pp | 78.23 | 104.55 | 206/229 | PASS |
| Adaptive Conformal Inference (ACI) | 90.4% | +0.4 pp | 79.01 | 106.00 | 207/229 | PASS |

## 3. Rolling-Origin Cross-Validation Summary

5-fold expanding-window CV (horizon = 28 days):

| Model | Mean MAPE (%) | Std MAPE (%) | Mean MAE | Mean RMSE | Mean WAPE (%) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Random Forest | 9.50% | 2.10% | 18.82 | 23.66 | 9.30% |
| Ridge Regression | 9.61% | 2.48% | 18.74 | 23.25 | 9.32% |
| HistGradientBoosting (LightGBM-style) | 9.97% | 2.14% | 19.79 | 25.03 | 9.77% |
| 4-Wk Same-Weekday | 10.31% | 2.25% | 20.31 | 25.33 | 10.04% |
| Seasonal Naive (t-7) | 12.03% | 2.48% | 23.94 | 30.35 | 11.81% |
| Persistence (t-1) | 12.72% | 2.07% | 25.24 | 31.40 | 12.45% |

## 4. Internal VitalOptima Census Dataset Cross-Check

- **Selected Model:** Ridge Regression
- **Daily MAPE:** 7.66% (PASS)
- **Static Split Conformal 90% Coverage:** 84.6%
- **Adaptive Conformal (ACI) 90% Coverage:** 88.5%
