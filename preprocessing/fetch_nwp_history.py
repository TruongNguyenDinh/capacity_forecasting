"""Download archived NWP forecasts for the farm site and build lead-aware daily features.

Open-Meteo's Previous Runs API returns, for every hour, the value that was
forecast ``N`` days before that hour (``*_previous_dayN``). For a forecast made
after local day ``D`` closes, every hour of target day ``D + k`` has a
``previous_day{k}`` value issued no later than the origin, so using lead ``k``
for target day ``D + k`` does not leak future information.

Output per source (one daily row per target day and lead):
    dataset/external/<source>_previous_runs_hourly.csv.gz
    dataset/external/<source>_previous_runs_daily.csv.gz

    python -m preprocessing.fetch_nwp_history --source gfs
    python -m preprocessing.fetch_nwp_history --source ecmwf
    python -m preprocessing.fetch_nwp_history --source icon
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

from webapp.providers.weather import SITE_LATITUDE, SITE_LONGITUDE

ROOT = Path(__file__).resolve().parents[1]
EXTERNAL_DIR = ROOT / "dataset" / "external"
ENDPOINT = "https://previous-runs-api.open-meteo.com/v1/forecast"
MAX_LEAD = 7
TIMEZONE = "Asia/Ho_Chi_Minh"


@dataclass(frozen=True)
class NWPSource:
    key: str
    model: str            # Open-Meteo model id
    speed: str            # hourly wind-speed field
    direction: str        # hourly wind-direction field
    temperature: str | None
    prefix: str           # feature-column prefix


SOURCES = {
    "gfs": NWPSource("gfs", "gfs_global", "wind_speed_100m", "wind_direction_100m", "temperature_2m", "nwp"),
    "ecmwf": NWPSource("ecmwf", "ecmwf_ifs025", "wind_speed_10m", "wind_direction_10m", None, "ecmwf"),
    "icon": NWPSource("icon", "icon_global", "wind_speed_100m", "wind_direction_100m", None, "icon"),
}


def hourly_path(source: str) -> Path:
    return EXTERNAL_DIR / f"{source}_previous_runs_hourly.csv.gz"


def daily_path(source: str) -> Path:
    return EXTERNAL_DIR / f"{source}_previous_runs_daily.csv.gz"


DAILY_PATH = daily_path("gfs")


def _fields(source: NWPSource) -> list[str]:
    return [f for f in (source.speed, source.direction, source.temperature) if f]


def _request(source: NWPSource, start: str, end: str, timeout: int = 60) -> dict:
    hourly = [f"{field}_previous_day{lead}" for field in _fields(source) for lead in range(1, MAX_LEAD + 1)]
    params = {
        "latitude": SITE_LATITUDE, "longitude": SITE_LONGITUDE,
        "hourly": ",".join(hourly), "models": source.model,
        "wind_speed_unit": "ms", "timezone": TIMEZONE, "cell_selection": "sea",
        "start_date": start, "end_date": end,
    }
    request = Request(f"{ENDPOINT}?{urlencode(params)}",
                      headers={"User-Agent": "capacity-forecasting/1.0"})
    for attempt in range(1, 6):
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.load(response)
            break
        except OSError as exc:  # URLError and socket timeouts
            if attempt == 5:
                raise
            print(f"[nwp] {start}..{end} attempt {attempt} failed ({exc}); retrying", flush=True)
            time.sleep(5 * attempt)
    if payload.get("error"):
        raise ValueError(f"Open-Meteo error: {payload.get('reason')}")
    if payload.get("timezone") != TIMEZONE:
        raise ValueError("Unexpected timezone in Open-Meteo response")
    return payload


def fetch_hourly(source: NWPSource, start: pd.Timestamp, end: pd.Timestamp,
                 chunk_days: int = 90) -> pd.DataFrame:
    """Return long hourly rows: time, lead, wind_speed, wind_direction[, temperature]."""
    frames = []
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + pd.Timedelta(days=chunk_days - 1), end)
        hourly = _request(source, f"{cursor:%Y-%m-%d}", f"{chunk_end:%Y-%m-%d}")["hourly"]
        times = pd.to_datetime(hourly["time"])
        for lead in range(1, MAX_LEAD + 1):
            block = {
                "time": times, "lead": lead,
                "wind_speed_m_s": hourly[f"{source.speed}_previous_day{lead}"],
                "wind_direction_deg": hourly[f"{source.direction}_previous_day{lead}"],
            }
            if source.temperature:
                block["temperature_c"] = hourly[f"{source.temperature}_previous_day{lead}"]
            frames.append(pd.DataFrame(block))
        print(f"[nwp:{source.key}] fetched {cursor:%Y-%m-%d}..{chunk_end:%Y-%m-%d}", flush=True)
        cursor = chunk_end + pd.Timedelta(days=1)
        time.sleep(1.0)
    data = pd.concat([f.astype({"wind_speed_m_s": float, "wind_direction_deg": float}) for f in frames],
                     ignore_index=True)
    if "temperature_c" in data:
        data["temperature_c"] = pd.to_numeric(data["temperature_c"], errors="coerce")
    return data.sort_values(["lead", "time"]).reset_index(drop=True)


def daily_features(hourly: pd.DataFrame, prefix: str = "nwp") -> pd.DataFrame:
    """Aggregate complete 24-hour local days per lead into model features."""
    required = ["wind_speed_m_s", "wind_direction_deg"]
    data = hourly.dropna(subset=required).copy()
    data["timestamp"] = data["time"].dt.normalize()
    radians = np.deg2rad(data["wind_direction_deg"])
    data["dir_sin"] = np.sin(radians)
    data["dir_cos"] = np.cos(radians)
    data["wind_cubed"] = data["wind_speed_m_s"] ** 3
    data["above_cut_in"] = data["wind_speed_m_s"].ge(3.0).astype(float)
    aggregations = {
        "hours": ("wind_speed_m_s", "size"),
        f"{prefix}_wind_speed_mean": ("wind_speed_m_s", "mean"),
        f"{prefix}_wind_speed_std": ("wind_speed_m_s", "std"),
        f"{prefix}_wind_speed_max": ("wind_speed_m_s", "max"),
        f"{prefix}_wind_speed_min": ("wind_speed_m_s", "min"),
        f"{prefix}_wind_cubed_mean": ("wind_cubed", "mean"),
        f"{prefix}_hours_above_cut_in": ("above_cut_in", "sum"),
        f"{prefix}_dir_sin": ("dir_sin", "mean"),
        f"{prefix}_dir_cos": ("dir_cos", "mean"),
    }
    if "temperature_c" in data and data["temperature_c"].notna().any():
        aggregations[f"{prefix}_temperature_mean"] = ("temperature_c", "mean")
    daily = data.groupby(["timestamp", "lead"]).agg(**aggregations).reset_index()
    daily = daily.loc[daily["hours"].eq(24)].drop(columns="hours")
    norm = np.hypot(daily[f"{prefix}_dir_sin"], daily[f"{prefix}_dir_cos"]).replace(0, np.nan)
    daily[f"{prefix}_dir_sin"] = daily[f"{prefix}_dir_sin"] / norm
    daily[f"{prefix}_dir_cos"] = daily[f"{prefix}_dir_cos"] / norm
    return daily.sort_values(["lead", "timestamp"]).reset_index(drop=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=SOURCES, default="gfs")
    parser.add_argument("--start", default="2021-10-25")
    parser.add_argument("--end", default=None, help="Inclusive end date (default: yesterday)")
    args = parser.parse_args()
    source = SOURCES[args.source]
    start = pd.Timestamp(args.start)
    end = pd.Timestamp(args.end) if args.end else pd.Timestamp.now().normalize() - pd.Timedelta(days=1)
    EXTERNAL_DIR.mkdir(parents=True, exist_ok=True)
    hourly = fetch_hourly(source, start, end)
    hourly.to_csv(hourly_path(source.key), index=False, compression="infer")
    daily = daily_features(hourly, source.prefix)
    daily.to_csv(daily_path(source.key), index=False, compression="infer", date_format="%Y-%m-%d")
    coverage = daily.groupby("lead")["timestamp"].agg(["min", "max", "size"])
    print(f"[nwp:{source.key}] saved {daily_path(source.key)} rows={len(daily):,}")
    print(coverage.to_string())


if __name__ == "__main__":
    main()
