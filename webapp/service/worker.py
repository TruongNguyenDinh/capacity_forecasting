"""Persistent JSON-lines worker. Node owns scheduling and HTTP connections."""
from __future__ import annotations

import hashlib
import json
import math
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from webapp.providers.scada import (
    fetch_logger_history, fetch_scada_snapshot, record_history,
    record_snapshot, load_history, contiguous_history,
)
from webapp.service import store
from webapp.service import auth_store

INFERENCE_LOCK = threading.Lock()
SYNC_LOCK = threading.Lock()
OUTPUT_LOCK = threading.Lock()
# Samples per turbine the short-horizon model needs (24 h of 10-minute data).
SHORT_REQUIRED = 144


def current_version():
    """Model version of the 10-minute forecast (single source for horizon 10m)."""
    from webapp.service.xgb_live import model_version
    return model_version('10m')


def version_for_horizon(horizon):
    if horizon == '10m':
        return current_version()
    from webapp.service.xgb_live import model_version, one_day_version
    return one_day_version() if horizon == '1d' else model_version(horizon)


def daily_lead(horizon):
    """Days between origin and target of the published forecasts for ``horizon``."""
    if horizon != '1d':
        return 1
    from webapp.service.xgb_live import one_day_lead
    return one_day_lead()


def publish_one_day(daily, farm_days):
    """Issued 1-day forecast (DAILY_FORECAST_ISSUE_TIME): lead 2 from the last complete
    day, saved from the issue time onwards; returns (origin, records of that origin)."""
    from webapp.service import xgb_live

    version, lead = xgb_live.one_day_version(), xgb_live.one_day_lead()
    now = store.local_time()
    complete = set(farm_days)
    origin = xgb_live.one_day_issued_origin(farm_days[-1], now)
    if origin in complete and not store.has_prediction(version, origin, '1d'):
        # A forecast computed after its target day began is a hindsight replay.
        kind = 'live' if now < origin + pd.Timedelta(days=lead) else 'replay'
        store.save_prediction(version, xgb_live.forecast_1d_ahead(daily, origin, lead), kind, horizon='1d')
    for days_back in range(1, 6):
        past_origin = origin - pd.Timedelta(days=days_back)
        if past_origin in complete and not store.has_prediction(version, past_origin, '1d'):
            store.save_prediction(version, xgb_live.forecast_1d_ahead(daily, past_origin, lead),
                                  'replay', horizon='1d')
    return origin, store.predictions_for_origin(version, origin, '1d')


def forecast_10m(window):
    """+10 min forecast = first step of the farm-wide short-horizon XGBoost.

    Chosen over the former LSTM 10m on identical holdout rows (Nov 2025-Oct 2026):
    MAE 116.3 vs 116.7 kW, RMSE 225.4 vs 232.1 kW, ramp-row MAE 799 vs 835 kW.
    """
    from webapp.service import xgb_live
    result = xgb_live.forecast_1h(window)
    target = pd.Timestamp(window['timestamp'].max()) + pd.Timedelta(minutes=10)
    return result.loc[result.target_timestamp.eq(target)].reset_index(drop=True)


def sync():
    with SYNC_LOCK:
        store.state(last_attempt=store.wire_time(store.local_time()))
        latest_rows = store.latest_complete()
        latest = pd.Timestamp(latest_rows[0]['timestamp']) if latest_rows else None
        sheet_error = None
        source_timestamp = None
        try:
            snapshot = fetch_scada_snapshot(timeout=20)
            source_timestamp = snapshot.timestamp
            if latest is None or snapshot.timestamp > latest:
                record_snapshot(snapshot, path=store.DB_PATH)
            store.state(last_success=store.wire_time(store.local_time()), sync_error=None,
                        scada_source_timestamp=store.wire_time(snapshot.timestamp))
        except Exception as error:
            sheet_error = f'SCADA Sheet: {error}'
            store.state(sync_error=sheet_error)
        latest_rows = store.latest_complete()
        return {'ok': sheet_error is None,
                'latest': store.wire_time(latest_rows[0]['timestamp']) if latest_rows else None,
                'source_timestamp': store.wire_time(source_timestamp),
                'error': sheet_error}


