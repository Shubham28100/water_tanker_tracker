"""IST (Asia/Kolkata) APScheduler for incremental trip detection, report archival, and Expo push alerts."""

from __future__ import annotations

import calendar
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .database import SessionLocal
from .engine.trip_detector import run_trip_worker_once
from .models import DevicePushToken
from .services.exporters import export_summary_to_xlsx, export_summary_to_pdf
from .services.reporting import PeriodType, get_fleet_report_summary

IST = ZoneInfo("Asia/Kolkata")
EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
logger = logging.getLogger(__name__)


def send_expo_push_alerts(
    tokens: list[str],
    zero_trip_vehicles: list[str],
    report_date: date,
    *,
    http_post: Any = None,
) -> int:
    """Send Expo Push notifications listing zero-trip tankers for report_date."""
    if not tokens or not zero_trip_vehicles:
        return 0

    post_fn = http_post or httpx.post
    preview = ", ".join(zero_trip_vehicles[:5])
    extra = f" (+{len(zero_trip_vehicles) - 5} more)" if len(zero_trip_vehicles) > 5 else ""
    body = f"{len(zero_trip_vehicles)} tanker(s) recorded 0 trips on {report_date.isoformat()}: {preview}{extra}"

    messages = [
        {
            "to": tok,
            "sound": "default",
            "title": "Water Tanker Zero-Trip Alert",
            "body": body,
            "data": {"report_date": report_date.isoformat(), "zero_trip_vehicles": zero_trip_vehicles},
        }
        for tok in tokens
    ]

    sent = 0
    for i in range(0, len(messages), 100):
        chunk = messages[i : i + 100]
        resp = post_fn(EXPO_PUSH_URL, json=chunk, timeout=10.0)
        if getattr(resp, "status_code", 500) < 300:
            sent += len(chunk)
    return sent


def archive_report_pair(
    session: Session,
    output_dir: Path,
    *,
    period_type: PeriodType,
    start_date: date,
    end_date: date,
) -> tuple[Path, Path]:
    """Generate and write both .xlsx and .pdf reports under output_dir/<period_type>/."""
    summary = get_fleet_report_summary(
        session,
        period_type=period_type,
        start_date=start_date,
        end_date=end_date,
    )
    target_dir = output_dir / period_type.value
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = f"tanker_{period_type.value}_{start_date.isoformat()}_{end_date.isoformat()}"
    xlsx_path = target_dir / f"{stem}.xlsx"
    pdf_path = target_dir / f"{stem}.pdf"
    xlsx_path.write_bytes(export_summary_to_xlsx(summary))
    pdf_path.write_bytes(export_summary_to_pdf(summary))
    return xlsx_path, pdf_path


def run_daily_archive_and_alerts(
    session: Session,
    *,
    reference_date_ist: date | None = None,
    output_dir: Path | None = None,
    http_post: Any = None,
) -> dict[str, Any]:
    """Archive yesterday's Daily report (plus Weekly on Mondays, Monthly on 1st) and alert zero-trip tankers."""
    settings = get_settings()
    today_ist = reference_date_ist or datetime.now(IST).date()
    yesterday_ist = today_ist - timedelta(days=1)
    base_dir = output_dir or Path(settings.reports_output_dir)

    archived: list[str] = []
    d_xlsx, d_pdf = archive_report_pair(
        session,
        base_dir,
        period_type=PeriodType.DAILY,
        start_date=yesterday_ist,
        end_date=yesterday_ist,
    )
    archived.extend([str(d_xlsx), str(d_pdf)])

    # Weekly archive every Monday (covering previous Mon..Sun)
    if today_ist.weekday() == 0:
        week_start = today_ist - timedelta(days=7)
        week_end = today_ist - timedelta(days=1)
        w_xlsx, w_pdf = archive_report_pair(
            session,
            base_dir,
            period_type=PeriodType.WEEKLY,
            start_date=week_start,
            end_date=week_end,
        )
        archived.extend([str(w_xlsx), str(w_pdf)])

    # Monthly archive on the 1st of each month (covering previous calendar month)
    if today_ist.day == 1:
        prev_month_end = today_ist - timedelta(days=1)
        prev_month_start = date(prev_month_end.year, prev_month_end.month, 1)
        _, last_day = calendar.monthrange(prev_month_start.year, prev_month_start.month)
        m_xlsx, m_pdf = archive_report_pair(
            session,
            base_dir,
            period_type=PeriodType.MONTHLY,
            start_date=prev_month_start,
            end_date=date(prev_month_start.year, prev_month_start.month, last_day),
        )
        archived.extend([str(m_xlsx), str(m_pdf)])

    daily_summary = get_fleet_report_summary(
        session,
        period_type=PeriodType.DAILY,
        start_date=yesterday_ist,
        end_date=yesterday_ist,
    )
    zero_trip_vehicles = sorted(
        {
            row.vehicle_number
            for row in daily_summary.rows
            if row.trips_expected > 0 and row.trips_completed == 0
        }
    )

    tokens = list(
        session.execute(
            select(DevicePushToken.expo_push_token).where(DevicePushToken.active.is_(True))
        ).scalars().all()
    )
    alerts_sent = send_expo_push_alerts(
        tokens, zero_trip_vehicles, yesterday_ist, http_post=http_post
    )

    return {
        "archived_files": archived,
        "zero_trip_vehicles": zero_trip_vehicles,
        "alerts_sent": alerts_sent,
    }


def _job_incremental_worker() -> None:
    try:
        with SessionLocal() as session:
            summary = run_trip_worker_once(session)
            session.commit()
            logger.info("Scheduled incremental trip worker: %s", summary)
    except Exception:
        logger.exception("Scheduled incremental trip worker failed")


def _job_daily_archive() -> None:
    try:
        with SessionLocal() as session:
            result = run_daily_archive_and_alerts(session)
            session.commit()
            logger.info("Scheduled 00:15 IST archive complete: %s", result)
    except Exception:
        logger.exception("Scheduled 00:15 IST archive failed")


def create_scheduler() -> BackgroundScheduler:
    """Create the APScheduler instance pinned to Asia/Kolkata."""
    scheduler = BackgroundScheduler(timezone=IST)
    scheduler.add_job(
        _job_incremental_worker,
        trigger=IntervalTrigger(minutes=5, timezone=IST),
        id="incremental_trip_worker",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _job_daily_archive,
        trigger=CronTrigger(hour=0, minute=15, timezone=IST),
        id="daily_ist_archive_and_alerts",
        replace_existing=True,
        max_instances=1,
    )
    return scheduler


if __name__ == "__main__":
    import signal
    import threading

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sched = create_scheduler()
    sched.start()
    logger.info("APScheduler started (IST timezone). Press Ctrl+C to stop.")
    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    try:
        while not stop_event.is_set():
            stop_event.wait(timeout=1.0)
    finally:
        sched.shutdown(wait=False)
