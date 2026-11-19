"""Streamlit dashboard for real SCADA based 10-minute turbine forecasts."""

from __future__ import annotations

import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
import streamlit as st
import altair as alt

from webapp.forecast_log import append_forecast_log
from webapp.live_forecast import forecast_10m, trained_models
from webapp.power_comparison import comparison_html, matched_power
from webapp.providers.scada import (
    DEFAULT_DB_PATH,
    ScadaSnapshot,
    contiguous_history,
    history_bounds,
    load_history,
    load_collector_status,
)
from webapp.scada_collector import ScadaCollector


LOG_PATH = PROJECT_ROOT / "logs" / "web_forecast_log.csv"
HISTORY_REQUIRED = 145
TURBINE_CHOICES = ("All turbines", *(f"Turbine {number:02d}" for number in range(1, 17)))
FORECAST_TABS = ("10m", "1h", "1w")
@st.cache_resource
def _dashboard_runtime():
    """Persist jobs across full script reruns and share them across browsers."""
    return (
        ThreadPoolExecutor(max_workers=2, thread_name_prefix="scada-dashboard"),
        threading.Lock(),
        {},
    )


@st.cache_resource
def _background_scada_collector() -> ScadaCollector:
    """One collector shared by all Streamlit sessions in this server process."""
    return ScadaCollector(interval_seconds=60)


def _format_power(value: float) -> str:
    return f"{value:,.0f} kW"


def _snapshot_from_history(history: pd.DataFrame) -> ScadaSnapshot:
    """Build a dashboard snapshot from the latest complete logger sample."""
    columns = ["timestamp", "turbine", "active_power_kw", "temperature_c",
               "wind_speed_m_s", "wind_direction_deg"]
    if history.empty or not set(columns).issubset(history.columns):
        raise ValueError("Cloud logger has no usable SCADA samples")
    valid = history.dropna(subset=columns).sort_values("timestamp", ascending=False)
    for timestamp, group in valid.groupby("timestamp", sort=False):
        sample = group.drop_duplicates("turbine", keep="last").sort_values("turbine")
        if sample["turbine"].tolist() != list(range(1, 17)):
            continue
        return ScadaSnapshot(
            timestamp=pd.Timestamp(timestamp), readings=sample.copy(),
            mean_wind_speed_m_s=float(sample["wind_speed_m_s"].mean()),
            mean_wind_direction_deg=float(sample["wind_direction_deg"].mean()),
            mean_temperature_c=float(sample["temperature_c"].mean()),
            total_power_kw=float(sample["active_power_kw"].sum()),
        )
    raise ValueError("Cloud logger has no complete sample for all 16 turbines")


def _merge_snapshot(history: pd.DataFrame, snapshot: ScadaSnapshot) -> pd.DataFrame:
    """Replace or append the snapshot used by the forecast to its history input."""
    columns = ["timestamp", "turbine", "active_power_kw", "temperature_c",
               "wind_speed_m_s", "wind_direction_deg"]
    readings = snapshot.readings.loc[:, columns]
    history = history.loc[
        ~history["timestamp"].eq(snapshot.timestamp)
        | ~history["turbine"].isin(readings["turbine"])
    ]
    return (pd.concat([history, readings], ignore_index=True)
            .sort_values(["timestamp", "turbine"], kind="stable")
            .drop_duplicates(["timestamp", "turbine"], keep="last")
            .reset_index(drop=True))


def _render_live_scada(snapshot, turbine: int | None) -> None:
    """Show live weather; power readings appear with the forecast for clarity."""
    if turbine is None:
        st.subheader("Live SCADA overview")
        metrics = st.columns(3)
        metrics[0].metric("Average wind", f"{snapshot.mean_wind_speed_m_s:.1f} m/s")
        metrics[1].metric("Wind direction", f"{snapshot.mean_wind_direction_deg:.0f}°")
        metrics[2].metric("Air temperature", f"{snapshot.mean_temperature_c:.1f} °C")
    else:
        st.subheader(f"Turbine {turbine:02d} · live SCADA")
        metrics = st.columns(3)
        metrics[0].metric("Wind speed", f"{snapshot.mean_wind_speed_m_s:.1f} m/s")
        metrics[1].metric("Wind direction", f"{snapshot.mean_wind_direction_deg:.0f}°")
        metrics[2].metric("Air temperature", f"{snapshot.mean_temperature_c:.1f} °C")


