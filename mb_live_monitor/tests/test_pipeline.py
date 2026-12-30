"""End-to-end tests of the pipeline steps with the dummy source and models."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.cli import main
from mb_live_monitor.config import GlacierConfig
from mb_live_monitor.exceptions import (
    DataFileError,
    ForcingError,
    ForcingNotYetAvailable,
    ModelError,
)
from mb_live_monitor.forcing.registry import register as register_source
from mb_live_monitor.glacier.elevation_bands import ElevationBands
from mb_live_monitor.io.netcdf import open_checked
from mb_live_monitor.io.timeseries import ceil_step, floor_step
from mb_live_monitor.paths import GlacierPaths
from mb_live_monitor.pipeline.context import GlacierContext
from mb_live_monitor.pipeline.daily import run_daily
from mb_live_monitor.pipeline.forcing import (
    backfill,
    current_slot,
    forecast_due,
    update_forcing,
)
from mb_live_monitor.pipeline.runs import import_results, run_forecast, run_historical
from mb_live_monitor.tests import dummies  # noqa: F401  (registers the dummies)

NOW = pd.Timestamp("2026-06-10T12:00")
START = "2026-06-01"


def _config(tmp_path, **overrides) -> dict:
    data = {
        "id": "TEST-01",
        "name": "Test Glacier",
        "lat": 47.0,
        "lon": 11.0,
        "forcing": {
            "dummy_source": {
                "schedule": ["03:00", "15:00"],
                "forecast_at": "03:00",
                "start": START,
                "options": {"now": str(NOW), "lookback_hours": 48},
            }
        },
        "runs": [{"model": "dummy_model", "forcing": "dummy_source"}],
        "retention": {"states": 3, "forecasts": 2},
    }
    data.update(overrides)
    return data


@pytest.fixture
def ctx(tmp_path) -> GlacierContext:
    config = GlacierConfig.from_dict(_config(tmp_path))
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    ElevationBands([2800, 2900, 3000, 3100], [1e5, 3e5, 4e5, 2e5], 100.0).save(
        paths.elevation_bands_file
    )
    return GlacierContext(config, paths)


def _step_state(ctx, step):
    return ctx.status()["steps"][step]["state"]


# ------------------------------------------------------------ time helpers


def test_step_helpers():
    assert floor_step("2026-06-15T10:00", "1D") == pd.Timestamp("2026-06-15")
    assert floor_step("2026-06-15T10:00", "MS") == pd.Timestamp("2026-06-01")
    assert floor_step("2026-06-01T10:00", "MS") == pd.Timestamp("2026-06-01")
    assert floor_step("2026-06-01", "MS") == pd.Timestamp("2026-06-01")
    assert ceil_step("2026-06-15T10:00", "1D") == pd.Timestamp("2026-06-16")
    assert ceil_step("2026-06-15", "1D") == pd.Timestamp("2026-06-15")
    assert ceil_step("2026-06-15", "MS") == pd.Timestamp("2026-07-01")
    assert ceil_step("2026-06-01T10:00", "MS") == pd.Timestamp("2026-07-01")
    assert ceil_step("2026-06-01", "MS") == pd.Timestamp("2026-06-01")
    with pytest.raises(DataFileError, match="unknown time step"):
        floor_step("2026-06-01", "fortnightly")


def test_forecast_slot():
    schedule = ["03:00", "09:00", "15:00", "21:00"]
    assert current_slot(schedule, pd.Timestamp("2026-06-10T03:05")) == "03:00"
    assert current_slot(schedule, pd.Timestamp("2026-06-10T08:59")) == "03:00"
    assert current_slot(schedule, pd.Timestamp("2026-06-10T01:00")) == "21:00"
    assert current_slot([], NOW) is None

    class Cfg:
        schedule = ["03:00", "09:00", "15:00", "21:00"]
        forecast_at = "03:00"

    assert forecast_due(Cfg, pd.Timestamp("2026-06-10T03:04"))
    assert not forecast_due(Cfg, pd.Timestamp("2026-06-10T09:04"))
    Cfg.forecast_at = None
    assert forecast_due(Cfg, pd.Timestamp("2026-06-10T09:04"))


# ---------------------------------------------------------------- forcing


def test_update_forcing_and_backfill(ctx):
    # first update at the forecast slot: 48 h look-back + forecast
    out = update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    assert out.ok, out.message
    files = ctx.files("dummy_source")
    cov = files.coverage()
    assert cov.start == NOW - pd.Timedelta("48h") and cov.end == NOW
    assert files.future.exists() and files.historical_daily.exists()
    assert out.details["missing_days"] == 8  # 2026-06-01 .. 06-08 (06-08 partial)
    assert "backfill pending" in out.message
    assert _step_state(ctx, "forcing:dummy_source") == "ok"

    # a later update in a non-forecast slot does not touch the forecast
    mtime = files.future.stat().st_mtime_ns
    out = update_forcing(ctx, "dummy_source", now=NOW.replace(hour=15))
    assert out.ok and files.future.stat().st_mtime_ns == mtime
    assert out.details["n_added"] == 0

    # backfill closes the gaps from `start` on (today excluded)
    out = backfill(ctx, "dummy_source", now=NOW)
    assert out.ok, out.message
    assert out.details["missing_days_before"] == 8  # 06-01..06-07 + partial 06-08
    assert out.details["missing_days_after"] == 0
    assert files.missing_days(START) == []
    assert files.coverage().start == pd.Timestamp(START)
    assert _step_state(ctx, "forcing:dummy_source:backfill") == "ok"

    # nothing left: still ok, nothing fetched
    out = backfill(ctx, "dummy_source", now=NOW)
    assert out.ok and "days_fetched" not in out.details


@register_source
class BackfillOnlySource(dummies.DummySource):
    """An archive without live data, like an institute's model archive."""

    name = "dummy_archive"
    supports_forecast = False

    def fetch_latest(self, point, variables, *, since=None):
        raise ForcingError("archive without live data")

    @property
    def archive_start(self):
        return pd.Timestamp("2026-06-03")


