"""
Bot E – APScheduler-based data refresh scheduler.

Jobs
----
forecast_refresh  every 2 h  → NWS period + QPF data for all 20 cities
alerts_refresh    every 30 m → NOAA active alerts for all 50 states
signal_cycle      every 2 h  → generate + persist arbitrage signals
                              (runs after forecast_refresh)
"""

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from bote.config import FORECAST_REFRESH_MINUTES, ALERTS_REFRESH_MINUTES
from bote.data.nws import refresh_all_forecasts
from bote.data.noaa_alerts import refresh_all_alerts
from bote.signals.weather_arb import run_signal_cycle

log = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None


def _safe(fn, *args, **kwargs):
    """Wrap a job in try/except so one failure doesn't kill the scheduler."""
    try:
        fn(*args, **kwargs)
    except Exception as exc:
        log.error("Scheduler job %s failed: %s", fn.__name__, exc, exc_info=True)


def forecast_job():
    log.info("=== Forecast refresh job started ===")
    _safe(refresh_all_forecasts)
    _safe(run_signal_cycle)
    log.info("=== Forecast refresh job complete ===")


def alerts_job():
    log.info("=== Alerts refresh job started ===")
    _safe(refresh_all_alerts)
    log.info("=== Alerts refresh job complete ===")


def start_scheduler() -> BackgroundScheduler:
    """
    Start the background scheduler.  Returns the scheduler instance.
    Call stop_scheduler() for clean shutdown.
    """
    global _scheduler
    if _scheduler and _scheduler.running:
        log.warning("Scheduler already running – returning existing instance")
        return _scheduler

    _scheduler = BackgroundScheduler(timezone="UTC")

    _scheduler.add_job(
        forecast_job,
        trigger=IntervalTrigger(minutes=FORECAST_REFRESH_MINUTES),
        id="forecast_refresh",
        name="NWS Forecast Refresh",
        replace_existing=True,
        misfire_grace_time=300,
    )
    _scheduler.add_job(
        alerts_job,
        trigger=IntervalTrigger(minutes=ALERTS_REFRESH_MINUTES),
        id="alerts_refresh",
        name="NOAA Alerts Refresh",
        replace_existing=True,
        misfire_grace_time=120,
    )

    _scheduler.start()
    log.info(
        "Bot E scheduler started | forecast=every %dm | alerts=every %dm",
        FORECAST_REFRESH_MINUTES,
        ALERTS_REFRESH_MINUTES,
    )
    return _scheduler


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
        log.info("Bot E scheduler stopped")
    _scheduler = None


def get_scheduler_status() -> dict:
    if not _scheduler or not _scheduler.running:
        return {"running": False, "jobs": []}
    jobs = []
    for job in _scheduler.get_jobs():
        jobs.append({
            "id":       job.id,
            "name":     job.name,
            "next_run": str(job.next_run_time),
        })
    return {"running": True, "jobs": jobs}
