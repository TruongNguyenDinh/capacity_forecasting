"""Trial NSMO portal bulletins (experimental; never used for official figures).

Three bulletins required by the NSMO portal rules, run alongside the deployed models:

* ``nsmo_day``  15-minute periods for D+1 and D+2, issued at 08:00 on day D, before the
  08:30 deadline at which the D+1 values are fixed.
* ``nsmo_rt``   15-minute periods for the next 4.5 h (18 periods), re-issued at every
  new SCADA sample; a period's value must be issued >= 5 minutes before it starts.
* ``nsmo_week`` 30-minute periods for Monday-Sunday of week W+1, issued before 07:00
  on Tuesday of week W.

Method (no retraining of the XGBoost models): an empirical farm power curve maps the
archived NWP wind (GFS, ECMWF IFS, ICON; Open-Meteo) to farm power, averaged over the
sources. Curves are fitted per weather lead by ``python -m training.fit_nsmo_trial``
on data before the fit cutoff, so the live period is out of sample. The day-ahead
weather uses ``previous_day{k}`` values issued at least k days before each hour, i.e.
before the 08:30 origin; the real-time bulletin adds
the change the curve expects into the current output (factor fitted on data after the
curve cutoff).

Accuracy follows NSMO QĐ 1022/QĐ-NSMO (28/11/2025), Điều 16-17: for each period
APE = |P_forecast - P_actual| / P_rated x 100 %, MAPE = mean APE over the periods of a
day; a period without a bulletin published on time counts as APE 100 %. A day passes
when its MAPE is within the requirement for wind farms (công văn 1499/NSMO-NLTT).
When no real-time bulletin covers a period, the day-ahead value applies (Điều 13.1).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pandas as pd

from webapp.service import store

ROOT = Path(__file__).resolve().parents[2]
TRIAL_DIR = ROOT / "models" / "nsmo_trial"
CURVES_PATH = TRIAL_DIR / "curves.json"
BACKTEST_PATH = TRIAL_DIR / "backtest.json"
CAPACITY_KW = 16 * 3100.0
TURBINE_KW = 3100.0
SOURCES = ("gfs", "ecmwf", "icon")
FIVE = pd.Timedelta(minutes=5)

TRIALS = {
    "nsmo_day": {
        "name": "NSMO ngày tới", "period_minutes": 15, "issue": "08:00 hằng ngày (hạn 08:30)",
        "scope": "Từng chu kỳ 15 phút của ngày D+1 và D+2; giá trị D+1 ấn định lúc 08:30 ngày D.",
        "compare_with": "XGBoost 1 ngày đang chạy (một giá trị trung bình cho cả ngày, chốt 23:51 ngày D)",
    },
    "nsmo_rt": {
        "name": "NSMO chu kỳ tới", "period_minutes": 15, "issue": "mỗi mẫu SCADA mới (10 phút)",
        "scope": "18 chu kỳ 15 phút (4,5 giờ) kế tiếp; mỗi chu kỳ được chốt muộn nhất 5 phút trước khi bắt đầu. "
                 "Chu kỳ không có bản tin chu kỳ tới thì lấy giá trị của bản tin ngày tới.",
        "compare_with": "Giữ nguyên công suất hiện tại (persistence)",
    },
    "nsmo_week": {
        "name": "NSMO tuần tới", "period_minutes": 30, "issue": "trước 07:00 thứ Ba",
        "scope": "Từng chu kỳ 30 phút của 7 ngày tuần W+1 (thứ Hai – Chủ nhật).",
        "compare_with": "Trung bình 7 ngày trước khi phát hành (giữ nguyên)",
    },
}
DAY_ISSUE = pd.Timedelta(hours=8)                # issue time, before the deadline
DAY_DEADLINE = pd.Timedelta(hours=8, minutes=30)  # "Trước 8h30 hàng ngày (ngày D)"
WEEK_ISSUE = pd.Timedelta(hours=6, minutes=30)   # Tuesday, before the 07:00 deadline
WEEK_DEADLINE = pd.Timedelta(hours=7)
RT_PERIODS = 18
# MAPE requirement (%) for wind farms, công văn 1499/NSMO-NLTT (27/12/2024), year 2025.
THRESHOLDS = {"nsmo_week": 18.0, "nsmo_day": 18.0, "nsmo_rt": 14.5}
THRESHOLD_SOURCE = "Công văn 1499/NSMO-NLTT ngày 27/12/2024 – yêu cầu năm 2025 cho nhà máy điện gió"


def trial_end() -> pd.Timestamp:
    """Last day of the trial (inclusive); no bulletin is issued after it."""
    return pd.Timestamp(os.environ.get("TRIAL_END", "2026-12-19")).normalize()


# ----------------------------------------------------------------------------- curves
def load_curves(path: Path = CURVES_PATH) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def fit_curve(wind: np.ndarray, power: np.ndarray, width: float = 0.5, minimum: int = 20) -> dict:
    """Binned mean farm power by forecast wind, lightly smoothed and kept non-decreasing
    below the highest bin (the farm has no cut-out in the observed range)."""
    ok = np.isfinite(wind) & np.isfinite(power)
    if ok.sum() < 500:
        return None
    wind, power = wind[ok], power[ok]
    edges = np.arange(0.0, max(26.0, float(wind.max()) + width), width)
    index = np.digitize(wind, edges) - 1
    centers, values = [], []
    for i in range(len(edges) - 1):
        chosen = power[index == i]
        if len(chosen) >= minimum:
            centers.append(float(edges[i] + width / 2))
            values.append(float(chosen.mean()))
    smooth = pd.Series(values).rolling(3, center=True, min_periods=1).mean().to_numpy()
    smooth = np.maximum.accumulate(np.clip(smooth, 0, CAPACITY_KW))
    return {"wind": centers, "power_kw": [round(float(v), 1) for v in smooth], "samples": int(ok.sum())}


def _wind_at(hourly: pd.DataFrame, lead: int, times: pd.DatetimeIndex) -> np.ndarray:
    rows = hourly.loc[hourly["lead"].eq(lead), ["time", "wind_speed_m_s"]].dropna().sort_values("time")
    if rows.empty:
        return np.full(len(times), np.nan)
    x = rows["time"].to_numpy("datetime64[s]").astype(np.int64)
    t = times.to_numpy("datetime64[s]").astype(np.int64)
    out = np.interp(t, x, rows["wind_speed_m_s"].to_numpy(float))
    # Never extrapolate beyond the hours this lead covers (or across gaps > 1 h).
    position = np.searchsorted(x, t)
    left = np.clip(position - 1, 0, len(x) - 1)
    right = np.clip(position, 0, len(x) - 1)
    valid = (t >= x[0]) & (t <= x[-1]) & ((x[right] - x[left]) <= 3600)
    return np.where(valid, out, np.nan)


def curve_forecast(curves: dict, weather: dict[str, pd.DataFrame], lead: int,
                   times: pd.DatetimeIndex) -> np.ndarray:
    """Mean over sources of curve(wind) at ``times`` using weather lead ``lead``."""
    values = []
    for source in SOURCES:
        curve = curves["curves"].get(source, {}).get(str(lead))
        hourly = weather.get(source)
        if curve is None or hourly is None or hourly.empty:
            continue
        wind = _wind_at(hourly, lead, times)
        values.append(np.where(np.isfinite(wind), np.interp(wind, curve["wind"], curve["power_kw"]), np.nan))
    if not values:
        return np.full(len(times), np.nan)
    with np.errstate(all="ignore"):
        return np.nanmean(np.vstack(values), axis=0)


def period_mids(starts: pd.DatetimeIndex, minutes: int) -> pd.DatetimeIndex:
    return starts + pd.Timedelta(minutes=minutes / 2)


# ----------------------------------------------------------------------------- actuals
def farm_power(frame: pd.DataFrame) -> pd.Series:
    """Farm total per 10-minute timestamp with all 16 turbines reporting."""
    if frame.empty:
        return pd.Series(dtype=float)
    data = frame.assign(timestamp=pd.to_datetime(frame["timestamp"]),
                        active_power_kw=frame["active_power_kw"].clip(0, TURBINE_KW))
    grouped = data.groupby("timestamp").agg(n=("turbine", "nunique"), kw=("active_power_kw", "sum"))
    return grouped.loc[grouped["n"].eq(16), "kw"].sort_index()


def period_actuals(farm: pd.Series, starts: pd.DatetimeIndex, minutes: int) -> np.ndarray:
    """Mean farm power over [start, start + minutes): 10-minute samples linearly
    interpolated to 5 minutes, only between consecutive samples 10 minutes apart."""
    if farm.empty:
        return np.full(len(starts), np.nan)
    index = farm.index
    values = farm.to_numpy(float)
    x = index.to_numpy("datetime64[s]").astype(np.int64)
    out = np.full(len(starts), np.nan)
    steps = minutes // 5
    for i, start in enumerate(starts):
        points = [start + k * FIVE for k in range(steps)]
        t = np.array([p.to_datetime64() for p in points], dtype="datetime64[s]").astype(np.int64)
        position = np.searchsorted(x, t)
        ok = True
        result = []
        for value_time, pos in zip(t, position):
            if pos < len(x) and x[pos] == value_time:
                result.append(values[pos])
            elif 0 < pos < len(x) and x[pos] - x[pos - 1] == 600:
                w = (value_time - x[pos - 1]) / 600
                result.append(values[pos - 1] * (1 - w) + values[pos] * w)
            else:
                ok = False
                break
        if ok:
            out[i] = float(np.mean(result))
    return out


# ----------------------------------------------------------------------------- bulletins
LAGGED_RUNS = 3


def scale_to_level(shape: np.ndarray, level: float | None) -> np.ndarray:
    """Keep the intraday shape, move its daily mean to ``level`` (ratio clipped 0.3-3)."""
    mean = np.nanmean(shape) if np.isfinite(shape).any() else np.nan
    if level is None or not np.isfinite(level) or not np.isfinite(mean) or mean <= 0:
        return np.clip(shape, 0, CAPACITY_KW)
    return np.clip(shape * float(np.clip(level / mean, 0.3, 3.0)), 0, CAPACITY_KW)


def day_ahead(curves: dict, weather: dict, origin_day: pd.Timestamp,
              levels: dict | None = None) -> pd.DataFrame:
    """Issued 08:30 on ``origin_day`` (D). Shape: mean of the curve forecasts from three
    successive runs (D+k uses leads k+1..k+3, all issued >= 48 h before each hour, so
    before 08:30 on D). Level: the XGBoost daily mean for that day from the last complete
    day D-1 (``levels`` {day: farm kW}); without it the curve level is kept."""
    frames = []
    for offset in (1, 2):
        day = origin_day + pd.Timedelta(days=offset)
        starts = pd.date_range(day, periods=96, freq="15min")
        mids = period_mids(starts, 15)
        runs = [curve_forecast(curves, weather, lead, mids) for lead in range(offset + 1, offset + 1 + LAGGED_RUNS)]
        with np.errstate(all="ignore"):
            shape = np.nanmean(np.vstack(runs), axis=0)
        power = scale_to_level(shape, (levels or {}).get(day))
        frames.append(pd.DataFrame({"target": starts, "power_kw": power, "lead_days": offset}))
    return pd.concat(frames, ignore_index=True)


def real_time(curves: dict, weather: dict, origin: pd.Timestamp, current_kw: float,
              issued_at: pd.Timestamp | None = None) -> pd.DataFrame:
    """Next 18 15-minute periods starting >= 5 minutes after the issue time: the current
    output plus ``rt_beta`` x the change the weather curve expects from now to each period
    (only the change is used, so a seasonal bias in the curve level does not leak in)."""
    issued_at = origin if issued_at is None else max(origin, issued_at)
    first = (issued_at + FIVE).ceil("15min")
    starts = pd.date_range(first, periods=RT_PERIODS, freq="15min")
    mids = period_mids(starts, 15)
    curve = curve_forecast(curves, weather, 1, mids)
    now_curve = curve_forecast(curves, weather, 1, pd.DatetimeIndex([origin]))[0]
    beta = float(curves.get("rt_beta", 0.75))
    change = curve - now_curve if np.isfinite(now_curve) else np.zeros(len(curve))
    power = np.where(np.isfinite(change), current_kw + beta * change, current_kw)
    return pd.DataFrame({"target": starts, "power_kw": np.clip(power, 0, CAPACITY_KW)})


def week_start_for(issue_day: pd.Timestamp) -> pd.Timestamp:
    """Monday of week W+1 for an issue on any day of week W."""
    day = pd.Timestamp(issue_day).normalize()
    return day - pd.Timedelta(days=day.weekday()) + pd.Timedelta(days=7)


def week_ahead(curves: dict, forecast: dict, week_start: pd.Timestamp) -> pd.DataFrame:
    """336 30-minute periods of week W+1 from the latest model runs (Open-Meteo forecast API,
    stored with lead 0); the lead-7 curves apply (the longest archived lead)."""
    starts = pd.date_range(week_start, periods=7 * 48, freq="30min")
    renamed = {s: f.assign(lead=7) for s, f in forecast.items()}
    power = curve_forecast(curves, renamed, 7, period_mids(starts, 30))
    return pd.DataFrame({"target": starts, "power_kw": power})


# ----------------------------------------------------------------------------- storage
def initialize():
    with store.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS trial_forecasts (
            trial TEXT NOT NULL, issued_at TEXT NOT NULL, origin TEXT NOT NULL, target TEXT NOT NULL,
            power_kw REAL, available_kw REAL, PRIMARY KEY(trial, issued_at, target))""")
        db.execute("CREATE INDEX IF NOT EXISTS trial_forecasts_target ON trial_forecasts(trial, target)")


