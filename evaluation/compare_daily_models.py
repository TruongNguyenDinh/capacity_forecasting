"""Compare current live TFT 1d/1w with the daily NWP XGBoost on identical holdout rows.

The TFT models are run through ``webapp.service.tft_live`` exactly as the live
service does: seven consecutive complete days for all 16 turbines. TFT 1w gets
the archived GFS forecast for each target day at its true lead (what the live
Open-Meteo feed provides), not the measured weather it was trained on.

    python -m evaluation.compare_daily_models
Writes models/xgboost_daily_nwp/comparison_vs_tft.json (read-only for TFT dirs).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from preprocessing.fetch_nwp_history import daily_path
from preprocessing.forecasting_data import DEFAULT_DAILY_DATA_PATH
from training.train_daily_nwp import score
from webapp.service import tft_live

NWP_DIR = Path("models") / "xgboost_daily_nwp"


def gfs_future_weather(gfs: pd.DataFrame, origin: pd.Timestamp) -> pd.DataFrame | None:
    rows = []
    for lead in range(1, 8):
        day = origin + pd.Timedelta(days=lead)
        item = gfs.loc[(gfs.timestamp == day) & (gfs.lead == lead)]
        if len(item) != 1:
            return None
        item = item.iloc[0]
        rows.append({
            "timestamp": day,
            "temperature_c": item.nwp_temperature_mean,
            "wind_speed_m_s": item.nwp_wind_speed_mean,
            "wind_direction_deg": float(np.rad2deg(np.arctan2(item.nwp_dir_sin, item.nwp_dir_cos)) % 360),
        })
    return pd.DataFrame(rows)


def main() -> None:
    # After a --final refit the holdout files are kept as selection_*.
    prefix = "selection_" if (NWP_DIR / "selection_metrics.json").is_file() else ""
    metrics = json.loads((NWP_DIR / f"{prefix}metrics.json").read_text())
    validation_start = pd.Timestamp(metrics["validation_start"])
    xgb = pd.read_csv(NWP_DIR / f"{prefix}validation_predictions.csv.gz",
                      parse_dates=["origin", "target_timestamp"])
    daily = pd.read_csv(DEFAULT_DAILY_DATA_PATH, parse_dates=["timestamp"])
    daily = daily.loc[daily.sample_count.eq(144)]
    gfs = pd.read_csv(daily_path("gfs"), parse_dates=["timestamp"])

    complete_days = daily.groupby("timestamp").turbine.nunique()
    complete_days = set(complete_days[complete_days == 16].index)
    origins = [d for d in sorted(complete_days)
               if d >= validation_start
               and all(d - pd.Timedelta(days=i) in complete_days for i in range(7))]
    print(f"[compare] {len(origins)} origins with 7 complete farm days", flush=True)

    records = []
    for number, origin in enumerate(origins, 1):
        window = daily.loc[daily.timestamp.between(origin - pd.Timedelta(days=6), origin)]
        for horizon in ("1d", "1w"):
            if horizon == "1d":
                result = tft_live.forecast_1d(window)
            else:
                weather = gfs_future_weather(gfs, origin)
                if weather is None:
                    continue
                result = tft_live.forecast_1w(window, weather)
            result = result.assign(horizon=horizon)
            records.append(result)
        if number % 50 == 0:
            print(f"[compare] {number}/{len(origins)}", flush=True)
    tft = pd.concat(records, ignore_index=True).rename(columns={
        "timestamp": "origin", "forecast_power_kw": "tft_kw"})
    tft["origin"] = pd.to_datetime(tft["origin"]).dt.normalize()
    tft["target_timestamp"] = pd.to_datetime(tft["target_timestamp"]).dt.normalize()
    tft["forecast_lead"] = (tft.target_timestamp - tft.origin).dt.days

    report = {"validation_start": validation_start.isoformat(), "origins": len(origins), "horizons": {}}
    for horizon, group in tft.groupby("horizon"):
        merged = group.merge(xgb, on=["origin", "target_timestamp", "turbine", "forecast_lead"], how="inner")
        merged = merged.dropna(subset=["actual_kw"])
        lead_rows = []
        for lead, rows in merged.groupby("forecast_lead"):
            ok = rows.persistence_kw.notna()
            lead_rows.append({
                "forecast_lead": int(lead),
                "current_tft": score(rows.actual_kw, rows.tft_kw),
                "new_xgboost_nwp": score(rows.actual_kw, rows.predicted_kw),
                "persistence": score(rows.actual_kw[ok], rows.persistence_kw[ok]),
            })
        farm = merged.groupby(["origin", "target_timestamp"]).filter(lambda g: len(g) == 16)
        farm = farm.groupby(["origin", "target_timestamp"])[["actual_kw", "tft_kw", "predicted_kw"]].sum()
        report["horizons"][horizon] = {
            "rows": int(len(merged)),
            "current_tft": score(merged.actual_kw, merged.tft_kw),
            "new_xgboost_nwp": score(merged.actual_kw, merged.predicted_kw),
            "farm_total_current_tft": score(farm.actual_kw, farm.tft_kw, 16 * 3100.0),
            "farm_total_new_xgboost_nwp": score(farm.actual_kw, farm.predicted_kw, 16 * 3100.0),
            "by_forecast_lead": lead_rows,
        }
        cur, new = report["horizons"][horizon]["current_tft"], report["horizons"][horizon]["new_xgboost_nwp"]
        print(f"{horizon}: rows={len(merged)} MAE tft={cur['mae_kw']:.0f} new={new['mae_kw']:.0f} | "
              f"RMSE {cur['rmse_kw']:.0f}->{new['rmse_kw']:.0f} | R2 {cur['r2']:.2f}->{new['r2']:.2f} | "
              f"peak MAE {cur['peak_days_mae_kw']:.0f}->{new['peak_days_mae_kw']:.0f} | "
              f"low MAE {cur['low_days_mae_kw']:.0f}->{new['low_days_mae_kw']:.0f} | "
              f"std_ratio {cur['std_ratio']:.2f}->{new['std_ratio']:.2f}")
        for item in lead_rows:
            print(f"   lead {item['forecast_lead']}: tft {item['current_tft']['mae_kw']:.0f} "
                  f"new {item['new_xgboost_nwp']['mae_kw']:.0f} persistence {item['persistence']['mae_kw']:.0f}")
    (NWP_DIR / "comparison_vs_tft.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
