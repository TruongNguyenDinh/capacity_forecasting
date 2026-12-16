import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from webapp.providers.scada import record_history
from webapp.service import report, store

VERSIONS = {'10m': 'v10', '1h': 'v1h', '1d': 'v1d', '1w': 'v1w'}


def scada_day(day, power=1000.0, skip=()):
    rows = []
    for stamp in pd.date_range(day, periods=144, freq='10min'):
        for turbine in range(1, 17):
            if (stamp, turbine) in skip:
                continue
            rows.append({'timestamp': stamp, 'turbine': turbine, 'active_power_kw': power,
                         'temperature_c': 27.0, 'wind_speed_m_s': 8.0, 'wind_direction_deg': 90.0})
    return pd.DataFrame(rows)


def forecasts(version, horizon, origin, targets, power):
    frame = pd.DataFrame([{'timestamp': origin, 'target_timestamp': target, 'turbine': turbine,
                           'forecast_power_kw': power, 'forecast_low_kw': power - 100,
                           'forecast_high_kw': power + 100, 'weather_wind_m_s': 7.0}
                          for target in targets for turbine in range(1, 17)])
    store.save_prediction(version, frame, 'live', horizon=horizon)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = store.DB_PATH, report.REPORT_DIR
        store.DB_PATH = Path(self.temp.name) / 'history.sqlite3'
        report.REPORT_DIR = Path(self.temp.name) / 'reports'
        store.initialize()
        report.initialize()
        self.versions = patch.object(report, '_versions', return_value=VERSIONS)
        self.versions.start()

    def tearDown(self):
        self.versions.stop()
        store.DB_PATH, report.REPORT_DIR = self.original
        self.temp.cleanup()

    def test_settings_validate_emails_and_time(self):
        saved = report.save_settings({'recipients': 'A@x.vn, b@y.vn\nA@x.vn', 'send_time': '02:30',
                                      'unknown': 'ignored'})
        self.assertEqual(saved['recipients'], ['a@x.vn', 'b@y.vn'])
        self.assertEqual(report.get_settings()['send_time'], '02:30')
        self.assertNotIn('unknown', report.get_settings())
        with self.assertRaises(ValueError):
            report.save_settings({'cc': 'not-an-email'})
        with self.assertRaises(ValueError):
            report.save_settings({'send_time': '25:00'})

    def test_daily_figures_energy_gaps_and_partial_cutoff(self):
        day = pd.Timestamp('2026-12-01')
        record_history(scada_day(day, skip={(day + pd.Timedelta(hours=2), 5)}), path=store.DB_PATH)
        full = report.daily_figures(day, now='2026-12-02T01:00:00')
        self.assertFalse(full['partial'])
        # 16 turbines x 1 MW x 24 h minus one missing 10-minute reading.
        self.assertAlmostEqual(full['operation']['energy_mwh'], 384 - 1 / 6, places=6)
        self.assertEqual(full['operation']['complete_slots'], 143)
        self.assertEqual(full['events']['gaps'], ['02:00 (1 mốc)'])
        self.assertEqual(full['turbines'][4]['note'], 'Thiếu 1 mốc')
        partial = report.daily_figures(day, now='2026-12-01T06:05:00')
        self.assertTrue(partial['partial'])
        self.assertEqual(partial['operation']['slots'], 37)  # 00:00 .. 06:00
        self.assertAlmostEqual(partial['operation']['energy_mwh'], (37 * 16 - 1) / 6, places=6)

    def test_daily_accuracy_uses_farm_total_over_capacity(self):
        day = pd.Timestamp('2026-12-01')
        record_history(scada_day(day), path=store.DB_PATH)
        forecasts('v1d', '1d', day - pd.Timedelta(days=1), [day], 1500.0)
        figures = report.daily_figures(day, now='2026-12-02T01:00:00')
        self.assertEqual(figures['accuracy']['1d']['count'], 1)
        self.assertAlmostEqual(figures['accuracy']['1d']['mae_kw'], 16 * 500)
        self.assertAlmostEqual(figures['accuracy']['1d']['mape'], 100 * 8000 / 49600)
        self.assertEqual(figures['accuracy']['10m']['count'], 0)
        self.assertIsNone(figures['next_forecast'])

    def test_weekly_uses_last_complete_day_as_origin(self):
        origin = pd.Timestamp('2026-12-06')  # Sunday
        week = [origin + pd.Timedelta(days=k) for k in range(1, 8)]
        forecasts('v1w', '1w', origin, week, 2000.0)
        figures = report.weekly_figures(now='2026-12-07T01:00:00')
        self.assertEqual((figures['week_start'], figures['week_end']), ('2026-12-07', '2026-12-13'))
        self.assertEqual([d['weekday'] for d in figures['days']][0], 'Thứ Hai')
        self.assertAlmostEqual(figures['week_total']['energy_mwh'], 7 * 32 * 24)
        self.assertEqual(figures['comparison_total']['mape'], None)
        # Made later in the same week: still this week's Monday and the Sunday forecast.
        forecasts('v1w', '1w', origin + pd.Timedelta(days=2), week, 9999.0)
        later = report.weekly_figures(now='2026-12-10T15:00:00')  # Thursday
        self.assertEqual((later['week_start'], later['week_end']), ('2026-12-07', '2026-12-13'))
        self.assertAlmostEqual(later['week_total']['energy_mwh'], 7 * 32 * 24)

    def test_generate_numbers_official_reports_and_writes_files(self):
        day = pd.Timestamp('2026-12-01')
        record_history(scada_day(day), path=store.DB_PATH)
        preview = report.generate({'kind': 'daily', 'date': '2026-12-01', 'now': '2026-12-02T01:00:00'})
        first = report.generate({'kind': 'daily', 'date': '2026-12-01', 'now': '2026-12-02T01:00:00', 'official': True})
        second = report.generate({'kind': 'daily', 'date': '2026-12-01', 'now': '2026-12-02T01:00:00', 'official': True})
        self.assertIsNone(preview['number'])
        self.assertEqual((first['number'], second['number']), (1, 2))
        self.assertEqual(Path(first['pdf_path']).read_bytes()[:4], b'%PDF')
        with zipfile.ZipFile(first['docx_path']) as docx:
            body = docx.read('word/document.xml').decode('utf8')
        self.assertIn('BÁO CÁO NGÀY', body)
        self.assertIn('Số: 001', body)
        self.assertIn('Bản xem trước', zipfile.ZipFile(preview['docx_path']).read('word/document.xml').decode('utf8'))

    def test_email_content_and_status(self):
        record_history(scada_day(pd.Timestamp('2026-12-01')), path=store.DB_PATH)
        report.save_settings({'ten_don_vi': 'Đơn vị A', 'recipients': ['a@x.vn'], 'support_phone': '0123'})
        record = report.generate({'kind': 'daily', 'date': '2026-12-01', 'now': '2026-12-02T01:00:00', 'official': True})
        mail = report.email_content({'ids': [record['id']]})
        self.assertTrue(mail['subject'].startswith('Đây là email tự động, vui lòng không phản hồi'))
        self.assertIn('Đơn vị A', mail['subject'])
        self.assertIn('Điện thoại: 0123', mail['text'])
        self.assertEqual(len(mail['attachments']), 2)
        marked = report.mark_sent({'ids': [record['id']], 'status': 'sent', 'sent_to': ['a@x.vn']})[0]
        self.assertEqual((marked['status'], marked['attempts'], marked['sent_to']), ('sent', 1, ['a@x.vn']))

    def test_schedule_claims_each_day_once_and_skips_first_late_start(self):
        with patch.object(store, 'local_time', side_effect=lambda value=None: pd.Timestamp(value or '2026-12-07T09:00:00')):
            state = report.schedule_state()
        self.assertEqual(state['last_run_date'], '2026-12-07')  # deployed after 01:00: start tomorrow
        self.assertTrue(report.claim_run({'date': '2026-12-08'}))
        self.assertFalse(report.claim_run({'date': '2026-12-08'}))


if __name__ == '__main__':
    unittest.main()