def save(trial: str, issued_at: pd.Timestamp, origin: pd.Timestamp, frame: pd.DataFrame, available_kw: float):
    rows = [(trial, store.local_time(issued_at).isoformat(), store.local_time(origin).isoformat(),
             store.local_time(r.target).isoformat(),
             None if not np.isfinite(r.power_kw) else round(float(min(r.power_kw, available_kw)), 1),
             float(available_kw)) for r in frame.itertuples(index=False)]
    with store.connection() as db:
        db.executemany("INSERT OR IGNORE INTO trial_forecasts VALUES (?,?,?,?,?,?)", rows)
        cutoff = (store.local_time(issued_at) - pd.Timedelta(days=45)).isoformat()
        db.execute("DELETE FROM trial_forecasts WHERE issued_at < ?", (cutoff,))


def _issued(trial: str, since: pd.Timestamp) -> bool:
    with store.connection() as db:
        return db.execute("SELECT 1 FROM trial_forecasts WHERE trial=? AND issued_at>=? LIMIT 1",
                          (trial, store.local_time(since).isoformat())).fetchone() is not None


def started_at() -> str | None:
    with store.connection() as db:
        row = db.execute("SELECT MIN(issued_at) FROM trial_forecasts").fetchone()
    return row[0] if row else None


# ----------------------------------------------------------------------------- live
def fetch_forecast(source: str, start: pd.Timestamp, days: int = 16) -> pd.DataFrame:
    """Latest model run for ``days`` days (Open-Meteo forecast API), as hourly rows."""
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen

    from preprocessing.fetch_nwp_history import SOURCES as NWP
    from webapp.providers.weather import SITE_LATITUDE, SITE_LONGITUDE

    spec = NWP[source]
    key = os.environ.get("OPEN_METEO_API_KEY", "").strip()
    host = "customer-api.open-meteo.com" if key else "api.open-meteo.com"
    params = {"latitude": SITE_LATITUDE, "longitude": SITE_LONGITUDE, "hourly": spec.speed,
              "models": spec.model, "wind_speed_unit": "ms", "timezone": "Asia/Ho_Chi_Minh",
              "cell_selection": "sea", "start_date": f"{start:%Y-%m-%d}",
              "end_date": f"{start + pd.Timedelta(days=days - 1):%Y-%m-%d}"}
    if key:
        params["apikey"] = key
    request = Request(f"https://{host}/v1/forecast?{urlencode(params)}",
                      headers={"User-Agent": "capacity-forecasting/1.0"})
    with urlopen(request, timeout=30) as response:
        hourly = json.loads(response.read().decode("utf-8"))["hourly"]
    return pd.DataFrame({"time": pd.to_datetime(hourly["time"]), "lead": 0,
                         "wind_speed_m_s": pd.to_numeric(pd.Series(hourly[spec.speed]), errors="coerce")})


