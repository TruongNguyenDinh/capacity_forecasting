"""Read the public SCADA Google Sheet and keep a local 10-minute history."""

from __future__ import annotations

import csv
import io
import os
import shutil
import sqlite3
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd


SHEET_ID = "1EpCxjkB2U_MnB_trWsh71cUcg0QHvAGa8msknwMIOIE"
SHEET_GID = "0"
CSV_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv&gid={SHEET_GID}"
SCADA_LOGGER_URL = os.environ.get("SCADA_LOGGER_URL", "http://54.224.71.217").rstrip("/")
LOGGER_HISTORY_URL = f"{SCADA_LOGGER_URL}/api/download/ai-train.csv.gz"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = PROJECT_ROOT / "logs" / "scada_history.sqlite3"
HISTORY_COLUMNS = (
    "timestamp", "turbine", "active_power_kw", "temperature_c",
    "wind_speed_m_s", "wind_direction_deg",
)


@dataclass
class ScadaSnapshot:
    timestamp: pd.Timestamp
    readings: pd.DataFrame
    mean_wind_speed_m_s: float
    mean_wind_direction_deg: float
    mean_temperature_c: float
    total_power_kw: float


def _number(value: str) -> float:
    """Parse the sheet's decimal-comma numbers; turbine power is reported in MW."""
    text = str(value).strip().replace("\u00a0", "").replace(" ", "")
    if not text:
        return float("nan")
    return float(text.replace(",", "."))


def fetch_scada_snapshot(timeout: int = 20) -> ScadaSnapshot:
    content = None
    # WSL's DNS tunnel can intermittently fail while Windows DNS still works.
    # Fetch through the host in that environment so a new 10-minute sample is
    # not delayed by repeated Linux resolver timeouts. Linux servers keep the
    # normal urllib path.
    windows_curl = shutil.which("curl.exe") if os.environ.get("WSL_DISTRO_NAME") else None
    if windows_curl:
        try:
            result = subprocess.run(
                [windows_curl, "--fail", "--silent", "--show-error", "--location",
                 "--max-time", str(timeout), CSV_URL],
                capture_output=True, check=True, timeout=timeout + 2,
            )
            content = result.stdout.decode("utf-8-sig")
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
    if content is None:
        request = urllib.request.Request(CSV_URL, headers={"User-Agent": "capacity-forecasting/1.0"})
        for attempt in range(2):
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    content = response.read().decode("utf-8-sig")
                break
            except (urllib.error.URLError, TimeoutError):
                if attempt == 1:
                    raise
    rows = list(csv.reader(io.StringIO(content)))
    if len(rows) < 28 or len(rows[1]) < 2:
        raise ValueError("SCADA sheet format changed or contains no realtime column")

    timestamp = pd.to_datetime(rows[1][1], dayfirst=True, errors="coerce")
    if pd.isna(timestamp):
        raise ValueError(f"Could not parse SCADA timestamp: {rows[1][1]!r}")
    timestamp = pd.Timestamp(timestamp).floor("10min")

    values: dict[str, str] = {}
    for row in rows[2:]:
        if len(row) >= 2:
            values[row[0].strip().casefold()] = row[1]

    def value(label: str) -> float:
        key = label.casefold()
        if key not in values:
            raise ValueError(f"SCADA sheet is missing required field {label!r}")
        return _number(values[key])

    wind_speed = value("Average Wind Speed")
    wind_direction = value("Wind direction")
    temperature = value("Average air temperature")
    power_rows = []
    for turbine in range(1, 17):
        power_mw = value(f"Active power T{turbine}")
        power_rows.append({
            "timestamp": timestamp,
            "turbine": turbine,
            "active_power_kw": power_mw * 1000.0,
            "temperature_c": temperature,
            "wind_speed_m_s": wind_speed,
            "wind_direction_deg": wind_direction,
        })
    readings = pd.DataFrame(power_rows)
    if not np.isfinite(readings[list(HISTORY_COLUMNS[2:])].to_numpy(dtype=float)).all():
        raise ValueError("SCADA realtime data contains blank or non-numeric readings")
    # Keep the measured power as reported by SCADA. Model-specific clipping
    # belongs to inference, not ingestion; valid readings can exceed 3100 kW.
    return ScadaSnapshot(
        timestamp=timestamp,
        readings=readings,
        mean_wind_speed_m_s=wind_speed,
        mean_wind_direction_deg=wind_direction,
        mean_temperature_c=temperature,
        total_power_kw=float(readings["active_power_kw"].sum()),
    )