def bootstrap(params):
    """Import cloud history once per Node startup; realtime sync is separate."""
    store.state(history_bootstrap_last_attempt=store.wire_time(store.local_time()))
    try:
        frame = fetch_logger_history(timeout=25, mask_invalid_power=False)
        if frame.empty:
            raise ValueError('Cloud export is empty')
        preserve = params.get('preserve_timestamp')
        if preserve:
            frame = frame.loc[frame.timestamp.ne(store.local_time(preserve))]
        imported = record_history(frame, path=store.DB_PATH) if not frame.empty else 0
        store.state(history_bootstrapped_at=store.wire_time(store.local_time()),
                    history_bootstrap_error=None)
        return {'ok': True, 'rows': imported}
    except Exception as error:
        store.state(history_bootstrap_error=str(error))
        return {'ok': False, 'error': str(error)}


def input_window(data, origin, required, keep_high_power=False):
    source = data.loc[data.timestamp.le(origin)].copy()
    source['active_power_kw'] = source.active_power_kw.clip(lower=0) if keep_high_power else source.active_power_kw.clip(0, 3100)
    window, available = contiguous_history(source, required)
    if (window.empty or len(window) != 16 * required
            or not window.groupby('turbine').timestamp.max().eq(origin).all()):
        return None, available
    if not np.isfinite(window.select_dtypes(include='number').to_numpy()).all():
        return None, available
    return window, available


DAILY_REQUIRED_DAYS = 7


def replay_daily_forecasts(daily, daily_origin, model_version):
    """Fill up to five previous daily targets as hindsight forecasts.

    ``xgb_live`` truncates history at each past origin and uses only weather
    runs issued before it (``previous_day{k}``), so replays use no future data.
    """
    from webapp.service import xgb_live

    complete = set(xgb_live.complete_farm_days(daily))
    created = 0
    for days_back in range(1, 6):
        past_origin = daily_origin - pd.Timedelta(days=days_back)
        if past_origin not in complete or store.has_prediction(model_version, past_origin, '1d'):
            continue
        result = xgb_live.forecast_1d(daily, past_origin)
        store.save_prediction(model_version, result, 'replay', horizon='1d')
        created += 1
    return created


def replay_weekly_forecasts(daily, daily_origin, model_version, max_new=3):
    """Backfill past weekly forecasts from weather runs issued before each origin."""
    from webapp.service import xgb_live

    complete = set(xgb_live.complete_farm_days(daily))
    created = 0
    for days_back in range(1, 15):
        past_origin = daily_origin - pd.Timedelta(days=days_back)
        if (past_origin not in complete
                or store.has_prediction(model_version, past_origin, '1w', steps=7)
                or store.has_prediction(model_version, past_origin, '1w', steps=7, kind='replay')):
            continue
        result = xgb_live.forecast_1w(daily, past_origin)
        store.save_prediction(model_version, result, 'replay', horizon='1w')
        created += 1
        if created >= max_new:
            break
    return created