def _archived_weather(day: pd.Timestamp) -> dict:
    from webapp.service import xgb_live
    start, end = day - pd.Timedelta(days=2), day + pd.Timedelta(days=4)
    weather = {}
    for source in SOURCES:
        try:
            weather[source] = xgb_live.weather_hourly(source, start, end)
        except Exception as error:  # one missing source must not stop the bulletin
            print(f"[trial] weather {source}: {error}", flush=True)
    return weather


def run(data: pd.DataFrame, now: pd.Timestamp | None = None) -> dict:
    """Issue whatever bulletin is due. ``data``: recent 10-minute SCADA (all turbines)."""
    curves = load_curves()
    if curves is None:
        return {"status": "model_missing"}
    now = store.local_time(now)
    today = now.normalize()
    if today > trial_end():
        return {"status": "closed"}
    farm = farm_power(data)
    if farm.empty:
        return {"status": "waiting_data"}
    origin = farm.index[-1]
    latest = data.loc[pd.to_datetime(data["timestamp"]).eq(origin)]
    available = TURBINE_KW * int(latest["turbine"].nunique())
    issued = []
    weather = None
    if now >= today + DAY_ISSUE and not _issued("nsmo_day", today + DAY_ISSUE):
        weather = _archived_weather(today)
        save("nsmo_day", now, origin, day_ahead(curves, weather, today, xgb_levels(today)), CAPACITY_KW)
        issued.append("nsmo_day")
    if now - origin <= pd.Timedelta(minutes=20) and not _rt_issued(origin):
        weather = weather or _archived_weather(today)
        save("nsmo_rt", now, origin, real_time(curves, weather, origin, float(farm.iloc[-1]), now), available)
        issued.append("nsmo_rt")
    week_issue = today - pd.Timedelta(days=today.weekday()) + pd.Timedelta(days=1) + WEEK_ISSUE  # Tuesday 06:30
    if now >= week_issue and not _issued("nsmo_week", week_issue):
        start = week_start_for(today)
        forecast = {}
        for source in SOURCES:
            try:
                forecast[source] = fetch_forecast(source, today)
            except Exception as error:
                print(f"[trial] forecast {source}: {error}", flush=True)
        if forecast:
            save("nsmo_week", now, origin, week_ahead(curves, forecast, start), CAPACITY_KW)
            issued.append("nsmo_week")
    return {"status": "ready", "issued": issued}


