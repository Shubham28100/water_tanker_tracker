# Production VPS Deployment Guide (Ubuntu 24.04 LTS)

This guide deploys the 500-vehicle Water Tanker Tracker stack (`db`, `traccar`, `backend-api`, `backend-worker`, `caddy` automatic HTTPS) on a single Ubuntu 24.04 VPS.

## 1. Server Prerequisites (Ubuntu 24.04)
1. Provision an Ubuntu 24.04 LTS VPS (recommended minimum for 500 tankers: 4 vCPU, 8 GB RAM, 80 GB NVMe SSD) and point your DNS `A` record (e.g., `tracker.yourdomain.com`) to the VPS public IP.
2. Install Docker Engine & Docker Compose plugin:
   ```bash
   sudo apt-get update && sudo apt-get install -y ca-certificates curl gnupg ufw rclone
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker "$USER"
   newgrp docker
   ```

## 2. UFW Firewall Configuration
Keep PostgreSQL port `5432` and backend port `8000` **strictly closed** to the public internet. Allow only SSH, HTTP/HTTPS (Caddy), and GPS tracker ingestion ports:
```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp     # SSH
sudo ufw allow 80/tcp     # ACME HTTP challenge & redirect to HTTPS
sudo ufw allow 443/tcp    # HTTPS (FastAPI /api/* + Traccar UI)
sudo ufw allow 5055/tcp   # OsmAnd HTTP protocol
# Open only the hardware tracker protocols your devices actually use:
sudo ufw allow 5001/tcp   # GPS103
sudo ufw allow 5023/tcp   # GT06
sudo ufw allow 5027/tcp   # Teltonika
sudo ufw enable
sudo ufw status verbose
```

## 3. Configure Production Environment (`.env`)
1. Clone the repository and copy `.env.example` to `.env`:
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
2. Edit `.env` with strong generated secrets:
   - `APP_DOMAIN=tracker.yourdomain.com`
   - `POSTGRES_PASSWORD=<32-char random password>`
   - `JWT_SECRET_KEY=<64-char random hex secret>`
   - `ADMIN_PASSWORD=<strong operator password>`
   - `CORS_ORIGINS=https://tracker.yourdomain.com`
   - `FLEET_TIMEZONE=Asia/Kolkata`

## 4. Build, Migrate & Launch Stack
```bash
docker compose --env-file .env -f infra/prod/docker-compose.prod.yml build
docker compose --env-file .env -f infra/prod/docker-compose.prod.yml up -d db traccar
# Wait until db is healthy, then run Alembic migrations:
docker compose --env-file .env -f infra/prod/docker-compose.prod.yml run --rm backend-api \
  alembic -c backend/alembic.ini upgrade head
# Start API, IST scheduler/worker, and Caddy HTTPS reverse proxy:
docker compose --env-file .env -f infra/prod/docker-compose.prod.yml up -d
```
Verify health:
```bash
curl -fsS https://tracker.yourdomain.com/health
docker compose --env-file .env -f infra/prod/docker-compose.prod.yml ps
```

## 5. Automated Daily Off-Server Backups (`cron`)
Schedule `scripts/backup_db.sh` daily at 01:00 IST (`19:30 UTC`) after the `00:15 IST` report archive finishes:
```bash
chmod +x /opt/water-tanker-tracker/scripts/backup_db.sh
crontab -e
```
Add:
```cron
CRON_TZ=Asia/Kolkata
0 1 * * * /opt/water-tanker-tracker/scripts/backup_db.sh >> /var/log/wtt_backup.log 2>&1
```