def _render_turbine_cards(snapshot: ScadaSnapshot, forecast: pd.DataFrame | None = None) -> None:
    """Keep turbine-by-turbine readings visible while forecasts refresh or wait."""
    st.subheader("Turbine status")
    forecast_by_turbine = {}
    if forecast is not None and not forecast.empty:
        forecast_by_turbine = {
            int(row.turbine): row for row in forecast.itertuples(index=False)
        }
    columns = st.columns(4)
    for row in snapshot.readings.sort_values("turbine").itertuples(index=False):
        turbine = int(row.turbine)
        with columns[(turbine - 1) % len(columns)]:
            prediction = forecast_by_turbine.get(turbine)
            if prediction is None:
                st.metric(f"Turbine {turbine:02d}", _format_power(float(row.active_power_kw)))
                st.caption("Latest actual · forecast waiting")
            else:
                st.metric(
                    f"Turbine {turbine:02d}",
                    _format_power(float(prediction.forecast_power_kw)),
                    delta=f"{float(prediction.forecast_power_kw - prediction.current_power_kw):+,.0f} kW",
                    delta_color="normal",
                )
                st.caption(f"Actual: {_format_power(float(row.active_power_kw))}")
def _remember_forecast(model_name: str, forecast: pd.DataFrame) -> None:
    """Keep recent predictions in the Streamlit session for the live chart."""
    by_model = st.session_state.setdefault("live_forecast_history", {})
    model_history = by_model.setdefault(model_name, {})
    origin = pd.Timestamp(forecast["timestamp"].iloc[0])
    model_history[origin.isoformat()] = forecast[[
        "timestamp", "target_timestamp", "turbine", "current_power_kw", "forecast_power_kw",
    ]].to_dict("records")
    cutoff = origin - pd.Timedelta(days=7)
    for key in list(model_history):
        if pd.Timestamp(key) < cutoff:
            del model_history[key]


def _backfill_recent_forecasts(
    model_name: str, raw_history: pd.DataFrame, latest_actual: pd.Timestamp
) -> pd.DataFrame:
    """Recreate recent forecasts using only samples available at each origin."""
    latest_actual = pd.Timestamp(latest_actual)
    window_start = latest_actual - pd.Timedelta(hours=2)
    timestamps = pd.DatetimeIndex(
        pd.to_datetime(raw_history["timestamp"]).dropna().drop_duplicates().sort_values()
    )
    origins = timestamps[(timestamps >= window_start) & (timestamps < latest_actual)]
    results = []
    for origin in origins:
        available = raw_history.loc[raw_history["timestamp"] <= origin]
        available = available.copy()
        available["active_power_kw"] = available["active_power_kw"].clip(0, 3100)
        input_history, _ = contiguous_history(available, HISTORY_REQUIRED)
        if len(input_history) != 16 * HISTORY_REQUIRED:
            continue
        try:
            result = forecast_10m(model_name, input_history)
        except (ValueError, KeyError, RuntimeError):
            continue
        results.append(result)
    if not results:
        return pd.DataFrame(columns=[
            "timestamp", "target_timestamp", "turbine", "current_power_kw", "forecast_power_kw",
        ])
    return pd.concat(results, ignore_index=True)