def infer():
    with INFERENCE_LOCK:
        try:
            rows = store.latest_complete()
            if not rows:
                return store.state(inference_status='waiting_data')
            origin = store.local_time(rows[0]['timestamp'])
            age = (store.local_time() - origin).total_seconds()
            if age < -60:
                return store.state(inference_status='future_timestamp', inference_error='SCADA timestamp is ahead of server clock')
            if age > 20 * 60:
                return store.state(inference_status='stale', inference_error=None)
            version = current_version()
            required = SHORT_REQUIRED
            # 40 days: the daily model uses up to 30-day history means (store keeps 45).
            data = load_history(store.DB_PATH, start=origin-pd.Timedelta(days=40), end=origin)
            window, available = input_window(data, origin, required)
            store.state(available_points=available, required_points=required)
            if version == 'missing':
                store.state(inference_status='model_missing', inference_error='Short-horizon model files are missing')
            elif window is None:
                store.state(inference_status='waiting_history', inference_error=None)
            else:
                if not store.has_prediction(version, origin, '10m'):
                    store.save_prediction(version, forecast_10m(window), 'live')
                store.state(inference_status='ready', inference_error=None, forecast_origin=store.wire_time(origin))
                # A bounded startup replay fills the comparison plot. It is explicitly
                # labelled and is not reported as a forecast issued in the past.
                for past_origin in pd.date_range(origin-pd.Timedelta(hours=2), origin-pd.Timedelta(minutes=10), freq='10min'):
                    if store.has_prediction(version, past_origin, '10m'):
                        continue
                    replay_window, _ = input_window(data, past_origin, required)
                    if replay_window is not None:
                        store.save_prediction(version, forecast_10m(replay_window), 'replay')

            from webapp.service import xgb_live
            one_hour_version = xgb_live.model_version('1h')
            one_hour_window, one_hour_available = input_window(data, origin, 144)
            if one_hour_version == 'missing':
                store.state(tft_1h_status='model_missing', tft_1h_available=one_hour_available)
            elif one_hour_window is None:
                store.state(tft_1h_status='waiting_history', tft_1h_available=one_hour_available,
                            tft_1h_required=144)
            else:
                try:
                    if not store.has_prediction(one_hour_version, origin, '1h', steps=6):
                        result = xgb_live.forecast_1h(one_hour_window)
                        store.save_prediction(one_hour_version, result, 'live', horizon='1h')
                    replay_error = None
                    for past_origin in pd.date_range(
                        origin-pd.Timedelta(hours=2), origin-pd.Timedelta(minutes=10), freq='10min'
                    ):
                        steps = min(6, int((origin-past_origin) / pd.Timedelta(minutes=10)))
                        if store.has_prediction(one_hour_version, past_origin, '1h',
                                                steps=steps, kind='replay'):
                            continue
                        replay_window, _ = input_window(data, past_origin, 144)
                        if replay_window is None:
                            continue
                        replay = xgb_live.forecast_1h(replay_window)
                        replay = replay[replay.target_timestamp.le(origin)]
                        if len(replay) == 16 * steps:
                            store.save_prediction(one_hour_version, replay, 'replay', horizon='1h')
                    one_hour_records = store.predictions_for_origin(one_hour_version, origin, '1h')
                    store.state(tft_1h_status='ready', tft_1h_available=one_hour_available,
                                tft_1h_required=144, tft_1h_error=None,
                                tft_1h_replay_error=replay_error,
                                tft_1h_generated_at=store.wire_time(one_hour_records[0]['generated_at'])
                                if one_hour_records else None)
                except Exception as error:
                    store.state(tft_1h_status='error', tft_1h_error=str(error)[:500])

            daily = xgb_live.complete_daily_history(data)
            farm_days = xgb_live.complete_farm_days(daily)
            daily_days = len(farm_days)
            one_day_version = xgb_live.model_version('1d')
            if one_day_version == 'missing':
                store.state(tft_1d_status='model_missing', tft_1d_complete_days=daily_days)
            elif daily_days < DAILY_REQUIRED_DAYS:
                store.state(tft_1d_status='waiting_history', tft_1d_complete_days=daily_days,
                            tft_1d_required_days=DAILY_REQUIRED_DAYS)
            else:
                daily_origin = farm_days[-1]
                try:
                    if not store.has_prediction(one_day_version, daily_origin, '1d'):
                        result = xgb_live.forecast_1d(daily, daily_origin)
                        store.save_prediction(one_day_version, result, 'live', horizon='1d')
                    one_day_records = store.predictions_for_origin(one_day_version, daily_origin, '1d')
                    replay_error = None
                    try:
                        replay_daily_forecasts(daily, daily_origin, one_day_version)
                    except Exception as error:
                        replay_error = str(error)[:500]
                    # With an issue time the published forecast is the lead-2 one; the
                    # lead-1 records above keep being stored as the fallback.
                    if xgb_live.one_day_issue_time() is not None:
                        _, one_day_records = publish_one_day(daily, farm_days)
                    store.state(tft_1d_status='ready', tft_1d_complete_days=daily_days,
                                tft_1d_required_days=DAILY_REQUIRED_DAYS, tft_1d_error=None,
                                tft_1d_replay_error=replay_error,
                                tft_1d_generated_at=store.wire_time(one_day_records[0]['generated_at'])
                                if one_day_records else None)
                except Exception as error:
                    store.state(tft_1d_status='error', tft_1d_error=str(error)[:500])
            one_week_version = xgb_live.model_version('1w')
            if one_week_version == 'missing':
                store.state(tft_1w_status='model_missing', tft_1w_complete_days=daily_days)
            elif daily_days < DAILY_REQUIRED_DAYS:
                store.state(tft_1w_status='waiting_history', tft_1w_complete_days=daily_days,
                            tft_1w_required_days=DAILY_REQUIRED_DAYS)
            else:
                daily_origin = farm_days[-1]
                try:
                    if not store.has_prediction(one_week_version, daily_origin, '1w', steps=7):
                        result = xgb_live.forecast_1w(daily, daily_origin)
                        store.save_prediction(one_week_version, result, 'live', horizon='1w')
                        store.state(tft_1w_weather_source='Open-Meteo Previous Runs (GFS, ECMWF IFS, ICON)',
                                    tft_1w_weather_fetched_at=store.wire_time(store.local_time()))
                    one_week_records = store.predictions_for_origin(one_week_version, daily_origin, '1w')
                    replay_error = None
                    try:
                        replay_weekly_forecasts(daily, daily_origin, one_week_version)
                    except Exception as error:
                        replay_error = str(error)[:500]
                    store.state(tft_1w_status='ready', tft_1w_complete_days=daily_days,
                                tft_1w_required_days=DAILY_REQUIRED_DAYS, tft_1w_error=None,
                        tft_1w_replay_error=replay_error,
                                tft_1w_generated_at=store.wire_time(one_week_records[0]['generated_at'])
                                if one_week_records else None)
                except Exception as error:
                    store.state(tft_1w_status='error', tft_1w_error=str(error)[:500])
            # Trial NSMO bulletins: isolated so a failure never affects the deployed models.
            try:
                from webapp.service import nsmo_trial
                trial = nsmo_trial.run(data)
                store.state(trial_status=trial.get('status'), trial_error=None)
            except Exception as error:
                store.state(trial_status='error', trial_error=str(error)[:500])
            return store.state()
        except Exception as error:
            return store.state(inference_status='error', inference_error=str(error))


