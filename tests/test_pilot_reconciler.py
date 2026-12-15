"""Tests for the 5-tanker pilot logbook reconciler (scripts/reconcile_pilot.py)."""

from __future__ import annotations

from pathlib import Path

from scripts.reconcile_pilot import reconcile_csvs


def test_reconcile_pilot_sample_csv_pair(tmp_path: Path) -> None:
    sys_csv = tmp_path / "system_daily.csv"
    man_csv = tmp_path / "manual_logbook.csv"
    diff_csv = tmp_path / "diff.csv"

    sys_csv.write_text(
        "date,vehicle_number,trips_completed,distance_travelled_km\n"
        "2026-12-14,MH-13-WT-0001,3,69.28\n"
        "2026-12-14,MH-13-WT-0002,0,0.00\n"
        "2026-12-14,MH-13-WT-0003,1,33.95\n"
        "2026-12-14,MH-13-WT-0004,2,46.22\n"
        "2026-12-14,MH-13-WT-0005,1,19.54\n",
        encoding="utf-8",
    )
    man_csv.write_text(
        "date,vehicle_number,manual_trips,manual_odometer_km\n"
        "2026-12-14,mh-13-wt-0001,3,70.00\n"
        "2026-12-14,MH-13-WT-0002,0,0.00\n"
        "2026-12-14,MH-13-WT-0003,2,35.00\n"
        "2026-12-14,MH-13-WT-0004,2,47.00\n"
        "2026-12-14,MH-13-WT-0005,1,20.00\n",
        encoding="utf-8",
    )

    summary = reconcile_csvs(sys_csv, man_csv, diff_csv)
    assert summary.total_compared == 5
    assert summary.exact_trip_matches == 4
    assert summary.trip_match_pct == 80.0
    assert summary.total_trip_discrepancy == -1
    assert summary.overall_distance_variance_pct < 0.0
    assert diff_csv.exists()