def _render_power_chart(
    raw_history: pd.DataFrame,
    model_name: str | None,
    turbine: int | None,
    *,
    title: str,
    prediction_ready: bool = True,
    past_forecasts: pd.DataFrame | None = None,
) -> None:
    """Compare measured power, past forecast results, and the next forecast."""
    first_time, last_time = history_bounds()
    if first_time is None or last_time is None:
        st.info("Waiting for SCADA samples to be written to the local history database.")
        return
    chart_mode = st.radio(
        "Chart range", ("Live · latest 2 hours", "History · choose time"),
        horizontal=True, key=f"chart_mode_{turbine or 'all'}",
    )
    if chart_mode == "Live · latest 2 hours":
        window_end = last_time
        window_start = window_end - pd.Timedelta(hours=2)
    else:
        selected_date = st.date_input(
            "History date (from local disk)", value=last_time.date(),
            min_value=first_time.date(), max_value=last_time.date(),
            key=f"history_date_{turbine or 'all'}",
        )
        day_start = pd.Timestamp(selected_date)
        day_end = day_start + pd.Timedelta(days=1) - pd.Timedelta(minutes=10)
        day_data = load_history(start=day_start, end=day_end)
        if day_data.empty:
            st.info("No locally logged SCADA samples for this date.")
            return
        end_index = min(143, max(0, int((day_data["timestamp"].max() - day_start).total_seconds() // 600)))
        default_range = (max(0, end_index - 12), end_index)
        start_index, end_index = st.slider(
            "Scroll through the day (10-minute samples)", 0, 143,
            value=default_range, step=1,
            format="%d", key=f"history_window_{turbine or 'all'}",
        )
        window_start = day_start + pd.Timedelta(minutes=10 * start_index)
        window_end = day_start + pd.Timedelta(minutes=10 * end_index)
    selected_history = load_history(start=window_start, end=window_end)
    if selected_history.empty:
        st.info("No local samples in the selected time range.")
        return
    if turbine is None:
        actual = (selected_history.groupby("timestamp")["active_power_kw"]
                  .agg(lambda values: values.sum(min_count=16)).sort_index())
    else:
        actual = (selected_history.loc[selected_history["turbine"].eq(turbine)]
                  .set_index("timestamp")["active_power_kw"].sort_index())
    if actual.empty:
        st.info("Waiting for SCADA samples")
        return
    expected_points = int((window_end - window_start).total_seconds() // 600) + 1
    st.caption(
        f"Loaded from local disk: {len(actual)} plotted samples in the selected range "
        f"(expected up to {expected_points}, depending on recorded timestamps)."
    )

    latest = actual.index.max()
    chart = pd.DataFrame({"Actual": actual})
    chart.index.name = "Time"
    predictions = []
    if model_name and prediction_ready:
        if past_forecasts is not None and not past_forecasts.empty:
            predictions.extend(past_forecasts.to_dict("records"))
        by_model = st.session_state.get("live_forecast_history", {}).get(model_name, {})
        predictions.extend(row for batch in by_model.values() for row in batch)
        if LOG_PATH.is_file():
            try:
                saved = pd.read_csv(
                    LOG_PATH,
                    usecols=["target_timestamp", "model_id", "horizon", "turbine", "current_power_kw", "forecast_power_kw"],
                )
                saved = saved.loc[
                    saved["model_id"].astype(str).str.casefold().eq(model_name.casefold())
                    & saved["horizon"].astype(str).eq("10m")
                ]
                saved["timestamp"] = pd.to_datetime(saved["target_timestamp"]) - pd.Timedelta(minutes=10)
                saved["target_timestamp"] = pd.to_datetime(saved["target_timestamp"])
                predictions.extend(saved.to_dict("records"))
            except (OSError, ValueError, KeyError, pd.errors.ParserError):
                pass
    if turbine is not None:
        predictions = [row for row in predictions if int(row["turbine"]) == turbine]

    if predictions:
        forecast_frame = pd.DataFrame(predictions)
        forecast_frame["timestamp"] = pd.to_datetime(forecast_frame["timestamp"])
        forecast_frame["target_timestamp"] = pd.to_datetime(forecast_frame["target_timestamp"])
        forecast_frame["current_power_kw"] = pd.to_numeric(forecast_frame["current_power_kw"])
        forecast_frame["forecast_power_kw"] = pd.to_numeric(forecast_frame["forecast_power_kw"])
        forecast_frame = forecast_frame.drop_duplicates(
            ["target_timestamp", "turbine"], keep="last"
        )
        targets = forecast_frame.groupby("target_timestamp")["forecast_power_kw"].sum()
        past_targets = targets.loc[(targets.index >= window_start) & (targets.index <= latest)]
        past_targets.name = "Past forecast (same time)"
        chart = chart.join(past_targets, how="outer")

        next_targets = targets.loc[(targets.index > latest) & (targets.index <= window_end + pd.Timedelta(minutes=10))]
        future = pd.Series(
            [float(actual.loc[latest])], index=[latest], name="Future forecast (+10m)"
        )
        if not next_targets.empty:
            future = pd.concat([future, next_targets.rename("Future forecast (+10m)")])
        chart = chart.join(future, how="outer").sort_index()
    elif not prediction_ready:
        st.caption("Forecast appears when 145 consecutive 10-minute samples are available.")

    st.subheader(title)
    plot_data = (
        chart.rename_axis("Time").reset_index()
        .melt(id_vars="Time", var_name="Series", value_name="Power (kW)")
        .dropna(subset=["Power (kW)"])
    )
    colors = alt.Scale(
        domain=["Actual", "Past forecast (same time)", "Future forecast (+10m)"],
        range=["#1677d2", "#7b8794", "#ef7d22"],
    )
    dashes = alt.Scale(
        domain=["Actual", "Past forecast (same time)", "Future forecast (+10m)"],
        range=[[1, 0], [7, 4], [3, 2]],
    )
    power_chart = (
        alt.Chart(plot_data)
        .mark_line(point=alt.OverlayMarkDef(filled=True, size=48), strokeWidth=2.5)
        .encode(
            x=alt.X(
                "Time:T", title="Time",
                axis=alt.Axis(format="%H:%M", labelAngle=-35, tickCount=8),
            ),
            y=alt.Y(
                "Power (kW):Q", title="Active power (kW)",
                scale=alt.Scale(zero=False),
            ),
            color=alt.Color("Series:N", title=None, scale=colors),
            strokeDash=alt.StrokeDash("Series:N", scale=dashes, legend=None),
            tooltip=[
                alt.Tooltip("Time:T", title="Time", format="%Y-%m-%d %H:%M"),
                alt.Tooltip("Series:N", title="Series"),
                alt.Tooltip("Power (kW):Q", title="Power", format=",.0f"),
            ],
        )
        .properties(height=420)
        .interactive()
    )
    st.altair_chart(power_chart, width="stretch")
    if model_name:
        st.caption(
            "Past forecast points are aligned to the timestamp they predicted; "
            "the orange line extends from the latest actual to the next 10-minute forecast."
        )


def _past_forecast_errors(
    raw_history: pd.DataFrame,
    turbine: int | None,
    past_forecasts: pd.DataFrame | None,
) -> tuple[float, float | None, int] | None:
    """Compare completed past predictions with SCADA at their target times."""
    if past_forecasts is None or past_forecasts.empty:
        return None
    forecasts = past_forecasts.copy()
    forecasts["target_timestamp"] = pd.to_datetime(forecasts["target_timestamp"])
    forecasts["forecast_power_kw"] = pd.to_numeric(
        forecasts["forecast_power_kw"], errors="coerce"
    )
    observed = raw_history[["timestamp", "turbine", "active_power_kw"]].copy()
    observed["timestamp"] = pd.to_datetime(observed["timestamp"])
    observed["active_power_kw"] = pd.to_numeric(
        observed["active_power_kw"], errors="coerce"
    )

    if turbine is None:
        predicted = forecasts.groupby("target_timestamp")["forecast_power_kw"].agg(
            lambda values: values.sum(min_count=16)
        )
        actual = observed.groupby("timestamp")["active_power_kw"].agg(
            lambda values: values.sum(min_count=16)
        )
    else:
        forecasts = forecasts.loc[forecasts["turbine"].eq(turbine)]
        observed = observed.loc[observed["turbine"].eq(turbine)]
        predicted = forecasts.groupby("target_timestamp")["forecast_power_kw"].mean()
        actual = observed.groupby("timestamp")["active_power_kw"].mean()

    latest = observed["timestamp"].max()
    cutoff = latest - pd.Timedelta(hours=2)
    predicted = predicted.loc[(predicted.index >= cutoff) & (predicted.index <= latest)]
    paired = pd.concat(
        [actual.rename("actual"), predicted.rename("predicted")], axis=1, join="inner"
    ).dropna()
    if paired.empty:
        return None
    absolute_errors = (paired["predicted"] - paired["actual"]).abs()
    nonzero_actual = paired["actual"].abs().gt(1e-9)
    mape = (
        float((absolute_errors[nonzero_actual] / paired.loc[nonzero_actual, "actual"].abs()).mean() * 100)
        if nonzero_actual.any() else None
    )
    return float(absolute_errors.mean()), mape, len(paired)


def _load_dashboard_data(model_name: str | None) -> dict:
    """Read the recent disk-backed history and forecast when it is fresh."""
    history_source = "local SQLite log (background synchronized)"
    raw_history = load_history(start=pd.Timestamp.now() - pd.Timedelta(days=3))
    if raw_history.empty:
        return {"error": "No SCADA samples have been logged yet. The background collector is retrying."}
    try:
        snapshot = _snapshot_from_history(raw_history)
    except ValueError as error:
        return {"error": str(error), "raw_history": raw_history}
    snapshot_source = "latest complete locally logged sample"
    now = pd.Timestamp.now().floor("10min")
    age_minutes = (now - snapshot.timestamp).total_seconds() / 60
    model_input_history = raw_history.copy()
    model_input_history["active_power_kw"] = model_input_history["active_power_kw"].clip(0, 3100)
    history, available_points = contiguous_history(model_input_history, HISTORY_REQUIRED)
    history_ready = len(history) == 16 * HISTORY_REQUIRED
    result = {
        "raw_history": raw_history, "snapshot": snapshot,
        "snapshot_source": snapshot_source, "history_source": history_source,
        "history": history, "available_points": available_points,
        "history_ready": history_ready, "forecast": None,
        "stale_warning": (f"Latest SCADA sample is {age_minutes:.0f} minutes old; "
                          "the displayed forecast uses the latest saved reading while synchronization retries.")
                         if age_minutes > 20 else None,
    }
    if not history_ready:
        return result

    if model_name is None:
        return result
    forecast = forecast_10m(model_name, history)
    forecast["snapshot_id"] = f"{model_name}:10m:{pd.Timestamp(forecast['timestamp'].iloc[0]).isoformat()}"
    forecast["generated_at"] = pd.Timestamp.now().floor("s")
    forecast["model_id"] = model_name.casefold()
    forecast["horizon"] = "10m"
    forecast["is_simulated"] = False
    past_forecasts = _backfill_recent_forecasts(model_name, raw_history, snapshot.timestamp)
    result["forecast"] = forecast
    result["past_forecasts"] = past_forecasts
    return result


def _dashboard_job(model_name: str | None, refresh_seconds: int) -> tuple[dict | None, bool, str | None]:
    """Share one background refresh and last result across browser sessions."""
    job_key = model_name or "inactive"
    executor, lock, jobs = _dashboard_runtime()
    _, latest_sample = history_bounds()
    source_stamp = latest_sample.isoformat() if latest_sample is not None else None
    with lock:
        job = jobs.setdefault(
            job_key,
            {"future": None, "result": None, "next_refresh": 0.0,
             "error": None, "source_stamp": None},
        )
        future = job["future"]
        if future is not None and future.done():
            try:
                result = future.result()
                if result.get("error"):
                    job["error"] = result["error"]
                else:
                    job["result"] = result
                    job["error"] = None
            except Exception as error:
                job["error"] = f"Background refresh failed: {error}"
            job["future"] = None
            job["next_refresh"] = time.monotonic() + refresh_seconds
        sample_changed = source_stamp != job["source_stamp"]
        if job["future"] is None and (sample_changed or time.monotonic() >= job["next_refresh"]):
            job["source_stamp"] = source_stamp
            job["future"] = executor.submit(_load_dashboard_data, model_name)
        return job["result"], job["future"] is not None, job["error"]


def render_dashboard(
    data: dict | None, model_name: str | None, turbine: int | None,
    save_log: bool, refreshing: bool, error: str | None,
) -> None:
    if data is None:
        if error:
            st.error(error)
            st.caption(f"Local history database: `{DEFAULT_DB_PATH.relative_to(PROJECT_ROOT)}`")
        else:
            st.info("Loading SCADA data and preparing the forecast in the background…")
        return
    if refreshing:
        st.caption("Refreshing the forecast in the background; showing the latest completed result.")
    if error:
        st.warning(f"Refresh issue: {error} Showing the latest completed data.")
    if data.get("stale_warning"):
        st.warning(data["stale_warning"])

    raw_history = data["raw_history"]
    snapshot = data["snapshot"]
    history_ready = data["history_ready"]
    available_points = data["available_points"]
    _render_live_scada(snapshot, turbine)
    st.caption(
        f"Current data: {data['snapshot_source']} | History source: {data['history_source']} | "
        f"latest logged sample: {raw_history['timestamp'].max():%Y-%m-%d %H:%M}"
    )
    if not history_ready:
        chart_title = "Total farm active power" if turbine is None else f"Turbine {turbine:02d} active power"
        _render_power_chart(raw_history, model_name, turbine, title=chart_title, prediction_ready=False)
        st.subheader("Forecast history collection")
        cols = st.columns(3)
        cols[0].metric("Latest SCADA sample", f"{snapshot.timestamp:%Y-%m-%d %H:%M}")
        cols[1].metric("SCADA refresh", "Live")
        cols[2].metric("10-minute samples", f"{available_points} / {HISTORY_REQUIRED}")
        st.progress(min(available_points / HISTORY_REQUIRED, 1.0))
        st.caption("Prediction chart will populate when the 24-hour live history buffer is ready.")
        if turbine is None:
            _render_turbine_cards(snapshot)
        st.info("A valid 10-minute forecast needs 145 consecutive 10-minute samples per turbine (24 hours of history).")
        return
    if model_name is None:
        chart_title = "Total farm active power" if turbine is None else f"Turbine {turbine:02d} active power"
        _render_power_chart(raw_history, None, turbine, title=chart_title)
        if turbine is None:
            _render_turbine_cards(snapshot)
        st.info("This model/horizon is not active yet. SCADA collection continues in the background.")
        return

    forecast = data.get("forecast")
    if forecast is None:
        current_power = (
            float(snapshot.total_power_kw) if turbine is None else float(
                snapshot.readings.loc[snapshot.readings["turbine"].eq(turbine), "active_power_kw"].iloc[0]
            )
        )
        metric_cols = st.columns(2)
        metric_cols[0].metric("Latest actual power", _format_power(current_power))
        metric_cols[1].metric("Forecast (+10m)", "Waiting for a valid model result")
        chart_title = "Total farm active power" if turbine is None else f"Turbine {turbine:02d} active power"
        _render_power_chart(
            raw_history, model_name, turbine, title=chart_title,
            prediction_ready=not bool(data.get("stale_warning")),
            past_forecasts=data.get("past_forecasts"),
        )
        if turbine is None:
            _render_turbine_cards(snapshot)
        st.info("Forecast is waiting for fresh SCADA data. Saved history remains available above.")
        return
    _remember_forecast(model_name, forecast)

    if turbine is None:
        current_power = float(snapshot.total_power_kw)
        predicted_power = float(forecast["forecast_power_kw"].sum())
        chart_title = f"Total farm power | {model_name} 10m forecast"
    else:
        selected = forecast.loc[forecast["turbine"].eq(turbine)].iloc[0]
        current_power = float(snapshot.readings.loc[
            snapshot.readings["turbine"].eq(turbine), "active_power_kw"
        ].iloc[0])
        predicted_power = float(selected["forecast_power_kw"])
        chart_title = f"Turbine {turbine:02d} power | {model_name} 10m forecast"
    metrics = st.columns(3)
    scope = "Farm" if turbine is None else f"Turbine {turbine:02d}"
    comparison_batches = []
    past = data.get("past_forecasts")
    if past is not None and not past.empty:
        comparison_batches.append(past)
    remembered = st.session_state.get("live_forecast_history", {}).get(model_name, {})
    remembered_rows = [row for batch in remembered.values() for row in batch]
    if remembered_rows:
        comparison_batches.append(pd.DataFrame(remembered_rows))
    comparison_predictions = (
        pd.concat(comparison_batches, ignore_index=True)
        if comparison_batches else pd.DataFrame()
    )
    actual_at_time, predicted_at_time = matched_power(
        snapshot.readings, comparison_predictions, snapshot.timestamp, turbine,
    )
    with metrics[0]:
        st.markdown(comparison_html(actual_at_time, predicted_at_time), unsafe_allow_html=True)
        st.caption(f"Cùng thời điểm: {snapshot.timestamp:%d/%m/%Y %H:%M}")
    metrics[1].metric(f"{scope} forecast (+10m)", _format_power(predicted_power))
    metrics[1].caption(
        f"Input: {forecast['timestamp'].iloc[0]:%H:%M} → "
        f"Target: {forecast['target_timestamp'].iloc[0]:%H:%M} | "
        f"Calculated: {forecast['generated_at'].iloc[0]:%H:%M:%S}"
    )
    metrics[2].metric(
        "Change over 10m",
        f"{predicted_power - current_power:+,.0f} kW",
    )
    st.subheader("Past forecast accuracy · last 2 hours")
    error_metrics = _past_forecast_errors(
        raw_history, turbine, data.get("past_forecasts")
    )
    error_cols = st.columns(3)
    if error_metrics is None:
        error_cols[0].metric("MAE", "Waiting for matched samples")
        error_cols[1].metric("MAPE", "—")
        error_cols[2].metric("Compared samples", "0")
    else:
        mae, mape, sample_count = error_metrics
        error_cols[0].metric("MAE", f"{mae:,.1f} kW")
        error_cols[1].metric("MAPE", f"{mape:.1f}%" if mape is not None else "—")
        error_cols[2].metric("Compared samples", f"{sample_count}")
    st.caption(
        "MAE and MAPE compare previous forecasts with SCADA at the same target times. "
        "MAPE skips zero actual readings. The newest +10m prediction has no error score "
        "until its actual reading arrives."
    )
    st.caption(
        f"Actual SCADA: {snapshot.timestamp:%Y-%m-%d %H:%M} · "
        f"Forecast target: {forecast['target_timestamp'].iloc[0]:%Y-%m-%d %H:%M}"
    )
    _render_power_chart(
        raw_history, model_name, turbine, title=chart_title,
        past_forecasts=data.get("past_forecasts"),
    )
    if turbine is None:
        _render_turbine_cards(snapshot, forecast)
    if save_log:
        saved = st.session_state.setdefault("saved_forecast_ids", set())
        key = forecast["snapshot_id"].iloc[0]
        if key not in saved:
            append_forecast_log(
                forecast, model_id=model_name.casefold(), horizon="10m",
                snapshot_id=key, path=LOG_PATH,
            )
            saved.add(key)
            if len(saved) > 5000:
                saved.clear()
            st.success(f"Forecast saved to `{LOG_PATH.relative_to(PROJECT_ROOT)}`.")

def main() -> None:
    st.set_page_config(page_title="Wind Farm Forecast", page_icon="🌬️", layout="wide")
    # Starts once per Streamlit server process, independent of which browser
    # session is currently viewing the dashboard.
    _background_scada_collector()
    st.title("Wind farm capacity forecast")
    availability = trained_models()
    with st.sidebar:
        st.header("Forecast settings")
        turbine_label = st.selectbox("View", TURBINE_CHOICES)
        refresh_seconds = st.slider("Refresh interval (seconds)", 30, 300, 60, step=30)
        save_log = st.checkbox("Save forecast log", value=False)
        collector = load_collector_status()
        if collector.get("last_success"):
            st.caption(f"Background log sync: last success {collector['last_success'][:19]}")
        else:
            st.caption("Background log sync is starting; it retries automatically.")
        if collector.get("last_error"):
            st.caption(f"Latest source issue (will retry): {collector['last_error']}")
        st.caption("SCADA history is continuously saved to `logs/scada_history.sqlite3` (45-day retention).")
        st.caption("Historical charts load the selected date and time range from disk.")
        st.caption("Forecast log is optional and saved to `logs/web_forecast_log.csv`.")

    turbine = None if turbine_label == "All turbines" else int(turbine_label[-2:])
    tabs = st.tabs(FORECAST_TABS, key="forecast_horizon_tabs", on_change="rerun")
    default_models = {"10m": "LSTM", "1h": "TFT", "1w": "TFT"}

    for horizon, tab in zip(FORECAST_TABS, tabs):
        with tab:
            selected_model = default_models[horizon]
            model_ready = (
                availability.get(selected_model, False)
                if horizon == "10m" else True
            )
            active_model = selected_model if horizon == "10m" and model_ready else None

            @st.fragment(run_every="2s")
            def live_fragment(
                active_model=active_model, horizon=horizon,
                selected_model=selected_model, model_ready=model_ready,
            ) -> None:
                data, refreshing, error = _dashboard_job(active_model, refresh_seconds)
                render_dashboard(data, active_model, turbine, save_log, refreshing, error)
                if horizon != "10m":
                    st.info(
                        f"{selected_model} {horizon} is selected. Live inference for this horizon "
                        "is not connected yet; SCADA and the current dashboard layout remain available."
                    )
                elif not model_ready:
                    st.error(
                        f"The {selected_model} 10-minute checkpoint is missing from `models/`. "
                        "SCADA collection remains active."
                    )

            if tab.open:
                live_fragment()


if __name__ == "__main__":
    main()