# Ramp warning: the farm's ~80% 1h band reaches >= 10 MW away from current output.
# Holdout (Nov 2025-Oct 2026): flags 49% of actual >= 8 MW 1h swings with 57%
# precision, vs a 17% base rate. It signals risk, not a certain ramp.
RAMP_ALERT_KW = 10000.0
RAMP_EVENT_KW = 8000.0


def ramp_risk(current_rows, one_hour_rows):
    """Farm-level swing risk for the next hour from the latest 1h forecast and band."""
    if not current_rows or not one_hour_rows:
        return None
    now = sum(float(r['active_power_kw']) for r in current_rows)
    steps = {}
    for record in one_hour_rows:
        steps.setdefault(record['target'], []).append(record)
    if len(steps) != 6 or any(len(items) != 16 for items in steps.values()):
        return None
    if any(r.get('power_low') is None or r.get('power_high') is None for r in one_hour_rows):
        return {'available': False}
    point = [sum(r['power'] for r in items) for items in steps.values()]
    low = min(sum(r['power_low'] for r in items) for items in steps.values())
    high = max(sum(r['power_high'] for r in items) for items in steps.values())
    up, down = high - now, now - low
    direction = 'up' if up >= down else 'down'
    return {'available': True, 'alert': max(up, down) >= RAMP_ALERT_KW, 'direction': direction,
            'now_kw': now, 'low_kw': low, 'high_kw': high,
            'expected_change_kw': max(point, key=lambda value: abs(value - now)) - now,
            'alert_threshold_kw': RAMP_ALERT_KW, 'event_kw': RAMP_EVENT_KW,
            'holdout_precision': 0.57, 'holdout_recall': 0.49}


