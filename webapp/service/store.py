"""Bounded SQL queries, explicit Vietnam time and durable prediction records."""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

from webapp.providers.scada import DEFAULT_DB_PATH, _ensure_schema

DB_PATH = Path(os.environ.get("FORECAST_DB", DEFAULT_DB_PATH)).resolve()
ZONE = "Asia/Ho_Chi_Minh"
# Frame column -> forecast_records column for optional extras.
OPTIONAL_FORECAST_FIELDS = {"forecast_low_kw": "power_low", "forecast_high_kw": "power_high",
                            "weather_wind_m_s": "weather_wind_m_s"}
OPTIONAL_FORECAST_COLUMNS = tuple(OPTIONAL_FORECAST_FIELDS.values())


def local_time(value=None):
    stamp = pd.Timestamp.now(tz=ZONE) if value is None else pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("Invalid timestamp")
    return stamp.tz_convert(ZONE).tz_localize(None) if stamp.tzinfo else stamp


def wire_time(value):
    return local_time(value).tz_localize(ZONE).isoformat() if value is not None else None


@contextmanager
def connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH, timeout=15) as db:
        db.row_factory = sqlite3.Row
        yield db


def initialize():
    with connection() as db:
        _ensure_schema(db)
        existing = db.execute("PRAGMA table_info(forecast_records)").fetchall()
        primary_key = [row["name"] for row in sorted(existing, key=lambda row: row["pk"]) if row["pk"]]
        expected_key = ["model_version", "horizon", "origin", "target", "turbine"]
        if primary_key and primary_key != expected_key:
            db.execute("ALTER TABLE forecast_records RENAME TO forecast_records_legacy")
            db.execute("""CREATE TABLE forecast_records (
                model_version TEXT NOT NULL, horizon TEXT NOT NULL,
                origin TEXT NOT NULL, target TEXT NOT NULL, turbine INTEGER NOT NULL,
                power REAL NOT NULL, generated_at TEXT NOT NULL, kind TEXT NOT NULL,
                PRIMARY KEY(model_version,horizon,origin,target,turbine)
            )""")
            db.execute("""INSERT OR IGNORE INTO forecast_records
                SELECT model_version,horizon,origin,target,turbine,power,generated_at,kind
                FROM forecast_records_legacy""")
            db.execute("DROP TABLE forecast_records_legacy")
        elif not existing:
            db.execute("""CREATE TABLE IF NOT EXISTS forecast_records (
            model_version TEXT NOT NULL, horizon TEXT NOT NULL,
            origin TEXT NOT NULL, target TEXT NOT NULL, turbine INTEGER NOT NULL,
            power REAL NOT NULL, generated_at TEXT NOT NULL, kind TEXT NOT NULL,
            PRIMARY KEY(model_version,horizon,origin,target,turbine)
        )""")
        # Optional per-row extras (nullable, so older rows and models stay valid):
        # an ~80% prediction band and the forecast wind used for daily targets.
        columns = {row["name"] for row in db.execute("PRAGMA table_info(forecast_records)")}
        for column in OPTIONAL_FORECAST_COLUMNS:
            if column not in columns:
                db.execute(f"ALTER TABLE forecast_records ADD COLUMN {column} REAL")
        db.execute("CREATE INDEX IF NOT EXISTS forecast_target ON forecast_records(model_version,horizon,target)")
        db.execute("""CREATE TABLE IF NOT EXISTS service_state (
            key TEXT PRIMARY KEY, value TEXT
        )""")


def state(**values):
    with connection() as db:
        if values:
            db.executemany("INSERT OR REPLACE INTO service_state VALUES (?, ?)",
                           [(key, str(value) if value is not None else None) for key, value in values.items()])
        return {row['key']: row['value'] for row in db.execute('SELECT * FROM service_state')}


def bounds():
    with connection() as db:
        row = db.execute('SELECT MIN(timestamp), MAX(timestamp) FROM scada_history').fetchone()
    return [wire_time(v) for v in row]


def latest_complete():
    with connection() as db:
        row = db.execute("""SELECT timestamp FROM scada_history
            GROUP BY timestamp HAVING COUNT(DISTINCT turbine)=16
            ORDER BY timestamp DESC LIMIT 1""").fetchone()
        if not row:
            return []
        return [dict(r) for r in db.execute(
            'SELECT * FROM scada_history WHERE timestamp=? ORDER BY turbine', (row[0],))]


