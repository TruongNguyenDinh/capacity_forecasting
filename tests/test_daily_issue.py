import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from webapp.service import store, xgb_live


class DailyIssueTimeTests(unittest.TestCase):
    def test_without_issue_time_the_lead_1_forecast_is_published(self):
        with patch.dict(os.environ, {'DAILY_FORECAST_ISSUE_TIME': ''}):
            self.assertEqual(xgb_live.one_day_lead(), 1)
            self.assertEqual(xgb_live.one_day_issued_origin(pd.Timestamp('2026-12-04'),
                                                            pd.Timestamp('2026-12-05T00:30')),
                             pd.Timestamp('2026-12-04'))

    def test_issue_time_switches_to_lead_2_at_nine(self):
        with patch.dict(os.environ, {'DAILY_FORECAST_ISSUE_TIME': '09:00'}):
            self.assertEqual(xgb_live.one_day_lead(), 2)
            latest = pd.Timestamp('2026-12-04')  # last complete day, seen on 05/12
            # Before 09:00 on 05/12 the forecast issued on 04/12 (origin 03/12, target 05/12) stays.
            self.assertEqual(xgb_live.one_day_issued_origin(latest, pd.Timestamp('2026-12-05T08:59')),
                             pd.Timestamp('2026-12-03'))
            # From 09:00 on 05/12: origin 04/12, target 06/12.
            self.assertEqual(xgb_live.one_day_issued_origin(latest, pd.Timestamp('2026-12-05T09:00')),
                             pd.Timestamp('2026-12-04'))
            with patch.object(xgb_live, 'model_version', return_value='xgb-abc'):
                self.assertEqual(xgb_live.one_day_version(), 'xgb-abc-l2')

    def test_invalid_issue_time_is_rejected(self):
        with patch.dict(os.environ, {'DAILY_FORECAST_ISSUE_TIME': '9h'}):
            with self.assertRaises(ValueError):
                xgb_live.one_day_issue_time()


class DailyLeadQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / 'history.sqlite3'
        store.initialize()

    def tearDown(self):
        store.DB_PATH = self.original
        self.temp.cleanup()

    def test_predictions_match_the_requested_daily_lead(self):
        def save(version, origin, target, power):
            store.save_prediction(version, pd.DataFrame([
                {'timestamp': pd.Timestamp(origin), 'target_timestamp': pd.Timestamp(target),
                 'turbine': turbine, 'forecast_power_kw': power} for turbine in range(1, 17)]), 'live', horizon='1d')
        save('v-l2', '2026-12-03', '2026-12-05', 2000.0)
        save('v', '2026-12-04', '2026-12-05', 1000.0)
        target = pd.Timestamp('2026-12-05')
        self.assertEqual({r['power'] for r in store.predictions('v-l2', target, target, '1d', 2)}, {2000.0})
        self.assertEqual(store.predictions('v-l2', target, target, '1d'), [])
        self.assertEqual({r['power'] for r in store.predictions('v', target, target, '1d')}, {1000.0})


if __name__ == '__main__':
    unittest.main()