def test_backfill_only_source_grows_to_yesterday(tmp_path):
    forcing = {
        **_config(tmp_path)["forcing"],
        "dummy_archive": {
            "role": "backfill",
            "start": "2026-06-01",  # before the archive: clamped
            "options": {"now": str(NOW)},
        },
    }
    config = GlacierConfig.from_dict(_config(tmp_path, forcing=forcing))
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    ctx = GlacierContext(config, paths)
    out = backfill(ctx, "dummy_archive", now=NOW)
    assert out.ok, out.message
    files = ctx.files("dummy_archive")
    cov = files.coverage()
    assert cov.start == pd.Timestamp("2026-06-03")
    assert cov.end == pd.Timestamp("2026-06-09T23")  # yesterday, complete
    assert out.details["days_fetched"] == 7 and out.details["missing_days_after"] == 0
    assert files.historical_daily.exists()
    # two days later the file grows by two days; nothing is fetched twice
    out = backfill(ctx, "dummy_archive", now=NOW + pd.Timedelta("2D"))
    assert out.ok and out.details["days_fetched"] == 2
    assert files.coverage().end == pd.Timestamp("2026-06-11T23")
    out = backfill(ctx, "dummy_archive", now=NOW + pd.Timedelta("2D"))
    assert out.ok and "days_fetched" not in out.details
    # without `start` the file begins with the archive
    del forcing["dummy_archive"]["start"]
    config = GlacierConfig.from_dict(_config(tmp_path, id="TEST-02", forcing=forcing))
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    ctx = GlacierContext(config, paths)
    out = backfill(ctx, "dummy_archive", now=NOW)
    assert out.ok and out.details["days_fetched"] == 7
    assert ctx.files("dummy_archive").coverage().start == pd.Timestamp("2026-06-03")
    # the live update has nothing to do for this role (and records nothing)
    out = update_forcing(ctx, "dummy_archive", now=NOW)
    assert (
        out.state == "skipped" and "forcing:dummy_archive" not in ctx.status()["steps"]
    )

    # days the archive does not hold yet leave the step waiting, not failed
    def not_yet(self, point, variables, t0, t1):
        if pd.Timestamp(t1) > pd.Timestamp("2026-06-10"):
            raise ForcingNotYetAvailable("no run after the window yet")
        return dummies.DummySource.fetch_archive(self, point, variables, t0, t1)

    monkeypatch_target = BackfillOnlySource
    original = monkeypatch_target.fetch_archive
    monkeypatch_target.fetch_archive = not_yet
    try:
        out = backfill(ctx, "dummy_archive", now=NOW + pd.Timedelta("2D"))
    finally:
        monkeypatch_target.fetch_archive = original
    assert (
        out.state == "waiting" and "not in the archive yet: 2026-06-10" in out.message
    )
    assert _step_state(ctx, "forcing:dummy_archive:backfill") == "waiting"


def test_backfill_interval_and_errors(ctx, monkeypatch):
    from mb_live_monitor.monitoring import status as status_mod

    # status.json stamps with the real clock; pin it to the test's "now"
    monkeypatch.setattr(status_mod, "utc_now", lambda: NOW)
    ctx.config.forcing["dummy_source"].backfill_interval_days = 7
    update_forcing(ctx, "dummy_source", now=NOW)
    assert backfill(ctx, "dummy_source", now=NOW).ok
    skipped = backfill(ctx, "dummy_source", now=NOW + pd.Timedelta("1D"))
    assert skipped.state == "skipped"
    assert backfill(ctx, "dummy_source", now=NOW + pd.Timedelta("8D")).ok
    assert backfill(ctx, "dummy_source", now=NOW + pd.Timedelta("1D"), force=True).ok

    # a failing archive request is reported, the step is 'failed'
    from mb_live_monitor.exceptions import ForcingError

    def boom(*args, **kwargs):
        raise ForcingError("archive down")

    (ctx.paths.historical_climate("dummy_source")).unlink()
    monkeypatch.setattr(dummies.DummySource, "fetch_archive", boom)
    out = backfill(ctx, "dummy_source", now=NOW, force=True)
    assert out.state == "failed" and "archive down" in out.message
    assert _step_state(ctx, "forcing:dummy_source:backfill") == "failed"