def snapshot():
    rows = store.latest_complete()
    status = store.state()
    version = current_version()
    one_hour_version = version_for_horizon('1h')
    one_day_version = version_for_horizon('1d')
    one_week_version = version_for_horizon('1w')
    payload = {'status': status, 'bounds': store.bounds(), 'server_time': store.wire_time(store.local_time()),
               'horizons': [{'id':'10m','model':'XGBoost','active':version != 'missing',
                             'experiment_active':False},
                            {'id':'1h','model':'XGBoost','active':one_hour_version != 'missing',
                             'status':status.get('tft_1h_status','waiting_data')},
                            {'id':'1d','model':'XGBoost','active':one_day_version != 'missing',
                             'status':status.get('tft_1d_status','waiting_data')},
                            {'id':'1w','model':'XGBoost','active':one_week_version != 'missing',
                             'status':status.get('tft_1w_status','waiting_data')}], 'turbines': []}
    if not rows:
        return payload
    origin = store.local_time(rows[0]['timestamp'])
    next_time = origin+pd.Timedelta(minutes=10)
    predictions = store.predictions(version, origin, next_time)
    matched = {r['turbine']: r for r in predictions if store.local_time(r['target']) == origin}
    following = {r['turbine']: r for r in predictions if store.local_time(r['origin']) == origin}
    one_hour_rows = store.predictions_for_origin(one_hour_version, origin, '1h') if one_hour_version != 'missing' else []
    one_hour_future = {r['turbine']:r for r in one_hour_rows if store.local_time(r['target']) == origin+pd.Timedelta(hours=1)}
    one_hour_past = store.predictions(one_hour_version, origin, origin, '1h') if one_hour_version != 'missing' else []
    one_hour_matched = {r['turbine']:r for r in one_hour_past}
    payload['ramp_risk'] = ramp_risk(rows, one_hour_rows)
    daily_actual_rows = store.latest_complete_daily()
    daily_origin = store.local_time(daily_actual_rows[0]['timestamp']) if daily_actual_rows else None
    from webapp.service import xgb_live
    one_day_lead = xgb_live.one_day_lead()
    one_day_origin = xgb_live.one_day_issued_origin(daily_origin, store.local_time()) if daily_origin else None
    daily_forecast_rows = store.predictions_for_origin(one_day_version, one_day_origin, '1d') if daily_origin and one_day_version != 'missing' else []
    daily_future = {r['turbine']:r for r in daily_forecast_rows}
    daily_matched_rows = store.predictions(one_day_version, daily_origin, daily_origin, '1d', one_day_lead) if daily_origin and one_day_version != 'missing' else []
    daily_matched = {r['turbine']:r for r in daily_matched_rows}
    weekly_forecast_rows = store.predictions_for_origin(one_week_version, daily_origin, '1w') if daily_origin and one_week_version != 'missing' else []
    weekly_future = {}
    for forecast in weekly_forecast_rows:
        weekly_future.setdefault(forecast['turbine'], []).append(forecast['power'])
    weekly_matched_rows = store.predictions(one_week_version, daily_origin, daily_origin, '1w') if daily_origin and one_week_version != 'missing' else []
    weekly_matched = {r['turbine']:r for r in weekly_matched_rows}
    daily_actual = {r['turbine']:r for r in daily_actual_rows}
    for row in rows:
        previous, future = matched.get(row['turbine']), following.get(row['turbine'])
        payload['turbines'].append({**row, 'timestamp':store.wire_time(row['timestamp']),
            'matched_power_kw': previous['power'] if previous else None,
            'matched_kind': previous['kind'] if previous else None,
            'forecast_power_kw': future['power'] if future else None,
            'matched_1h_power_kw':one_hour_matched.get(row['turbine'],{}).get('power'),
            'forecast_1h_power_kw':one_hour_future.get(row['turbine'],{}).get('power'),
            'daily_active_power_kw':daily_actual.get(row['turbine'],{}).get('active_power_kw'),
            'matched_1d_power_kw':daily_matched.get(row['turbine'],{}).get('power'),
            'matched_1d_kind':daily_matched.get(row['turbine'],{}).get('kind'),
            'forecast_1d_power_kw':daily_future.get(row['turbine'],{}).get('power'),
            'matched_1w_power_kw':weekly_matched.get(row['turbine'],{}).get('power'),
            'matched_1w_kind':weekly_matched.get(row['turbine'],{}).get('kind'),
            'forecast_1w_mean_power_kw':sum(weekly_future[row['turbine']])/7
            if len(weekly_future.get(row['turbine'],[])) == 7 else None})
    payload.update(origin=store.wire_time(origin), target=store.wire_time(next_time),
                   age_seconds=max(0,(store.local_time()-origin).total_seconds()), model_version=version,
                   generated_at=store.wire_time(next(iter(following.values()))['generated_at']) if following else None,
                   targets={'10m':store.wire_time(origin+pd.Timedelta(minutes=10)),
                            '1h':store.wire_time(origin+pd.Timedelta(hours=1)),
                            '1d':store.wire_time(one_day_origin+pd.Timedelta(days=one_day_lead)) if daily_origin else None,
                            '1w_start':store.wire_time(daily_origin+pd.Timedelta(days=1)) if daily_origin else None,
                            '1w':store.wire_time(daily_origin+pd.Timedelta(days=7)) if daily_origin else None},
                   daily_origin=store.wire_time(daily_origin) if daily_origin else None,
                   one_day_origin=store.wire_time(one_day_origin) if one_day_origin is not None else None,
                   one_day_issue_time=(lambda t: f'{int(t.total_seconds()//3600):02d}:{int(t.total_seconds()%3600//60):02d}'
                                       if t is not None else None)(xgb_live.one_day_issue_time()))
    return payload


