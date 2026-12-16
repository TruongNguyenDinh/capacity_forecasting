"""Daily and weekly reports for the plant: figures, .docx/.pdf files and email text.

Every number comes from the stored SCADA rows and forecast records; nothing is typed
in by hand except the plant details, which an ADMIN saves in the report settings.
Missing data is written as "Chưa đủ dữ liệu", never estimated. Generated reports and
their figures are kept in their own tables and folder, outside the 45-day retention.
"""
from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pandas as pd

from webapp.service import store

ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = Path(os.environ.get("REPORT_DIR", ROOT / "logs" / "reports")).expanduser().resolve()
FONT_DIR = Path(os.environ.get("REPORT_FONT_DIR", "/usr/share/fonts/truetype/dejavu"))
CAPACITY_KW = 49600.0
TURBINES = range(1, 17)
SLOT = pd.Timedelta(minutes=10)
NA = "Chưa đủ dữ liệu"
WEEKDAYS = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ nhật"]
KIND_NAMES = {"daily": "Báo cáo ngày", "weekly": "Báo cáo tuần"}
EMAIL_RE = re.compile(r"^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$")
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

# Plant details are left empty on purpose: the ADMIN fills them in the Report tab.
DEFAULT_SETTINGS = {
    "enabled": True,
    "send_time": "01:00",
    "ten_co_quan_cap_tren": "",
    "ten_don_vi": "",
    "ma_so_thue": "",
    "dia_chi": "",
    "dien_thoai": "",
    "email_don_vi": "",
    "noi_lap": "",
    "ky_hieu_so": "",
    "kinh_gui": "",
    "noi_nhan": "Như trên;\nLưu: VT.",
    "loi_cam_ket": ("{ten_don_vi} xin cam đoan số liệu trong báo cáo được trích xuất từ hệ thống "
                    "SCADA và hệ thống dự báo công suất của nhà máy, và xin chịu trách nhiệm "
                    "về nội dung báo cáo trên./."),
    "chuc_danh_nguoi_ky": "GIÁM ĐỐC",
    "ho_ten_nguoi_ky": "",
    "recipients": [],
    "cc": [],
    "bcc": [],
    "sender_name": "Hệ thống dự báo công suất",
    "email_subject": ("Đây là email tự động, vui lòng không phản hồi – {loai_bao_cao} "
                      "{ky_bao_cao} – {ten_don_vi}"),
    "email_greeting": "Kính gửi Quý cơ quan,",
    "email_closing": "Trân trọng.",
    "support_name": "",
    "support_phone": "",
    "support_email": "",
    "support_hours": "",
}
LIST_KEYS = ("recipients", "cc", "bcc")
TEXT_LIMIT = 2000


# --------------------------------------------------------------------------- storage

def initialize():
    with store.connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS report_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS report_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL, period_start TEXT NOT NULL, period_end TEXT NOT NULL,
            cutoff TEXT NOT NULL, partial INTEGER NOT NULL, official INTEGER NOT NULL,
            number INTEGER, number_year INTEGER, trigger TEXT NOT NULL, created_at TEXT NOT NULL,
            created_by TEXT, docx_path TEXT, pdf_path TEXT, data TEXT NOT NULL,
            status TEXT NOT NULL, error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
            sent_at TEXT, sent_to TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS report_records_created ON report_records(created_at)")


def get_settings():
    initialize()
    with store.connection() as db:
        stored = {row["key"]: json.loads(row["value"]) for row in db.execute("SELECT * FROM report_settings")}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in DEFAULT_SETTINGS}}


def _clean_emails(values, label):
    if isinstance(values, str):
        values = re.split(r"[\s,;]+", values)
    result = []
    for value in values or []:
        value = str(value).strip().lower()
        if not value:
            continue
        if len(value) > 254 or not EMAIL_RE.match(value):
            raise ValueError(f"Email không hợp lệ ở mục {label}: {value}")
        if value not in result:
            result.append(value)
    if len(result) > 50:
        raise ValueError(f"Tối đa 50 địa chỉ ở mục {label}")
    return result


def save_settings(values: dict):
    current = get_settings()
    updates = {}
    for key, value in (values or {}).items():
        if key not in DEFAULT_SETTINGS:
            continue
        if key == "enabled":
            updates[key] = bool(value)
        elif key == "send_time":
            if not isinstance(value, str) or not TIME_RE.match(value):
                raise ValueError("Giờ gửi phải có dạng HH:MM (00:00 – 23:59)")
            updates[key] = value
        elif key in LIST_KEYS:
            updates[key] = _clean_emails(value, {"recipients": "Người nhận", "cc": "CC", "bcc": "BCC"}[key])
        else:
            text = str(value if value is not None else "").replace("\r\n", "\n").strip()
            if len(text) > TEXT_LIMIT:
                raise ValueError(f"Nội dung quá dài ở mục {key}")
            updates[key] = text
    with store.connection() as db:
        db.executemany("INSERT OR REPLACE INTO report_settings VALUES (?, ?)",
                       [(key, json.dumps(value, ensure_ascii=False)) for key, value in updates.items()])
    return {**current, **updates}


def _record(row):
    if row is None:
        return None
    item = dict(row)
    item["data"] = json.loads(item["data"])
    item["sent_to"] = json.loads(item["sent_to"]) if item.get("sent_to") else None
    return item


def get_record(record_id):
    initialize()
    with store.connection() as db:
        return _record(db.execute("SELECT * FROM report_records WHERE id=?", (int(record_id),)).fetchone())


def list_records(limit=100):
    initialize()
    with store.connection() as db:
        rows = db.execute("""SELECT id,kind,period_start,period_end,cutoff,partial,official,number,number_year,
            trigger,created_at,created_by,status,error,attempts,sent_at,sent_to FROM report_records
            ORDER BY id DESC LIMIT ?""", (int(limit),)).fetchall()
    return [{**dict(r), "sent_to": json.loads(r["sent_to"]) if r["sent_to"] else None} for r in rows]


def mark_sent(params):
    ids = [int(i) for i in params.get("ids", [])]
    status = params.get("status")
    if status not in ("sent", "error", "not_sent"):
        raise ValueError("Unknown report status")
    now = store.local_time().isoformat()
    with store.connection() as db:
        for record_id in ids:
            db.execute("""UPDATE report_records SET status=?, error=?, attempts=attempts+?,
                sent_at=CASE WHEN ?='sent' THEN ? ELSE sent_at END,
                sent_to=CASE WHEN ?='sent' THEN ? ELSE sent_to END WHERE id=?""",
                       (status, (params.get("error") or None) and str(params["error"])[:500],
                        1 if status in ("sent", "error") else 0, status, now, status,
                        json.dumps(params.get("sent_to") or [], ensure_ascii=False), record_id))
    return [get_record(i) for i in ids]


def schedule_state():
    settings = get_settings()
    now = store.local_time()
    with store.connection() as db:
        row = db.execute("SELECT value FROM service_state WHERE key='report_last_run_date'").fetchone()
        if row is None and now.strftime("%H:%M") >= settings["send_time"]:
            # First start after today's send time (e.g. right after deployment): begin tomorrow
            # instead of sending a report immediately.
            db.execute("INSERT INTO service_state VALUES ('report_last_run_date', ?)", (now.date().isoformat(),))
            row = (now.date().isoformat(),)
    return {"enabled": settings["enabled"], "send_time": settings["send_time"],
            "today": now.date().isoformat(), "now_hm": now.strftime("%H:%M"),
            "weekday": now.weekday(), "last_run_date": row[0] if row else None}