def test_update_forcing_failure_is_recorded(ctx, monkeypatch):
    from mb_live_monitor.exceptions import ForcingError

    def boom(*args, **kwargs):
        raise ForcingError("no connection")

    monkeypatch.setattr(dummies.DummySource, "fetch_latest", boom)
    out = update_forcing(ctx, "dummy_source", now=NOW)
    assert out.state == "failed" and "no connection" in out.message
    assert _step_state(ctx, "forcing:dummy_source") == "failed"
    assert not ctx.paths.historical_climate("dummy_source").exists()


def test_update_forcing_outage_is_bridged_by_stored_forecasts(ctx, monkeypatch):
    """The provider is down for some updates: the hours since the last
    good fetch come from the forecast fetched earlier, flagged 2, and are
    fetched again once the provider is back."""
    from mb_live_monitor.forcing.fill import SOURCE, SUBSTITUTE

    def boom(*args, **kwargs):
        raise ForcingError("503 from the provider")

    def at(when):
        return property(lambda self: pd.Timestamp(when))

    files = ctx.files("dummy_source")
    first = update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    assert first.ok and files.future.exists()
    assert _step_state(ctx, "forcing:dummy_source:forecast") == "ok"

    # the provider is down at the next update: six hours from the forecast,
    # the step is `waiting` (visible, but the models go on)
    with monkeypatch.context() as m:
        m.setattr(dummies.DummySource, "fetch_latest", boom)
        out = update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("6h"))
    assert out.state == "waiting", out.message
    assert _step_state(ctx, "forcing:dummy_source") == "waiting"
    assert ctx.status()["steps"]["forcing:dummy_source"]["last_success"] is not None
    assert "fetch failed: 503" in out.message and "6 hour(s) taken" in out.message
    assert (
        out.details["hours_from_forecasts"] == 6 and "forecast_end" not in out.details
    )
    ds = open_checked(files.historical)
    assert pd.Timestamp(ds.time.values[-1]) == NOW + pd.Timedelta("6h")
    flags = ds["tas_filled"].sel(time=slice(NOW, None)).values.tolist()
    assert flags == [SOURCE] + [SUBSTITUTE] * 6
    assert ds["pr_filled"].dtype.kind == "i"
    assert files.refetch_from(NOW - pd.Timedelta("48h")) == NOW + pd.Timedelta("1h")

    # a forecast slot while down: the hours are bridged, but the forecast
    # could not be fetched, which is a failure the operator must see
    with monkeypatch.context() as m:
        m.setattr(dummies.DummySource, "fetch_latest", boom)
        m.setattr(dummies.DummySource, "fetch_forecast", boom)
        out = update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("15h"))
    assert out.state == "failed" and "forecast failed: 503" in out.message
    assert out.details["hours_from_forecasts"] == 9
    assert _step_state(ctx, "forcing:dummy_source:forecast") == "failed"

    # the provider is back: the flagged hours are fetched again and replaced
    with monkeypatch.context() as m:
        m.setattr(dummies.DummySource, "now", at(NOW + pd.Timedelta("18h")))
        out = update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("18h"))
    assert out.state == "ok" and "fetch failed" not in out.message
    assert out.details["n_replaced"] == 15 and out.details["n_added"] == 3
    ds = open_checked(files.historical)
    assert int(ds["tas_filled"].max()) == SOURCE
    assert files.refetch_from(NOW - pd.Timedelta("48h")) == NOW + pd.Timedelta("18h")

    # down again, and the stored forecasts end before now: failed
    with monkeypatch.context() as m:
        m.setattr(dummies.DummySource, "fetch_latest", boom)
        m.setattr(dummies.DummySource, "fetch_forecast", boom)
        out = update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("8D"))
    assert out.state == "failed" and "503" in out.message
    assert "hour(s) taken from stored forecasts" in out.message
    assert "step(s) behind" in out.message
    assert _step_state(ctx, "forcing:dummy_source") == "failed"


def test_forecast_retried_when_stale(ctx, monkeypatch):
    """The forecast fetch fails in its slot: the next update fetches it."""

    def boom(*args, **kwargs):
        raise ForcingError("forecast storage busy")

    files = ctx.files("dummy_source")
    with monkeypatch.context() as m:
        m.setattr(dummies.DummySource, "fetch_forecast", boom)
        out = update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    assert out.state == "failed" and "forecast failed" in out.message
    assert not files.future.exists() and files.historical.exists()
    assert _step_state(ctx, "forcing:dummy_source:forecast") == "failed"
    # the next slot is not the forecast slot, but there is no forecast yet
    out = update_forcing(ctx, "dummy_source", now=NOW.replace(hour=15))
    assert out.state == "ok" and files.future.exists()
    assert "forecast_end" in out.details
    assert _step_state(ctx, "forcing:dummy_source:forecast") == "ok"
    # a fresh forecast is not fetched again outside the slot
    mtime = files.future.stat().st_mtime_ns
    out = update_forcing(ctx, "dummy_source", now=NOW.replace(hour=15, minute=30))
    assert out.ok and files.future.stat().st_mtime_ns == mtime
    assert files.forecast_stale(NOW + pd.Timedelta("2D"))
    assert not files.forecast_stale(NOW + pd.Timedelta("12h"))