def history(params, measurements=None, forecasts=None, experiment_forecasts=None):
    horizon = params.get('horizon','10m')
    if horizon not in ('10m','1h','1d','1w'):
        raise ValueError('Unknown forecast horizon')
    start, end = store.time_range(params['start'], params['end'], 21 if horizon == '1w' else 7)
    turbine = int(params.get('turbine',0))
    if turbine not in range(17):
        raise ValueError('Turbine must be 0 (farm) or 1..16')
    measurements = store.measurements(start,end) if measurements is None else measurements
    forecasts = (store.predictions(version_for_horizon(horizon),start,end,horizon,daily_lead(horizon))
                 if forecasts is None else forecasts)
    experiment_forecasts = []
    if params.get('turbine_series') == '1':
        maximum = pd.Timedelta(days=21 if horizon == '1w' else 7) if horizon in ('1d', '1w') else pd.Timedelta(hours=1)
        if end-start > maximum:
            raise ValueError('Turbine history range is too long')
        return {'turbines': {str(t): history(
            {**params, 'turbine_series':'0', 'turbine':t}, measurements, forecasts, experiment_forecasts)['points']
            for t in range(1,17)}}
    actual_groups, forecast_groups, experiment_groups = {}, {}, {}
    if horizon in ('1d', '1w') and measurements:
        daily_frame = pd.DataFrame(measurements)
        daily_frame['timestamp'] = pd.to_datetime(daily_frame['timestamp'])
        daily_frame['day'] = daily_frame.timestamp.dt.normalize()
        daily = daily_frame.groupby(['day','turbine'],as_index=False).agg(
            active_power_kw=('active_power_kw','mean'), sample_count=('active_power_kw','count'))
        daily = daily[daily.sample_count.eq(144)]
        for row in daily.itertuples(index=False):
            if not turbine or int(row.turbine) == turbine:
                actual_groups.setdefault(pd.Timestamp(row.day).isoformat(),[]).append(
                    {'turbine':int(row.turbine),'active_power_kw':float(row.active_power_kw)})
    else:
        for row in measurements:
            if not turbine or row['turbine'] == turbine:
                actual_groups.setdefault(row['timestamp'],[]).append(row)
    for row in forecasts:
        if not turbine or row['turbine'] == turbine:
            forecast_groups.setdefault(row['target'],[]).append(row)
    for row in experiment_forecasts:
        if not turbine or row['turbine'] == turbine:
            experiment_groups.setdefault(row['target'],[]).append(row)
    # Insert explicit empty slots so charts never bridge missing SCADA intervals.
    cadence = '1D' if horizon in ('1d', '1w') else '10min'
    stamps = {t.isoformat() for t in pd.date_range(start.ceil(cadence),end.floor(cadence),freq=cadence)}
    stamps.update(actual_groups)
    stamps.update(forecast_groups)
    stamps.update(experiment_groups)
    count = 1 if turbine else 16
    points = []
    pairs = []  # (forecast, actual, kind) at timestamps with both values
    for timestamp in sorted(stamps):
        observed, predicted = actual_groups.get(timestamp,[]), forecast_groups.get(timestamp,[])
        experiment_predicted = experiment_groups.get(timestamp,[])
        actual = sum(r['active_power_kw'] for r in observed) if len(observed)==count else None
        power = sum(r['power'] for r in predicted) if len(predicted)==count else None
        experiment_power = sum(r['power'] for r in experiment_predicted) if len(experiment_predicted)==count else None
        kind = ('replay' if any(r['kind']=='replay' for r in predicted) else 'live') if power is not None else None
        # ~80% band: per-turbine bands summed for the farm (holdout farm coverage 87% daily).
        complete_band = power is not None and all(r.get('power_low') is not None and r.get('power_high') is not None
                                                  for r in predicted)
        low = sum(r['power_low'] for r in predicted) if complete_band else None
        high = sum(r['power_high'] for r in predicted) if complete_band else None
        winds = [r['weather_wind_m_s'] for r in predicted if r.get('weather_wind_m_s') is not None]
        weather_wind = sum(winds) / len(winds) if winds else None
        experiment_kind = ('replay' if any(r['kind']=='replay' for r in experiment_predicted) else 'live') if experiment_power is not None else None
        points.append({'timestamp':store.wire_time(timestamp), 'actual':actual, 'predicted':power, 'kind':kind,
                       'predicted_low':low, 'predicted_high':high, 'weather_wind_m_s':weather_wind,
                       'experiment_predicted':experiment_power, 'experiment_kind':experiment_kind})
        # Live and backfilled replay predictions are both comparable when
        # actual SCADA exists for their target timestamp.
        if actual is not None and power is not None:
            pairs.append((power, actual, kind))
    return {'points':points, 'metrics':error_metrics(pairs, TURBINE_CAPACITY_KW * count)}