def xgb_levels(today: pd.Timestamp) -> dict:
    """Farm daily means for D+1/D+2 from the deployed weekly XGBoost run of origin D-1
    (computed after D-1 closed, so available at 08:30 on D)."""
    from webapp.service import xgb_live
    version = xgb_live.model_version("1w")
    if version == "missing":
        return {}
    rows = store.predictions_for_origin(version, today - pd.Timedelta(days=1), "1w")
    levels = {}
    for row in rows:
        target = store.local_time(row["target"])
        levels.setdefault(target, []).append(row["power"])
    return {day: sum(v) for day, v in levels.items() if len(v) == 16}


def _rt_issued(origin: pd.Timestamp) -> bool:
    with store.connection() as db:
        return db.execute("SELECT 1 FROM trial_forecasts WHERE trial='nsmo_rt' AND origin=? LIMIT 1",
                          (store.local_time(origin).isoformat(),)).fetchone() is not None


# ----------------------------------------------------------------------------- evaluation
def _deadline(trial: str, target: pd.Series) -> pd.Series:
    """Portal deadline for the bulletin that fixes each target period."""
    day = target.dt.normalize()
    if trial == "nsmo_day":
        return day - pd.Timedelta(days=1) + DAY_DEADLINE
    if trial == "nsmo_week":
        monday = day - pd.to_timedelta(day.dt.weekday, unit="D")
        return monday - pd.Timedelta(days=6) + WEEK_DEADLINE   # Tuesday of the week before
    return target - FIVE