def test_update_forcing_waits_when_the_source_stays_behind(ctx, monkeypatch):
    """A fetch that succeeds without reaching the current step is not ok."""
    first = update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    assert first.ok
    files = ctx.files("dummy_source")
    # the dummy source's data end at NOW; the stored forecast bridges the
    # hours after it: ok with a note (the source's latency, not a problem)
    out = update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("3h"))
    assert out.state == "ok" and "3 hour(s) taken" in out.message
    # with only a short forecast to bridge, the file stays behind
    files.future.unlink()
    for old in files.forecast_files():
        old.unlink()
    original = dummies.DummySource.fetch_forecast
    monkeypatch.setattr(
        dummies.DummySource,
        "fetch_forecast",
        lambda self, point, variables, horizon="5D": original(
            self, point, variables, horizon="4h"
        ),
    )
    out = update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("9h"))
    assert out.state == "waiting" and "5 step(s) behind" in out.message
    assert "1 hour(s) taken" in out.message and "fetch failed" not in out.message
    assert _step_state(ctx, "forcing:dummy_source") == "waiting"


def test_run_daily_reports_forcing_problems(ctx, monkeypatch):
    import mb_live_monitor.pipeline.daily as daily_mod

    pings = []
    monkeypatch.setattr(
        daily_mod, "ping", lambda url, **kw: pings.append((url, kw)) or True
    )
    ctx.config.healthcheck_url = "https://hc.example.org/ping/abc"
    update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    backfill(ctx, "dummy_source", now=NOW)
    # a bridged outage within the grace period: the ping stays green
    ctx.record("forcing:dummy_source", "waiting", message="fetch failed: 503")
    result = run_daily(ctx, now=NOW.replace(hour=4), figures=False)
    assert result.ok and pings[-1][1]["ok"] is True
    # ... but not after a day without a successful fetch (last_success is
    # wall-clock time, so the clock moves, not the pipeline's `now`)
    real_now = daily_mod.utc_now()
    monkeypatch.setattr(daily_mod, "utc_now", lambda: real_now + pd.Timedelta("2D"))
    result = run_daily(ctx, now=NOW.replace(hour=4), figures=False)
    assert not result.ok and pings[-1][1]["ok"] is False
    assert result.forcing_problems == ["forcing:dummy_source: fetch failed: 503"]
    assert "forcing:dummy_source: fetch failed: 503" in pings[-1][1]["message"]
    assert "forcing:dummy_source" in result.summary()
    # a failed forecast is reported at once
    ctx.record("forcing:dummy_source", "ok")
    ctx.record("forcing:dummy_source:forecast", "failed", message="503")
    result = run_daily(ctx, now=NOW.replace(hour=4), figures=False)
    assert result.forcing_problems == ["forcing:dummy_source:forecast: 503"]
    # a waiting backfill (the archive lags) is normal, a failed one is not
    ctx.record("forcing:dummy_source:forecast", "ok")
    ctx.record("forcing:dummy_source:backfill", "waiting", message="7 day(s) missing")
    result = run_daily(ctx, now=NOW.replace(hour=4), figures=False)
    assert result.ok and result.forcing_problems == []
    ctx.record("forcing:dummy_source:backfill", "failed", message="archive gone")
    result = run_daily(ctx, now=NOW.replace(hour=4), figures=False)
    assert result.forcing_problems == ["forcing:dummy_source:backfill: archive gone"]


def test_update_forcing_fills_old_holes_of_a_source_without_archive(ctx, monkeypatch):
    """A hole older than refetch_hours would stop the models for good."""
    files = ctx.files("dummy_source")
    first = update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    assert first.ok
    # a hole of four hours, three days old (refetch_hours of the dummy: 48)
    ds = open_checked(files.historical)
    hole = slice("2026-06-09T06:00", "2026-06-09T09:00")
    ds["tas"].loc[{"time": hole}] = np.nan
    ds.to_netcdf(files.historical)
    assert len(files.gaps()) == 1
    # a source with an archive leaves it to the backfill
    out = update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("3D"))
    assert "hours_filled" not in out.details and len(files.gaps()) == 1
    monkeypatch.setattr(dummies.DummySource, "supports_archive", False)
    out = update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("3D"))
    assert out.details["hours_filled"] == 4
    assert "4 old hour(s) filled" in out.message
    assert files.gaps() == []
    assert int(open_checked(files.historical)["tas_filled"].sel(time=hole).max()) == 1


def test_update_forcing_crash_is_recorded(ctx, monkeypatch):
    """A bug in a source leaves a failed status behind, not a traceback."""

    def crash(*args, **kwargs):
        raise KeyError("forecast:horizon")

    monkeypatch.setattr(dummies.DummySource, "fetch_latest", crash)
    out = update_forcing(ctx, "dummy_source", now=NOW)
    assert out.state == "failed" and "KeyError" in out.message
    assert _step_state(ctx, "forcing:dummy_source") == "failed"