def claim_run(params):
    """Atomically mark today's scheduled run as taken; False if it already ran."""
    today = str(params["date"])
    with store.connection() as db:
        row = db.execute("SELECT value FROM service_state WHERE key='report_last_run_date'").fetchone()
        if row and row[0] == today:
            return False
        db.execute("INSERT OR REPLACE INTO service_state VALUES ('report_last_run_date', ?)", (today,))
    return True


# --------------------------------------------------------------------------- figures

def _versions():
    from webapp.service import xgb_live
    # 1d is the published daily forecast (lead 2 when DAILY_FORECAST_ISSUE_TIME is set).
    return {h: xgb_live.one_day_version() if h == "1d" else xgb_live.model_version(h)
            for h in ("10m", "1h", "1d", "1w")}


def _daily_lead(horizon):
    if horizon != "1d":
        return 1
    from webapp.service import xgb_live
    return xgb_live.one_day_lead()


def _frame(start, end):
    """SCADA rows with start <= timestamp < end."""
    rows = store.measurements(start, end - pd.Timedelta(seconds=1))
    frame = pd.DataFrame(rows, columns=["timestamp", "turbine", "active_power_kw", "temperature_c",
                                        "wind_speed_m_s", "wind_direction_deg"])
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    return frame


def _farm(frame):
    """Per-timestamp farm totals; ``complete`` means all 16 turbines reported."""
    if frame.empty:
        return pd.DataFrame(columns=["timestamp", "n", "power_kw", "wind"]).set_index("timestamp")
    farm = frame.groupby("timestamp").agg(n=("turbine", "nunique"), power_kw=("active_power_kw", "sum"),
                                         wind=("wind_speed_m_s", "mean"))
    return farm


def _gaps(farm, slots):
    """Consecutive slots without all 16 turbines, as 'HH:MM–HH:MM (n mốc)'."""
    complete = set(farm.index[farm["n"].eq(16)]) if not farm.empty else set()
    missing = [s for s in slots if s not in complete]
    groups = []
    for slot in missing:
        if groups and slot - groups[-1][-1] == SLOT:
            groups[-1].append(slot)
        else:
            groups.append([slot])
    return [f"{g[0]:%H:%M}–{(g[-1] + SLOT):%H:%M} ({len(g)} mốc)" if len(g) > 1 else f"{g[0]:%H:%M} (1 mốc)"
            for g in groups], len(missing)


def _farm_accuracy(version, horizon, start, end, actual_farm):
    """Farm-total error of recorded forecasts whose target lies in [start, end)."""
    if version == "missing":
        return {"count": 0, "mae_kw": None, "mape": None}
    predictions = store.predictions(version, start, end - pd.Timedelta(seconds=1), horizon, _daily_lead(horizon))
    by_target = {}
    for row in predictions:
        by_target.setdefault(store.local_time(row["target"]), []).append(row["power"])
    errors = [abs(sum(values) - actual_farm[target]) for target, values in by_target.items()
              if len(values) == 16 and target in actual_farm]
    if not errors:
        return {"count": 0, "mae_kw": None, "mape": None}
    mae = sum(errors) / len(errors)
    return {"count": len(errors), "mae_kw": mae, "mape": 100 * mae / CAPACITY_KW}


def _daily_forecasts(version, horizon, days, latest_origin):
    """Farm forecast per target day from the newest origin <= latest_origin (live preferred)."""
    if version == "missing" or not days:
        return {}
    with store.connection() as db:
        rows = [dict(r) for r in db.execute(f"""SELECT * FROM forecast_records
            WHERE model_version=? AND horizon=? AND target>=? AND target<=? AND origin<=?
            AND target IN ({",".join("?" * len(days))})
            ORDER BY origin DESC, CASE WHEN kind='live' THEN 0 ELSE 1 END, generated_at DESC""",
            (version, horizon, days[0].isoformat(), days[-1].isoformat(), latest_origin.isoformat(),
             *[d.isoformat() for d in days]))]
    chosen = {}
    for row in rows:
        target = store.local_time(row["target"])
        origin = row["origin"]
        if target not in chosen:
            chosen[target] = {"origin": origin, "rows": {}}
        if chosen[target]["origin"] == origin:
            chosen[target]["rows"].setdefault(row["turbine"], row)
    result = {}
    for target, item in chosen.items():
        rows = list(item["rows"].values())
        if len(rows) != 16:
            continue
        has_band = all(r.get("power_low") is not None and r.get("power_high") is not None for r in rows)
        winds = [r["weather_wind_m_s"] for r in rows if r.get("weather_wind_m_s") is not None]
        result[target] = {
            "origin": store.wire_time(item["origin"]),
            "generated_at": store.wire_time(max(r["generated_at"] for r in rows)),
            "kind": rows[0]["kind"],
            "power_mw": sum(r["power"] for r in rows) / 1000,
            "low_mw": sum(r["power_low"] for r in rows) / 1000 if has_band else None,
            "high_mw": sum(r["power_high"] for r in rows) / 1000 if has_band else None,
            "wind": sum(winds) / len(winds) if winds else None,
        }
    return result


def _ramp_alerts(version, start, end, farm):
    """Origins in [start, end) where the 1h band reached the ramp alert threshold."""
    from webapp.service.worker import RAMP_ALERT_KW
    if version == "missing":
        return 0
    with store.connection() as db:
        rows = [dict(r) for r in db.execute("""SELECT origin,target,turbine,power_low,power_high
            FROM forecast_records WHERE model_version=? AND horizon='1h' AND kind='live'
            AND origin>=? AND origin<?""", (version, start.isoformat(), end.isoformat()))]
    by_origin = {}
    for row in rows:
        by_origin.setdefault(row["origin"], []).append(row)
    count = 0
    for origin, items in by_origin.items():
        stamp = store.local_time(origin)
        if len(items) != 96 or stamp not in farm.index or farm.at[stamp, "n"] != 16:
            continue
        if any(r["power_low"] is None or r["power_high"] is None for r in items):
            continue
        steps = {}
        for r in items:
            steps.setdefault(r["target"], []).append(r)
        now = farm.at[stamp, "power_kw"]
        low = min(sum(r["power_low"] for r in s) for s in steps.values())
        high = max(sum(r["power_high"] for r in s) for s in steps.values())
        count += max(high - now, now - low) >= RAMP_ALERT_KW
    return count


def _operation(frame, farm, slots):
    complete = farm[farm["n"].eq(16)] if not farm.empty else farm
    energy = frame["active_power_kw"].sum() / 6 / 1000 if not frame.empty else None
    peak = complete["power_kw"].idxmax() if not complete.empty else None
    avg_mw = complete["power_kw"].mean() / 1000 if not complete.empty else None
    return {
        "energy_mwh": energy,
        "avg_mw": avg_mw,
        "max_mw": complete["power_kw"].max() / 1000 if peak is not None else None,
        "max_at": store.wire_time(peak) if peak is not None else None,
        "capacity_factor": 100 * avg_mw * 1000 / CAPACITY_KW if avg_mw is not None else None,
        "turbines_running": int((frame.groupby("turbine")["active_power_kw"].max() > 0).sum()) if not frame.empty else 0,
        "wind_avg": farm["wind"].mean() if not farm.empty else None,
        "wind_max": farm["wind"].max() if not farm.empty else None,
        "complete_slots": int(len(complete)),
        "slots": len(slots),
    }


