#!/usr/bin/env python3
"""Reconcile system Daily Report CSV against manual supervisor logbook CSV for 5-tanker pilot."""

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class ReconciledRow:
    date: str
    vehicle_number: str
    system_trips: int
    manual_trips: int
    trip_diff: int
    system_km: float
    manual_km: float
    distance_variance_pct: float


@dataclass(slots=True)
class ReconciliationSummary:
    rows: list[ReconciledRow]
    total_compared: int
    exact_trip_matches: int
    trip_match_pct: float
    total_system_trips: int
    total_manual_trips: int
    total_trip_discrepancy: int
    total_system_km: float
    total_manual_km: float
    overall_distance_variance_pct: float


def _norm_veh(val: str) -> str:
    return " ".join(val.strip().upper().split())


def reconcile_csvs(
    system_csv: Path,
    manual_csv: Path,
    output_csv: Path | None = None,
) -> ReconciliationSummary:
    """Compare system Daily Report CSV against manual logbook CSV."""
    sys_map: dict[tuple[str, str], tuple[int, float]] = {}
    with system_csv.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            dt = (row.get("date") or row.get("trip_date") or "").strip()
            veh = _norm_veh(row.get("vehicle_number", ""))
            if not dt or not veh:
                continue
            trips = int(float(row.get("trips_completed", 0) or 0))
            dist = float(row.get("distance_travelled_km", 0) or 0.0)
            prev_t, prev_d = sys_map.get((dt, veh), (0, 0.0))
            sys_map[(dt, veh)] = (prev_t + trips, prev_d + dist)

    man_map: dict[tuple[str, str], tuple[int, float]] = {}
    with manual_csv.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            dt = (row.get("date") or row.get("trip_date") or "").strip()
            veh = _norm_veh(row.get("vehicle_number", ""))
            if not dt or not veh:
                continue
            trips = int(float(row.get("manual_trips", 0) or 0))
            dist = float(row.get("manual_odometer_km", 0) or 0.0)
            prev_t, prev_d = man_map.get((dt, veh), (0, 0.0))
            man_map[(dt, veh)] = (prev_t + trips, prev_d + dist)

    all_keys = sorted(set(sys_map.keys()) | set(man_map.keys()))
    reconciled: list[ReconciledRow] = []
    exact_matches = 0
    tot_sys_trips = 0
    tot_man_trips = 0
    tot_sys_km = 0.0
    tot_man_km = 0.0

    for dt, veh in all_keys:
        s_trips, s_km = sys_map.get((dt, veh), (0, 0.0))
        m_trips, m_km = man_map.get((dt, veh), (0, 0.0))
        diff = s_trips - m_trips
        if diff == 0:
            exact_matches += 1
        var_pct = ((s_km - m_km) / m_km * 100.0) if m_km > 0 else (0.0 if s_km == 0 else 100.0)
        reconciled.append(
            ReconciledRow(
                date=dt,
                vehicle_number=veh,
                system_trips=s_trips,
                manual_trips=m_trips,
                trip_diff=diff,
                system_km=round(s_km, 2),
                manual_km=round(m_km, 2),
                distance_variance_pct=round(var_pct, 2),
            )
        )
        tot_sys_trips += s_trips
        tot_man_trips += m_trips
        tot_sys_km += s_km
        tot_man_km += m_km

    total = len(reconciled)
    match_pct = round((exact_matches / total) * 100.0, 2) if total > 0 else 100.0
    overall_var = (
        round(((tot_sys_km - tot_man_km) / tot_man_km) * 100.0, 2)
        if tot_man_km > 0
        else (0.0 if tot_sys_km == 0 else 100.0)
    )

    if output_csv is not None:
        output_csv.parent.mkdir(parents=True, exist_ok=True)
        with output_csv.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "date",
                    "vehicle_number",
                    "system_trips",
                    "manual_trips",
                    "trip_discrepancy",
                    "system_km",
                    "manual_km",
                    "distance_variance_pct",
                ]
            )
            for item in reconciled:
                writer.writerow(
                    [
                        item.date,
                        item.vehicle_number,
                        item.system_trips,
                        item.manual_trips,
                        item.trip_diff,
                        f"{item.system_km:.2f}",
                        f"{item.manual_km:.2f}",
                        f"{item.distance_variance_pct:.2f}",
                    ]
                )

    return ReconciliationSummary(
        rows=reconciled,
        total_compared=total,
        exact_trip_matches=exact_matches,
        trip_match_pct=match_pct,
        total_system_trips=tot_sys_trips,
        total_manual_trips=tot_man_trips,
        total_trip_discrepancy=tot_sys_trips - tot_man_trips,
        total_system_km=round(tot_sys_km, 2),
        total_manual_km=round(tot_man_km, 2),
        overall_distance_variance_pct=overall_var,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile system report CSV vs manual logbook CSV.")
    parser.add_argument("system_csv", type=Path, help="System daily report CSV path")
    parser.add_argument("manual_csv", type=Path, help="Manual supervisor logbook CSV path")
    parser.add_argument("--output-csv", type=Path, default=None, help="Optional diff CSV output")
    args = parser.parse_args()

    summary = reconcile_csvs(args.system_csv, args.manual_csv, args.output_csv)
    print("=== Pilot Reconciliation Summary ===")
    print(f"Rows Compared       : {summary.total_compared}")
    print(f"Exact Trip Match %  : {summary.trip_match_pct:.2f}% ({summary.exact_trip_matches}/{summary.total_compared})")
    print(
        f"Trip Discrepancy    : {summary.total_trip_discrepancy:+d} "
        f"(System={summary.total_system_trips}, Manual={summary.total_manual_trips})"
    )
    print(
        f"Distance Variance % : {summary.overall_distance_variance_pct:+.2f}% "
        f"(System={summary.total_system_km:.2f} km, Manual={summary.total_manual_km:.2f} km)"
    )
    print("\nDate       | Vehicle        | SysTrips | ManTrips | Diff | SysKm  | ManKm  | Var%")
    for row in summary.rows:
        print(
            f"{row.date} | {row.vehicle_number:<14} | {row.system_trips:>8} | "
            f"{row.manual_trips:>8} | {row.trip_diff:>+4} | {row.system_km:>6.2f} | "
            f"{row.manual_km:>6.2f} | {row.distance_variance_pct:>+6.2f}%"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
