"""Live XGBoost forecasters: shapes, no network, and no use of future data."""
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from webapp.service import xgb_live


def synthetic_weather(source, start, end):
    hours = pd.date_range(pd.Timestamp(start), pd.Timestamp(end) + pd.Timedelta(hours=23), freq="h")
    rng = np.random.default_rng(len(source))
    frames = []
    for lead in range(1, 8):
        frame = pd.DataFrame({"time": hours, "lead": lead,
                              "wind_speed_m_s": 6 + 2 * np.sin(np.arange(len(hours)) / 9) + rng.normal(0, .3, len(hours)),
                              "wind_direction_deg": 40.0})
        if source == "gfs":
            frame["temperature_c"] = 28.0
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def scada(days=12, end=pd.Timestamp("2026-03-10 23:50")):
    stamps = pd.date_range(end - pd.Timedelta(days=days) + pd.Timedelta(minutes=10), end, freq="10min")
    rng = np.random.default_rng(0)
    rows = []
    for turbine in range(1, 17):
        power = np.clip(1200 + 600 * np.sin(np.arange(len(stamps)) / 50) + rng.normal(0, 80, len(stamps)), 0, 3100)
        rows.append(pd.DataFrame({"timestamp": stamps, "turbine": turbine, "active_power_kw": power,
                                  "temperature_c": 28.0, "wind_speed_m_s": 7.0, "wind_direction_deg": 40.0}))
    return pd.concat(rows, ignore_index=True)


@patch.object(xgb_live, "weather_hourly", side_effect=synthetic_weather)
class XGBLiveTests(unittest.TestCase):
    def setUp(self):
        if "missing" in {xgb_live.model_version(h) for h in ("1h", "1d")}:
            self.skipTest("trained XGBoost models are not present")

    def test_one_hour_returns_six_steps_for_every_turbine(self, _):
        data = scada(days=2)
        window = data.loc[data.timestamp.gt(data.timestamp.max() - pd.Timedelta(minutes=1440))]
        result = xgb_live.forecast_1h(window, weather_day=pd.Timestamp("2026-03-10"))
        self.assertEqual(len(result), 96)
        self.assertEqual(sorted(result.target_timestamp.unique()),
                         [window.timestamp.max() + pd.Timedelta(minutes=10 * k) for k in range(1, 7)])
        self.assertTrue(result.forecast_power_kw.between(0, 3100).all())

    def test_daily_and_weekly_shapes(self, _):
        daily = xgb_live.complete_daily_history(scada())
        origin = xgb_live.complete_farm_days(daily)[-1]
        self.assertEqual(len(xgb_live.forecast_1d(daily, origin)), 16)
        week = xgb_live.forecast_1w(daily, origin)
        self.assertEqual(len(week), 112)
        self.assertEqual(week.target_timestamp.max(), origin + pd.Timedelta(days=7))

    def test_past_origin_ignores_later_measurements(self, _):
        daily = xgb_live.complete_daily_history(scada())
        origin = xgb_live.complete_farm_days(daily)[-4]
        truncated = daily.loc[daily.timestamp.le(origin)]
        later = daily.copy()
        later.loc[later.timestamp.gt(origin), "active_power_kw"] = 3000.0  # change only the future
        a = xgb_live.forecast_1w(truncated, origin).forecast_power_kw.to_numpy()
        b = xgb_live.forecast_1w(later, origin).forecast_power_kw.to_numpy()
        np.testing.assert_allclose(a, b)

    def test_band_brackets_forecast(self, _):
        if xgb_live._band(xgb_live.MODEL_DIRS["1d"]) is None:
            self.skipTest("band model not trained")
        daily = xgb_live.complete_daily_history(scada())
        week = xgb_live.forecast_1w(daily, xgb_live.complete_farm_days(daily)[-1])
        self.assertTrue((week.forecast_low_kw <= week.forecast_power_kw + 1e-6).all())
        self.assertTrue((week.forecast_high_kw >= week.forecast_power_kw - 1e-6).all())
        self.assertTrue(week.forecast_low_kw.between(0, 3100).all() and week.forecast_high_kw.between(0, 3100).all())
        self.assertTrue(week.weather_wind_m_s.notna().all())

    def test_rated_output_holds_at_persistence(self, _):
        data = scada(days=2)
        data["active_power_kw"] = 3050.0  # every turbine at rated output
        window = data.loc[data.timestamp.gt(data.timestamp.max() - pd.Timedelta(minutes=1440))]
        result = xgb_live.forecast_1h(window, weather_day=pd.Timestamp("2026-03-10"))
        self.assertTrue(np.allclose(result.forecast_power_kw, 3050.0))

    def test_daily_forecast_reports_adaptive_scale(self, _):
        from models.xgboost import adaptive
        daily = xgb_live.complete_daily_history(scada())
        week = xgb_live.forecast_1w(daily, xgb_live.complete_farm_days(daily)[-1])
        scale = week.adaptive_scale.unique()
        self.assertEqual(len(scale), 1)
        self.assertTrue(adaptive.LOW ** adaptive.STRENGTH <= scale[0] <= adaptive.HIGH ** adaptive.STRENGTH)

    def test_incomplete_origin_day_is_rejected(self, _):
        data = scada()
        data = data.loc[~((data.turbine == 5) & (data.timestamp >= "2026-03-10 12:00"))]
        daily = xgb_live.complete_daily_history(data)
        with self.assertRaises(ValueError):
            xgb_live.forecast_1d(daily, pd.Timestamp("2026-03-10"))