def daily_figures(day, now=None):
    now = store.local_time(now)
    start = pd.Timestamp(day).normalize()
    end = start + pd.Timedelta(days=1)
    if start > now:
        raise ValueError("Không thể lập báo cáo cho ngày chưa tới")
    cutoff = min(end, now)
    partial = cutoff < end
    slots = [s for s in pd.date_range(start, end - SLOT, freq="10min") if s <= cutoff]
    frame = _frame(start, min(end, cutoff + pd.Timedelta(seconds=1)))
    farm = _farm(frame)
    versions = _versions()
    actual = farm.loc[farm["n"].eq(16), "power_kw"].to_dict() if not farm.empty else {}
    turbines = []
    for turbine in TURBINES:
        rows = frame[frame["turbine"].eq(turbine)]
        note = []
        if rows.empty:
            note.append("Không có dữ liệu")
        else:
            if rows["active_power_kw"].max() <= 0:
                note.append("Không phát điện")
            if len(rows) < len(slots):
                note.append(f"Thiếu {len(slots) - len(rows)} mốc")
        turbines.append({
            "turbine": turbine,
            "energy_mwh": rows["active_power_kw"].sum() / 6 / 1000 if not rows.empty else None,
            "avg_kw": rows["active_power_kw"].mean() if not rows.empty else None,
            "max_kw": rows["active_power_kw"].max() if not rows.empty else None,
            "rows": int(len(rows)), "note": "; ".join(note)})
    gaps, missing = _gaps(farm, slots)
    accuracy = {h: _farm_accuracy(versions[h], h, start, min(end, cutoff + pd.Timedelta(seconds=1)), actual)
                for h in ("10m", "1h")}
    full_day = (not partial) and len(actual) == 144 and len(frame) == 144 * 16
    if full_day:
        day_actual = {start: frame["active_power_kw"].sum() / 144}
        accuracy["1d"] = _farm_accuracy(versions["1d"], "1d", start, start + pd.Timedelta(seconds=1), day_actual)
    else:
        accuracy["1d"] = {"count": 0, "mae_kw": None, "mape": None}
    next_day = end
    forecast = _daily_forecasts(versions["1d"], "1d", [next_day], start).get(next_day) \
        or _daily_forecasts(versions["1w"], "1w", [next_day], start).get(next_day)
    ten_minute_targets = {store.local_time(r["target"]) for r in store.predictions(
        versions["10m"], start, cutoff, "10m")} if versions["10m"] != "missing" else set()
    return {
        "kind": "daily", "day": start.date().isoformat(), "cutoff": store.wire_time(cutoff),
        "partial": partial, "operation": _operation(frame, farm, slots), "turbines": turbines,
        "accuracy": accuracy, "next_day": next_day.date().isoformat(), "next_forecast": forecast,
        "events": {"ramp_alerts": _ramp_alerts(versions["1h"], start, cutoff, farm),
                   "gaps": gaps, "missing_slots": missing,
                   "missing_10m_forecasts": len([s for s in slots if s not in ten_minute_targets])},
        "model_versions": versions,
    }


def _complete_farm_days(start, end):
    """Daily farm mean (MW) for days in [start, end) with 144 x 16 SCADA rows."""
    frame = _frame(start, end)
    if frame.empty:
        return {}, frame
    frame["day"] = frame["timestamp"].dt.normalize()
    counts = frame.groupby("day")["active_power_kw"].agg(["count", "sum"])
    return {day: row["sum"] / 144 / 1000 for day, row in counts.iterrows() if row["count"] == 144 * 16}, frame


def weekly_figures(now=None):
    """Forecast for the current Monday–Sunday week, plus a check of the previous week.

    The week always starts on this week's Monday, whatever day the report is made, and uses
    the forecast issued from data up to the Sunday before (the scheduled Monday 01:00 run)."""
    now = store.local_time(now)
    today = now.normalize()
    versions = _versions()
    actual_days, _ = _complete_farm_days(today - pd.Timedelta(days=14), today)
    origin = today - pd.Timedelta(days=today.weekday() + 1)  # Sunday before this week's Monday
    week = [origin + pd.Timedelta(days=k) for k in range(1, 8)]
    forecasts = _daily_forecasts(versions["1w"], "1w", week, origin)
    days = []
    for target in week:
        item = forecasts.get(target)
        days.append({"day": target.date().isoformat(), "weekday": WEEKDAYS[target.weekday()],
                     **({"power_mw": item["power_mw"], "low_mw": item["low_mw"], "high_mw": item["high_mw"],
                         "energy_mwh": item["power_mw"] * 24,
                         "capacity_factor": 100 * item["power_mw"] * 1000 / CAPACITY_KW,
                         "wind": item["wind"], "origin": item["origin"],
                         "generated_at": item["generated_at"]} if item else {"power_mw": None})})
    available = [d for d in days if d["power_mw"] is not None]
    previous = [origin - pd.Timedelta(days=k) for k in range(6, -1, -1)]
    issued = _daily_forecasts(versions["1w"], "1w", previous, origin - pd.Timedelta(days=7))
    comparison = []
    for target in previous:
        forecast = issued.get(target, {}).get("power_mw")
        actual = actual_days.get(target)
        comparison.append({"day": target.date().isoformat(), "weekday": WEEKDAYS[target.weekday()],
                           "forecast_mw": forecast, "actual_mw": actual,
                           "difference_mw": forecast - actual if forecast is not None and actual is not None else None,
                           "mape": 100 * abs(forecast - actual) * 1000 / CAPACITY_KW
                           if forecast is not None and actual is not None else None})
    paired = [c for c in comparison if c["difference_mw"] is not None]
    previous_start, previous_end = previous[0], origin + pd.Timedelta(days=1)
    frame = _frame(previous_start, previous_end)
    farm = _farm(frame)
    slots = list(pd.date_range(previous_start, previous_end - SLOT, freq="10min"))
    operation = _operation(frame, farm, slots)
    operation["complete_days"] = sum(1 for d in previous if d in actual_days)
    gaps, missing = _gaps(farm, slots)
    widest = max((d for d in available if d.get("low_mw") is not None),
                 key=lambda d: d["high_mw"] - d["low_mw"], default=None)
    lowest = min(available, key=lambda d: d["power_mw"], default=None)
    return {
        "kind": "weekly", "origin": origin.date().isoformat(), "cutoff": store.wire_time(now),
        "partial": False, "week_start": week[0].date().isoformat(), "week_end": week[-1].date().isoformat(),
        "days": days,
        "week_total": {"avg_mw": sum(d["power_mw"] for d in available) / len(available) if available else None,
                       "energy_mwh": sum(d["energy_mwh"] for d in available) if available else None,
                       "capacity_factor": (100 * sum(d["power_mw"] for d in available) / len(available) * 1000
                                           / CAPACITY_KW) if available else None,
                       "days_available": len(available)},
        "generated_at": max((d["generated_at"] for d in available), default=None),
        "previous_start": previous_start.date().isoformat(), "previous_end": origin.date().isoformat(),
        "comparison": comparison,
        "comparison_total": {
            "forecast_mw": sum(c["forecast_mw"] for c in paired) / len(paired) if paired else None,
            "actual_mw": sum(c["actual_mw"] for c in paired) / len(paired) if paired else None,
            "difference_mw": sum(c["difference_mw"] for c in paired) / len(paired) if paired else None,
            "mape": sum(c["mape"] for c in paired) / len(paired) if paired else None},
        "operation": operation,
        "notes": {"lowest_day": lowest and lowest["day"], "lowest_mw": lowest and lowest["power_mw"],
                  "widest_day": widest and widest["day"],
                  "missing_slots": missing, "gap_groups": len(gaps),
                  "ramp_alerts": _ramp_alerts(versions["1h"], previous_start, previous_end, farm)},
        "model_versions": versions,
    }