def latest_complete_daily():
    with connection() as db:
        day = db.execute("""WITH complete AS (
                SELECT date(timestamp) AS day,turbine
                FROM scada_history GROUP BY date(timestamp),turbine HAVING COUNT(*)=144
            ) SELECT day FROM complete GROUP BY day HAVING COUNT(*)=16 ORDER BY day DESC LIMIT 1""").fetchone()
        if not day:
            return []
        return [dict(row) for row in db.execute("""SELECT date(timestamp) AS timestamp,turbine,
                AVG(active_power_kw) AS active_power_kw,AVG(temperature_c) AS temperature_c,
                AVG(wind_speed_m_s) AS wind_speed_m_s,AVG(wind_direction_deg) AS wind_direction_deg
            FROM scada_history WHERE date(timestamp)=? GROUP BY turbine ORDER BY turbine""", (day[0],))]


def has_prediction(version, origin, horizon='10m', steps=1, kind=None):
    with connection() as db:
        sql = "SELECT COUNT(*) FROM forecast_records WHERE model_version=? AND horizon=? AND origin=?"
        values = [version, horizon, local_time(origin).isoformat()]
        if kind is not None:
            sql += " AND kind=?"
            values.append(kind)
        count = db.execute(sql, values).fetchone()[0]
    return count == 16 * steps


def save_prediction(version, frame, kind, horizon='10m'):
    generated = local_time().isoformat()

    def optional(record, field):
        value = getattr(record, field, None)
        return None if value is None or pd.isna(value) else float(value)

    rows = [(version, horizon, local_time(r.timestamp).isoformat(), local_time(r.target_timestamp).isoformat(),
             int(r.turbine), float(r.forecast_power_kw), generated, kind,
             *(optional(r, field) for field in OPTIONAL_FORECAST_FIELDS))
            for r in frame.itertuples(index=False)]
    expected = {'10m':16, '1h':96, '1d':16, '1w':112}.get(horizon)
    valid_count = len(rows) == expected
    expected_pairs = expected
    if horizon == '1h' and kind == 'replay':
        valid_count = len(rows) in {16 * step for step in range(1, 7)}
        expected_pairs = len(rows)
    if (expected is None or not valid_count or {r[4] for r in rows} != set(range(1,17))
            or len({r[2] for r in rows}) != 1
            or len({(r[3],r[4]) for r in rows}) != expected_pairs):
        raise ValueError(f'Forecast has an invalid shape for horizon {horizon}')
    with connection() as db:
        columns = ('model_version,horizon,origin,target,turbine,power,generated_at,kind,'
                   + ','.join(OPTIONAL_FORECAST_COLUMNS))
        db.executemany(f'INSERT OR IGNORE INTO forecast_records ({columns}) '
                       f'VALUES ({",".join("?" * (8 + len(OPTIONAL_FORECAST_COLUMNS)))})', rows)
        cutoff = (local_time(frame.timestamp.max()) - pd.Timedelta(days=45)).isoformat()
        db.execute('DELETE FROM forecast_records WHERE origin < ?', (cutoff,))


def predictions(version, start, end, horizon='10m', daily_lead=1):
    """Best forecast per (target, turbine). ``daily_lead``: days between origin and target for 1d."""
    with connection() as db:
        return [dict(row) for row in db.execute("""WITH ranked AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY target,turbine
                ORDER BY CASE WHEN kind='live' THEN 0 ELSE 1 END,origin DESC,generated_at DESC) AS rank
            FROM forecast_records WHERE model_version=? AND horizon=? AND target>=? AND target<=?
              AND (horizon!='1h' OR datetime(origin,'+60 minutes')=datetime(target))
              AND (horizon!='1d' OR datetime(origin,?)=datetime(target))
              AND (horizon!='1w' OR kind='live' OR datetime(origin,'+1 day')=datetime(target))
        ) SELECT model_version,horizon,origin,target,turbine,power,generated_at,kind,
                 power_low,power_high,weather_wind_m_s FROM ranked
          WHERE rank=1 ORDER BY target,turbine""",
          (version, horizon, local_time(start).isoformat(), local_time(end).isoformat(),
           f'+{int(daily_lead)} day'))]


def predictions_for_origin(version, origin, horizon):
    with connection() as db:
        return [dict(row) for row in db.execute("""SELECT * FROM forecast_records
            WHERE model_version=? AND horizon=? AND origin=? ORDER BY target,turbine""",
            (version, horizon, local_time(origin).isoformat()))]