# ------------------------------------------------------------------- runs


def test_run_historical_waits_then_runs_step_by_step(ctx):
    run = ctx.config.runs[0]
    # no forcing yet: the initial state is created at the configured start
    out = run_historical(ctx, run, now=NOW)
    assert out.state == "waiting" and "without a gap" in out.message
    assert _step_state(ctx, "run:dummy_model__dummy_source:historical") == "waiting"
    model = ctx.model(run)
    assert model.load_latest()[0] == pd.Timestamp(START).date()  # initial state saved
    assert (model.workdir / "bands.json").exists()  # setup() ran

    # live data only: starts 06-08T12, configured start 06-01 is a gap
    update_forcing(ctx, "dummy_source", now=NOW)
    out = run_historical(ctx, run, now=NOW)
    assert out.state == "waiting" and "without a gap" in out.message

    # without a configured start the run would begin at the first full day
    ctx.config.forcing["dummy_source"].start = None
    other = ctx.run("dummy_model__dummy_source")
    from mb_live_monitor.pipeline.runs import _first_start

    assert _first_start(model, ctx.files("dummy_source"), None) == pd.Timestamp(
        "2026-06-09"
    )
    ctx.config.forcing["dummy_source"].start = pd.Timestamp(START).date()
    assert other is run

    # after the backfill: 06-01 .. 06-09 complete, 06-10 partial
    backfill(ctx, "dummy_source", now=NOW)
    out = run_historical(ctx, run, now=NOW)
    assert out.ok, out.message
    assert out.details["steps_run"] == 9 and out.details["state_at"] == "2026-06-10"
    smb = ctx.smb_files(run).load()
    assert smb.time.size == 9
    assert smb.time_bnds.values[-1, 1] == np.datetime64("2026-06-10")
    assert (
        smb.attrs["run"] == "dummy_model__dummy_source"
        and smb.attrs["glacier_id"] == "TEST-01"
    )
    assert {"smb", "smb_bands", "acc", "melt", "area"} <= set(smb.data_vars)
    # states: last `retention.states` kept
    dates = [r.date for r in model.state_store.records()]
    assert len(dates) == 3 and dates[-1] == pd.Timestamp("2026-06-10").date()

    # nothing new: waiting, files untouched
    mtime = ctx.smb_files(run).historical.stat().st_mtime_ns
    out = run_historical(ctx, run, now=NOW)
    assert out.state == "waiting" and "no complete" in out.message
    assert ctx.smb_files(run).historical.stat().st_mtime_ns == mtime

    # the next day's data arrives: exactly one more step
    ctx.source("dummy_source").options["now"] = str(NOW + pd.Timedelta("1D"))
    update_forcing(ctx, "dummy_source", now=NOW + pd.Timedelta("1D"))
    out = run_historical(ctx, run, now=NOW + pd.Timedelta("1D"))
    assert out.ok and out.details["steps_run"] == 1
    assert ctx.smb_files(run).load().time.size == 10

    # recovery: rerun from an earlier state overwrites, same result
    before = ctx.smb_files(run).load()["smb"].values.copy()
    out = run_historical(ctx, run, from_date="2026-06-09", now=NOW + pd.Timedelta("1D"))
    assert (
        out.ok
        and out.details["start"] == "2026-06-09"
        and out.details["steps_run"] == 2
    )
    np.testing.assert_allclose(ctx.smb_files(run).load()["smb"].values, before)
    out = run_historical(ctx, run, from_date="2026-01-01")
    assert out.state == "failed" and "no stored state" in out.message


def test_run_historical_advances_to_a_gap_and_waits_there(ctx):
    from mb_live_monitor.tests.dummies import synthetic_hourly

    def hourly(start, hours):
        return synthetic_hourly(pd.date_range(start, periods=hours, freq="1h"))

    run = ctx.config.runs[0]
    files = ctx.files("dummy_source")
    # day 1 is there, day 2 is missing, the live update appended days 3 and 4
    files.update_historical(hourly("2026-06-01", 24))
    files.update_historical(hourly("2026-06-03", 48))
    files.write_daily()
    out = run_historical(ctx, run, now=NOW)
    assert out.ok, out.message
    assert out.details["steps_run"] == 1 and out.details["state_at"] == "2026-06-02"
    # the state now lies in the hole: wait for the backfill, do not fail
    out = run_historical(ctx, run, now=NOW)
    assert out.state == "waiting" and "without a gap" in out.message
    assert _step_state(ctx, "run:dummy_model__dummy_source:historical") == "waiting"
    # the hole is closed: the run continues to the end of the data
    files.update_historical(hourly("2026-06-02", 24))
    files.write_daily()
    out = run_historical(ctx, run, now=NOW)
    assert out.ok and out.details["steps_run"] == 3
    assert out.details["state_at"] == "2026-06-05"
    assert ctx.smb_files(run).load().time.size == 4