# --------------------------------------------------------------------------- formatting

def num(value, digits=1, empty="–"):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return empty
    text = f"{value:,.{digits}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def vn_date(value):
    stamp = pd.Timestamp(value)
    return f"{stamp:%d/%m/%Y}"


def _filled(text, settings):
    return (text or "").replace("{ten_don_vi}", settings.get("ten_don_vi") or "…")


def _or_dots(value):
    return value if value else "…"


def _common_header(record, settings):
    number = record.get("number")
    suffix = f"/{settings['ky_hieu_so']}" if settings.get("ky_hieu_so") else ""
    created = store.local_time(record["created_at"])
    return {
        "superior": settings.get("ten_co_quan_cap_tren") or "",
        "unit": (settings.get("ten_don_vi") or "…").upper(),
        "number": f"Số: {number:03d}{suffix}" if number else "Số: Bản xem trước",
        "place_date": f"{_or_dots(settings.get('noi_lap'))}, ngày {created:%d} tháng {created:%m} năm {created:%Y}",
    }


def _unit_lines(settings, versions):
    return [
        f"Tên đơn vị báo cáo: {_or_dots(settings.get('ten_don_vi'))}",
        f"Mã số thuế: {_or_dots(settings.get('ma_so_thue'))}",
        f"Địa chỉ: {_or_dots(settings.get('dia_chi'))}",
        f"Điện thoại: {_or_dots(settings.get('dien_thoai'))}",
        f"Email: {_or_dots(settings.get('email_don_vi'))}",
        "Quy mô: 16 tuabin, tổng công suất lắp đặt 49,6 MW",
        f"Hệ thống dự báo: mô hình {versions.get('10m')} (10 phút, 1 giờ), {versions.get('1d')} (1 ngày, 1 tuần)",
    ]


def _lines(text):
    return [line.strip(" -") for line in (text or "").splitlines() if line.strip(" -")]