def time_range(start, end, max_days=7):
    start, end = local_time(start), local_time(end)
    if end < start or end - start > pd.Timedelta(days=max_days):
        raise ValueError(f'Select a time range between 0 and {max_days} days')
    return start, end


def measurements(start, end):
    with connection() as db:
        return [dict(row) for row in db.execute("""SELECT * FROM scada_history
            WHERE timestamp>=? AND timestamp<=? ORDER BY timestamp,turbine""",
            (local_time(start).isoformat(), local_time(end).isoformat()))]


def log_records(version, start=None, end=None, turbine=0, horizon='10m', limit=100, offset=0):
    """Read timestamped SCADA rows with the forecast for the same target time."""
    if horizon not in ('10m', '1h', '1d', '1w'):
        raise ValueError('Unknown forecast horizon')
    if turbine not in range(17):
        raise ValueError('Turbine must be 0 (all) or 1..16')
    if (start is None) != (end is None):
        raise ValueError('Start and end must be provided together')
    if start is not None:
        start, end = time_range(start, end, 21 if horizon == '1w' else 7)
    if horizon == '1w':
        return log_weekly_measurements(version, start, end, turbine, limit, offset)
    if horizon == '1h':
        return log_hourly_measurements(version, start, end, turbine, limit, offset)
    if horizon == '1d':
        day_filters, day_values = [], []
        forecast_filters, forecast_values = ['f.model_version=?', 'f.horizon=?'], [version, horizon]
        if start is not None:
            day_filters.extend(('date(timestamp)>=?', 'date(timestamp)<=?'))
            day_values.extend((start.date().isoformat(), end.date().isoformat()))
            forecast_filters.extend(('f.target>=?', 'f.target<=?'))
            forecast_values.extend((start.isoformat(), end.isoformat()))
        if turbine:
            day_filters.append('turbine=?'); day_values.append(turbine)
            forecast_filters.append('f.turbine=?'); forecast_values.append(turbine)
        daily_where = (' WHERE ' + ' AND '.join(day_filters)) if day_filters else ''
        with connection() as db:
            total = db.execute(f"""SELECT COUNT(*) FROM (
                SELECT date(timestamp),turbine FROM scada_history{daily_where}
                GROUP BY date(timestamp),turbine HAVING COUNT(*)=144
            )""", day_values).fetchone()[0]
            rows = db.execute(f"""WITH daily AS (
                SELECT date(timestamp)||'T00:00:00' AS timestamp,turbine,
                    AVG(active_power_kw) AS active_power_kw,AVG(temperature_c) AS temperature_c,
                    AVG(wind_speed_m_s) AS wind_speed_m_s,AVG(wind_direction_deg) AS wind_direction_deg
                FROM scada_history{daily_where} GROUP BY date(timestamp),turbine HAVING COUNT(*)=144
            ), ranked_forecasts AS (
                SELECT f.*,ROW_NUMBER() OVER (PARTITION BY f.target,f.turbine
                    ORDER BY CASE WHEN f.kind='live' THEN 0 ELSE 1 END,f.origin DESC,f.generated_at DESC) AS row_number
                FROM forecast_records f WHERE {' AND '.join(forecast_filters)}
                    AND (f.horizon!='1w' OR f.kind='live' OR datetime(f.origin,'+1 day')=datetime(f.target))
            ) SELECT d.timestamp,d.turbine,d.active_power_kw,d.temperature_c,d.wind_speed_m_s,d.wind_direction_deg,
                f.power AS forecast_power_kw,f.origin AS forecast_origin,f.target AS forecast_target,
                f.model_version,f.generated_at AS forecast_generated_at,f.kind AS forecast_kind
              FROM daily d LEFT JOIN ranked_forecasts f ON f.target=d.timestamp AND f.turbine=d.turbine AND f.row_number=1
              ORDER BY d.timestamp DESC,d.turbine ASC LIMIT ? OFFSET ?""",
                [*day_values, *forecast_values, limit, offset]).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            for key in ('timestamp','forecast_origin','forecast_target','forecast_generated_at'):
                item[key] = wire_time(item[key])
            result.append(item)
        return {'rows':result,'total':total}
    conditions, values = [], []
    if start is not None:
        conditions.extend(('s.timestamp>=?', 's.timestamp<=?'))
        values.extend((start.isoformat(), end.isoformat()))
    if turbine:
        conditions.append('s.turbine=?')
        values.append(turbine)
    where = (' WHERE ' + ' AND '.join(conditions)) if conditions else ''
    forecast_conditions = ['f.model_version=?', 'f.horizon=?']
    forecast_values = [version, horizon]
    if start is not None:
        forecast_conditions.extend(('f.target>=?', 'f.target<=?'))
        forecast_values.extend((start.isoformat(), end.isoformat()))
    if turbine:
        forecast_conditions.append('f.turbine=?')
        forecast_values.append(turbine)
    with connection() as db:
        total = db.execute(f'SELECT COUNT(*) FROM scada_history s{where}', values).fetchone()[0]
        rows = db.execute(f"""WITH ranked_forecasts AS (
            SELECT f.*, ROW_NUMBER() OVER (PARTITION BY f.target,f.turbine ORDER BY f.generated_at DESC) AS row_number
            FROM forecast_records f WHERE {' AND '.join(forecast_conditions)}
        )
            SELECT s.timestamp, s.turbine, s.active_power_kw,
            s.temperature_c, s.wind_speed_m_s, s.wind_direction_deg,
            f.power AS forecast_power_kw, f.origin AS forecast_origin, f.target AS forecast_target,
            f.model_version, f.generated_at AS forecast_generated_at, f.kind AS forecast_kind
            FROM scada_history s LEFT JOIN ranked_forecasts f
              ON f.target=s.timestamp AND f.turbine=s.turbine AND f.row_number=1{where}
            ORDER BY s.timestamp DESC, s.turbine ASC LIMIT ? OFFSET ?""",
            [*forecast_values, *values, limit, offset]).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        for key in ('timestamp', 'forecast_origin', 'forecast_target', 'forecast_generated_at'):
            item[key] = wire_time(item[key])
        result.append(item)
    return {'rows': result, 'total': total}