def binding(trial: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """The value that counts for each target period in [start, end], with ``on_time``:
    day   - the D+1 value issued on D (deadline 08:30 D);
    week  - the issue for that week (deadline 07:00 Tuesday of the week before);
    rt    - the latest issue made >= 5 minutes before the period starts; a real-time
            issue for a day without any day-ahead bulletin is not valid on the portal.
            Periods without one take the day-ahead value (QĐ 1022, Điều 13.1)."""
    chosen = _binding(trial, start, end)
    if trial != "nsmo_rt":
        return chosen
    day = _binding("nsmo_day", start, end)
    covered = set(day.target.dt.normalize())
    chosen = chosen.loc[chosen.target.dt.normalize().isin(covered)].assign(source="rt", on_time=True)
    fill = day.loc[~day.target.isin(chosen.target)].assign(source="day")
    return pd.concat([chosen, fill], ignore_index=True).sort_values("target", ignore_index=True)


def _binding(trial: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    with store.connection() as db:
        rows = pd.read_sql("""SELECT issued_at, origin, target, power_kw, available_kw FROM trial_forecasts
            WHERE trial=? AND target>=? AND target<=? ORDER BY target, issued_at""", db,
                           params=(trial, store.local_time(start).isoformat(), store.local_time(end).isoformat()))
    if rows.empty:
        return pd.DataFrame({c: pd.Series(dtype="datetime64[ns]" if c in ("target", "issued_at", "origin") else float)
                             for c in ("target", "power_kw", "issued_at", "origin", "available_kw", "on_time")})
    for column in ("issued_at", "origin", "target"):
        rows[column] = pd.to_datetime(rows[column].str.slice(0, 19))
    if trial == "nsmo_day":
        rows = rows.loc[(rows.target.dt.normalize() - rows.issued_at.dt.normalize()).dt.days.eq(1)]
    elif trial == "nsmo_rt":
        rows = rows.loc[rows.issued_at <= rows.target - FIVE]
    rows = rows.groupby("target", as_index=False).last()
    # Day/week: "trước 8h30" / "trước 7h00" (strictly before); rt: no later than 5 min before.
    deadline = _deadline(trial, rows.target)
    rows["on_time"] = rows.issued_at <= deadline if trial == "nsmo_rt" else rows.issued_at < deadline
    return rows


def latest_issue(trial: str) -> pd.DataFrame:
    with store.connection() as db:
        rows = pd.read_sql("""SELECT issued_at, origin, target, power_kw, available_kw FROM trial_forecasts
            WHERE trial=? AND issued_at=(SELECT MAX(issued_at) FROM trial_forecasts WHERE trial=?)
            ORDER BY target""", db, params=(trial, trial))
    for column in ("issued_at", "origin", "target"):
        rows[column] = pd.to_datetime(rows[column].str.slice(0, 19))
    return rows


def metrics(actual, predicted) -> dict:
    a, p = np.asarray(actual, float), np.asarray(predicted, float)
    ok = np.isfinite(a) & np.isfinite(p)
    if not ok.any():
        return {"count": 0}
    error = p[ok] - a[ok]
    mae = float(np.abs(error).mean())
    return {"count": int(ok.sum()), "mae_kw": mae, "rmse_kw": float(np.sqrt((error ** 2).mean())),
            "bias_kw": float(error.mean()), "nmae_percent": 100 * mae / CAPACITY_KW}


def _comparator(trial: str, targets: pd.DatetimeIndex, issues: pd.Series, farm: pd.Series) -> np.ndarray:
    if trial == "nsmo_rt":
        # Persistence: the farm output at the issue's data origin.
        return np.array([farm.get(o, np.nan) for o in issues])
    if trial == "nsmo_day":
        from webapp.service import xgb_live
        version = xgb_live.model_version("1d")
        days = sorted({t.normalize() for t in targets})
        daily = {}
        for day in days:
            rows = store.predictions(version, day, day, "1d") if version != "missing" else []
            if len(rows) == 16:
                daily[day] = sum(r["power"] for r in rows)
        return np.array([daily.get(t.normalize(), np.nan) for t in targets])
    # Week: mean of the 7 days before the issue, held flat.
    out = []
    for issued in issues:
        window = farm.loc[(farm.index >= issued - pd.Timedelta(days=7)) & (farm.index < issued)]
        out.append(float(window.mean()) if len(window) > 7 * 144 * 0.8 else np.nan)
    return np.array(out)


def evaluate(trial: str, start: pd.Timestamp, end: pd.Timestamp) -> dict:
    minutes = TRIALS[trial]["period_minutes"]
    chosen = binding(trial, start, end)
    if chosen.empty:
        return {"trial": {"count": 0}, "comparator": {"count": 0}, "points": []}
    farm = farm_power(pd.DataFrame(store.measurements(start - pd.Timedelta(days=8),
                                                      end + pd.Timedelta(minutes=minutes))))
    targets = pd.DatetimeIndex(chosen.target)
    actual = period_actuals(farm, targets, minutes)
    reference = _comparator(trial, targets, chosen.origin if trial == "nsmo_rt" else chosen.issued_at, farm)
    sources = chosen["source"] if "source" in chosen else pd.Series([trial] * len(chosen))
    points = [{"timestamp": store.wire_time(t), "period": int((t - t.normalize()) / pd.Timedelta(minutes=minutes)) + 1,
               "actual": None if not np.isfinite(a) else float(a),
               "trial": None if pd.isna(p) else float(p), "comparator": None if not np.isfinite(c) else float(c),
               "source": s, "on_time": bool(o)}
              for t, a, p, c, s, o in zip(targets, actual, chosen.power_kw, reference, sources, chosen.on_time)]
    both = np.isfinite(actual) & np.isfinite(reference.astype(float))
    return {"trial": metrics(actual, chosen.power_kw), "comparator": metrics(actual, reference),
            "trial_same_rows": metrics(actual[both], chosen.power_kw.to_numpy(float)[both]),
            "points": points}


def day_score(predicted, actual, on_time) -> dict:
    """NSMO accuracy of one day (QĐ 1022, Điều 16-17).
    APE_i = |P_db - P_tt| / P_dm x 100; a period without a value published on time
    counts 100 %. Periods without measured output (missing SCADA) are left out of N."""
    p, a = np.asarray(predicted, float), np.asarray(actual, float)
    published = np.isfinite(p) & np.asarray(on_time, bool)
    measured = np.isfinite(a)
    if not measured.any():
        return {"periods": len(a), "measured": 0}
    ape = np.where(published, np.abs(p - a) / CAPACITY_KW * 100.0, 100.0)[measured]
    values = np.isfinite(p) & measured
    return {"periods": len(a), "measured": int(measured.sum()), "published_on_time": int(published.sum()),
            "mape": float(ape.mean()),
            # Accuracy of the values themselves, whether or not they were on time.
            "mape_values": float((np.abs(p - a)[values] / CAPACITY_KW * 100).mean()) if values.any() else None,
            "energy_forecast_mwh": float(np.nansum(p) * (24 / len(p)) / 1000) if np.isfinite(p).all() else None,
            "energy_actual_mwh": float(a.sum() * (24 / len(a)) / 1000) if measured.all() else None}


def nsmo_days(trial: str, first_day: pd.Timestamp, last_day: pd.Timestamp) -> list[dict]:
    """Per-day NSMO evaluation of the binding values, for complete days only."""
    minutes = TRIALS[trial]["period_minutes"]
    if last_day < first_day:
        return []
    start, end = first_day, last_day + pd.Timedelta(days=1) - pd.Timedelta(minutes=minutes)
    chosen = binding(trial, start, end).set_index("target")
    farm = farm_power(pd.DataFrame(store.measurements(start, end + pd.Timedelta(minutes=minutes))))
    threshold = THRESHOLDS[trial]
    days = []
    for day in pd.date_range(first_day, last_day, freq="D"):
        starts = pd.date_range(day, periods=1440 // minutes, freq=f"{minutes}min")
        sel = chosen.reindex(starts)
        score = day_score(sel.power_kw.to_numpy(float), period_actuals(farm, starts, minutes),
                          sel.on_time.fillna(False).to_numpy(bool))
        enough = score["measured"] >= 0.8 * score["periods"]
        days.append({"day": day.date().isoformat(), **score, "threshold": threshold,
                     "evaluated": enough, "passed": bool(enough and score["mape"] <= threshold),
                     "from_day_ahead": int((sel.get("source") == "day").sum()) if "source" in sel else 0})
    return days


def nsmo_scope(trial: str, now: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Days to evaluate: from the first day whose bulletin was due after the trial began
    (or, for the week, the first week with an issue) to the last complete day."""
    started = started_at()
    last = min(now.normalize() - pd.Timedelta(days=1), trial_end() + pd.Timedelta(days=9))
    if not started:
        return now.normalize(), last
    begin = pd.Timestamp(started[:19])
    if trial == "nsmo_week":
        first = week_start_for(begin.normalize())
    else:
        first = begin.normalize() + pd.Timedelta(days=1)
    return first, last


def punctuality(trial: str) -> dict:
    """Issues made on time against the portal deadline."""
    with store.connection() as db:
        issues = [pd.Timestamp(r[0][:19]) for r in db.execute(
            "SELECT DISTINCT issued_at FROM trial_forecasts WHERE trial=? ORDER BY issued_at", (trial,))]
    if trial == "nsmo_rt":
        return {"issues": len(issues), "on_time": len(issues)}  # targets start >= 5 min after issue
    if trial == "nsmo_day":
        late = [i for i in issues if i >= i.normalize() + DAY_DEADLINE]
    else:
        late = [i for i in issues if not (i.weekday() == 1 and i - i.normalize() < WEEK_DEADLINE)]  # before 07:00 Tue
    return {"issues": len(issues), "on_time": len(issues) - len(late),
            "late": [store.wire_time(i) for i in late]}


# ----------------------------------------------------------------------------- worker API
def summary(params: dict) -> dict:
    now = store.local_time()
    started = started_at()
    start = pd.Timestamp(started[:19]) if started else now
    backtest = json.loads(BACKTEST_PATH.read_text(encoding="utf-8")) if BACKTEST_PATH.is_file() else {}
    curves = load_curves() or {}
    items = []
    for key, spec in TRIALS.items():
        result = evaluate(key, start.normalize(), now)
        latest = latest_issue(key)
        days = nsmo_days(key, *nsmo_scope(key, now))
        judged = [d for d in days if d["evaluated"]]
        items.append({
            "id": key, **spec,
            "live": {k: result[k] for k in ("trial", "comparator", "trial_same_rows") if k in result},
            "punctuality": punctuality(key),
            "latest_issue": store.wire_time(latest.issued_at.iloc[0]) if not latest.empty else None,
            "latest_targets": [store.wire_time(latest.target.min()), store.wire_time(latest.target.max())]
            if not latest.empty else None,
            "backtest": backtest.get(key),
            "backtest_nsmo": {k: v for k, v in (backtest.get("nsmo_daily") or {}).get(key, {}).items() if k != "rows"} or None,
            "nsmo": {"threshold": THRESHOLDS[key], "days": days, "evaluated": len(judged),
                     "passed": sum(d["passed"] for d in judged),
                     "published": sum(d.get("published_on_time", 0) == d["periods"] for d in days),
                     "mape": float(np.mean([d["mape"] for d in judged])) if judged else None},
        })
    return {"started_at": store.wire_time(started[:19]) if started else None,
            "end_date": trial_end().date().isoformat(), "closed": now.normalize() > trial_end(),
            "now": store.wire_time(now), "method": curves.get("method"), "fit": curves.get("fit"),
            "backtest_window": backtest.get("window"), "trials": items,
            "rules": {"capacity_mw": CAPACITY_KW / 1000, "threshold_source": THRESHOLD_SOURCE,
                      "method_source": "QĐ 1022/QĐ-NSMO ngày 28/11/2025 (Điều 16–17); Hướng dẫn 01/HD-NLTT ngày 05/02/2026"}}


def series(params: dict) -> dict:
    """Trial values for charts: binding values in [start, end] plus the latest issue.
    ``resolution=day`` returns daily means of complete days (for the 1d/1w charts)."""
    trial = params.get("trial")
    if trial not in TRIALS:
        raise ValueError("Unknown trial")
    start, end = store.time_range(params["start"], params["end"], 21)
    chosen = binding(trial, start, end)
    latest = latest_issue(trial)
    latest = latest.loc[(latest.target >= start) & (latest.target <= end)]
    merged = pd.concat([chosen[["target", "power_kw"]].assign(kind="binding"),
                        latest.loc[~latest.target.isin(chosen.target), ["target", "power_kw"]].assign(kind="latest")])
    merged = merged.sort_values("target")
    if params.get("resolution") == "day":
        per_day = 96 if TRIALS[trial]["period_minutes"] == 15 else 48
        grouped = merged.groupby(merged.target.dt.normalize())
        merged = pd.DataFrame([{"target": day, "power_kw": g.power_kw.mean(), "kind": g.kind.iloc[-1]}
                               for day, g in grouped if g.power_kw.notna().sum() == per_day])
    points = [] if merged.empty else [
        {"timestamp": store.wire_time(r.target), "power_kw": None if pd.isna(r.power_kw) else float(r.power_kw),
         "kind": r.kind} for r in merged.itertuples(index=False)]
    return {"trial": trial, "name": TRIALS[trial]["name"], "points": points}


def detail(params: dict) -> dict:
    """Developer-log chart: actual vs trial vs comparator at the trial's own resolution."""
    trial = params.get("trial")
    if trial not in TRIALS:
        raise ValueError("Unknown trial")
    days = min(int(params.get("days", 3)), 14)
    now = store.local_time()
    end = now + pd.Timedelta(days=9)
    start = now.normalize() - pd.Timedelta(days=days)
    result = evaluate(trial, start, end)
    latest = latest_issue(trial)
    future = latest.loc[latest.target > now] if not latest.empty else latest
    known = {p["timestamp"] for p in result["points"]}
    for row in future.itertuples(index=False):
        stamp = store.wire_time(row.target)
        if stamp not in known:
            result["points"].append({"timestamp": stamp, "actual": None, "trial": row.power_kw, "comparator": None})
    result["points"].sort(key=lambda p: p["timestamp"])
    return {"trial": trial, "name": TRIALS[trial]["name"], **result}


def dispatch(action: str, params: dict):
    if action == "summary":
        return summary(params)
    if action == "series":
        return series(params)
    if action == "detail":
        return detail(params)
    raise ValueError("Unknown trial action")
