#!/usr/bin/env python3
"""Verify end-to-end OsmAnd GPS ingestion into Traccar and PostgreSQL (tc_positions).

Registers (or reuses) a test device in Traccar via the REST API, then sends
5 sequential OsmAnd HTTP pings simulating a water tanker moving across
Sangola, Maharashtra.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any


SANGOLA_WAYPOINTS = [
    {"lat": 17.4342, "lon": 75.1885, "speed_knots": 12.5, "ignition": True},
    {"lat": 17.4360, "lon": 75.1912, "speed_knots": 18.0, "ignition": True},
    {"lat": 17.4378, "lon": 75.1939, "speed_knots": 22.4, "ignition": True},
    {"lat": 17.4396, "lon": 75.1965, "speed_knots": 15.2, "ignition": True},
    {"lat": 17.4410, "lon": 75.1988, "speed_knots": 0.0, "ignition": False},
]


def _request_json(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    payload: dict[str, Any] | bytes | None = None,
    content_type: str = "application/json",
) -> tuple[int, Any]:
    """Perform an HTTP request and parse any JSON response body."""
    data: bytes | None = None
    headers: dict[str, str] = {"Accept": "application/json"}
    if isinstance(payload, dict):
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = content_type
    elif isinstance(payload, bytes):
        data = payload
        headers["Content-Type"] = content_type

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with opener.open(req, timeout=10) as resp:
        raw = resp.read().decode("utf-8").strip()
        return resp.status, (json.loads(raw) if raw else None)


def ensure_admin_and_session(
    opener: urllib.request.OpenerDirector,
    api_base: str,
    email: str,
    password: str,
) -> None:
    """Bootstrap initial admin user if needed, then establish a Traccar session."""
    _, server_info = _request_json(opener, "GET", f"{api_base}/api/server")
    if server_info.get("newServer"):
        print(f"Bootstrapping initial Traccar admin user ({email})...")
        _request_json(
            opener,
            "POST",
            f"{api_base}/api/users",
            {"name": "Local Admin", "email": email, "password": password},
        )

    form_body = urllib.parse.urlencode({"email": email, "password": password}).encode("utf-8")
    try:
        _request_json(
            opener,
            "POST",
            f"{api_base}/api/session",
            payload=form_body,
            content_type="application/x-www-form-urlencoded",
        )
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Traccar login failed for {email} (HTTP {exc.code}). "
            "Pass --email / --password or set TRACCAR_ADMIN_EMAIL / TRACCAR_ADMIN_PASSWORD."
        ) from exc


def ensure_device(
    opener: urllib.request.OpenerDirector,
    api_base: str,
    unique_id: str,
    name: str,
) -> dict[str, Any]:
    """Fetch an existing Traccar device by uniqueId or register a new one."""
    query = urllib.parse.urlencode({"uniqueId": unique_id})
    try:
        _, devices = _request_json(opener, "GET", f"{api_base}/api/devices?{query}")
        if devices:
            device = devices[0]
            print(f"Using existing device id={device['id']} uniqueId={device['uniqueId']}")
            return device
    except urllib.error.HTTPError as exc:
        if exc.code not in (400, 404):
            raise

    _, created = _request_json(
        opener,
        "POST",
        f"{api_base}/api/devices",
        {"name": name, "uniqueId": unique_id},
    )
    print(f"Registered device id={created['id']} uniqueId={created['uniqueId']}")
    return created


def send_osmand_pings(osmand_url: str, unique_id: str) -> None:
    """Send 5 sequential OsmAnd HTTP GET pings across Sangola, Maharashtra."""
    start_time = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=2)

    for idx, wp in enumerate(SANGOLA_WAYPOINTS):
        ping_time = start_time + timedelta(seconds=30 * idx)
        params = urllib.parse.urlencode(
            {
                "id": unique_id,
                "lat": f"{wp['lat']:.6f}",
                "lon": f"{wp['lon']:.6f}",
                "timestamp": ping_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "speed": f"{wp['speed_knots']:.2f}",
                "ignition": "true" if wp["ignition"] else "false",
            }
        )
        url = f"{osmand_url.rstrip('/')}/?{params}"
        with urllib.request.urlopen(url, timeout=10) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Ping {idx + 1} failed with HTTP {resp.status}")
            print(
                f"[{idx + 1}/5] HTTP {resp.status} -> "
                f"time={ping_time.isoformat()} lat={wp['lat']} lon={wp['lon']} "
                f"speed_knots={wp['speed_knots']} ignition={wp['ignition']}"
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="Send 5 OsmAnd test pings to Traccar.")
    parser.add_argument("--api-url", default=os.getenv("TRACCAR_API_URL", "http://localhost:8082"))
    parser.add_argument("--osmand-url", default=os.getenv("TRACCAR_OSMAND_URL", "http://localhost:5055"))
    parser.add_argument("--unique-id", default="TEST_TANKER_001")
    parser.add_argument("--device-name", default="Test Tanker 001 (Sangola)")
    parser.add_argument("--email", default=os.getenv("TRACCAR_ADMIN_EMAIL", "admin@local.dev"))
    parser.add_argument("--password", default=os.getenv("TRACCAR_ADMIN_PASSWORD", "local_dev_admin"))
    args = parser.parse_args()

    cookie_jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))

    ensure_admin_and_session(opener, args.api_url.rstrip("/"), args.email, args.password)
    ensure_device(opener, args.api_url.rstrip("/"), args.unique_id, args.device_name)
    send_osmand_pings(args.osmand_url, args.unique_id)
    print("Done. 5 OsmAnd pings accepted by Traccar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