def document_blocks(record, settings, chart_path=None):
    """Report content as neutral blocks, rendered identically to .docx and .pdf."""
    data = record["data"]
    blocks = [("header", _common_header(record, settings))]
    if data["kind"] == "daily":
        op = data["operation"]
        blocks += [("title", "BÁO CÁO NGÀY"),
                   ("subtitle", f"Về tình hình vận hành và dự báo công suất phát điện ngày {vn_date(data['day'])}")]
        if data["partial"]:
            cut = store.local_time(data["cutoff"])
            blocks.append(("note", f"Số liệu tạm tính đến {cut:%H:%M} ngày {cut:%d/%m/%Y}"))
    else:
        blocks += [("title", "BÁO CÁO TUẦN"),
                   ("subtitle", f"Về dự báo công suất phát điện tuần từ {vn_date(data['week_start'])} "
                                f"đến {vn_date(data['week_end'])}")]
    recipients = _lines(settings.get("kinh_gui"))
    if len(recipients) <= 1:
        blocks.append(("para", f"Kính gửi: {recipients[0] if recipients else '…'}", "center"))
    else:
        blocks.append(("para", "Kính gửi:", "center"))
        blocks.append(("bullets", recipients))
    blocks.append(("bullets", _unit_lines(settings, data["model_versions"])))

    if data["kind"] == "daily":
        op, acc = data["operation"], data["accuracy"]
        blocks += [
            ("heading", "1. Tổng hợp vận hành trong ngày"),
            ("table", ["TT", "Chỉ tiêu", "Giá trị", "Đơn vị"], [
                ["1", "Sản lượng điện phát", num(op["energy_mwh"], 2, NA), "MWh"],
                ["2", "Công suất trung bình", num(op["avg_mw"], 2, NA), "MW"],
                ["3", "Công suất cực đại (thời điểm)",
                 f"{num(op['max_mw'], 2)} ({store.local_time(op['max_at']):%H:%M})" if op["max_at"] else NA, "MW"],
                ["4", "Hệ số công suất", num(op["capacity_factor"], 1, NA), "%"],
                ["5", "Số tuabin có phát điện", f"{op['turbines_running']}/16", "tuabin"],
                ["6", "Tốc độ gió trung bình / cực đại", f"{num(op['wind_avg'])} / {num(op['wind_max'])}", "m/s"],
                ["7", "Số mốc SCADA đủ 16 tuabin", f"{op['complete_slots']}/{op['slots']}", "mốc 10 phút"],
            ], [1, 7, 4, 3], False),
            ("small", "Tốc độ gió lấy từ cảm biến chung của bảng SCADA, thấp hơn gió tại tuabin khoảng "
                      "1 m/s khi gần định mức."),
            ("heading", "2. Chi tiết theo tuabin"),
            ("table", ["TT", "Tuabin", "Sản lượng (MWh)", "Công suất TB (kW)", "Công suất cực đại (kW)",
                       "Số mốc có dữ liệu", "Ghi chú"],
             [[str(t["turbine"]), f"T{t['turbine']:02d}", num(t["energy_mwh"], 2), num(t["avg_kw"], 0),
               num(t["max_kw"], 0), f"{t['rows']}/{op['slots']}", t["note"]] for t in data["turbines"]]
             + [["", "Tổng", num(op["energy_mwh"], 2), "", "", "", ""]], [1.4, 2.2, 3, 3, 3, 3, 4], True),
            ("heading", "3. Đánh giá độ chính xác dự báo trong ngày"),
            ("table", ["Tầm dự báo", "Số mốc đánh giá", "MAE (kW)", "MAPE tổng nhà máy (%)"],
             [[name, str(acc[h]["count"]), num(acc[h]["mae_kw"], 0, NA), num(acc[h]["mape"], 2, NA)]
              for h, name in (("10m", "10 phút"), ("1h", "1 giờ"), ("1d", "1 ngày"))], [4, 3, 3, 4], False),
            ("small", "MAPE = |dự báo − thực đo| / 49,6 MW, chỉ tính mốc đủ 16 tuabin. "
                      "Tầm 1 ngày chỉ đánh giá khi đủ số liệu cả ngày."),
            ("heading", f"4. Dự báo ngày kế tiếp ({vn_date(data['next_day'])})"),
        ]
        fc = data["next_forecast"]
        blocks.append(("table", ["Công suất TB dự báo (MW)", "Khoảng dự báo ~80% (MW)", "Sản lượng dự kiến (MWh)",
                                 "Gió dự báo TB (m/s)"],
                       [[num(fc["power_mw"], 2), f"{num(fc['low_mw'], 2)} – {num(fc['high_mw'], 2)}"
                         if fc["low_mw"] is not None else "–", num(fc["power_mw"] * 24, 1), num(fc["wind"])]]
                       if fc else [["Chưa có dự báo", "–", "–", "–"]], [3, 3, 3, 3], False))
        if fc:
            blocks.append(("small", f"Lập dự báo lúc {store.local_time(fc['generated_at']):%H:%M %d/%m/%Y}; "
                                    "bản tin thời tiết GFS, ECMWF IFS, ICON (Open-Meteo)."))
        ev = data["events"]
        gaps = ev["gaps"]
        gap_text = "Không có" if not gaps else "; ".join(gaps[:12]) + (f"; … (tổng {len(gaps)} khoảng)" if len(gaps) > 12 else "")
        blocks += [("heading", "5. Sự kiện trong ngày"),
                   ("bullets", [f"Số lần cảnh báo biến động công suất 1 giờ (từ 10.000 kW): {ev['ramp_alerts']}",
                                f"Các khoảng thiếu dữ liệu SCADA ({ev['missing_slots']} mốc): {gap_text}",
                                f"Mốc không có dự báo 10 phút: {ev['missing_10m_forecasts']}/{op['slots']}"])]
    else:
        total = data["week_total"]
        blocks += [("heading", "1. Dự báo công suất 7 ngày tới"),
                   ("table", ["Ngày", "Thứ", "Công suất TB dự báo (MW)", "Khoảng dự báo ~80% (MW)",
                              "Sản lượng dự kiến (MWh)", "Hệ số công suất dự kiến (%)", "Gió dự báo TB (m/s)"],
                    [[vn_date(d["day"]), d["weekday"], num(d["power_mw"], 2, "Chưa có dự báo"),
                      f"{num(d['low_mw'], 2)} – {num(d['high_mw'], 2)}" if d.get("low_mw") is not None else "–",
                      num(d.get("energy_mwh"), 1), num(d.get("capacity_factor"), 1), num(d.get("wind"))]
                     for d in data["days"]]
                    + [["Cả tuần", "", num(total["avg_mw"], 2), "", num(total["energy_mwh"], 1),
                        num(total["capacity_factor"], 1), ""]], [3.2, 2.6, 3, 3.2, 3, 3, 2.4], True)]
        generated = f"{store.local_time(data['generated_at']):%H:%M %d/%m/%Y}" if data["generated_at"] else "–"
        blocks.append(("small", f"Lập dự báo lúc {generated}, dữ liệu vận hành đến hết ngày {vn_date(data['origin'])}; "
                                "bản tin thời tiết GFS, ECMWF IFS, ICON. Khoảng ~80%: khoảng 8/10 lần công suất "
                                "thực tế nằm trong khoảng này."
                                + ("" if total["days_available"] == 7 else
                                   f" Có {7 - total['days_available']} ngày chưa có dự báo; tổng tuần chỉ tính "
                                   f"{total['days_available']} ngày.")))
        blocks.append(("heading", "2. Biểu đồ dự báo 7 ngày"))
        if chart_path:
            blocks.append(("image", str(chart_path)))
        ct = data["comparison_total"]
        blocks += [("heading", f"3. Đối chiếu dự báo tuần vừa qua ({vn_date(data['previous_start'])} – "
                               f"{vn_date(data['previous_end'])})"),
                   ("table", ["Ngày", "Dự báo đã phát (MW)", "Thực tế (MW)", "Chênh lệch (MW)", "MAPE (%)"],
                    [[f"{vn_date(c['day'])} ({c['weekday']})", num(c["forecast_mw"], 2), num(c["actual_mw"], 2),
                      num(c["difference_mw"], 2), num(c["mape"], 2)] for c in data["comparison"]]
                    + [["Cả tuần", num(ct["forecast_mw"], 2), num(ct["actual_mw"], 2), num(ct["difference_mw"], 2),
                        num(ct["mape"], 2)]], [4, 3, 3, 3, 3], True),
                   ("small", "Dự báo đã phát = bản dự báo 1 tuần lập từ số liệu đến hết ngày "
                             f"{vn_date(pd.Timestamp(data['previous_start']) - pd.Timedelta(days=1))} "
                             "(bản gửi kỳ trước). MAPE = |dự báo − thực tế| / 49,6 MW. "
                             "Dòng cả tuần chỉ tính ngày có đủ cả dự báo và số đo. –: chưa đủ dữ liệu.")]
        op = data["operation"]
        notes = data["notes"]
        blocks += [("heading", "4. Tổng hợp vận hành tuần vừa qua"),
                   ("table", ["Chỉ tiêu", "Giá trị", "Đơn vị"], [
                       ["Sản lượng điện phát", num(op["energy_mwh"], 1, NA), "MWh"],
                       ["Công suất trung bình / cực đại", f"{num(op['avg_mw'], 2)} / {num(op['max_mw'], 2)}", "MW"],
                       ["Hệ số công suất", num(op["capacity_factor"], 1, NA), "%"],
                       ["Số ngày đủ dữ liệu", f"{op['complete_days']}/7", "ngày"]], [6, 4, 3], False),
                   ("heading", "5. Lưu ý vận hành"),
                   ("bullets", [
                       f"Ngày dự báo phát thấp nhất: {vn_date(notes['lowest_day'])} ({num(notes['lowest_mw'], 2)} MW)"
                       if notes["lowest_day"] else "Ngày dự báo phát thấp nhất: –",
                       f"Ngày dự báo kém chắc chắn nhất (khoảng ~80% rộng nhất): {vn_date(notes['widest_day'])}"
                       if notes["widest_day"] else "Ngày dự báo kém chắc chắn nhất: –",
                       f"Dữ liệu thiếu trong tuần qua: {notes['missing_slots']} mốc 10 phút "
                       f"({notes['gap_groups']} khoảng); cảnh báo biến động công suất 1 giờ: {notes['ramp_alerts']} lần"])]
    blocks.append(("para_bold_lead", "Cam kết của đơn vị: ", _filled(settings.get("loi_cam_ket"), settings)))
    blocks.append(("signature", {
        "recipients": _lines(settings.get("noi_nhan")),
        "title": (settings.get("chuc_danh_nguoi_ky") or "…").upper(),
        "sign_note": "(Văn bản được lập tự động từ hệ thống)",
        "name": settings.get("ho_ten_nguoi_ky") or "",
    }))
    if data["kind"] == "daily":
        cut = store.local_time(data["cutoff"])
        blocks.append(("small", f"Thời gian chốt số liệu: 00:00 – {cut:%H:%M} ngày {vn_date(data['day'])}"
                                if data["partial"] else
                                f"Thời gian chốt số liệu: 00:00 – 24:00 ngày {vn_date(data['day'])}"
                                ", giờ Việt Nam (UTC+7)."))
    return blocks


