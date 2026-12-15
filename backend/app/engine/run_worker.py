"""CLI entrypoint for the incremental trip detection and mileage worker."""

from __future__ import annotations

import argparse
import sys
import time

from ..database import SessionLocal
from .trip_detector import run_trip_worker_once


def main() -> int:
    parser = argparse.ArgumentParser(description="Run water tanker trip detection worker.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Execute a single incremental pass across all active vehicles and exit.",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=300,
        help="Polling interval in seconds when running continuously (without --once).",
    )
    args = parser.parse_args()

    if args.once:
        t0 = time.perf_counter()
        with SessionLocal() as session:
            summary = run_trip_worker_once(session)
            session.commit()
        elapsed = time.perf_counter() - t0
        print(
            f"Worker pass complete in {elapsed:.3f}s: "
            f"vehicles={summary['vehicles_processed']}, "
            f"new_trips={summary['new_trips_inserted']}"
        )
        return 0

    while True:
        t0 = time.perf_counter()
        with SessionLocal() as session:
            summary = run_trip_worker_once(session)
            session.commit()
        elapsed = time.perf_counter() - t0
        print(
            f"Worker pass complete in {elapsed:.3f}s: "
            f"vehicles={summary['vehicles_processed']}, "
            f"new_trips={summary['new_trips_inserted']}"
        )
        time.sleep(max(1, args.interval_seconds))


if __name__ == "__main__":
    sys.exit(main())