def log_hourly_measurements(version, start=None, end=None, turbine=0, limit=100, offset=0):
    """One completed clock hour per turbine, using six ten-minute measurements."""
    conditions, values = [], []
    if start is not None:
        conditions.extend(('s.timestamp>=?', 's.timestamp<=?'))
        values.extend((start.isoformat(), end.isoformat()))
    if turbine:
        conditions.append('s.turbine=?')
        values.append(turbine)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    forecast_conditions = ['f.model_version=?', "f.horizon='1h'",
                           "datetime(f.origin,'+60 minutes')=datetime(f.target)"]
    forecast_values = [version]
    if start is not None:
        forecast_conditions.extend(('f.target>=?', 'f.target<=?'))
        forecast_values.extend((start.isoformat(), end.isoformat()))
    if turbine:
        forecast_conditions.append('f.turbine=?')
        forecast_values.append(turbine)
    hourly = f"""WITH ranked_forecasts AS (
        SELECT f.*, ROW_NUMBER() OVER (PARTITION BY f.target,f.turbine
            ORDER BY f.generated_at DESC) AS row_number
        FROM forecast_records f WHERE {' AND '.join(forecast_conditions)}
    ), hourly AS (
        SELECT substr(s.timestamp,1,13)||':00:00' AS timestamp,s.turbine,
            AVG(s.active_power_kw) AS active_power_kw,
            AVG(s.temperature_c) AS temperature_c,
            AVG(s.wind_speed_m_s) AS wind_speed_m_s,
            AVG(s.wind_direction_deg) AS wind_direction_deg,
            CASE WHEN COUNT(f.power)=6 THEN AVG(f.power) END AS forecast_power_kw,
            CASE WHEN COUNT(f.power)=6 THEN MIN(f.origin) END AS forecast_origin,
            CASE WHEN COUNT(f.power)=6 THEN MAX(f.generated_at) END AS forecast_generated_at,
            COUNT(f.power) AS forecast_points
        FROM scada_history s LEFT JOIN ranked_forecasts f
            ON f.target=s.timestamp AND f.turbine=s.turbine AND f.row_number=1{where}
        GROUP BY substr(s.timestamp,1,13),s.turbine HAVING COUNT(s.timestamp)=6
    )"""
    with connection() as db:
        total = db.execute(hourly + ' SELECT COUNT(*) FROM hourly',
                           [*forecast_values, *values]).fetchone()[0]
        rows = db.execute(hourly + ''' SELECT * FROM hourly
            ORDER BY timestamp DESC,turbine ASC LIMIT ? OFFSET ?''',
            [*forecast_values, *values, limit, offset]).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        for key in ('timestamp', 'forecast_origin', 'forecast_generated_at'):
            item[key] = wire_time(item[key])
        item['forecast_target'] = item['timestamp'] if item['forecast_power_kw'] is not None else None
        item['model_version'] = version if item['forecast_power_kw'] is not None else None
        item['forecast_kind'] = 'live' if item['forecast_power_kw'] is not None else None
        result.append(item)
    return {'rows': result, 'total': total}


