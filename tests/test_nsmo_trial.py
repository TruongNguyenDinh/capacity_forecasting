import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from webapp.service import nsmo_trial as trial
from webapp.service import store

CURVE = {"wind": [0.0, 5.0, 10.0, 15.0], "power_kw": [0.0, 10000.0, 30000.0, 49600.0]}
CURVES = {"curves": {s: {str(k): CURVE for k in range(1, 8)} for s in trial.SOURCES}, "rt_beta": 0.75}


def weather(leads, wind=lambda t: 5.0 + (t.hour % 10)):
    hours = pd.date_range("2026-12-01", "2026-12-12", freq="h")
    frame = pd.DataFrame([{"time": t, "lead": k, "wind_speed_m_s": wind(t)} for k in leads for t in hours])
    return {s: frame for s in trial.SOURCES}


class TrialTests(unittest.TestCase):
    def test_period_average_interpolates_ten_minute_samples(self):
        farm = pd.Series([0.0, 600.0, 1200.0],
                         index=pd.DatetimeIndex(["2026-12-01 00:00", "2026-12-01 00:10", "2026-12-01 00:20"]))
        # 00:00, 00:05 (interpolated 300), 00:10 -> mean 300.
        value = trial.period_actuals(farm, pd.DatetimeIndex(["2026-12-01 00:00"]), 15)[0]
        self.assertAlmostEqual(value, 300.0)
        # A missing sample leaves the period empty instead of bridging it.
        gap = farm.drop(pd.Timestamp("2026-12-01 00:10"))
        self.assertTrue(np.isnan(trial.period_actuals(gap, pd.DatetimeIndex(["2026-12-01 00:00"]), 15)[0]))

    def test_day_ahead_uses_only_runs_issued_before_the_origin(self):
        # Only lead-1 weather exists: D+1 needs leads >= 2, so nothing may be forecast.
        frame = trial.day_ahead(CURVES, weather([1]), pd.Timestamp("2026-12-03"))
        self.assertEqual(len(frame), 192)
        self.assertTrue(frame.power_kw.isna().all())
        full = trial.day_ahead(CURVES, weather(range(1, 8)), pd.Timestamp("2026-12-03"),
                               {pd.Timestamp("2026-12-04"): 20000.0})
        day1 = full.loc[full.lead_days.eq(1)]
        self.assertEqual(day1.target.min(), pd.Timestamp("2026-12-04 00:00"))
        self.assertEqual(day1.target.max(), pd.Timestamp("2026-12-04 23:45"))
        self.assertAlmostEqual(day1.power_kw.mean(), 20000.0, delta=1.0)  # level from XGBoost

    def test_real_time_starts_five_minutes_after_issue_and_follows_the_change(self):
        frame = trial.real_time(CURVES, weather([1], wind=lambda t: 5.0), pd.Timestamp("2026-12-05 10:10"), 12345.0)
        self.assertEqual(len(frame), 18)
        self.assertEqual(frame.target.iloc[0], pd.Timestamp("2026-12-05 10:15"))
        np.testing.assert_allclose(frame.power_kw, 12345.0)  # flat weather -> stays at current output
        late = trial.real_time(CURVES, weather([1]), pd.Timestamp("2026-12-05 10:10"), 0.0,
                               issued_at=pd.Timestamp("2026-12-05 10:11"))
        self.assertEqual(late.target.iloc[0], pd.Timestamp("2026-12-05 10:30"))

    def test_week_targets_next_monday_to_sunday(self):
        self.assertEqual(trial.week_start_for(pd.Timestamp("2026-12-08")), pd.Timestamp("2026-12-14"))
        frame = trial.week_ahead(CURVES, {s: f.assign(lead=0) for s, f in weather([0]).items()},
                                 pd.Timestamp("2026-12-07"))
        self.assertEqual(len(frame), 336)
        self.assertEqual(frame.target.iloc[-1], pd.Timestamp("2026-12-13 23:30"))


class BindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / "history.sqlite3"
        store.initialize()
        trial.initialize()

    def tearDown(self):
        store.DB_PATH = self.original
        self.temp.cleanup()

    def test_real_time_value_must_be_issued_five_minutes_before_the_period(self):
        target = pd.Timestamp("2026-12-05 11:00")
        trial.save("nsmo_day", pd.Timestamp("2026-12-04 08:00"), pd.Timestamp("2026-12-04 07:50"),
                   pd.DataFrame({"target": [target], "power_kw": [0.5]}), 49600.0)
        for issued, power in (("10:50", 1.0), ("10:56", 2.0)):
            trial.save("nsmo_rt", pd.Timestamp(f"2026-12-05 {issued}"), pd.Timestamp(f"2026-12-05 {issued}"),
                       pd.DataFrame({"target": [target], "power_kw": [power]}), 49600.0)
        chosen = trial.binding("nsmo_rt", target, target)
        self.assertEqual(chosen.power_kw.tolist(), [1.0])

    def test_day_binding_is_the_issue_of_the_previous_day(self):
        target = pd.Timestamp("2026-12-06 12:00")
        trial.save("nsmo_day", pd.Timestamp("2026-12-04 08:30"), pd.Timestamp("2026-12-04 08:20"),
                   pd.DataFrame({"target": [target], "power_kw": [5.0]}), 49600.0)   # D+2 issue
        trial.save("nsmo_day", pd.Timestamp("2026-12-05 08:30"), pd.Timestamp("2026-12-05 08:20"),
                   pd.DataFrame({"target": [target], "power_kw": [7.0]}), 49600.0)   # D+1 issue (binding)
        self.assertEqual(trial.binding("nsmo_day", target, target).power_kw.tolist(), [7.0])
        # Issued at 08:30 is not "before 08:30": late.
        self.assertFalse(trial.binding("nsmo_day", target, target).on_time.iloc[0])

    def test_real_time_falls_back_to_day_ahead_and_needs_it(self):
        day_target, rt_target = pd.Timestamp("2026-12-06 11:00"), pd.Timestamp("2026-12-06 11:15")
        trial.save("nsmo_day", pd.Timestamp("2026-12-05 08:00"), pd.Timestamp("2026-12-05 07:50"),
                   pd.DataFrame({"target": [day_target, rt_target], "power_kw": [3.0, 4.0]}), 49600.0)
        trial.save("nsmo_rt", pd.Timestamp("2026-12-06 11:05"), pd.Timestamp("2026-12-06 11:00"),
                   pd.DataFrame({"target": [rt_target], "power_kw": [9.0]}), 49600.0)
        chosen = trial.binding("nsmo_rt", day_target, rt_target)
        self.assertEqual(chosen.power_kw.tolist(), [3.0, 9.0])
        self.assertEqual(chosen.source.tolist(), ["day", "rt"])
        # A real-time issue for a day with no day-ahead bulletin is not valid.
        other = pd.Timestamp("2026-12-07 11:15")
        trial.save("nsmo_rt", pd.Timestamp("2026-12-07 11:05"), pd.Timestamp("2026-12-07 11:00"),
                   pd.DataFrame({"target": [other], "power_kw": [9.0]}), 49600.0)
        self.assertTrue(trial.binding("nsmo_rt", other, other).empty)


class ScoreTests(unittest.TestCase):
    def test_nsmo_ape_uses_rated_capacity_and_counts_missing_as_100(self):
        cap = trial.CAPACITY_KW
        score = trial.day_score([0.1 * cap, np.nan, 0.5 * cap, 0.2 * cap], [0.0, 0.3 * cap, 0.5 * cap, np.nan],
                                [True, True, False, True])
        self.assertEqual(score["measured"], 3)          # missing SCADA period left out
        self.assertAlmostEqual(score["mape"], (10 + 100 + 100) / 3)   # late period = 100 %
        self.assertAlmostEqual(score["mape_values"], 5.0)


if __name__ == "__main__":
    unittest.main()