def test_run_historical_rejects_implausible_state(ctx, monkeypatch):
    run = ctx.config.runs[0]
    update_forcing(ctx, "dummy_source", now=NOW)
    backfill(ctx, "dummy_source", now=NOW)
    monkeypatch.setattr(dummies.DummyModel, "check_state", lambda self, s: ["snow bad"])
    out = run_historical(ctx, run, now=NOW, max_steps=2)
    assert out.state == "failed" and "plausibility" in out.message
    assert ctx.model(run).load_latest() is None  # the initial state was never valid
    assert not ctx.smb_files(run).historical.exists()


def test_run_forecast(ctx):
    run = ctx.config.runs[0]
    assert run_forecast(ctx, run).state == "waiting"
    update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    backfill(ctx, "dummy_source", now=NOW)
    run_historical(ctx, run, now=NOW)
    out = run_forecast(ctx, run)
    assert out.ok, out.message
    # state at 06-10; analysis to 06-10T12, forecast to 06-15T12 -> 5 full days
    assert out.details["steps"] == 5 and out.details["end"] == "2026-06-15 00:00"
    future = ctx.smb_files(run).load("future")
    assert future.time.values[0] == np.datetime64("2026-06-10")
    assert "forecast_issued" in future.attrs
    # a second forecast archives the first (retention.forecasts = 2)
    assert run_forecast(ctx, run).ok
    assert len(list(ctx.smb_files(run).archive_dir.iterdir())) == 1

    # without a forecast file: waiting
    ctx.files("dummy_source").future.unlink()
    assert run_forecast(ctx, run).state == "waiting"


def test_hourly_model_gets_exactly_the_step_window(tmp_path):
    data = _config(
        tmp_path, runs=[{"model": "dummy_hourly", "forcing": "dummy_source"}]
    )
    config = GlacierConfig.from_dict(data)
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    ElevationBands([2900, 3000], [5e5, 5e5], 100.0).save(paths.elevation_bands_file)
    ctx = GlacierContext(config, paths)
    run = config.runs[0]
    update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3), forecast=True)
    backfill(ctx, "dummy_source", now=NOW)
    out = run_historical(ctx, run, now=NOW)
    assert out.ok and out.details["steps_run"] == 9
    hist = ctx.smb_files(run).load()
    assert hist.time.size == 9
    # state at 06-10; analysis to 06-10T12, forecast to 06-15T12: 5 full
    # days, the half day 06-15 must not become a sixth (partial) step
    out = run_forecast(ctx, run)
    assert out.ok, out.message
    assert out.details["steps"] == 5 and out.details["end"] == "2026-06-15 00:00"
    future = ctx.smb_files(run).load("future")
    assert future.time.size == 5
    assert future.time_bnds.values[-1, 1] == np.datetime64("2026-06-15")
    # the synthetic forcing repeats daily: every full day has the same balance
    np.testing.assert_allclose(future["smb"].values, future["smb"].values[0])
    np.testing.assert_allclose(future["smb"].values[0], hist["smb"].values[-1])


def test_monthly_model(tmp_path):
    data = _config(
        tmp_path, runs=[{"model": "dummy_monthly", "forcing": "dummy_source"}]
    )
    data["forcing"]["dummy_source"]["start"] = "2026-05-20"
    config = GlacierConfig.from_dict(data)
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    ElevationBands([2900, 3000], [5e5, 5e5], 100.0).save(paths.elevation_bands_file)
    ctx = GlacierContext(config, paths)
    run = config.runs[0]
    update_forcing(ctx, "dummy_source", now=NOW)
    backfill(ctx, "dummy_source", now=NOW)
    # start rounds up to the first month boundary; June is not complete yet
    out = run_historical(ctx, run, now=NOW)
    assert out.state == "waiting" and out.details["start"] == "2026-06-01"
    # data until July 2: June is complete, one monthly step
    later = pd.Timestamp("2026-07-02T06:00")
    ctx.source("dummy_source").options["now"] = str(later)
    update_forcing(ctx, "dummy_source", now=later)
    backfill(ctx, "dummy_source", now=later)
    out = run_historical(ctx, run, now=later)
    assert out.ok and out.details["steps_run"] == 1
    smb = ctx.smb_files(run).load()
    assert smb.time.size == 1 and smb.attrs["time_step"] == "MS"
    assert smb.time_bnds.values[0, 1] == np.datetime64("2026-07-01")
    # the forecast (5 days) is shorter than a month: waiting
    assert run_forecast(ctx, run).state == "waiting"


# ---------------------------------------------------------------- imports


def test_import_results(tmp_path):
    data = _config(
        tmp_path,
        forcing={},
        runs=[
            {
                "model": "glogem",
                "forcing": "era5",
                "kind": "imported",
                "source": {
                    "importer": "dummy_importer",
                    "options": {"now": "2026-06-13", "days": 20},
                },
            }
        ],
    )
    config = GlacierConfig.from_dict(data)
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    ctx = GlacierContext(config, paths)
    run = config.runs[0]
    out = import_results(ctx, run, now=NOW)
    assert out.ok, out.message
    files = ctx.smb_files(run)
    hist, future = files.load(), files.load("future")
    # intervals ending by NOW (06-10T12) -> days up to 06-09; later ones -> future
    assert str(hist.time.values[-1])[:10] == "2026-06-09"
    assert str(future.time.values[0])[:10] == "2026-06-10"
    assert future.time.size == 3
    assert (
        hist.attrs["importer"] == "dummy_importer" and hist.attrs["kind"] == "imported"
    )
    # second import: nothing new
    out = import_results(ctx, run, now=NOW)
    assert out.ok and out.details["n_added"] == 0
    assert _step_state(ctx, "run:glogem__era5:import") == "ok"