def log_weekly_measurements(version, start=None, end=None, turbine=0, limit=100, offset=0):
    """Summarize complete daily measurements by local calendar week."""
    conditions, values = [], []
    if start is not None:
        start_week = start.date() - pd.Timedelta(days=start.weekday())
        end_week = end.date() + pd.Timedelta(days=6 - end.weekday())
        conditions.extend(('date(timestamp)>=?', 'date(timestamp)<=?'))
        values.extend((start_week.isoformat(), end_week.isoformat()))
    if turbine:
        conditions.append('turbine=?')
        values.append(turbine)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    with connection() as db:
        daily = [dict(row) for row in db.execute(f"""SELECT date(timestamp) AS day,turbine,
            AVG(active_power_kw) AS active_power_kw,AVG(temperature_c) AS temperature_c,
            AVG(wind_speed_m_s) AS wind_speed_m_s,AVG(wind_direction_deg) AS wind_direction_deg
            FROM scada_history{where} GROUP BY date(timestamp),turbine HAVING COUNT(*)=144
            ORDER BY day,turbine""", values)]
    if not daily:
        return {'rows': [], 'total': 0}
    forecast_start = pd.Timestamp(daily[0]['day'])
    forecast_end = pd.Timestamp(daily[-1]['day'])
    forecast_by_day = {(row['target'][:10], row['turbine']): row for row in
                       predictions(version, forecast_start, forecast_end, '1w')}
    groups = {}
    for item in daily:
        day = pd.Timestamp(item['day'])
        week = day - pd.Timedelta(days=day.weekday())
        group = groups.setdefault((week, item['turbine']), {'daily': [], 'forecasts': []})
        group['daily'].append(item)
        matched = forecast_by_day.get((item['day'], item['turbine']))
        if matched:
            group['forecasts'].append(matched)
    rows = []
    for (week, turbine_id), group in groups.items():
        observed, matched = group['daily'], group['forecasts']
        mean = lambda key: sum(item[key] for item in observed) / len(observed)
        comparable = len(matched) == len(observed)
        rows.append({'timestamp': wire_time(week), 'period_end': wire_time(week + pd.Timedelta(days=6)),
                     'turbine': turbine_id, 'actual_days': len(observed),
                     'forecast_days': len(matched), 'active_power_kw': mean('active_power_kw'),
                     'temperature_c': mean('temperature_c'), 'wind_speed_m_s': mean('wind_speed_m_s'),
                     'wind_direction_deg': mean('wind_direction_deg'),
                     'forecast_power_kw': sum(row['power'] for row in matched) / len(matched) if comparable else None,
                     'forecast_origin': wire_time(max(row['origin'] for row in matched)) if comparable else None,
                     'forecast_target': wire_time(week) if comparable else None,
                     'model_version': version if comparable else None,
                     'forecast_generated_at': wire_time(max(row['generated_at'] for row in matched)) if comparable else None,
                     'forecast_kind': ('replay' if any(row['kind'] == 'replay' for row in matched) else 'live') if comparable else None})
    rows.sort(key=lambda row: (row['timestamp'], -row['turbine']), reverse=True)
    return {'rows': rows[offset:offset + limit], 'total': len(rows)}


