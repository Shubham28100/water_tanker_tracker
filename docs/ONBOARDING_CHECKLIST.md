# Weekly Fleet Onboarding SOP (50–100 Tankers / Batch)

Standard operating procedure to onboard weekly batches of water tankers safely up to 500+ active vehicles.

## Pre-Onboarding Checklist (Day Before Batch)
- [ ] **Verify geofences exist** in `Geofences` mobile tab (or `GET /api/geofences`) for every fill station (`START`, 150m) and village drop-off (`END`, 200m) referenced by the batch.
- [ ] **Prepare CSV/XLSX sheet** with exact columns:
  `vehicle_number,imei,capacity_liters,start_location_name,end_location_name,expected_trips_per_day,effective_from`
- [ ] **Confirm hardware tracker setup**:
  - SIM card active with data plan & APN configured
  - Tracker pointed to `<VPS_PUBLIC_IP>` on assigned Traccar port (`5055` OsmAnd, `5023` GT06, or `5027` Teltonika)
  - Tracker reporting interval set to `30s` moving / `300s` stationary

## Onboarding Execution (Day 1)
1. **Dry-run validation first:**
   ```bash
   python scripts/import_fleet.py batch_week_N.csv --dry-run
   ```
   Resolve any rejected rows listed in the generated error CSV (duplicate registration, duplicate IMEI, invalid integer/date, or missing geofence name).
2. **Execute live import (API sync so Traccar registers devices immediately without restart):**
   ```bash
   python scripts/import_fleet.py batch_week_N.csv --traccar-sync api
   ```
   *(Or upload directly via the authenticated API endpoint `POST /api/vehicles/bulk-upload`.)*
3. **Verify vehicles appear on Live Map:**
   Open the Mobile App -> **Live Map**, confirm new tankers transition from `OFFLINE` (Red) to `IDLE` (Amber) or `MOVING` (Green) within 5 minutes of powering trackers on.

## Post-Onboarding Verification (24 Hours Later)
1. **Check Daily Report in Mobile App (`Reports` tab):**
   Filter `Shortfalls Only` to spot zero-trip tankers early (check power wiring, ignition wire sensing, or geofence radius if a tanker drove right outside a polygon).
2. **Run Pilot Reconciliation (First Batch):**
   Export Daily CSV and compare against supervisor logbooks using:
   ```bash
   python scripts/reconcile_pilot.py system_daily.csv supervisor_logbook.csv
   ```
   Target `>= 95%` trip match before onboarding the next 50–100 tanker wave.