# ---------------------------------------------------------- orchestrator


def test_run_daily_and_cli(tmp_path, capsys, monkeypatch):
    data = _config(tmp_path)
    data["runs"].append(
        {
            "model": "glogem",
            "forcing": "era5",
            "kind": "imported",
            "source": {"importer": "dummy_importer", "options": {"now": "2026-06-10"}},
        }
    )
    config = GlacierConfig.from_dict(data)
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    ElevationBands([2900, 3000], [5e5, 5e5], 100.0).save(paths.elevation_bands_file)
    cfg_path = tmp_path / "glacier.yml"
    import yaml

    cfg_path.write_text(yaml.safe_dump(data))
    args = [str(cfg_path), "--data-dir", str(tmp_path)]

    assert main(["forcing", "update", *args, "dummy_source", "--forecast"]) == 0
    out = capsys.readouterr().out
    # the dummy's data end in June 2026: behind the real clock, hence waiting
    assert out.startswith("forcing dummy_source: waiting (")
    assert "step(s) behind" in out
    assert main(["forcing", "backfill", *args, "dummy_source"]) == 0
    capsys.readouterr()

    ctx = GlacierContext(config, paths)
    # the daily run reports a live source that never succeeded; here it is
    # only the dummy behind the real clock, so mark it good first
    ctx.record("forcing:dummy_source", "ok")
    result = run_daily(ctx, now=NOW)
    assert result.ok, result.summary()
    assert [(o.label, o.state) for o in result.outcomes] == [
        ("dummy_model__dummy_source historical", "ok"),
        ("dummy_model__dummy_source forecast", "ok"),
        ("glogem__era5 import", "ok"),
        ("figures", "ok"),
    ]  # no output_dir: publish skipped and not listed
    figures = sorted(p.name for p in paths.default_output_dir.iterdir())
    assert "TEST-01_cumulative.png" in figures and "TEST-01_recent.png" in figures
    assert "TEST-01_smb.csv" in figures and "TEST-01_cumulative.html" in figures
    assert _step_state(ctx, "figures") == "ok"
    assert ctx.status()["steps"]["figures"]["details"]["runs"] == [
        "dummy_model__dummy_source",
        "glogem__era5",
    ]
    assert "publish" not in ctx.status()["steps"]

    assert main(["run", "daily", *args]) == 0
    out = capsys.readouterr().out
    assert "dummy_model__dummy_source historical: waiting" in out
    assert "glogem__era5 import: ok" in out
    assert "figures: ok" in out
    assert main(["smb", *args]) == 0
    out = capsys.readouterr().out
    assert "dummy_model__dummy_source historical: 9 step(s)" in out
    assert "glogem__era5 future:" in out
    assert main(["status", *args]) == 1  # 'waiting' is not 'ok'
    capsys.readouterr()
    assert main(["run", "historical", *args, "--run", "dummy_model__dummy_source"]) == 0
    assert main(["run", "forecast", *args]) == 0
    assert main(["run", "import", *args]) == 0
    assert main(["figures", *args, "--no-publish"]) == 0
    capsys.readouterr()
    assert (paths.logs_dir / "mblm.log").exists()

    # publishing into an output_dir: atomic copies, previous version kept
    www = tmp_path / "www"
    ctx.config.output_dir = www
    from mb_live_monitor.pipeline.figures import publish

    out = publish(ctx)
    assert (
        out.ok and out.details["files"] >= 7 and out.details["output_dir"] == str(www)
    )
    assert (www / "TEST-01_cumulative.png").exists()
    assert not (www / "TEST-01_cumulative_old.png").exists()
    assert publish(ctx).ok
    assert (www / "TEST-01_cumulative_old.png").exists()
    assert _step_state(ctx, "publish") == "ok"
    published = sorted(p.name for p in www.iterdir() if "_old" not in p.name)
    assert published == sorted(
        p.name for p in paths.default_output_dir.iterdir() if "_old" not in p.name
    )
    # the daily run now lists publish as well
    result = run_daily(ctx, now=NOW, runs=["glogem__era5"])
    assert [o.label for o in result.outcomes] == [
        "glogem__era5 import",
        "figures",
        "publish",
    ]
    # the figures directory holds no _old copies; the publish step keeps them
    assert not any("_old" in p.name for p in paths.default_output_dir.iterdir())

    # a failing run does not stop the others
    monkeypatch.setattr(
        dummies.DummyModel, "run", lambda *a, **k: (_ for _ in ()).throw(ValueError)
    )
    with pytest.raises(ValueError):  # bugs are not swallowed
        run_daily(ctx, now=NOW, runs=["dummy_model__dummy_source"])


