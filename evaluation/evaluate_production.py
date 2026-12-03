"""Holdout report for the production forecasters (10m, 1h, 1d, 1w).

Uses the selection run's untouched holdout predictions (Nov 2025 - Oct 2026),
never the final refit (which was trained on those days). Scores each horizon
per turbine and for the farm total against persistence, with the shared
definitions in ``evaluation.metrics`` (MAE, RMSE, bias, nMAE, skill), plus the
calibrated band coverage and the head-to-head results vs the previous models.

    python -m evaluation.evaluate_production [--lstm-predictions PATH]
Writes evaluation/reports/production_holdout.{json,md}.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from evaluation.metrics import FARM_CAPACITY_KW, TURBINE_CAPACITY_KW, point_metrics, skill_percent

SHORT = Path("models/xgboost_short_horizon")
DAILY = Path("models/xgboost_daily_nwp")
OUT = Path("evaluation/reports")


def selection_file(directory: Path, name: str) -> Path:
    for candidate in (directory / f"selection_{name}", directory / name):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"No {name} in {directory}; run the selection training first")


def band_validation(directory: Path) -> dict | None:
    path = directory / "band.json"
    if not path.is_file():
        return None
    validation = json.loads(path.read_text())["validation"]
    return validation.get("selection_validation") if validation.get("final_refit") else validation


def apply_rated_gate(short: pd.DataFrame) -> pd.DataFrame:
    """Deployed 1h/10m rule: persistence when the turbine is at rated output."""
    from webapp.service.xgb_live import RATED_GATE_KW
    out = short.copy()
    rated = out.persistence_kw >= RATED_GATE_KW
    out.loc[rated, "predicted_kw"] = out.loc[rated, "persistence_kw"]
    return out


def apply_adaptive_scale(daily: pd.DataFrame) -> pd.DataFrame:
    """Deployed daily correction (models/xgboost/adaptive.py), from completed lead-1 days only."""
    from models.xgboost import adaptive
    lead1 = daily.loc[daily.forecast_lead.eq(1)].groupby("target_timestamp")[["predicted_kw", "actual_kw"]].sum()
    lead1 = lead1.reindex(pd.date_range(lead1.index.min(), lead1.index.max(), freq="1D"))
    scales = {}
    for origin in daily.origin.unique():
        window = lead1.loc[origin - pd.Timedelta(days=adaptive.WINDOW - 1):origin].dropna()
        scales[origin] = adaptive.scale_from_totals(window.predicted_kw.sum(), window.actual_kw.sum(), len(window))
    out = daily.copy()
    out["predicted_kw"] = (out.predicted_kw * out.origin.map(scales)).clip(0, 3100)
    return out


def compare(frame: pd.DataFrame, origin: str, extra: dict[str, str] | None = None) -> dict:
    """Model vs persistence (and extra columns) per turbine and for complete farm totals."""
    extra = extra or {}
    rows = frame.dropna(subset=["persistence_kw"])
    result = {"per_turbine": {}, "farm_total": {}}
    columns = {"model": "predicted_kw", "persistence": "persistence_kw", **extra}
    for name, column in columns.items():
        result["per_turbine"][name] = point_metrics(rows.actual_kw, rows[column], TURBINE_CAPACITY_KW)
    keys = [origin, "target_timestamp"]
    farm = rows.groupby(keys).filter(lambda g: len(g) == 16).groupby(keys)[["actual_kw", *columns.values()]].sum()
    for name, column in columns.items():
        result["farm_total"][name] = point_metrics(farm.actual_kw, farm[column], FARM_CAPACITY_KW)
    for scope in ("per_turbine", "farm_total"):
        part = result[scope]
        part["skill_vs_persistence_percent"] = skill_percent(part["model"]["mae_kw"], part["persistence"]["mae_kw"])
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lstm-predictions", type=Path,
                        help="Optional evaluate_lstm --save-predictions export for the former LSTM 10m")
    args = parser.parse_args()

    short = pd.read_csv(selection_file(SHORT, "validation_predictions.csv.gz"),
                        parse_dates=["timestamp", "target_timestamp"])
    daily = pd.read_csv(selection_file(DAILY, "validation_predictions.csv.gz"),
                        parse_dates=["origin", "target_timestamp"])
    # Score the deployed pipeline, not the bare model.
    short, daily = apply_rated_gate(short), apply_adaptive_scale(daily)
    report = {"holdout": {"short_origins_from": str(short.timestamp.min()), "short_origins_to": str(short.timestamp.max()),
                          "daily_origins_from": str(daily.origin.min()), "daily_origins_to": str(daily.origin.max())},
              "horizons": {}}

    ten = short.loc[short.forecast_lead.eq(1)].copy()
    extra = {}
    if args.lstm_predictions:
        lstm = pd.read_csv(args.lstm_predictions, parse_dates=["origin_timestamp"]).rename(
            columns={"origin_timestamp": "timestamp", "predicted_kw": "lstm_kw"})
        ten = ten.merge(lstm[["timestamp", "turbine", "lstm_kw"]], on=["timestamp", "turbine"], how="inner")
        ten["lstm_kw"] = ten.lstm_kw.clip(0, 3100)
        extra = {"former_lstm_10m": "lstm_kw"}
    report["horizons"]["10m"] = compare(ten, "timestamp", extra)

    report["horizons"]["1h"] = {"all_steps": compare(short, "timestamp"), "by_step": {
        f"+{10 * k}m": compare(short.loc[short.forecast_lead.eq(k)], "timestamp")["per_turbine"]
        for k in range(1, 7)}}
    report["horizons"]["1d"] = compare(daily.loc[daily.forecast_lead.eq(1)], "origin")
    report["horizons"]["1w"] = {"all_leads": compare(daily, "origin"), "by_lead": {
        f"day {k}": compare(daily.loc[daily.forecast_lead.eq(k)], "origin")["per_turbine"] for k in range(1, 8)}}

    report["bands_80_percent"] = {"short_horizon": band_validation(SHORT), "daily": band_validation(DAILY)}
    tft = DAILY / "comparison_vs_tft.json"
    if tft.is_file():
        data = json.loads(tft.read_text())["horizons"]
        report["vs_former_tft_same_rows"] = {
            h: {"rows": v["rows"], "former_tft_mae_kw": v["current_tft"]["mae_kw"],
                "xgboost_mae_kw": v["new_xgboost_nwp"]["mae_kw"], "former_tft_r2": v["current_tft"]["r2"],
                "xgboost_r2": v["new_xgboost_nwp"]["r2"]} for h, v in data.items()}

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "production_holdout.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (OUT / "production_holdout.md").write_text(markdown(report), encoding="utf-8")
    print(markdown(report))


def _row(name: str, m: dict) -> str:
    return (f"| {name} | {m['mae_kw']:.0f} | {m['rmse_kw']:.0f} | {m['nmae_percent']:.2f}% | "
            f"{m['bias_kw']:+.0f} | {m['r2']:.3f} |")


def markdown(report: dict) -> str:
    h = report["horizons"]
    lines = ["# Production forecasters: holdout evaluation", "",
             f"Holdout: short-horizon origins {report['holdout']['short_origins_from'][:10]} to "
             f"{report['holdout']['short_origins_to'][:10]}; daily origins {report['holdout']['daily_origins_from'][:10]} "
             f"to {report['holdout']['daily_origins_to'][:10]}. Not used for training, tuning or early stopping.",
             "Metrics: `evaluation/metrics.py`. nMAE = MAE / installed capacity (3.1 MW per turbine, "
             "49.6 MW farm). Skill = MAE improvement over persistence. MAPE is not used (unstable near zero output).", ""]
    sections = [("10 minutes (XGBoost v2 +10m step, with rated-output rule)", h["10m"]), ("1 hour (XGBoost v2, mean of 6 steps, with rated-output rule)", h["1h"]["all_steps"]),
                ("1 day (XGBoost v2 + NWP, lead 1, with adaptive scale)", h["1d"]), ("1 week (XGBoost v2 + NWP, mean of 7 leads, with adaptive scale)", h["1w"]["all_leads"])]
    for title, data in sections:
        lines += [f"## {title}", ""]
        for scope, label in (("per_turbine", "Per turbine"), ("farm_total", "Farm total")):
            part = data[scope]
            lines += [f"**{label}** - skill vs persistence: {part['skill_vs_persistence_percent']:.1f}%", "",
                      "| Forecast | MAE kW | RMSE kW | nMAE | Bias kW | R² |", "|---|---|---|---|---|---|"]
            lines += [_row(name, m) for name, m in part.items() if isinstance(m, dict)]
            lines.append("")
    lines += ["## Error by step / lead (per turbine, MAE kW)", "", "| Step | Model | Persistence | Skill |", "|---|---|---|---|"]
    for group in (h["1h"]["by_step"], h["1w"]["by_lead"]):
        for step, part in group.items():
            lines.append(f"| {step} | {part['model']['mae_kw']:.0f} | {part['persistence']['mae_kw']:.0f} | "
                         f"{skill_percent(part['model']['mae_kw'], part['persistence']['mae_kw']):.1f}% |")
    lines += ["", "## ~80% prediction bands (holdout)", "", "| Model | Coverage | Mean width kW | Interval score |", "|---|---|---|---|"]
    for name, band in report["bands_80_percent"].items():
        if band:
            lines.append(f"| {name} | {band['coverage']:.1%} | {band['mean_width_kw']:.0f} | {band['interval_score']:.0f} |")
    if "vs_former_tft_same_rows" in report:
        lines += ["", "## Versus the former TFT models (same rows; XGBoost column = earlier v1 selection model, before v2 and adaptive scale)", "",
                  "| Horizon | Rows | TFT MAE | XGBoost MAE | TFT R² | XGBoost R² |", "|---|---|---|---|---|---|"]
        for hz, v in report["vs_former_tft_same_rows"].items():
            lines.append(f"| {hz} | {v['rows']} | {v['former_tft_mae_kw']:.0f} | {v['xgboost_mae_kw']:.0f} | "
                         f"{v['former_tft_r2']:.2f} | {v['xgboost_r2']:.2f} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
