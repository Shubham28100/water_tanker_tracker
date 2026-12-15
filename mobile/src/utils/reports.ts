import type { PeriodType, ReportRow } from '@/src/api/client';

export function getTodayIstDateString(): string {
  // en-CA formats YYYY-MM-DD natively in the target timezone
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date());
}

export function shiftDateString(
  isoDate: string,
  periodType: PeriodType,
  direction: -1 | 1,
): string {
  const [y, m, d] = isoDate.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (periodType === 'monthly') {
    dt.setUTCMonth(dt.getUTCMonth() + direction, 1);
  } else if (periodType === 'weekly') {
    dt.setUTCDate(dt.getUTCDate() + 7 * direction);
  } else {
    dt.setUTCDate(dt.getUTCDate() + direction);
  }
  return dt.toISOString().slice(0, 10);
}

export function isShortfallRow(row: ReportRow): boolean {
  return row.trips_expected > 0 && row.trips_completed < row.trips_expected;
}

export function filterReportRows(
  rows: ReportRow[],
  shortfallsOnly: boolean,
  searchQuery: string,
): ReportRow[] {
  const q = searchQuery.trim().toUpperCase();
  return rows.filter((row) => {
    if (shortfallsOnly && !isShortfallRow(row)) {
      return false;
    }
    if (!q) return true;
    return (
      row.vehicle_number.toUpperCase().includes(q) ||
      row.start_location.toUpperCase().includes(q) ||
      row.end_location.toUpperCase().includes(q)
    );
  });
}

export interface FormattedReportDisplay {
  vehicleNumber: string;
  routeLabel: string;
  tripsLabel: string;
  distanceLabel: string;
  overrideBadge: string | null;
  isShortfall: boolean;
}

export function formatReportRowDisplay(row: ReportRow): FormattedReportDisplay {
  return {
    vehicleNumber: row.vehicle_number,
    routeLabel: `${row.start_location} -> ${row.end_location}`,
    tripsLabel: `${row.trips_completed} / ${row.trips_expected} (${row.completion_pct.toFixed(1)}%)`,
    distanceLabel: `${row.distance_travelled_km.toFixed(2)} km`,
    overrideBadge:
      row.manual_override_count > 0 ? `+${row.manual_override_count} Manual` : null,
    isShortfall: isShortfallRow(row),
  };
}
