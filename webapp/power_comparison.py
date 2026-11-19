"""Same-time power comparison and a lightweight HTML donut."""

import math

import pandas as pd


def matched_power(readings: pd.DataFrame, predictions: pd.DataFrame, timestamp,
                  turbine: int | None = None) -> tuple[float | None, float | None]:
    """Require a complete observed/predicted panel at exactly the requested time."""
    expected = {turbine} if turbine is not None else set(range(1, 17))
    observed = readings.loc[pd.to_datetime(readings["timestamp"]).eq(timestamp)]
    observed = observed.loc[observed["turbine"].isin(expected)].drop_duplicates("turbine", keep="last")
    actual = None
    if set(observed["turbine"]) == expected and observed["active_power_kw"].notna().all():
        actual = float(observed["active_power_kw"].sum())
    if predictions.empty:
        return actual, None
    targets = pd.to_datetime(predictions["target_timestamp"])
    origins = pd.to_datetime(predictions["timestamp"])
    selected = predictions.loc[targets.eq(timestamp) & origins.lt(targets)]
    selected = selected.loc[selected["turbine"].isin(expected)].drop_duplicates("turbine", keep="last")
    if set(selected["turbine"]) != expected or selected["forecast_power_kw"].isna().any():
        return actual, None
    return actual, float(selected["forecast_power_kw"].sum())


def comparison_html(actual: float | None, predicted: float | None) -> str:
    """Shares use actual + predicted; the center is signed difference / sum."""
    valid = (actual is not None and predicted is not None
             and math.isfinite(actual) and math.isfinite(predicted)
             and actual >= 0 and predicted >= 0)
    total = actual + predicted if valid else 0
    actual_label = f"{actual:,.0f} kW" if actual is not None else "—"
    predicted_label = f"{predicted:,.0f} kW" if predicted is not None else "Chưa có"
    actual_share = f"{actual / total * 100:.2f}%" if total > 0 else "—"
    predicted_share = f"{predicted / total * 100:.2f}%" if total > 0 else "—"
    if total > 0:
        difference = predicted - actual
        center = f"{difference / total * 100:+.2f}%"
        color = "#15803d" if difference > 0 else "#dc2626" if difference < 0 else "#64748b"
        background = "#ecfdf5" if difference > 0 else "#fef2f2" if difference < 0 else "#f1f5f9"
        ring = f"conic-gradient(#1677d2 0% {actual / total * 100:.8f}%, #f59e0b {actual / total * 100:.8f}% 100%)"
        detail = f"{difference:+,.0f} kW"
    else:
        center, detail = "—", "Tổng công suất = 0" if valid else "Chờ dự báo cùng thời điểm"
        color, background, ring = "#64748b", "#f1f5f9", "#cbd5e1"
    return f'''<div style="text-align:center;max-width:350px;margin:auto">
<div style="font-weight:600;margin-bottom:12px">Thực tế / dự báo cùng thời điểm</div>
<div role="img" aria-label="Thực tế {actual_label}; dự báo {predicted_label}; chênh lệch {center}"
style="width:220px;height:220px;border-radius:50%;background:{ring};display:flex;align-items:center;justify-content:center;margin:auto">
<div style="width:144px;height:144px;border-radius:50%;background:{background};border:4px solid white;display:flex;flex-direction:column;justify-content:center;color:{color}">
<span style="font-size:28px;font-weight:700">{center}</span>
<span style="font-size:12px">Chênh lệch / tổng</span><span style="font-size:12px">{detail}</span></div></div>
<div style="display:flex;justify-content:space-around;gap:10px;margin-top:12px;font-size:14px">
<div><span style="color:#1677d2">● Thực tế</span><br><b>{actual_label}</b><br>{actual_share}</div>
<div><span style="color:#f59e0b">● Dự báo</span><br><b>{predicted_label}</b><br>{predicted_share}</div>
</div></div>'''