# Rated power per turbine (Vien An: 16 x 3.1 MW). nMAE/nRMSE are normalised by the
# installed capacity of what is shown (farm 49.6 MW or one turbine 3.1 MW).
TURBINE_CAPACITY_KW = 3100.0


def error_metrics(pairs, capacity_kw):
    """Accuracy of recorded forecasts against measurements.

    MAE/RMSE/bias in kW, and nMAE/nRMSE in % of installed capacity: the usual
    wind-power normalisation. MAPE is not reported: dividing by actual power,
    which is often near zero, makes it unstable and misleading for wind.
    ``count_live`` / ``count_replay`` separate forecasts issued in real time
    from hindsight replays computed with data available before each origin.
    """
    if not pairs:
        return {'count': 0, 'count_live': 0, 'count_replay': 0, 'mae': None, 'rmse': None,
                'bias': None, 'nmae_percent': None, 'nrmse_percent': None, 'capacity_kw': capacity_kw}
    errors = [forecast - actual for forecast, actual, _ in pairs]
    mae = sum(abs(e) for e in errors) / len(errors)
    rmse = math.sqrt(sum(e * e for e in errors) / len(errors))
    return {'count': len(errors),
            'count_live': sum(kind == 'live' for *_, kind in pairs),
            'count_replay': sum(kind == 'replay' for *_, kind in pairs),
            'mae': mae, 'rmse': rmse, 'bias': sum(errors) / len(errors),
            'nmae_percent': 100 * mae / capacity_kw, 'nrmse_percent': 100 * rmse / capacity_kw,
            'capacity_kw': capacity_kw}


