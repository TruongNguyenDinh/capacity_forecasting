# Production forecasters: holdout evaluation

Holdout: short-horizon origins 2025-11-09 to 2026-10-16; daily origins 2025-11-09 to 2026-10-15. Not used for training, tuning or early stopping.
Metrics: `evaluation/metrics.py`. nMAE = MAE / installed capacity (3.1 MW per turbine, 49.6 MW farm). Skill = MAE improvement over persistence. MAPE is not used (unstable near zero output).

## 10 minutes (XGBoost v2 +10m step, with rated-output rule)

**Per turbine** - skill vs persistence: 1.7%

| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |
|---|---|---|---|---|---|
| model | 116 | 227 | 3.75% | -8 | 0.942 |
| persistence | 118 | 240 | 3.82% | +1 | 0.936 |

**Farm total** - skill vs persistence: 1.8%

| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |
|---|---|---|---|---|---|
| model | 1366 | 2845 | 2.75% | -133 | 0.959 |
| persistence | 1392 | 2977 | 2.81% | +12 | 0.955 |

## 1 hour (XGBoost v2, mean of 6 steps, with rated-output rule)

**Per turbine** - skill vs persistence: 3.4%

| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |
|---|---|---|---|---|---|
| model | 202 | 373 | 6.52% | -20 | 0.844 |
| persistence | 209 | 394 | 6.75% | +0 | 0.826 |

**Farm total** - skill vs persistence: 2.6%

| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |
|---|---|---|---|---|---|
| model | 2741 | 5126 | 5.53% | -319 | 0.866 |
| persistence | 2815 | 5351 | 5.68% | +5 | 0.854 |

## 1 day (XGBoost v2 + NWP, lead 1, with adaptive scale)

**Per turbine** - skill vs persistence: 35.6%

| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |
|---|---|---|---|---|---|
| model | 245 | 324 | 7.91% | +7 | 0.826 |
| persistence | 381 | 529 | 12.29% | +2 | 0.534 |

**Farm total** - skill vs persistence: 40.6%

| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |
|---|---|---|---|---|---|
| model | 3558 | 4567 | 7.17% | +78 | 0.845 |
| persistence | 5988 | 8113 | 12.07% | -6 | 0.511 |

## 1 week (XGBoost v2 + NWP, mean of 7 leads, with adaptive scale)

**Per turbine** - skill vs persistence: 49.9%

| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |
|---|---|---|---|---|---|
| model | 315 | 418 | 10.16% | -6 | 0.708 |
| persistence | 629 | 845 | 20.28% | +5 | -0.195 |

**Farm total** - skill vs persistence: 53.2%

| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |
|---|---|---|---|---|---|
| model | 4618 | 6054 | 9.31% | -109 | 0.724 |
| persistence | 9870 | 12974 | 19.90% | +106 | -0.268 |

## Error by step / lead (per turbine, MAE kW)

| Step | Model | Persistence | Skill |
|---|---|---|---|
| +10m | 116 | 118 | 1.7% |
| +20m | 167 | 172 | 2.9% |
| +30m | 199 | 206 | 3.3% |
| +40m | 223 | 232 | 3.6% |
| +50m | 245 | 254 | 3.8% |
| +60m | 263 | 274 | 3.9% |
| day 1 | 245 | 381 | 35.6% |
| day 2 | 266 | 550 | 51.7% |
| day 3 | 285 | 623 | 54.3% |
| day 4 | 316 | 671 | 52.9% |
| day 5 | 326 | 690 | 52.8% |
| day 6 | 351 | 735 | 52.2% |
| day 7 | 420 | 758 | 44.6% |

## ~80% prediction bands (holdout)

| Model | Coverage | Mean width kW | Interval score |
|---|---|---|---|
| short_horizon | 79.4% | 514 | 1076 |
| daily | 84.8% | 1082 | 1431 |

## Versus the former TFT models (same rows; XGBoost column = earlier v1 selection model, before v2 and adaptive scale)

| Horizon | Rows | TFT MAE | XGBoost MAE | TFT R² | XGBoost R² |
|---|---|---|---|---|---|
| 1d | 2536 | 354 | 260 | 0.59 | 0.81 |
| 1w | 17329 | 474 | 318 | 0.30 | 0.71 |