def fetch_logger_history(timeout: int = 30, *, mask_invalid_power: bool = True) -> pd.DataFrame:
    """Load the cloud logger's AI-ready, regularly sampled turbine time series."""
    request = urllib.request.Request(
        LOGGER_HISTORY_URL, headers={"User-Agent": "capacity-forecasting/1.0"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        compressed = response.read()
    frame = pd.read_csv(io.BytesIO(compressed), compression="gzip", parse_dates=["timestamp"])
    missing = set(HISTORY_COLUMNS).difference(frame.columns)
    if missing:
        raise ValueError(f"Cloud logger export is missing columns: {sorted(missing)}")
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], errors="coerce")
    # The logger export may use UTC ISO timestamps (with Z/+00:00), while the
    # live Google Sheet and the dashboard use Vietnam local time without a
    # timezone suffix. Normalize both to the same local, timezone-naive clock.
    if isinstance(frame["timestamp"].dtype, pd.DatetimeTZDtype):
        frame["timestamp"] = (
            frame["timestamp"].dt.tz_convert("Asia/Ho_Chi_Minh").dt.tz_localize(None)
        )
    frame["turbine"] = pd.to_numeric(frame["turbine"], errors="coerce")
    for column in HISTORY_COLUMNS[2:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if mask_invalid_power and "flag_power_out_of_range" in frame:
        invalid_power = frame["flag_power_out_of_range"].fillna(False).astype(bool)
        frame.loc[invalid_power, "active_power_kw"] = np.nan
    frame = frame.dropna(subset=["timestamp", "turbine"])
    frame["turbine"] = frame["turbine"].astype(int)
    frame = frame.loc[frame["turbine"].between(1, 16)]
    frame = frame.sort_values(["timestamp", "turbine"], kind="stable")
    frame = frame.drop_duplicates(["timestamp", "turbine"], keep="last")
    return frame.loc[:, HISTORY_COLUMNS].reset_index(drop=True)


def record_snapshot(snapshot: ScadaSnapshot, path: Path = DEFAULT_DB_PATH) -> int:
    """Upsert one observation per turbine and 10-minute interval; retain 45 days."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = snapshot.readings.loc[:, HISTORY_COLUMNS]
    rows = [
        (pd.Timestamp(row.timestamp).isoformat(), int(row.turbine), float(row.active_power_kw),
         float(row.temperature_c), float(row.wind_speed_m_s), float(row.wind_direction_deg))
        for row in frame.itertuples(index=False)
    ]
    return record_history(frame, path=path, retention_timestamp=snapshot.timestamp)


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=10000")
    connection.execute("""CREATE TABLE IF NOT EXISTS scada_history (
            timestamp TEXT NOT NULL, turbine INTEGER NOT NULL, active_power_kw REAL NOT NULL,
            temperature_c REAL NOT NULL, wind_speed_m_s REAL NOT NULL,
            wind_direction_deg REAL NOT NULL, PRIMARY KEY(timestamp, turbine)
        )""")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_scada_history_timestamp ON scada_history(timestamp)")
    connection.execute("""CREATE TABLE IF NOT EXISTS collector_status (
            id INTEGER PRIMARY KEY CHECK(id = 1), last_attempt TEXT, last_success TEXT,
            last_error TEXT, rows_written INTEGER NOT NULL DEFAULT 0
        )""")


def record_history(
    frame: pd.DataFrame, path: Path = DEFAULT_DB_PATH,
    *, retention_timestamp: pd.Timestamp | None = None,
) -> int:
    """Upsert SCADA rows to disk and prune rows older than 45 days."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if frame.empty:
        return 0
    rows = []
    for row in frame.loc[:, HISTORY_COLUMNS].itertuples(index=False):
        values = [getattr(row, column) for column in HISTORY_COLUMNS]
        if pd.isna(values[0]) or pd.isna(values[1]):
            continue
        numeric = [pd.to_numeric(value, errors="coerce") for value in values[2:]]
        if not np.isfinite(np.asarray(numeric, dtype=float)).all():
            continue
        timestamp = pd.Timestamp(values[0])
        if timestamp.tzinfo is not None:
            timestamp = timestamp.tz_convert("Asia/Ho_Chi_Minh").tz_localize(None)
        rows.append((timestamp.isoformat(), int(values[1]), *map(float, numeric)))
    if not rows:
        return 0
    newest = pd.Timestamp(retention_timestamp) if retention_timestamp is not None else pd.Timestamp(frame["timestamp"].max())
    with sqlite3.connect(path, timeout=10) as connection:
        _ensure_schema(connection)
        connection.executemany(
            """INSERT INTO scada_history VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(timestamp, turbine) DO UPDATE SET
               active_power_kw=excluded.active_power_kw,
               temperature_c=excluded.temperature_c,
               wind_speed_m_s=excluded.wind_speed_m_s,
               wind_direction_deg=excluded.wind_direction_deg""",
            rows,
        )
        connection.execute(
            "DELETE FROM scada_history WHERE timestamp < ?",
            ((newest - pd.Timedelta(days=45)).isoformat(),),
        )
        connection.execute(
            """INSERT INTO collector_status(id, last_attempt, last_success, last_error, rows_written)
               VALUES (1, ?, ?, NULL, ?)
               ON CONFLICT(id) DO UPDATE SET last_attempt=excluded.last_attempt,
               last_success=excluded.last_success, last_error=NULL,
               rows_written=collector_status.rows_written + excluded.rows_written""",
            (pd.Timestamp.now().isoformat(), pd.Timestamp.now().isoformat(), len(rows)),
        )
    return len(rows)


def record_collector_attempt(error: str | None, path: Path = DEFAULT_DB_PATH) -> None:
    """Persist collector health so every browser session sees the same status."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=10) as connection:
        _ensure_schema(connection)
        connection.execute(
            """INSERT INTO collector_status(id, last_attempt, last_success, last_error, rows_written)
               VALUES (1, ?, NULL, ?, 0)
               ON CONFLICT(id) DO UPDATE SET last_attempt=excluded.last_attempt,
               last_error=excluded.last_error""",
            (pd.Timestamp.now().isoformat(), str(error)[:1000] if error else None),
        )


def load_collector_status(path: Path = DEFAULT_DB_PATH) -> dict:
    if not Path(path).exists():
        return {}
    with sqlite3.connect(path, timeout=10) as connection:
        try:
            row = connection.execute(
                "SELECT last_attempt, last_success, last_error, rows_written FROM collector_status WHERE id=1"
            ).fetchone()
        except sqlite3.OperationalError:
            return {}
    if row is None:
        return {}
    return dict(zip(("last_attempt", "last_success", "last_error", "rows_written"), row))


def history_bounds(path: Path = DEFAULT_DB_PATH) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    if not Path(path).exists():
        return None, None
    with sqlite3.connect(path, timeout=10) as connection:
        try:
            first, last = connection.execute(
                "SELECT MIN(timestamp), MAX(timestamp) FROM scada_history"
            ).fetchone()
        except sqlite3.OperationalError:
            return None, None
    return (pd.Timestamp(first), pd.Timestamp(last)) if first and last else (None, None)


def load_history(
    path: Path = DEFAULT_DB_PATH, *, start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
) -> pd.DataFrame:
    path = Path(path)
    if not path.exists():
        return pd.DataFrame(columns=HISTORY_COLUMNS)
    with sqlite3.connect(path) as connection:
        try:
            clauses, params = [], []
            if start is not None:
                clauses.append("timestamp >= ?")
                params.append(pd.Timestamp(start).isoformat())
            if end is not None:
                clauses.append("timestamp <= ?")
                params.append(pd.Timestamp(end).isoformat())
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            frame = pd.read_sql_query(
                f"SELECT * FROM scada_history{where} ORDER BY timestamp, turbine",
                connection, params=params,
            )
        except sqlite3.OperationalError:
            return pd.DataFrame(columns=HISTORY_COLUMNS)
    if not frame.empty:
        frame["timestamp"] = pd.to_datetime(frame["timestamp"])
        if isinstance(frame["timestamp"].dtype, pd.DatetimeTZDtype):
            frame["timestamp"] = (
                frame["timestamp"].dt.tz_convert("Asia/Ho_Chi_Minh").dt.tz_localize(None)
            )
        frame["turbine"] = frame["turbine"].astype(int)
    return frame.loc[:, HISTORY_COLUMNS]


def contiguous_history(history: pd.DataFrame, required_points: int = 145) -> tuple[pd.DataFrame, int]:
    """Return the latest uninterrupted 10-minute panel and its available length."""
    if history.empty:
        return history.copy(), 0
    frames = []
    lengths = []
    for turbine, group in history.groupby("turbine", sort=True):
        group = group.sort_values("timestamp").drop_duplicates("timestamp", keep="last")
        times = pd.DatetimeIndex(group["timestamp"])
        breaks = np.flatnonzero(np.diff(times.asi8) != pd.Timedelta(minutes=10).value)
        segment_start = int(breaks[-1] + 1) if len(breaks) else 0
        tail = group.iloc[segment_start:].copy()
        lengths.append(len(tail))
        if len(tail) >= required_points:
            frames.append(tail.tail(required_points))
    available = min(lengths) if lengths else 0
    if len(frames) != 16:
        return pd.DataFrame(columns=HISTORY_COLUMNS), min(available, required_points)
    return pd.concat(frames, ignore_index=True), required_points