# --------------------------------------------------------------------------- chart

def weekly_chart(data, path):
    """Bar per day (forecast MW) with ~80% whiskers and the forecast wind as a line."""
    from PIL import Image, ImageDraw, ImageFont

    def font(size, bold=False):
        name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
        try:
            return ImageFont.truetype(str(FONT_DIR / name), size)
        except OSError:
            return ImageFont.load_default()

    width, height = 1600, 760
    left, right, top, bottom = 120, 120, 70, 120
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    days = data["days"]
    values = [d.get("high_mw") or d.get("power_mw") or 0 for d in days]
    ymax = max(10.0, max(values) * 1.15)
    ymax = float(int(ymax / 5 + 1) * 5)
    winds = [d.get("wind") for d in days if d.get("wind") is not None]
    wmax = max(5.0, max(winds) * 1.2) if winds else 10.0
    wmax = float(int(wmax / 2 + 1) * 2)
    plot_h = height - top - bottom
    plot_w = width - left - right

    def y(v):
        return top + plot_h * (1 - v / ymax)

    def yw(v):
        return top + plot_h * (1 - v / wmax)

    for i in range(6):
        value = ymax * i / 5
        draw.line([(left, y(value)), (width - right, y(value))], fill="#e3e8ee", width=2)
        draw.text((left - 14, y(value)), num(value, 0), fill="#4a5a6a", font=font(22), anchor="rm")
        wind = wmax * i / 5
        draw.text((width - right + 14, yw(wind)), num(wind, 0), fill="#b06a1f", font=font(22), anchor="lm")
    step = plot_w / len(days)
    points = []
    for i, d in enumerate(days):
        center = left + step * (i + 0.5)
        if d.get("power_mw") is not None:
            draw.rectangle([center - step * 0.28, y(d["power_mw"]), center + step * 0.28, y(0)], fill="#2a7fa8")
            if d.get("low_mw") is not None:
                draw.line([(center, y(d["low_mw"])), (center, y(d["high_mw"]))], fill="#0c2035", width=4)
                for v in (d["low_mw"], d["high_mw"]):
                    draw.line([(center - 16, y(v)), (center + 16, y(v))], fill="#0c2035", width=4)
            draw.text((center, y(d.get("high_mw") or d["power_mw"]) - 12), num(d["power_mw"], 1), fill="#0c2035",
                      font=font(22, True), anchor="mb")
        else:
            draw.text((center, y(0) - 20), "Chưa có", fill="#8a98a8", font=font(22), anchor="mb")
        if d.get("wind") is not None:
            points.append((center, yw(d["wind"])))
        draw.text((center, y(0) + 16), d["weekday"], fill="#20354d", font=font(22, True), anchor="mt")
        draw.text((center, y(0) + 46), f"{pd.Timestamp(d['day']):%d/%m}", fill="#4a5a6a", font=font(22), anchor="mt")
    if len(points) > 1:
        draw.line(points, fill="#e08a2e", width=4)
    for point in points:
        draw.ellipse([point[0] - 7, point[1] - 7, point[0] + 7, point[1] + 7], fill="#e08a2e")
    draw.line([(left, y(0)), (width - right, y(0))], fill="#4a5a6a", width=2)
    draw.text((left, 22), "Công suất TB dự báo (MW), vạch đen: khoảng ~80%", fill="#20354d", font=font(24, True))
    draw.text((width - right, 22), "Gió dự báo TB (m/s)", fill="#b06a1f", font=font(24, True), anchor="ra")
    image.save(path, "PNG")
    return path


# --------------------------------------------------------------------------- docx

def render_docx(blocks, path):
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    document = Document()
    section = document.sections[0]
    section.page_height, section.page_width = Cm(29.7), Cm(21)
    section.left_margin, section.right_margin = Cm(3), Cm(2)
    section.top_margin, section.bottom_margin = Cm(2), Cm(2)
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(13)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    normal.paragraph_format.space_after = Pt(3)
    center = WD_ALIGN_PARAGRAPH.CENTER

    def paragraph(text="", bold=False, italic=False, align=None, size=None, container=None):
        p = (container or document).add_paragraph()
        if align:
            p.alignment = align
        run = p.add_run(text)
        run.bold, run.italic = bold, italic
        if size:
            run.font.size = Pt(size)
        return p

    def cell_text(cell, lines, bold=False, italic=False, align=center, size=None):
        cell.paragraphs[0].text = ""
        for index, (text, b, i) in enumerate(lines):
            p = cell.paragraphs[0] if index == 0 else cell.add_paragraph()
            p.alignment = align
            run = p.add_run(text)
            run.bold, run.italic = b or bold, i or italic
            if size:
                run.font.size = Pt(size)

    for block in blocks:
        kind = block[0]
        if kind == "header":
            h = block[1]
            table = document.add_table(rows=2, cols=2)
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            left_lines = ([(h["superior"], True, False)] if h["superior"] else []) + \
                [(h["unit"], True, False), ("--------", False, False)]
            cell_text(table.cell(0, 0), left_lines, size=12)
            cell_text(table.cell(0, 1), [("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", True, False),
                                         ("Độc lập - Tự do - Hạnh phúc", True, False),
                                         ("---------------", False, False)], size=12)
            cell_text(table.cell(1, 0), [(h["number"], False, False)], size=12)
            cell_text(table.cell(1, 1), [(h["place_date"], False, True)], size=12)
            paragraph()
        elif kind == "title":
            paragraph(block[1], bold=True, align=center, size=14)
        elif kind == "subtitle":
            paragraph(block[1], bold=True, align=center)
        elif kind == "note":
            paragraph(block[1], italic=True, align=center)
        elif kind == "para":
            paragraph(block[1], align=center if block[2] == "center" else None)
        elif kind == "para_bold_lead":
            p = document.add_paragraph()
            p.add_run(block[1]).bold = True
            p.add_run(block[2])
        elif kind == "heading":
            paragraph(block[1], bold=True).paragraph_format.space_before = Pt(8)
        elif kind == "small":
            paragraph(block[1], italic=True, size=11)
        elif kind == "bullets":
            for item in block[1]:
                paragraph(f"- {item}")
        elif kind == "table":
            _, header, rows, widths, bold_last = block
            table = document.add_table(rows=1 + len(rows), cols=len(header))
            table.style = "Table Grid"
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            total = sum(widths)
            for c, title in enumerate(header):
                cell_text(table.cell(0, c), [(title, True, False)], size=11)
            for r, row in enumerate(rows, start=1):
                last = bold_last and r == len(rows)
                for c, value in enumerate(row):
                    cell_text(table.cell(r, c), [(value, last, False)], size=11,
                              align=WD_ALIGN_PARAGRAPH.LEFT if header[c] in ("Chỉ tiêu", "Ghi chú") else center)
            for c, w in enumerate(widths):
                for row in table.rows:
                    row.cells[c].width = Cm(16 * w / total)
        elif kind == "image":
            document.add_picture(block[1], width=Cm(16))
            document.paragraphs[-1].alignment = center
        elif kind == "signature":
            s = block[1]
            paragraph()
            table = document.add_table(rows=1, cols=2)
            left = [("Nơi nhận:", True, True)] + [(f"- {line}", False, False) for line in s["recipients"]]
            cell_text(table.cell(0, 0), left, align=WD_ALIGN_PARAGRAPH.LEFT, size=11)
            cell_text(table.cell(0, 1), [(s["title"], True, False), (s["sign_note"], False, True),
                                         ("", False, False), ("", False, False), (s["name"], True, False)])
    document.save(path)
    return path


