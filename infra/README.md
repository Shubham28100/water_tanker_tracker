# Infrastructure (`infra/`)

Local Docker Compose stack for GPS ingestion (**Traccar 6.18**) and spatial/time-series storage (**PostgreSQL 16 + TimescaleDB + PostGIS**).

## Quick Start

Run from the repository root (`d:\projects\wtt`):

```powershell
docker compose --env-file .env -f infra/docker-compose.yml up -d
docker compose --env-file .env -f infra/docker-compose.yml ps
```

- Traccar Web UI & REST API: `http://localhost:8082`
- OsmAnd GPS Ingestion Port: `5055`
- PostgreSQL: `localhost:5432` (database `water_tanker_tracker`)

---

## Testing with a Real Phone (Traccar Client Android / iOS)

You can stream live GPS coordinates from a smartphone into this local Traccar server using the free **Traccar Client** app (OsmAnd protocol on port `5055`).

### 1. Find Your PC's Local LAN IP
Both your phone and your PC must be on the **same Wi-Fi / LAN** network.

On Windows PowerShell, run:
```powershell
ipconfig
```
Note the **IPv4 Address** of your active Wi-Fi or Ethernet adapter (for example, `192.168.1.42`). Do **not** use `localhost` or `127.0.0.1` on the phone.

### 2. Allow Port `5055` Through Windows Firewall
If your phone pings time out, allow inbound TCP traffic on port `5055` for your Private network (run PowerShell as Administrator):
```powershell
New-NetFirewallRule -DisplayName "Traccar OsmAnd 5055" -Direction Inbound -Protocol TCP -LocalPort 5055 -Action Allow -Profile Private
```

### 3. Register the Phone in Traccar Web UI
Because `database.ignoreUnknown` defaults to `true`, Traccar discards pings from unregistered device IDs.
1. Open `http://localhost:8082` in your browser and sign in.
2. Click **+** (Add Device).
3. Enter a **Name** (e.g., `Phone Test Tanker`) and copy the **Device identifier** shown in your phone's Traccar Client app into the **Identifier** field (e.g., `PHONE_TANKER_01`).
4. Save the device.

### 4. Configure the Traccar Client Mobile App
Install **Traccar Client** from Google Play Store or Apple App Store, then set:
- **Device identifier:** Exact same Identifier you registered in step 3 (e.g., `PHONE_TANKER_01`).
- **Server URL:** `http://<YOUR_PC_LAN_IP>:5055` (e.g., `http://192.168.1.42:5055`).
- **Location accuracy:** `High` (for testing).
- **Frequency:** `10` or `30` seconds (how often pings are sent).
- **Service status:** Toggle **ON**.

### 5. Verify Pings Arrived
Check the **Status** panel in Traccar Client (you should see successful location updates without connection errors), check the Traccar Web UI map at `http://localhost:8082`, or query PostgreSQL directly:
```powershell
docker compose --env-file .env -f infra/docker-compose.yml exec db psql -U tanker_app -d water_tanker_tracker -c "SELECT p.id, d.uniqueid, p.devicetime, p.latitude, p.longitude, p.speed, p.attributes FROM tc_positions p JOIN tc_devices d ON d.id = p.deviceid ORDER BY p.id DESC LIMIT 10;"
```
