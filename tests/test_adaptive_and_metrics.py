"""Adaptive daily scaling rule and the shared metric definitions."""
import math
import unittest

import numpy as np

from evaluation.metrics import FARM_CAPACITY_KW, point_metrics, skill_percent
from models.xgboost import adaptive


class AdaptiveScaleTests(unittest.TestCase):
    def test_too_few_days_or_no_forecast_means_no_change(self):
        self.assertEqual(adaptive.scale_from_totals(100.0, 200.0, adaptive.MIN_DAYS - 1), 1.0)
        self.assertEqual(adaptive.scale_from_totals(0.0, 200.0, 7), 1.0)

    def test_small_deviation_inside_dead_band_is_ignored(self):
        self.assertEqual(adaptive.scale_from_totals(100.0, 120.0, 7), 1.0)   # +20% < 25%
        self.assertEqual(adaptive.scale_from_totals(100.0, 80.0, 7), 1.0)    # -20%

    def test_large_deviation_is_scaled_at_half_strength_and_clipped(self):
        self.assertAlmostEqual(adaptive.scale_from_totals(100.0, 140.0, 7), math.sqrt(1.4))
        self.assertAlmostEqual(adaptive.scale_from_totals(100.0, 400.0, 7), adaptive.HIGH ** adaptive.STRENGTH)
        self.assertAlmostEqual(adaptive.scale_from_totals(100.0, 10.0, 7), adaptive.LOW ** adaptive.STRENGTH)


class MetricTests(unittest.TestCase):
    def test_definitions(self):
        actual = np.array([0.0, 1000.0, 2000.0, 3000.0])
        forecast = np.array([100.0, 900.0, 2200.0, 3000.0])
        m = point_metrics(actual, forecast, FARM_CAPACITY_KW)
        self.assertAlmostEqual(m["mae_kw"], 100.0)
        self.assertAlmostEqual(m["rmse_kw"], math.sqrt((100**2 + 100**2 + 200**2) / 4))
        self.assertAlmostEqual(m["bias_kw"], 50.0)
        self.assertAlmostEqual(m["nmae_percent"], 100 * 100.0 / FARM_CAPACITY_KW)

    def test_zero_actuals_do_not_break_metrics(self):
        m = point_metrics(np.zeros(5), np.full(5, 10.0))
        self.assertAlmostEqual(m["mae_kw"], 10.0)
        self.assertIsNone(m["r2"])

    def test_skill(self):
        self.assertAlmostEqual(skill_percent(90.0, 100.0), 10.0)
        self.assertIsNone(skill_percent(90.0, 0.0))


if __name__ == "__main__":
    unittest.main()