# --------------------------------------------------------------------------- pdf

def _register_fonts():
    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    if "ReportSerif" in pdfmetrics.getRegisteredFontNames():
        return "ReportSerif"
    files = {"ReportSerif": "DejaVuSerif.ttf", "ReportSerif-Bold": "DejaVuSerif-Bold.ttf",
             "ReportSerif-Italic": "DejaVuSerif-Italic.ttf", "ReportSerif-BoldItalic": "DejaVuSerif-BoldItalic.ttf"}
    for name, file in files.items():
        source = FONT_DIR / file
        if not source.exists():
            source = FONT_DIR / "DejaVuSerif.ttf"
        if not source.exists():
            raise RuntimeError(f"Không tìm thấy phông chữ tiếng Việt trong {FONT_DIR}")
        pdfmetrics.registerFont(TTFont(name, str(source)))
    addMapping("ReportSerif", 0, 0, "ReportSerif")
    addMapping("ReportSerif", 1, 0, "ReportSerif-Bold")
    addMapping("ReportSerif", 0, 1, "ReportSerif-Italic")
    addMapping("ReportSerif", 1, 1, "ReportSerif-BoldItalic")
    return "ReportSerif"


def render_pdf(blocks, path):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font = _register_fonts()
    base = ParagraphStyle("base", fontName=font, fontSize=11.5, leading=15)
    styles = {
        "center": ParagraphStyle("center", parent=base, alignment=TA_CENTER),
        "left": ParagraphStyle("left", parent=base, alignment=TA_LEFT),
        "title": ParagraphStyle("title", parent=base, alignment=TA_CENTER, fontSize=13, leading=18),
        "small": ParagraphStyle("small", parent=base, fontSize=9.5, leading=12.5),
        "cell": ParagraphStyle("cell", parent=base, fontSize=9.5, leading=12, alignment=TA_CENTER),
        "cell_head": ParagraphStyle("cell_head", parent=base, fontSize=9.5, leading=12, alignment=TA_CENTER),
        "head": ParagraphStyle("head", parent=base, fontSize=10.5, leading=13.5, alignment=TA_CENTER),
    }

    def p(text, style="left", bold=False, italic=False):
        text = html.escape(text or "")
        if bold:
            text = f"<b>{text}</b>"
        if italic:
            text = f"<i>{text}</i>"
        return Paragraph(text, styles[style])

    width = A4[0] - 5 * cm
    story = []
    for block in blocks:
        kind = block[0]
        if kind == "header":
            h = block[1]
            left = ([p(h["superior"], "head", bold=True)] if h["superior"] else []) + [p(h["unit"], "head", bold=True),
                                                                            p("--------", "head")]
            right = [p("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", "head", bold=True),
                     p("Độc lập - Tự do - Hạnh phúc", "head", bold=True), p("---------------", "head")]
            table = Table([[left, right], [p(h["number"], "center"), p(h["place_date"], "center", italic=True)]],
                          colWidths=[width * 0.4, width * 0.6])
            table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story += [table, Spacer(1, 10)]
        elif kind == "title":
            story.append(p(block[1], "title", bold=True))
        elif kind == "subtitle":
            story.append(p(block[1], "center", bold=True))
        elif kind == "note":
            story.append(p(block[1], "center", italic=True))
        elif kind == "para":
            story += [Spacer(1, 6), p(block[1], "center" if block[2] == "center" else "left")]
        elif kind == "para_bold_lead":
            story += [Spacer(1, 8), Paragraph(f"<b>{html.escape(block[1])}</b>{html.escape(block[2])}", styles["left"])]
        elif kind == "heading":
            story += [Spacer(1, 8), p(block[1], bold=True), Spacer(1, 3)]
        elif kind == "small":
            story += [Spacer(1, 2), p(block[1], "small", italic=True)]
        elif kind == "bullets":
            story += [p(f"- {item}") for item in block[1]]
        elif kind == "table":
            _, header, rows, widths, bold_last = block
            total = sum(widths)
            data = [[p(h, "cell_head", bold=True) for h in header]]
            for r, row in enumerate(rows, start=1):
                data.append([p(v, "cell", bold=bold_last and r == len(rows)) for v in row])
            table = Table(data, colWidths=[width * w / total for w in widths], repeatRows=1)
            table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                                       ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                       ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f6"))]))
            story.append(table)
        elif kind == "image":
            image = Image(block[1], width=width, height=width * 760 / 1600)
            story.append(image)
        elif kind == "signature":
            s = block[1]
            left = [p("Nơi nhận:", bold=True, italic=True)] + [p(f"- {line}", "small") for line in s["recipients"]]
            right = [p(s["title"], "center", bold=True), p(s["sign_note"], "center", italic=True),
                     Spacer(1, 40), p(s["name"], "center", bold=True)]
            table = Table([[left, right]], colWidths=[width * 0.45, width * 0.55])
            table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story += [Spacer(1, 14), table]
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=3 * cm, rightMargin=2 * cm, topMargin=2 * cm,
                      bottomMargin=2 * cm, title="Báo cáo", author="Hệ thống dự báo công suất").build(story)
    return path


# --------------------------------------------------------------------------- generate

def _clean(value):
    """Plain JSON values: numpy scalars to Python, NaN to None."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        value = value.item()
    if isinstance(value, float) and value != value:
        return None
    return value


def generate(params):
    """Compute figures, store a record and write the .docx and .pdf files.

    ``official`` reports get the next number of their kind for the year; previews
    (download only) carry "Bản xem trước" instead of a number.
    """
    initialize()
    kind = params.get("kind")
    if kind not in ("daily", "weekly"):
        raise ValueError("Loại báo cáo phải là daily hoặc weekly")
    now = store.local_time(params.get("now")) if params.get("now") else store.local_time()
    if kind == "daily":
        day = pd.Timestamp(params.get("date") or (now - pd.Timedelta(days=1)).date().isoformat()).normalize()
        if day < now.normalize() - pd.Timedelta(days=44):
            raise ValueError("Chỉ lập được báo cáo cho 45 ngày gần nhất (số đo cũ hơn đã bị xóa)")
        data = daily_figures(day, now)
        period_start = period_end = data["day"]
    else:
        data = weekly_figures(now)
        period_start, period_end = data["week_start"], data["week_end"]
    data = _clean(data)
    official = bool(params.get("official"))
    created = store.local_time()
    with store.connection() as db:
        number = None
        if official:
            number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM report_records WHERE kind=? AND number_year=?",
                                (kind, created.year)).fetchone()[0]
        cursor = db.execute("""INSERT INTO report_records(kind,period_start,period_end,cutoff,partial,official,
            number,number_year,trigger,created_at,created_by,data,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (kind, period_start, period_end, data["cutoff"], int(data["partial"]), int(official),
                             number, created.year if official else None, params.get("trigger", "manual"),
                             created.isoformat(), params.get("created_by"),
                             json.dumps(data, ensure_ascii=False, allow_nan=False, default=float),
                             "pending" if official else "preview"))
        record_id = cursor.lastrowid
    record = get_record(record_id)
    settings = get_settings()
    folder = REPORT_DIR / created.strftime("%Y") / created.strftime("%m")
    folder.mkdir(parents=True, exist_ok=True)
    label = "BaoCaoNgay" if kind == "daily" else "BaoCaoTuan"
    stem = f"{label}_{period_start}" + ("_tam-tinh" if data["partial"] else "") + f"_{record_id}"
    chart = None
    if kind == "weekly":
        chart = weekly_chart(data, folder / f"{stem}.png")
    blocks = document_blocks(record, settings, chart)
    docx_path = render_docx(blocks, folder / f"{stem}.docx")
    pdf_path = render_pdf(blocks, folder / f"{stem}.pdf")
    with store.connection() as db:
        db.execute("UPDATE report_records SET docx_path=?, pdf_path=? WHERE id=?",
                   (str(docx_path), str(pdf_path), record_id))
    return get_record(record_id)


