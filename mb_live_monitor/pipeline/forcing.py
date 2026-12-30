"""Pipeline steps for forcing: ``update`` (live) and ``backfill`` (gaps).

Both steps are idempotent: the newest data wins on overlap, nothing is
written when nothing changed, and the outcome goes to ``status.json`` under
``forcing:<source>`` and ``forcing:<source>:backfill``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import pandas as pd

from ..exceptions import ForcingError, ForcingNotYetAvailable, MBLMError
from ..io.timeseries import utc_now
from .context import GlacierContext

logger = logging.getLogger(__name__)


@dataclass
class ForcingOutcome:
    """What a forcing step did (also written to ``status.json``)."""

    source: str
    state: str
    message: str = ""
    details: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.state == "ok"

    @property
    def label(self) -> str:
        return f"forcing {self.source}"


# ------------------------------------------------------------------- update


def current_slot(schedule: list[str], now: pd.Timestamp) -> str | None:
    """The scheduled time (``HH:MM``) this invocation belongs to.

    The latest schedule entry at or before ``now`` (wrapping to the last
    entry of the previous day); None for an empty schedule.
    """
    if not schedule:
        return None
    hhmm = now.strftime("%H:%M")
    earlier = [t for t in schedule if t <= hhmm]
    return earlier[-1] if earlier else schedule[-1]


def forecast_due(source_config, now: pd.Timestamp) -> bool:
    """Is the multi-day forecast fetched in this update?

    Every update when ``forecast_at`` is not set; otherwise only in the
    scheduled slot that ``forecast_at`` falls into.
    """
    if source_config.forecast_at is None:
        return True
    slot = current_slot(source_config.schedule, now)
    if slot is None:
        return True
    return current_slot(
        source_config.schedule, _at(now, source_config.forecast_at)
    ) == (slot)


def _at(day: pd.Timestamp, hhmm: str) -> pd.Timestamp:
    hour, minute = (int(x) for x in hhmm.split(":"))
    return day.normalize() + pd.Timedelta(hours=hour, minutes=minute)


def update_forcing(
    ctx: GlacierContext,
    source_name: str,
    *,
    now: pd.Timestamp | None = None,
    forecast: bool | None = None,
) -> ForcingOutcome:
    """Fetch the newest data of ``source_name`` and extend the forcing files.

    1. ``fetch_latest`` from the last stored hour on, or from the first
       hour within the source's ``refetch_hours`` that is missing or
       flagged (the source may return more; overlapping hours are
       replaced) -> ``historical_climate.nc``;
    2. the hours up to now that are still missing (the fetch failed, or
       the provider no longer has the runs) are taken from the stored
       forecasts, flagged as substitutes (``ForcingFiles.fill_from_forecasts``);
    3. when due (``forecast_at``), when the stored forecast is older than a
       day, or with ``forecast=True``: ``fetch_forecast`` ->
       ``future_climate.nc`` (previous one archived);
    4. derive the daily files.

    Older gaps are reported, not fixed: that is the job of :func:`backfill`.
    For a source without an archive, gaps older than ``refetch_hours``
    (which the provider cannot serve any more) are closed by interpolation
    or diurnal template instead (``ForcingFiles.fill_old_gaps``, flags
    ``1``/``3``), so that a hole does not stop the models for good.
    The outcome is ``ok`` when the fetch succeeded and the file reaches the
    current hour (the last hours may come from the stored forecasts when
    the source's latency leaves them open; the message says so);
    ``waiting`` when the fetch failed but the stored forecasts bridged the
    hours, or the file stays behind the current hour (the models go on,
    the problem is visible, the last success stays the last complete
    fetch); ``failed`` when a fetch failed and the hours stay missing, or
    the forecast could not be fetched. The forecast is recorded under its
    own key ``forcing:<source>:forecast``.
    """
    now = pd.Timestamp(now) if now is not None else utc_now()
    step = f"forcing:{source_name}"
    cfg = ctx.forcing_config(source_name)
    details: dict = {}
    if cfg.role == "backfill":
        # no live feed: the backfill step is the one that extends its file
        logger.info("%s: role 'backfill', nothing to update live", source_name)
        return ForcingOutcome(source_name, "skipped", "role 'backfill'")
    errors: list[str] = []
    try:
        source = ctx.source(source_name)
        files = ctx.files(source_name)
        point = source.grid_point(ctx.config.lat, ctx.config.lon)
        step_td = pd.Timedelta(source.time_step)
        now_step = now.floor(step_td)
        since = files.refetch_from(now_step - pd.Timedelta(hours=source.refetch_hours))
        try:
            ds = source.fetch_latest(point, files.variables, since=since)
            result = files.update_historical(ds)
            details.update(
                {
                    "end": str(result.dataset.time.values[-1])[:16],
                    "n_added": result.n_added,
                    "n_replaced": result.n_replaced,
                }
            )
        except MBLMError as exc:
            logger.error("%s: fetching the newest data failed: %s", source_name, exc)
            errors.append(f"fetch failed: {exc}")
        # the forecast: in its slot, on request, or when the stored one is
        # older than a day (the slot's fetch failed or was skipped)
        if forecast is not None:
            want_forecast = forecast
        else:
            want_forecast = forecast_due(cfg, now) or (
                cfg.forecast_at is not None and files.forecast_stale(now)
            )
        forecast_failed = False
        if want_forecast and source.supports_forecast:
            # the forecast has its own status key: a failed forecast must
            # not hide that the historical data is fine, and vice versa
            try:
                fc = source.fetch_forecast(point, files.variables)
                files.replace_future(fc)
                details["forecast_end"] = str(fc.time.values[-1])[:16]
                # a source may deliver a reduced forecast (e.g. one of two
                # collections missing): fine for the models, but visible
                warning = fc.attrs.get("forecast_warning")
                if warning:
                    logger.warning("%s: forecast %s", source_name, warning)
                ctx.record(
                    f"{step}:forecast",
                    "ok",
                    message=f"reduced forecast: {warning}" if warning else None,
                    details={"forecast_end": details["forecast_end"]},
                )
            except MBLMError as exc:
                logger.error("%s: fetching the forecast failed: %s", source_name, exc)
                errors.append(f"forecast failed: {exc}")
                forecast_failed = True
                ctx.record(f"{step}:forecast", "failed", message=str(exc))
        elif want_forecast:
            logger.info("%s: source provides no forecast", source_name)
        # what the live fetch left open up to now: the stored forecasts
        # (after the forecast fetch, so that a fresh one can serve too)
        filled = files.fill_from_forecasts(now_step)
        if filled is not None:
            details["hours_from_forecasts"] = filled.n_added + filled.n_replaced
        # holes the provider cannot close any more (no archive, older than
        # what it still serves) would stop the models for good
        refetch_td = pd.Timedelta(hours=source.refetch_hours)
        if not source.supports_archive:
            repaired = files.fill_old_gaps(now_step - refetch_td)
            if repaired:
                details["hours_filled"] = repaired
        files.write_daily()
        cov = files.coverage()
        if cov is None:
            raise ForcingError(errors[0] if errors else "no data")
        details["end"] = str(cov.end)[:16]
        missing = files.missing_days(cfg.start)
        missing = [d for d in missing if d < now.normalize()]
        details["missing_days"] = len(missing)
        notes: list[str] = []
        if missing:
            details["first_missing_day"] = str(missing[0].date())
            notes.append(f"{len(missing)} day(s) with gaps; backfill pending")
        if "hours_from_forecasts" in details:
            notes.append(
                f"{details['hours_from_forecasts']} hour(s) taken from stored forecasts"
            )
        if "hours_filled" in details:
            notes.append(
                f"{details['hours_filled']} old hour(s) filled by interpolation "
                f"or template"
            )
        # the file has to reach the current step for the update to count
        horizon = now_step - refetch_td
        recent = [
            max(a, horizon)
            for a, b in files.gaps(until=now_step - step_td)
            if b >= horizon
        ]
        # within the source's latency the file may legitimately lag
        allowed_lag = max(step_td, pd.Timedelta(source.latency))
        behind = cov.end < now_step - allowed_lag
        if behind:
            lag = int((now_step - cov.end) / step_td)
            details["steps_behind"] = lag
            notes.append(f"file ends at {str(cov.end)[:16]}, {lag} step(s) behind")
        elif recent:
            notes.append(f"{len(recent)} recent gap(s)")
        message = "; ".join(errors + notes)
        if forecast_failed or (errors and (recent or behind)):
            state = "failed"
        elif errors or behind or recent:
            # an outage bridged by the stored forecasts, or a file that does
            # not reach the current step: visible as a problem, the last
            # success stays the last complete fetch
            state = "waiting"
        else:
            state = "ok"
        ctx.record(step, state, message=message or None, details=details)
        return ForcingOutcome(source_name, state, message, details)
    except MBLMError as exc:
        logger.error("%s: update failed: %s", source_name, exc)
        ctx.record(step, "failed", message=str(exc), details=details)
        return ForcingOutcome(source_name, "failed", str(exc), details)
    except Exception as exc:  # a bug must still leave a status behind
        logger.exception("%s: update crashed", source_name)
        message = f"{type(exc).__name__}: {exc}"
        ctx.record(step, "failed", message=message, details=details)
        return ForcingOutcome(source_name, "failed", message, details)


# ----------------------------------------------------------------- backfill


def _ranges(days: list[pd.Timestamp]) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Group consecutive days into ``(first_day, last_day)`` ranges."""
    ranges: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    for day in days:
        if ranges and day - ranges[-1][1] == pd.Timedelta("1D"):
            ranges[-1] = (ranges[-1][0], day)
        else:
            ranges.append((day, day))
    return ranges


def backfill_due(ctx: GlacierContext, source_name: str, now: pd.Timestamp) -> bool:
    """Is a scheduled backfill due (``backfill_interval_days``)?"""
    cfg = ctx.forcing_config(source_name)
    if cfg.backfill_interval_days is None:
        return True
    last = ctx.last_success(f"forcing:{source_name}:backfill")
    if last is None:
        return True
    return now - pd.Timestamp(last) >= pd.Timedelta(days=cfg.backfill_interval_days)


def backfill(
    ctx: GlacierContext,
    source_name: str,
    *,
    start: pd.Timestamp | str | None = None,
    now: pd.Timestamp | None = None,
    force: bool = False,
    max_days_per_request: int = 31,
) -> ForcingOutcome:
    """Close the gaps of ``historical_climate.nc`` from the source's archive.

    Missing days (from ``start``, the source's configured ``start``, or the
    first hour in the file, but not before the source's ``archive_start``)
    before today are fetched in contiguous ranges with ``fetch_archive``
    and merged; a range that fails is logged and the others are still
    tried. For a source with role ``backfill`` (no live update extends its
    file) the days up to yesterday count as missing too, so its file grows
    with the archive. The step is skipped when the configured interval has
    not passed (unless ``force``). State: ``ok`` when no gap remains,
    ``waiting`` when gaps remain but nothing failed (including ranges the
    source reported as not available yet), ``failed`` when a fetch raised.
    """
    now = pd.Timestamp(now) if now is not None else utc_now()
    step = f"forcing:{source_name}:backfill"
    cfg = ctx.forcing_config(source_name)
    if not force and not backfill_due(ctx, source_name, now):
        logger.info("%s: backfill not due, skipping", source_name)
        return ForcingOutcome(source_name, "skipped", "not due")
    details: dict = {}
    try:
        source = ctx.source(source_name)
        if not source.supports_archive:
            raise ForcingError(f"forcing source {source_name!r} provides no archive")
        files = ctx.files(source_name)
        first = pd.Timestamp(start) if start is not None else cfg.start
        first = pd.Timestamp(first) if first is not None else None
        archive_start = source.archive_start
        if first is None and cfg.role == "backfill" and archive_start is not None:
            # no live update ever starts this file: begin with the archive
            logger.info(
                "%s: no start configured; the archive begins at %s",
                source_name,
                archive_start,
            )
            first = archive_start
        if first is not None and archive_start is not None and first < archive_start:
            logger.info(
                "%s: start %s lies before the first hour of the archive (%s); "
                "earlier days are not asked for",
                source_name,
                first.date(),
                archive_start,
            )
            first = archive_start
        step_td = pd.Timedelta(source.time_step)
        # a source without a live feed is expected to reach yesterday
        until = now.normalize() - step_td if cfg.role == "backfill" else None
        today = now.normalize()
        missing = [d for d in files.missing_days(first, until=until) if d < today]
        details["missing_days_before"] = len(missing)
        if not missing:
            ctx.record(step, "ok", details=details)
            return ForcingOutcome(source_name, "ok", "", details)
        point = source.grid_point(ctx.config.lat, ctx.config.lon)
        errors: list[str] = []
        pending: list[str] = []
        fetched_days = 0
        for first_day, last_day in _ranges(missing):
            day = first_day
            while day <= last_day:
                chunk_end = min(
                    day + pd.Timedelta(days=max_days_per_request - 1), last_day
                )
                t1 = chunk_end + pd.Timedelta("1D") - step_td
                try:
                    ds = source.fetch_archive(point, files.variables, day, t1)
                    files.update_historical(ds)
                    fetched_days += int((chunk_end - day) / pd.Timedelta("1D")) + 1
                except ForcingNotYetAvailable as exc:
                    logger.info(
                        "%s: backfill %s..%s not available yet: %s",
                        source_name,
                        day.date(),
                        chunk_end.date(),
                        exc,
                    )
                    pending.append(f"{day.date()}..{chunk_end.date()}")
                except MBLMError as exc:
                    logger.warning(
                        "%s: backfill %s..%s failed: %s",
                        source_name,
                        day.date(),
                        chunk_end.date(),
                        exc,
                    )
                    errors.append(f"{day.date()}..{chunk_end.date()}: {exc}")
                day = chunk_end + pd.Timedelta("1D")
        files.write_daily()
        remaining = [d for d in files.missing_days(first, until=until) if d < today]
        details.update(
            {"days_fetched": fetched_days, "missing_days_after": len(remaining)}
        )
        if errors:
            message = f"{len(errors)} range(s) failed, e.g. {errors[0]}"
            ctx.record(step, "failed", message=message, details=details)
            return ForcingOutcome(source_name, "failed", message, details)
        if remaining:
            message = f"{len(remaining)} day(s) still missing"
            message += (
                f", not in the archive yet: {pending[0]}"
                if pending
                else " (not in archive yet?)"
            )
            ctx.record(step, "waiting", message=message, details=details)
            return ForcingOutcome(source_name, "waiting", message, details)
        ctx.record(step, "ok", details=details)
        return ForcingOutcome(source_name, "ok", "", details)
    except MBLMError as exc:
        logger.error("%s: backfill failed: %s", source_name, exc)
        ctx.record(step, "failed", message=str(exc), details=details)
        return ForcingOutcome(source_name, "failed", str(exc), details)
