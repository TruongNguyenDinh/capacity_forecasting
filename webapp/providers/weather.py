"""Seven daily weather forecasts for the Vien An wind farm.

The site centre is derived from the DNV report's WGS84 / UTM 48N turbine
coordinates (Easting 492389 m, Northing 942156..947967 m). The weather grid
is coarser than the 5.8 km turbine row, so one forecast applies to the farm.
"""
from __future__ import annotations

import json
import math
import os
from datetime import timedelta
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd


SITE_LATITUDE = 8.549627
SITE_LONGITUDE = 104.930838
HOURLY_FIELDS = ('temperature_2m', 'wind_speed_100m', 'wind_direction_100m')


def fetch_weekly_weather(origin: pd.Timestamp, timeout: int = 20,
                         archive: bool = False) -> tuple[pd.DataFrame, dict]:
    """Return seven complete local-day means after ``origin`` or raise.

    Open-Meteo's free endpoint is suitable for local evaluation only. Set
    OPEN_METEO_API_KEY for the licensed customer endpoint in commercial use.
    """
    key = os.environ.get('OPEN_METEO_API_KEY', '').strip()
    endpoint = ('https://single-runs-api.open-meteo.com/v1/forecast' if archive else
                'https://customer-api.open-meteo.com/v1/forecast' if key else
                'https://api.open-meteo.com/v1/forecast')
    params = {
        'latitude': SITE_LATITUDE, 'longitude': SITE_LONGITUDE,
        'hourly': ','.join(HOURLY_FIELDS), 'wind_speed_unit': 'ms',
        'timezone': 'Asia/Ho_Chi_Minh', 'forecast_days': 9 if archive else 8,
        'cell_selection': 'sea',
    }
    if archive:
        utc_origin = pd.Timestamp(origin).tz_localize('Asia/Ho_Chi_Minh').tz_convert('UTC')
        run = utc_origin.normalize() + pd.Timedelta(hours=6)
        params['run'] = run.strftime('%Y-%m-%dT%H:%M')
        params['models'] = 'gfs_global'
    elif key:
        params['apikey'] = key
    request = Request(f'{endpoint}?{urlencode(params)}', headers={'User-Agent': 'capacity-forecasting/1.0'})
    with urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise ValueError('Weather provider returned an invalid response')
    if payload.get('error'):
        raise ValueError(f"Weather provider error: {payload.get('reason', 'invalid response')}")
    units = payload.get('hourly_units', {})
    if (payload.get('timezone') != 'Asia/Ho_Chi_Minh'
            or units.get('temperature_2m') != '°C'
            or units.get('wind_speed_100m') != 'm/s'
            or units.get('wind_direction_100m') != '°'):
        raise ValueError('Weather provider returned unexpected timezone or units')
    hourly = payload.get('hourly', {})
    times = hourly.get('time', [])
    if not times or any(len(hourly.get(field, [])) != len(times) for field in HOURLY_FIELDS):
        raise ValueError('Weather provider returned incomplete hourly arrays')
    buckets: dict[pd.Timestamp, list[tuple[float, float, float]]] = {}
    for index, stamp in enumerate(times):
        day = pd.Timestamp(stamp).normalize()
        values = tuple(hourly[field][index] for field in HOURLY_FIELDS)
        if any(value is None or not math.isfinite(float(value)) for value in values):
            continue
        temperature, speed, direction = map(float, values)
        buckets.setdefault(day, []).append((temperature, speed, direction))
    first_day = pd.Timestamp(origin).normalize() + timedelta(days=1)
    rows = []
    for offset in range(7):
        day = first_day + timedelta(days=offset)
        samples = buckets.get(day, [])
        if len(samples) != 24:
            raise ValueError(f'Weather forecast has {len(samples)}/24 hours for {day.date()}')
        angles = [math.radians(item[2]) for item in samples]
        direction = math.degrees(math.atan2(
            sum(math.sin(angle) for angle in angles),
            sum(math.cos(angle) for angle in angles))) % 360
        rows.append({'timestamp': day,
                     'temperature_c': sum(item[0] for item in samples) / 24,
                     'wind_speed_m_s': sum(item[1] for item in samples) / 24,
                     'wind_direction_deg': direction})
    return pd.DataFrame(rows), {
        'provider': 'Open-Meteo Single Runs (GFS)' if archive else 'Open-Meteo',
        'run': params.get('run'), 'grid_latitude': payload.get('latitude'),
        'grid_longitude': payload.get('longitude'),
        'fetched_at': pd.Timestamp.now(tz='Asia/Ho_Chi_Minh').isoformat(),
    }