# --------------------------------------------------------------------------- email

def _period_label(record):
    if record["kind"] == "daily":
        text = vn_date(record["period_start"])
        if record["partial"]:
            text += f" (tạm tính đến {store.local_time(record['cutoff']):%H:%M})"
        return text
    return f"từ {vn_date(record['period_start'])} đến {vn_date(record['period_end'])}"


def email_content(params):
    """Subject, plain text and HTML for one email carrying the given reports."""
    records = [get_record(i) for i in params.get("ids", [])]
    records = [r for r in records if r]
    if not records:
        raise ValueError("Không tìm thấy báo cáo")
    settings = get_settings()
    unit = settings.get("ten_don_vi") or "Nhà máy"
    main = records[0]
    kinds = " và ".join(KIND_NAMES[r["kind"]].lower() if i else KIND_NAMES[r["kind"]] for i, r in enumerate(records))
    period = "; ".join(_period_label(r) for r in records)
    subject = (settings["email_subject"] or "").replace("{loai_bao_cao}", kinds) \
        .replace("{ky_bao_cao}", period).replace("{ten_don_vi}", unit).replace("\n", " ").strip()
    if params.get("test"):
        subject = "[Thử] " + subject
    def value(number, digits, unit_name):
        return f"{num(number, digits)} {unit_name}" if number is not None else NA

    summary = []  # (label, value); the value is printed in bold
    for record in records:
        data = record["data"]
        if record["kind"] == "daily":
            op = data["operation"]
            summary.append((f"Sản lượng điện phát ngày {_period_label(record)}", value(op["energy_mwh"], 2, "MWh")))
            summary.append((f"Công suất trung bình ngày {_period_label(record)}", value(op["avg_mw"], 2, "MW")))
            fc = data.get("next_forecast")
            if fc:
                band = (f"{num(fc['low_mw'], 2)} – {num(fc['high_mw'], 2)} MW"
                        if fc.get("low_mw") is not None else "")
                summary.append((f"Dự báo công suất trung bình ngày {vn_date(data['next_day'])}",
                                value(fc["power_mw"], 2, "MW") + (f" (khoảng {band})" if band else "")))
        else:
            total = data["week_total"]
            summary.append((f"Sản lượng dự kiến tuần {vn_date(data['week_start'])} – {vn_date(data['week_end'])}",
                            value(total["energy_mwh"], 1, "MWh")))
    numbers = ", ".join(f"{r['number']:03d}" + (f"/{settings['ky_hieu_so']}" if settings.get("ky_hieu_so") else "")
                        for r in records if r.get("number"))
    support = [("Đơn vị hỗ trợ", settings.get("support_name")), ("Điện thoại", settings.get("support_phone")),
               ("Email", settings.get("support_email")), ("Giờ làm việc", settings.get("support_hours"))]
    support = [(k, v) for k, v in support if v]
    sent = store.local_time()
    notice = "Đây là email tự động từ hệ thống dự báo công suất. Vui lòng không trả lời email này."
    text_lines = [notice, "", settings.get("email_greeting") or "", "",
                  f"{unit} gửi {kinds} {period}. Tóm tắt:", *[f"- {k}: {v}" for k, v in summary], "",
                  "Chi tiết xem file đính kèm (.docx và .pdf).", "", settings.get("email_closing") or "", "",
                  "---"]
    if support:
        text_lines += ["Hỗ trợ kỹ thuật:", *[f"{k}: {v}" for k, v in support]]
    text_lines.append(f"Email được gửi tự động lúc {sent:%H:%M %d/%m/%Y}." + (f" Số báo cáo: {numbers}." if numbers else ""))
    esc = html.escape
    body = "".join(f"<li>{esc(k)}: <b>{esc(v)}</b></li>" for k, v in summary)
    support_html = ('<p style="margin:4px 0"><b>Hỗ trợ kỹ thuật:</b><br>'
                    + "<br>".join(f"{esc(k)}: {esc(v)}" for k, v in support) + "</p>") if support else ""
    html_body = f"""<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#20354d;max-width:680px">
<div style="background:#fff4e5;border:1px solid #f0c98a;color:#7a4b0c;padding:10px 14px;border-radius:6px">&#9888; {esc(notice)}</div>
<p>{esc(settings.get('email_greeting') or '')}</p>
<p>{esc(unit)} gửi {esc(kinds)} {esc(period)}. Tóm tắt:</p><ul>{body}</ul>
<p>Chi tiết xem file đính kèm (.docx và .pdf).</p>
<p>{esc(settings.get('email_closing') or '').replace(chr(10), '<br>')}</p>
<hr style="border:0;border-top:1px solid #dde5ed;margin:18px 0 10px">
<div style="font-size:12px;color:#5b6b7c">{support_html}<p style="margin:4px 0">Email được gửi tự động lúc {sent:%H:%M %d/%m/%Y}.{esc(f' Số báo cáo: {numbers}.' if numbers else '')}</p></div>
</div>"""
    attachments = []
    for record in records:
        for key in ("docx_path", "pdf_path"):
            if record.get(key):
                attachments.append(record[key])
    return {"subject": subject, "text": "\n".join(text_lines), "html": html_body,
            "attachments": attachments, "sender_name": settings.get("sender_name") or "",
            "to": settings["recipients"], "cc": settings["cc"], "bcc": settings["bcc"], "main_id": main["id"]}


def dispatch(action, params):
    if action == "get_settings":
        return get_settings()
    if action == "save_settings":
        return save_settings(params.get("settings") or {})
    if action == "generate":
        return {k: v for k, v in generate(params).items() if k != "data"}
    if action == "list":
        return list_records(params.get("limit", 100))
    if action == "get":
        record = get_record(params["id"])
        if not record:
            raise ValueError("Không tìm thấy báo cáo")
        return {k: v for k, v in record.items() if k != "data"}
    if action == "email":
        return email_content(params)
    if action == "mark":
        return [{k: v for k, v in r.items() if k != "data"} for r in mark_sent(params) if r]
    if action == "schedule_state":
        return schedule_state()
    if action == "claim_run":
        return claim_run(params)
    raise ValueError("Unknown report action")
