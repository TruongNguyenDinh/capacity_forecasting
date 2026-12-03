"""Temporal correctness and persistence without network, training or real DB writes."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from webapp.service import store, worker
from webapp.providers.scada import record_history


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_path = store.DB_PATH
        store.DB_PATH = Path(self.temp.name) / 'history.sqlite3'
        store.initialize()
        self.origin = store.local_time().floor('10min')
        self.data = pd.DataFrame([
            {'timestamp':stamp,'turbine':turbine,'active_power_kw':42.,
             'temperature_c':27.,'wind_speed_m_s':6.,'wind_direction_deg':120.}
            for stamp in pd.date_range(self.origin-pd.Timedelta(minutes=1440),self.origin,freq='10min')
            for turbine in range(1,17)
        ])
        record_history(self.data,path=store.DB_PATH)

    def tearDown(self):
        store.DB_PATH = self.original_path
        self.temp.cleanup()

    def prediction(self,origin):
        return pd.DataFrame({'timestamp':[origin]*16,
            'target_timestamp':[origin+pd.Timedelta(minutes=10)]*16,
            'turbine':list(range(1,17)),'forecast_power_kw':[45.]*16})

    def test_restart_deduplicates_predictions(self):
        frame=self.prediction(self.origin)
        store.save_prediction('test',frame,'live')
        store.initialize()
        store.save_prediction('test',frame,'live')
        rows=store.predictions('test',self.origin,self.origin+pd.Timedelta(minutes=10))
        self.assertEqual(len(rows),16)
        self.assertTrue(store.has_prediction('test',self.origin))

    def test_snapshot_pairs_exact_target_not_next_prediction(self):
        store.save_prediction('test',self.prediction(self.origin-pd.Timedelta(minutes=10)),'replay')
        future=self.prediction(self.origin)
        future['forecast_power_kw']=50.
        store.save_prediction('test',future,'live')
        with patch.object(worker,'current_version',return_value='test'):
            snapshot=worker.snapshot()
        self.assertEqual(snapshot['turbines'][0]['matched_power_kw'],45.)
        self.assertEqual(snapshot['turbines'][0]['forecast_power_kw'],50.)
        self.assertTrue(snapshot['origin'].endswith('+07:00'))

    def test_log_joins_production_forecast_by_target_and_pages_stably(self):
        origin = self.origin-pd.Timedelta(minutes=10)
        store.save_prediction('test',self.prediction(origin),'live')
        start=(self.origin-pd.Timedelta(minutes=10)).isoformat()
        end=(self.origin+pd.Timedelta(minutes=10)).isoformat()
        first=store.log_records('test',start,end,turbine=1,limit=1)
        second=store.log_records('test',start,end,turbine=1,limit=1,offset=1)
        self.assertEqual(first['total'],2)
        self.assertEqual(first['rows'][0]['forecast_power_kw'],45.)
        self.assertEqual(first['rows'][0]['forecast_target'],store.wire_time(self.origin))
        self.assertEqual(first['rows'][0]['model_version'],'test')
        self.assertEqual(first['rows'][0]['turbine'],1)
        self.assertEqual(first['rows'][0]['active_power_kw'],42.)
        self.assertIsNone(second['rows'][0]['forecast_power_kw'])

    def test_replay_forecasts_are_compared_at_their_target_timestamp(self):
        past=self.origin-pd.Timedelta(minutes=10)
        store.save_prediction('test',self.prediction(past),'replay')
        with patch.object(worker,'current_version',return_value='test'):
            history=worker.history({'start':past.isoformat(),'end':self.origin.isoformat()})
        self.assertEqual(history['metrics']['count'],1)
        self.assertEqual(history['metrics']['mae'],48.)
        self.assertEqual(history['points'][-1]['actual'],16*42)
        self.assertEqual(history['points'][-1]['predicted'],16*45)
        self.assertEqual(history['points'][-1]['kind'],'replay')

    def test_missing_turbine_prevents_misaligned_inference(self):
        valid,points=worker.input_window(self.data,self.origin,145)
        self.assertIsNotNone(valid)
        broken=self.data.loc[~(self.data.turbine.eq(16) & self.data.timestamp.eq(self.origin))]
        invalid,_=worker.input_window(broken,self.origin,145)
        self.assertIsNone(invalid)

    def test_stale_data_never_issues_current_forecast(self):
        real=store.local_time
        def clock(value=None):
            return self.origin+pd.Timedelta(hours=1) if value is None else real(value)
        with patch.object(store,'local_time',side_effect=clock), patch.object(worker,'forecast_10m') as model:
            status=worker.infer()
        self.assertEqual(status['inference_status'],'stale')
        model.assert_not_called()

    def test_infer_only_once_for_same_origin(self):
        from webapp.service import xgb_live
        # No network in tests: the 1h model must still forecast when weather is unavailable.
        with patch.object(worker,'current_version',return_value='test'), \
             patch.object(xgb_live,'weather_hourly',side_effect=OSError('offline')), \
             patch.object(worker,'forecast_10m',
                          side_effect=lambda window: self.prediction(window.timestamp.max())) as model:
            worker.infer()
            status = worker.infer()
        # The live forecast for the current origin is computed exactly once across
        # restarts; bounded replays of earlier origins are separate and also not repeated.
        origins = [call.args[0].timestamp.max() for call in model.call_args_list]
        self.assertEqual(origins.count(self.origin), 1)
        self.assertEqual(len(origins), len(set(origins)))
        if xgb_live.model_version('1h') != 'missing':
            self.assertEqual(status.get('tft_1h_status'), 'ready', status.get('tft_1h_error'))

    def test_range_limits_and_offset(self):
        with self.assertRaises(ValueError):
            store.time_range(self.origin,self.origin+pd.Timedelta(days=8))
        self.assertEqual(store.local_time('2026-11-07T16:00:00Z'),pd.Timestamp('2026-11-07 23:00'))


if __name__ == '__main__':
    unittest.main()