def export(params):
    import csv
    import io
    kind = params.get('kind','scada')
    if kind not in ('scada','forecasts'):
        raise ValueError('Unknown export kind')
    horizon = params.get('horizon','10m')
    start,end = store.time_range(params['start'],params['end'],21 if horizon == '1w' else 7)
    if kind == 'scada':
        rows = store.measurements(start,end)
    else:
        rows = [dict(row, model_name=f'XGBoost {horizon}') for row in
                store.predictions(version_for_horizon(horizon),start,end,horizon,daily_lead(horizon))]
    turbine = int(params.get('turbine',0))
    if turbine not in range(17):
        raise ValueError('Invalid turbine')
    if turbine:
        rows = [row for row in rows if row['turbine']==turbine]
    for row in rows:
        for key in ('timestamp','origin','target','generated_at'):
            if key in row:
                row[key] = store.wire_time(row[key])
    buffer = io.StringIO()
    if rows:
        writer = csv.DictWriter(buffer,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return buffer.getvalue()


def log(params):
    start, end = params.get('start'), params.get('end')
    turbine = int(params.get('turbine', 0))
    horizon = params.get('horizon', '10m')
    limit, offset = int(params.get('limit', 100)), int(params.get('offset', 0))
    if not 1 <= limit <= 20000 or offset < 0:
        raise ValueError('Invalid pagination values')
    if params.get('view', 'measurements') == 'forecasts':
        return store.log_forecast_records(version_for_horizon(horizon), start, end, turbine, horizon, limit, offset)
    return store.log_records(version_for_horizon(horizon), start, end, turbine, horizon, limit, offset)


def handle(message):
    request_id = message.get('id')
    try:
        method = message.get('method')
        if method in ('snapshot','sync','infer'):
            result = globals()[method]()
        elif method in ('history','export','log','bootstrap'):
            result = globals()[method](message.get('params',{}))
        elif method == 'auth':
            params = message.get('params', {})
            result = auth_store.dispatch(params.get('action', ''), params)
        elif method == 'trial':
            from webapp.service import nsmo_trial
            params = message.get('params', {})
            result = nsmo_trial.dispatch(params.get('action', ''), params)
        elif method == 'report':
            from webapp.service import report
            params = message.get('params', {})
            result = report.dispatch(params.get('action', ''), params)
        else:
            raise ValueError('Unknown worker method')
        response = {'id':request_id,'result':result}
        encoded = json.dumps(response,ensure_ascii=False,allow_nan=False)
    except Exception as error:
        encoded = json.dumps({'id':request_id,'error':str(error)},ensure_ascii=False)
    with OUTPUT_LOCK:
        print(encoded,flush=True)


def main():
    store.initialize()
    auth_store.initialize()
    from webapp.service import report
    report.initialize()
    from webapp.service import nsmo_trial
    nsmo_trial.initialize()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            pool.submit(handle,message)


if __name__ == '__main__':
    main()