class RampRiskTests(unittest.TestCase):
    @staticmethod
    def rows(low_offset, high_offset):
        from webapp.service import worker  # noqa: F401  (import check)
        current = [{"turbine": t, "active_power_kw": 2000.0} for t in range(1, 17)]
        forecast = [{"turbine": t, "target": f"2026-01-01T00:{10 * k:02d}:00", "power": 2000.0,
                     "power_low": 2000.0 - low_offset, "power_high": 2000.0 + high_offset}
                    for k in range(1, 7) for t in range(1, 17)]
        return current, forecast

    def test_alert_when_band_reaches_threshold(self):
        from webapp.service import worker
        risk = worker.ramp_risk(*self.rows(low_offset=700, high_offset=100))  # farm low 11.2 MW below now
        self.assertTrue(risk["alert"])
        self.assertEqual(risk["direction"], "down")

    def test_no_alert_for_narrow_band(self):
        from webapp.service import worker
        risk = worker.ramp_risk(*self.rows(low_offset=300, high_offset=300))  # 4.8 MW either way
        self.assertFalse(risk["alert"])

    def test_unavailable_without_band_or_complete_forecast(self):
        from webapp.service import worker
        current, forecast = self.rows(300, 300)
        for record in forecast:
            record["power_low"] = None
        self.assertEqual(worker.ramp_risk(current, forecast), {"available": False})
        self.assertIsNone(worker.ramp_risk(current, forecast[:-1]))


class BandStorageTests(unittest.TestCase):
    def test_band_and_wind_round_trip(self):
        import tempfile
        from pathlib import Path
        from webapp.service import store
        original = store.DB_PATH
        with tempfile.TemporaryDirectory() as folder:
            store.DB_PATH = Path(folder) / "db.sqlite3"
            try:
                store.initialize()
                origin = pd.Timestamp("2026-03-10")
                frame = pd.DataFrame({"timestamp": origin, "target_timestamp": origin + pd.Timedelta(days=1),
                                      "turbine": range(1, 17), "forecast_power_kw": 1000.0,
                                      "forecast_low_kw": 600.0, "forecast_high_kw": 1500.0,
                                      "weather_wind_m_s": 7.5})
                store.save_prediction("v", frame, "live", horizon="1d")
                rows = store.predictions("v", origin, origin + pd.Timedelta(days=2), "1d")
                self.assertEqual(len(rows), 16)
                self.assertEqual((rows[0]["power_low"], rows[0]["power_high"], rows[0]["weather_wind_m_s"]),
                                 (600.0, 1500.0, 7.5))
                # Frames without the optional columns (e.g. LSTM 10m) still save.
                plain = frame[["timestamp", "target_timestamp", "turbine", "forecast_power_kw"]].assign(
                    target_timestamp=origin + pd.Timedelta(minutes=10))
                store.save_prediction("v", plain, "live", horizon="10m")
            finally:
                store.DB_PATH = original


if __name__ == "__main__":
    unittest.main()