def log_forecast_records(version, start=None, end=None, turbine=0, horizon='1d', limit=100, offset=0):
    """Return every recorded daily forecast, filtered by issue time."""
    if horizon not in ('1d', '1w'):
        raise ValueError('Forecast log is available for daily horizons only')
    if turbine not in range(17):
        raise ValueError('Turbine must be 0 (all) or 1..16')
    if (start is None) != (end is None):
        raise ValueError('Start and end must be provided together')
    conditions = ['model_version=?', 'horizon=?']
    values = [version, horizon]
    if start is not None:
        start, end = time_range(start, end, 21 if horizon == '1w' else 7)
        conditions.extend(('generated_at>=?', 'generated_at<=?'))
        values.extend((start.isoformat(), end.isoformat()))
    if turbine:
        conditions.append('turbine=?')
        values.append(turbine)
    where = ' AND '.join(conditions)
    if horizon == '1w':
        return log_weekly_forecasts(where, values, limit, offset)
    with connection() as db:
        total = db.execute(f'SELECT COUNT(*) FROM forecast_records WHERE {where}', values).fetchone()[0]
        rows = db.execute(f"""WITH daily AS (
            SELECT date(timestamp)||'T00:00:00' AS timestamp,turbine,
                AVG(active_power_kw) AS active_power_kw,AVG(temperature_c) AS temperature_c,
                AVG(wind_speed_m_s) AS wind_speed_m_s,AVG(wind_direction_deg) AS wind_direction_deg
            FROM scada_history GROUP BY date(timestamp),turbine HAVING COUNT(*)=144
        ) SELECT f.target AS timestamp,f.turbine,d.active_power_kw,d.temperature_c,
            d.wind_speed_m_s,d.wind_direction_deg,f.power AS forecast_power_kw,
            f.origin AS forecast_origin,f.target AS forecast_target,f.model_version,
            f.generated_at AS forecast_generated_at,f.kind AS forecast_kind
          FROM forecast_records f LEFT JOIN daily d
            ON d.timestamp=f.target AND d.turbine=f.turbine
          WHERE {' AND '.join('f.'+condition for condition in conditions)}
          ORDER BY f.generated_at DESC,f.target ASC,f.turbine ASC LIMIT ? OFFSET ?""",
            [*values, limit, offset]).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        for key in ('timestamp', 'forecast_origin', 'forecast_target', 'forecast_generated_at'):
            item[key] = wire_time(item[key])
        result.append(item)
    return {'rows': result, 'total': total}


def log_weekly_forecasts(where, values, limit, offset):
    """Group each seven-day forecast run into Monday–Sunday log periods."""
    with connection() as db:
        forecasts = [dict(row) for row in db.execute(
            f'''SELECT * FROM forecast_records WHERE {where} ORDER BY generated_at DESC,target,turbine''', values)]
        if not forecasts:
            return {'rows': [], 'total': 0}
        first_day = min(row['target'][:10] for row in forecasts)
        last_day = max(row['target'][:10] for row in forecasts)
        daily = [dict(row) for row in db.execute('''SELECT date(timestamp) AS day,turbine,
            AVG(active_power_kw) AS active_power_kw,AVG(temperature_c) AS temperature_c,
            AVG(wind_speed_m_s) AS wind_speed_m_s,AVG(wind_direction_deg) AS wind_direction_deg
            FROM scada_history WHERE date(timestamp)>=? AND date(timestamp)<=?
            GROUP BY date(timestamp),turbine HAVING COUNT(*)=144''', (first_day, last_day))]
    actual_by_day = {(row['day'], row['turbine']): row for row in daily}
    groups = {}
    for item in forecasts:
        day = pd.Timestamp(item['target']).normalize()
        week = day - pd.Timedelta(days=day.weekday())
        key = (item['origin'], item['generated_at'], item['kind'], item['turbine'], week)
        groups.setdefault(key, []).append(item)
    rows = []
    for (origin, generated_at, kind, turbine_id, week), forecast_days in groups.items():
        measured = [actual_by_day.get((item['target'][:10], turbine_id)) for item in forecast_days]
        complete = all(item is not None for item in measured)
        mean = lambda key: sum(item[key] for item in measured) / len(measured) if complete else None
        rows.append({'timestamp': wire_time(week), 'period_end': wire_time(week + pd.Timedelta(days=6)),
                     'turbine': turbine_id, 'forecast_days': len(forecast_days),
                     'actual_days': sum(item is not None for item in measured),
                     'active_power_kw': mean('active_power_kw'), 'temperature_c': mean('temperature_c'),
                     'wind_speed_m_s': mean('wind_speed_m_s'), 'wind_direction_deg': mean('wind_direction_deg'),
                     'forecast_power_kw': sum(item['power'] for item in forecast_days) / len(forecast_days),
                     'forecast_origin': wire_time(origin), 'forecast_target': wire_time(week),
                     'model_version': forecast_days[0]['model_version'],
                     'forecast_generated_at': wire_time(generated_at), 'forecast_kind': kind})
    rows.sort(key=lambda row: (row['forecast_generated_at'], row['timestamp'], -row['turbine']), reverse=True)
    return {'rows': rows[offset:offset + limit], 'total': len(rows)}
