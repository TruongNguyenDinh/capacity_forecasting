"""Direct multi-lead daily table: turbine history + archived GFS forecasts.

One row per (turbine, origin day D, lead k), target = turbine mean power on
day D + k. Only information available after local day D closes is used:
measurements up to D and the ``previous_day{k}`` GFS values for D + k (issued
before the origin; see ``preprocessing.fetch_nwp_history``). Target days must
be complete (144 samples); history days may be missing and stay NaN.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from preprocessing.fetch_nwp_history import DAILY_PATH as NWP_DAILY_PATH
from preprocessing.forecasting_data import DEFAULT_DAILY_DATA_PATH

MAX_LEAD = 7
# Measured-sensor features. Live SCADA publishes one farm-wide wind/temperature
# from a different sensor than the turbine anemometers used in training (about
# 1 m/s lower near rated wind), so feature set v2 leaves them out and relies on
# the archived weather forecasts (same source in training and live).
MEASURED_WEATHER_FEATURES = ("wind_d0", "wind_mean_7", "temperature_d0", "farm_wind_d0",
                             "farm_wind_mean_7", "nwp_bias_d0")
CAPABILITY_FEATURES = ("power_max_7", "farm_power_max_7", "nwp_wind_d0", "nwp_wind_mean_7",
                       "farm_kw_per_nwp_ms_7", "turbine_kw_per_nwp_ms_7")


def select_features(columns, feature_set: str) -> list[str]:
    """v1: original features; v2: no measured-weather features, plus 7-day capability."""
    columns = list(columns)
    if feature_set == "v1":
        return [c for c in columns if c not in CAPABILITY_FEATURES]
    if feature_set == "v2":
        return [c for c in columns if c not in MEASURED_WEATHER_FEATURES]
    raise ValueError(f"Unknown feature set {feature_set!r}")


def daily_max_power(measurements: pd.DataFrame) -> pd.DataFrame:
    """Highest 10-minute power per turbine-day (days with at least half the samples)."""
    data = measurements.dropna(subset=["active_power_kw"]).copy()
    data["timestamp"] = pd.to_datetime(data["timestamp"]).dt.normalize()
    daily = data.groupby(["turbine", "timestamp"])["active_power_kw"].agg(["max", "count"]).reset_index()
    daily = daily.loc[daily["count"] >= 72]
    return daily.rename(columns={"max": "max_power_kw"})[["turbine", "timestamp", "max_power_kw"]].assign(
        max_power_kw=lambda d: d.max_power_kw.clip(0, 3100), turbine=lambda d: d.turbine.astype(int))

NWP_COLUMNS = [
    "nwp_wind_speed_mean", "nwp_wind_speed_std", "nwp_wind_speed_max", "nwp_wind_speed_min",
    "nwp_wind_cubed_mean", "nwp_hours_above_cut_in", "nwp_temperature_mean",
    "nwp_dir_sin", "nwp_dir_cos",
]


@dataclass
class DailyNWPTable:
    features: pd.DataFrame
    target: pd.Series
    keys: pd.DataFrame  # origin, target_timestamp, turbine, forecast_lead
    target_performance: pd.Series  # target-day actual / power-curve expectation


def fit_power_curve(measurements: pd.DataFrame, before: pd.Timestamp, bin_width: float = 0.5) -> pd.Series:
    """Median 10-minute power per nacelle wind bin, from data before ``before`` only."""
    data = measurements.loc[measurements["timestamp"] < before].dropna(
        subset=["wind_speed_m_s", "active_power_kw"])
    bins = (data["wind_speed_m_s"].clip(0, 25) / bin_width).round().astype(int)
    # The upper quantile approximates unconstrained operation (outages and
    # curtailment pull the median down; they are what we want to detect).
    curve = data.groupby(bins)["active_power_kw"].quantile(0.75)
    full = pd.Series(np.nan, index=range(int(25 / bin_width) + 1))
    full.loc[curve.index] = curve
    return full.interpolate(limit_direction="both").cummax().clip(0, 3100)


def daily_performance(measurements: pd.DataFrame, curve: pd.Series, bin_width: float = 0.5) -> pd.DataFrame:
    """Per turbine-day actual mean power divided by the power-curve expectation."""
    data = measurements.dropna(subset=["wind_speed_m_s", "active_power_kw"]).copy()
    bins = (data["wind_speed_m_s"].clip(0, 25) / bin_width).round().astype(int)
    data["expected_kw"] = curve.reindex(bins).to_numpy()
    data["timestamp"] = data["timestamp"].dt.normalize()
    daily = data.groupby(["turbine", "timestamp"]).agg(
        actual=("active_power_kw", "mean"), expected=("expected_kw", "mean"))
    ratio = (daily["actual"] / daily["expected"]).where(daily["expected"] > 150)
    return ratio.clip(0, 2).rename("performance").reset_index()


def load_daily_history(path: str | Path = DEFAULT_DAILY_DATA_PATH) -> pd.DataFrame:
    """Complete-day turbine means on a regular per-turbine daily calendar."""
    return regularize_daily(pd.read_csv(path, parse_dates=["timestamp"]))


def _history_features(history: pd.DataFrame, performance: pd.DataFrame | None = None) -> pd.DataFrame:
    """Features known at the end of origin day D, keyed by (turbine, timestamp=D)."""
    h = history.sort_values(["turbine", "timestamp"]).copy()
    if performance is not None:
        h = h.merge(performance, on=["turbine", "timestamp"], how="left")
    power = h.groupby("turbine", sort=False)["active_power_kw"]
    wind = h.groupby("turbine", sort=False)["wind_speed_m_s"]
    out = h[["turbine", "timestamp"]].copy()
    out["power_d0"] = h["active_power_kw"]
    out["power_d1"] = power.shift(1)
    out["power_d2"] = power.shift(2)
    out["power_mean_3"] = power.transform(lambda s: s.rolling(3, min_periods=1).mean())
    out["power_mean_7"] = power.transform(lambda s: s.rolling(7, min_periods=3).mean())
    out["power_mean_30"] = power.transform(lambda s: s.rolling(30, min_periods=10).mean())
    out["wind_d0"] = h["wind_speed_m_s"]
    out["wind_mean_7"] = wind.transform(lambda s: s.rolling(7, min_periods=3).mean())
    out["temperature_d0"] = h["temperature_c"]

    farm = h.groupby("timestamp").agg(
        farm_power_d0=("active_power_kw", "mean"),
        farm_wind_d0=("wind_speed_m_s", "mean"),
        farm_count_d0=("active_power_kw", "count"),
    ).sort_index()
    farm["farm_power_mean_7"] = farm["farm_power_d0"].rolling(7, min_periods=3).mean()
    farm["farm_wind_mean_7"] = farm["farm_wind_d0"].rolling(7, min_periods=3).mean()
    out = out.merge(farm.reset_index(), on="timestamp", how="left")
    # Turbine's recent share of farm output: captures availability/derating.
    ratio = (out["power_mean_7"] / out["farm_power_mean_7"]).where(out["farm_power_mean_7"] > 50)
    out["turbine_share_7"] = ratio.clip(0, 3)
    # Recent operating capability from power alone: low in curtailment/outage episodes.
    if "max_power_kw" in h:
        cap = h.groupby("turbine", sort=False)["max_power_kw"].transform(
            lambda s: s.rolling(7, min_periods=2).max())
        out["power_max_7"] = cap.to_numpy()
        out["farm_power_max_7"] = out.groupby("timestamp")["power_max_7"].transform("mean")
    else:
        out["power_max_7"] = np.nan
        out["farm_power_max_7"] = np.nan
    if "performance" in h:
        perf = h.groupby("turbine", sort=False)["performance"]
        out["performance_d0"] = h["performance"].to_numpy()
        out["performance_mean_3"] = perf.transform(lambda s: s.rolling(3, min_periods=1).mean()).to_numpy()
        out["performance_mean_7"] = perf.transform(lambda s: s.rolling(7, min_periods=2).mean()).to_numpy()
        farm_perf = h.groupby("timestamp")["performance"].mean().sort_index()
        farm_perf = pd.DataFrame({
            "farm_performance_d0": farm_perf,
            "farm_performance_mean_7": farm_perf.rolling(7, min_periods=2).mean(),
        }).reset_index()
        out = out.merge(farm_perf, on="timestamp", how="left")
    return out


def make_daily_nwp_table(
    max_lead: int = MAX_LEAD,
    history_path: str | Path = DEFAULT_DAILY_DATA_PATH,
    nwp_path: str | Path = NWP_DAILY_PATH,
    curve_fit_before: str | pd.Timestamp | None = None,
    measurements: pd.DataFrame | None = None,
    extra_sources: tuple[str, ...] = (),
    farm_weather: bool = False,
    capability: bool = False,
) -> DailyNWPTable:
    """``curve_fit_before`` enables power-curve performance features (fit on
    data before that date only, to avoid leaking validation behaviour).
    ``extra_sources`` adds other archived NWP models (e.g. "ecmwf", "icon");
    GFS stays required, extra sources may be missing (NaN) for some rows."""
    from preprocessing.fetch_nwp_history import daily_path

    history = load_daily_history(history_path)
    if farm_weather:
        # Live SCADA publishes one farm-wide wind/temperature; train on the same.
        for column in ("wind_speed_m_s", "temperature_c", "wind_direction_sin", "wind_direction_cos"):
            history[column] = history.groupby("timestamp")[column].transform("mean")
    nwp = pd.read_csv(nwp_path, parse_dates=["timestamp"])
    for source in extra_sources:
        extra = pd.read_csv(daily_path(source), parse_dates=["timestamp"])
        nwp = nwp.merge(extra, on=["timestamp", "lead"], how="left")
    performance = None
    if curve_fit_before is not None:
        if measurements is None:
            from preprocessing.forecasting_data import load_measurements
            measurements = load_measurements()
        curve = fit_power_curve(measurements, pd.Timestamp(curve_fit_before))
        performance = daily_performance(measurements, curve)
    if capability:
        if measurements is None:
            from preprocessing.forecasting_data import load_measurements
            measurements = load_measurements()
        history = history.merge(daily_max_power(measurements), on=["turbine", "timestamp"], how="left")
    return build_daily_table(history, nwp, max_lead, performance=performance)


def regularize_daily(daily: pd.DataFrame) -> pd.DataFrame:
    """Complete-day rows (sample_count == 144) -> regular per-turbine daily calendar."""
    daily = daily.loc[daily["sample_count"].eq(144)].copy()
    angle = np.deg2rad(daily["wind_direction_deg"])
    daily["wind_direction_sin"] = np.sin(angle)
    daily["wind_direction_cos"] = np.cos(angle)
    columns = ["active_power_kw", "wind_speed_m_s", "temperature_c",
               "wind_direction_sin", "wind_direction_cos"]
    days = pd.date_range(daily["timestamp"].min(), daily["timestamp"].max(), freq="1D")
    index = pd.MultiIndex.from_product([range(1, 17), days], names=["turbine", "timestamp"])
    return daily.set_index(["turbine", "timestamp"])[columns].reindex(index).reset_index()


def build_daily_table(
    history: pd.DataFrame,
    nwp: pd.DataFrame,
    max_lead: int = MAX_LEAD,
    performance: pd.DataFrame | None = None,
    origins: list[pd.Timestamp] | None = None,
    with_target: bool = True,
) -> DailyNWPTable:
    """Shared by training and live inference. ``with_target=False`` keeps rows
    whose target day has not happened yet (live forecasts for ``origins``)."""
    feats = _history_features(history, performance).rename(columns={"timestamp": "origin"})
    if origins is not None:
        feats = feats.loc[feats["origin"].isin(pd.DatetimeIndex(origins))]

    # Observed farm wind on D vs the lead-1 GFS forecast for D: recent NWP bias.
    nwp_d0 = nwp.loc[nwp["lead"].eq(1), ["timestamp", "nwp_wind_speed_mean"]].rename(
        columns={"timestamp": "origin", "nwp_wind_speed_mean": "nwp_wind_d0_lead1"})
    feats = feats.merge(nwp_d0, on="origin", how="left")
    feats["nwp_bias_d0"] = feats["farm_wind_d0"] - feats["nwp_wind_d0_lead1"]
    # Operating regime, sensor-independent: recent output per m/s of *forecast* wind.
    # Curtailed periods give few kW per m/s; unconstrained periods give many. Uses the
    # lead-1 GFS forecast for D-6..D (all issued before origin D closes).
    nwp_days = nwp_d0.set_index("origin")["nwp_wind_d0_lead1"].sort_index()
    nwp_days = nwp_days.reindex(pd.date_range(nwp_days.index.min(), nwp_days.index.max(), freq="1D"))
    regime = pd.DataFrame({"nwp_wind_mean_7": nwp_days.rolling(7, min_periods=3).mean()})
    regime.index.name = "origin"
    feats = feats.merge(regime.reset_index(), on="origin", how="left")
    feats["nwp_wind_d0"] = feats["nwp_wind_d0_lead1"]
    per_ms = feats["nwp_wind_mean_7"].where(feats["nwp_wind_mean_7"] > 1)
    feats["farm_kw_per_nwp_ms_7"] = feats["farm_power_mean_7"] / per_ms
    feats["turbine_kw_per_nwp_ms_7"] = feats["power_mean_7"] / per_ms

    target = history[["turbine", "timestamp", "active_power_kw"]].rename(
        columns={"timestamp": "target_timestamp", "active_power_kw": "target"})
    if performance is not None:
        target = target.merge(performance.rename(columns={
            "timestamp": "target_timestamp", "performance": "target_performance"}),
            on=["turbine", "target_timestamp"], how="left")
    else:
        target["target_performance"] = np.nan
    nwp_columns = [c for c in nwp.columns if c not in {"timestamp", "lead"}]
    blocks = []
    for lead in range(1, max_lead + 1):
        block = feats.copy()
        block["forecast_lead"] = lead
        block["target_timestamp"] = block["origin"] + pd.Timedelta(days=lead)
        lead_nwp = nwp.loc[nwp["lead"].eq(lead), ["timestamp", *nwp_columns]].rename(
            columns={"timestamp": "target_timestamp"})
        block = block.merge(lead_nwp, on="target_timestamp", how="inner")
        block = block.merge(target, on=["turbine", "target_timestamp"],
                            how="inner" if with_target else "left")
        blocks.append(block)
    table = pd.concat(blocks, ignore_index=True)
    table = table.dropna(subset=["target", "nwp_wind_speed_mean"] if with_target else ["nwp_wind_speed_mean"])
    # Require at least some recent turbine history so the row is forecastable live.
    table = table.loc[table["power_mean_7"].notna() | table["power_d0"].notna()].copy()

    doy = table["target_timestamp"].dt.dayofyear - 1
    table["target_doy_sin"] = np.sin(2 * np.pi * doy / 365.25)
    table["target_doy_cos"] = np.cos(2 * np.pi * doy / 365.25)
    for turbine in range(1, 17):
        table[f"turbine_{turbine}"] = table["turbine"].eq(turbine).astype(np.float32)

    table = table.sort_values(["origin", "forecast_lead", "turbine"]).reset_index(drop=True)
    key_columns = ["origin", "target_timestamp", "turbine", "forecast_lead"]
    excluded = {*key_columns, "target", "target_performance", "nwp_wind_d0_lead1"}
    feature_columns = [c for c in table.columns if c not in excluded]
    feature_columns.append("forecast_lead")
    return DailyNWPTable(
        features=table[feature_columns].astype(np.float32),
        target=table["target"].astype(np.float32),
        keys=table[key_columns],
        target_performance=table["target_performance"],
    )