def test_context_errors(ctx, tmp_path):
    from mb_live_monitor.exceptions import ConfigError

    with pytest.raises(ConfigError, match="not configured"):
        ctx.forcing_config("nope")
    with pytest.raises(ConfigError, match="unknown run"):
        ctx.run("x__y")
    with pytest.raises(ConfigError, match="not an imported run"):
        ctx.importer(ctx.config.runs[0])
    ctx.paths.elevation_bands_file.unlink()
    with pytest.raises(DataFileError, match="elevation bands not found"):
        _ = ctx.bands
    with pytest.raises(ConfigError, match="does not match"):
        GlacierContext(ctx.config, GlacierPaths(tmp_path, "OTHER"))
    assert ctx.variables_for("dummy_source") == ["pr", "tas"]


def test_smb_attrs_include_rgi7(ctx):
    ctx.config.rgi7_id = "RGI2000-v7.0-G-11-00897"
    attrs = ctx.smb_attrs(ctx.config.runs[0])
    assert attrs["rgi7_id"] == "RGI2000-v7.0-G-11-00897" and attrs["kind"] == "computed"
    assert isinstance(xr.Dataset(attrs=attrs).attrs["run"], str)


# ------------------------------------------------- other interpreter


def test_subprocess_runs(tmp_path, monkeypatch):
    import sys

    from mb_live_monitor.pipeline.daily import needs_subprocess, run_step_in_subprocess

    data = _config(tmp_path)
    data["runs"][0]["python"] = sys.executable
    config = GlacierConfig.from_dict(data)
    run = config.runs[0]
    assert not needs_subprocess(run)  # same interpreter: in-process
    assert needs_subprocess(run.model_copy(update={"python": "/opt/other/python"}))
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    ElevationBands([2900, 3000], [5e5, 5e5], 100.0).save(paths.elevation_bands_file)
    import yaml

    cfg_path = tmp_path / "glacier.yml"
    cfg_path.write_text(yaml.safe_dump(data))

    # without a config path the subprocess route cannot work
    from mb_live_monitor.exceptions import ConfigError

    with pytest.raises(ConfigError, match="glacier.yml path"):
        run_step_in_subprocess(GlacierContext(config, paths), run, "historical")

    ctx = GlacierContext.load(cfg_path, tmp_path)
    update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    backfill(ctx, "dummy_source", now=NOW)
    # the subprocess must register the dummies itself: MBLM_PLUGINS does that
    monkeypatch.setenv("MBLM_PLUGINS", "mb_live_monitor.tests.dummies")
    result = run_daily(ctx, force_subprocess=True, figures=False)
    assert [(o.label, o.state) for o in result.outcomes] == [
        ("dummy_model__dummy_source historical", "ok"),
        ("dummy_model__dummy_source forecast", "ok"),
    ], result.summary()
    assert result.outcomes[0].details["steps_run"] == 9
    assert ctx.smb_files(run).load().time.size == 9

    # a crashing interpreter is reported as failed and recorded
    broken = run.model_copy(update={"python": tmp_path / "no_such_python"})
    out = run_step_in_subprocess(ctx, broken, "forecast")
    assert out.state == "failed" and "cannot start interpreter" in out.message
    assert _step_state(ctx, "run:dummy_model__dummy_source:forecast") == "failed"
    # an interpreter that exits without recording the step
    (tmp_path / "fake_python").write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
    (tmp_path / "fake_python").chmod(0o755)
    fake = run.model_copy(update={"python": tmp_path / "fake_python"})
    out = run_step_in_subprocess(ctx, fake, "forecast")
    assert (
        out.state == "failed"
        and "exited with 3" in out.message
        and "boom" in out.message
    )


# ------------------------------------------------------- health check


def test_run_daily_pings_healthcheck(ctx, monkeypatch):
    import mb_live_monitor.pipeline.daily as daily_mod

    pings = []
    monkeypatch.setattr(
        daily_mod, "ping", lambda url, **kw: pings.append((url, kw)) or True
    )
    update_forcing(ctx, "dummy_source", now=NOW.replace(hour=3))
    backfill(ctx, "dummy_source", now=NOW)
    # no URL configured: no ping
    result = run_daily(ctx, now=NOW, figures=False)
    assert result.ok and result.healthcheck is None and pings == []
    ctx.config.healthcheck_url = "https://hc.example.org/ping/abc"
    result = run_daily(ctx, now=NOW, figures=False)
    assert result.healthcheck is True
    assert pings == [("https://hc.example.org/ping/abc", {"ok": True, "message": None})]
    # a failure posts the failed steps
    monkeypatch.setattr(
        dummies.DummyModel,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(ModelError("boom")),
    )
    result = run_daily(ctx, now=NOW.replace(day=NOW.day + 1), figures=False)
    assert not result.ok and pings[-1][1]["ok"] is False
    # the historical step had nothing new to do (waiting); the forecast failed
    assert pings[-1][1]["message"] == "dummy_model__dummy_source forecast: boom"
    # switched off explicitly
    run_daily(ctx, now=NOW, figures=False, healthcheck=False)
    assert len(pings) == 2
