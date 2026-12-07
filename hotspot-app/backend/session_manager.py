import asyncio
import datetime
import random
import socket
import time
import logging
from typing import Dict, Any, List, Optional
from .config import get_db_connection, get_settings, update_settings
from .network_driver import network_driver

logger = logging.getLogger("hotspot.session")


class SessionManager:
    DEMO_CLIENT_MACS = (
        "A4:83:E7:2B:91:04",
        "DC:A6:32:8F:11:C2",
        "70:85:C2:51:44:9A",
        "88:66:5A:12:34:56",
    )

    def __init__(self):
        self.current_pin: str = self._generate_pin()
        self.pin_generated_at: float = time.time()
        self.previous_pin: Optional[str] = None
        self.previous_pin_valid_until: float = 0.0
        self._task: Optional[asyncio.Task] = None

    def _generate_pin(self) -> str:
        return f"{random.randint(1000, 9999)}"

    def rotate_pin_now(self, grace_seconds: int = 0) -> str:
        if grace_seconds > 0 and self.current_pin:
            self.previous_pin = self.current_pin
            self.previous_pin_valid_until = time.time() + grace_seconds
        else:
            self.previous_pin = None
            self.previous_pin_valid_until = 0.0

        new_pin = self._generate_pin()
        while new_pin == self.current_pin:
            new_pin = self._generate_pin()

        self.current_pin = new_pin
        self.pin_generated_at = time.time()
        logger.info("Rotated access PIN to: %s (grace=%ds)", self.current_pin, grace_seconds)
        return self.current_pin

    def get_pin_info(self) -> Dict[str, Any]:
        settings = get_settings()
        interval_sec = max(60, int(settings.get("pin_rotation_minutes", 10)) * 60)
        now = time.time()
        elapsed = now - self.pin_generated_at
        if elapsed >= interval_sec:
            self.rotate_pin_now(grace_seconds=60)
            elapsed = 0
        remaining = max(0, int(interval_sec - elapsed))
        return {
            "pin": self.current_pin,
            "remaining_seconds": remaining,
            "total_seconds": interval_sec,
            "rotation_minutes": int(settings.get("pin_rotation_minutes", 10)),
            "ssid": settings.get("ssid", "School_Event_Pay"),
            "wpa_passphrase": settings.get("wpa_passphrase", ""),
            "school_name": settings.get("school_name", "Event Fast-Pay Wireless"),
            "primary_color": settings.get("primary_color", "#580f1a"),
            "secondary_color": settings.get("secondary_color", "#f2a900"),
            "session_duration_minutes": int(settings.get("session_duration_minutes", 10)),
        }

    def purge_mock_clients(self):
        settings = get_settings()
        conn = get_db_connection()
        cursor = conn.cursor()
        placeholders = ",".join("?" for _ in self.DEMO_CLIENT_MACS)
        rows = cursor.execute(
            f"SELECT ip FROM clients WHERE is_mock = 1 OR mac IN ({placeholders})",
            self.DEMO_CLIENT_MACS,
        ).fetchall()
        for row in rows:
            network_driver.revoke_client(row["ip"], settings)
        cursor.execute(
            f"DELETE FROM clients WHERE is_mock = 1 OR mac IN ({placeholders})",
            self.DEMO_CLIENT_MACS,
        )
        cursor.execute("DELETE FROM auth_events WHERE is_mock = 1")
        conn.commit()
        conn.close()

    def seed_demo_clients_if_empty(self):
        settings = get_settings()
        if not settings.get("mock_network", True):
            self.purge_mock_clients()
            return
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as cnt FROM clients")
        cnt = cursor.fetchone()["cnt"]
        if cnt == 0:
            now = time.time()
            dur = int(settings.get("session_duration_minutes", 10)) * 60
            demo_clients = [
                ("192.168.4.14", "A4:83:E7:2B:91:04", "Sarahs-iPhone", now - 240, now - 180, now - 180 + dur, "active", 0, 1, now - 200, 1),
                ("192.168.4.22", "DC:A6:32:8F:11:C2", "Concession-POS-iPad", now - 1800, now - 1800, now + 86400, "whitelisted", 1, 1, now - 1800, 1),
                ("192.168.4.35", "70:85:C2:51:44:9A", "Pixel-8-Pro", now - 900, now - 850, now - 250, "expired", 0, 1, now - 860, 1),
                ("192.168.4.41", "88:66:5A:12:34:56", "Demo-Guest-Phone", now - 90, 0, 0, "unauthenticated", 0, 1, now - 60, 0),
            ]
            for c in demo_clients:
                cursor.execute("""
                    INSERT OR IGNORE INTO clients
                    (ip, mac, hostname, first_seen, session_start, session_expires, status, always_on, is_mock, portal_opened_at, auth_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, c)
                if c[6] in ("active", "whitelisted"):
                    network_driver.authorize_client(c[0], settings)
            conn.commit()
        conn.close()

    def _lookup_lease(self, client_ip: str, settings: Dict[str, Any]) -> Optional[Dict[str, str]]:
        if settings.get("mock_network", True):
            return None
        for lease in network_driver.read_dhcp_leases(settings):
            if lease["ip"] == client_ip:
                return lease
        return None

    def sync_dhcp_leases(self):
        settings = get_settings()
        if settings.get("mock_network", True):
            return
        leases = network_driver.read_dhcp_leases(settings)
        if not leases:
            return
        now = time.time()
        conn = get_db_connection()
        cursor = conn.cursor()
        for lease in leases:
            ip = lease["ip"]
            mac = lease["mac"]
            hostname = lease["hostname"]
            cursor.execute("SELECT ip, mac, hostname FROM clients WHERE ip = ?", (ip,))
            row = cursor.fetchone()
            if not row:
                cursor.execute("""
                    INSERT INTO clients
                    (ip, mac, hostname, first_seen, session_start, session_expires, status, always_on, is_mock, portal_opened_at, auth_count)
                    VALUES (?, ?, ?, ?, 0, 0, 'unauthenticated', 0, 0, 0, 0)
                """, (ip, mac, hostname, now))
            else:
                next_host = row["hostname"] if (hostname == "Guest-Device" and row["hostname"]) else hostname
                cursor.execute("""
                    UPDATE clients SET mac = ?, hostname = ? WHERE ip = ?
                """, (mac, next_host, ip))
        conn.commit()
        conn.close()

    def record_portal_visit(self, client_ip: str):
        settings = get_settings()
        mock = bool(settings.get("mock_network", True))
        is_mock = 1 if mock else 0
        now = time.time()
        stats_reset_at = float(settings.get("stats_reset_at", 0) or 0)
        lease = self._lookup_lease(client_ip, settings)

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT ip, mac, hostname, portal_opened_at FROM clients WHERE ip = ?", (client_ip,))
        existing = cursor.fetchone()

        if existing:
            prev_opened = float(existing["portal_opened_at"] or 0)
            new_opened = now if (prev_opened <= 0 or (stats_reset_at > 0 and prev_opened < stats_reset_at)) else prev_opened
            mac_val = (lease["mac"] if lease else existing["mac"]) or self._pseudo_mac_for_ip(client_ip)
            host_val = existing["hostname"] or (lease["hostname"] if lease else "") or f"Guest-{client_ip.split('.')[-1]}"
            cursor.execute("""
                UPDATE clients
                SET portal_opened_at = ?, mac = ?, hostname = ?
                WHERE ip = ?
            """, (new_opened, mac_val, host_val, client_ip))
        else:
            mac_val = (lease["mac"] if lease else "") or self._pseudo_mac_for_ip(client_ip)
            host_val = (lease["hostname"] if lease else "") or f"Guest-{client_ip.split('.')[-1]}"
            cursor.execute("""
                INSERT INTO clients
                (ip, mac, hostname, first_seen, session_start, session_expires, status, always_on, is_mock, portal_opened_at, auth_count)
                VALUES (?, ?, ?, ?, 0, 0, 'unauthenticated', 0, ?, ?, 0)
            """, (client_ip, mac_val, host_val, now, is_mock, now))

        conn.commit()
        conn.close()

    def verify_and_authorize_client(self, client_ip: str, pin_submitted: str, hostname: str = "", mac: str = "") -> Dict[str, Any]:
        self.get_pin_info()
        settings = get_settings()
        mock = bool(settings.get("mock_network", True))
        is_mock = 1 if mock else 0
        now = time.time()
        submitted = pin_submitted.strip()

        if submitted == self.current_pin:
            reason = "ok"
        elif self.previous_pin and now <= self.previous_pin_valid_until and submitted == self.previous_pin:
            reason = "grace_pin"
        else:
            lease = self._lookup_lease(client_ip, settings)
            mac_val = mac or (lease["mac"] if lease else "")
            host_val = hostname or (lease["hostname"] if lease else "")
            conn = get_db_connection()
            conn.execute("""
                INSERT INTO auth_events (timestamp, client_ip, mac, hostname, success, reason, is_mock)
                VALUES (?, ?, ?, ?, 0, 'invalid_pin', ?)
            """, (now, client_ip, mac_val, host_val, is_mock))
            conn.commit()
            conn.close()
            return {"success": False, "error": "Invalid Access PIN. Please check the display screen for the current 4-digit code."}

        duration_sec = int(settings.get("session_duration_minutes", 10)) * 60
        expires = now + duration_sec
        stats_reset_at = float(settings.get("stats_reset_at", 0) or 0)
        lease = self._lookup_lease(client_ip, settings)

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM clients WHERE ip = ?", (client_ip,))
        existing = cursor.fetchone()

        if existing:
            mac_val = mac or (lease["mac"] if lease else "") or existing["mac"] or self._pseudo_mac_for_ip(client_ip)
            lease_host = lease["hostname"] if (lease and lease["hostname"] != "Guest-Device") else ""
            host_val = hostname or lease_host or existing["hostname"] or (lease["hostname"] if lease else "") or f"Guest-{client_ip.split('.')[-1]}"
            always_on = existing["always_on"]
            status = "whitelisted" if always_on else "active"
            prev_opened = float(existing["portal_opened_at"] or 0)
            opened_at = now if (prev_opened <= 0 or (stats_reset_at > 0 and prev_opened < stats_reset_at)) else prev_opened
            cursor.execute("""
                UPDATE clients
                SET mac = ?, hostname = ?, session_start = ?, session_expires = ?, status = ?,
                    is_mock = ?, portal_opened_at = ?, auth_count = COALESCE(auth_count, 0) + 1
                WHERE ip = ?
            """, (mac_val, host_val, now, expires, status, is_mock, opened_at, client_ip))
        else:
            mac_val = mac or (lease["mac"] if lease else "") or self._pseudo_mac_for_ip(client_ip)
            host_val = hostname or (lease["hostname"] if lease else "") or f"Guest-{client_ip.split('.')[-1]}"
            cursor.execute("""
                INSERT INTO clients
                (ip, mac, hostname, first_seen, session_start, session_expires, status, always_on, is_mock, portal_opened_at, auth_count)
                VALUES (?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, 1)
            """, (client_ip, mac_val, host_val, now, now, expires, is_mock, now))

        cursor.execute("""
            INSERT INTO auth_events (timestamp, client_ip, mac, hostname, success, reason, is_mock)
            VALUES (?, ?, ?, ?, 1, ?, ?)
        """, (now, client_ip, mac_val, host_val, reason, is_mock))

        conn.commit()
        conn.close()

        # Apply iptables FORWARD rule
        network_driver.authorize_client(client_ip, settings)

        return {
            "success": True,
            "ip": client_ip,
            "duration_minutes": int(settings.get("session_duration_minutes", 10)),
            "remaining_seconds": duration_sec,
            "expires_at": expires,
        }

    def _pseudo_mac_for_ip(self, ip: str) -> str:
        parts = ip.split(".")
        last = int(parts[-1]) if parts and parts[-1].isdigit() else 99
        return f"02:1A:2B:3C:4D:{last:02X}"

    def get_client_status(self, client_ip: str) -> Dict[str, Any]:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM clients WHERE ip = ?", (client_ip,))
        row = cursor.fetchone()
        conn.close()
        now = time.time()
        settings = get_settings()

        if not row:
            return {
                "ip": client_ip,
                "authenticated": False,
                "status": "unauthenticated",
                "remaining_seconds": 0,
                "session_duration_minutes": int(settings.get("session_duration_minutes", 10)),
            }

        always_on = bool(row["always_on"])
        status = row["status"]
        rem = max(0, int(row["session_expires"] - now)) if status == "active" else 0
        if always_on:
            status = "whitelisted"
            rem = 999999

        return {
            "ip": row["ip"],
            "mac": row["mac"],
            "hostname": row["hostname"],
            "authenticated": status in ("active", "whitelisted") and (rem > 0 or always_on),
            "status": status,
            "always_on": always_on,
            "remaining_seconds": rem,
            "session_duration_minutes": int(settings.get("session_duration_minutes", 10)),
        }

    def get_all_clients(self) -> List[Dict[str, Any]]:
        self.sync_dhcp_leases()
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM clients ORDER BY always_on DESC, session_expires DESC, first_seen DESC")
        rows = cursor.fetchall()
        conn.close()

        now = time.time()
        clients = []
        for r in rows:
            always_on = bool(r["always_on"])
            status = r["status"]
            if always_on:
                rem = -1  # Indicates Unlimited / Always-On
                status = "whitelisted"
            elif status == "active":
                rem = max(0, int(r["session_expires"] - now))
            else:
                rem = 0

            clients.append({
                "ip": r["ip"],
                "mac": r["mac"] or "UNKNOWN",
                "hostname": r["hostname"] or "Guest-Device",
                "first_seen": r["first_seen"],
                "session_start": r["session_start"],
                "session_expires": r["session_expires"],
                "remaining_seconds": rem,
                "status": status,
                "always_on": always_on,
            })
        return clients

    def get_authorized_ips(self) -> List[str]:
        conn = get_db_connection()
        cursor = conn.cursor()
        now = time.time()
        cursor.execute("""
            SELECT ip FROM clients
            WHERE always_on = 1 OR (status = 'active' AND session_expires > ?)
        """, (now,))
        ips = [r["ip"] for r in cursor.fetchall()]
        conn.close()
        return ips

    def revoke_client(self, client_ip: str) -> bool:
        settings = get_settings()
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE clients
            SET status = 'expired', always_on = 0, session_expires = 0
            WHERE ip = ?
        """, (client_ip,))
        conn.commit()
        conn.close()
        network_driver.revoke_client(client_ip, settings)
        return True

    def set_whitelist(self, client_ip: str, always_on: bool, hostname: str = "", mac: str = "") -> Dict[str, Any]:
        settings = get_settings()
        now = time.time()
        dur = int(settings.get("session_duration_minutes", 10)) * 60
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM clients WHERE ip = ?", (client_ip,))
        row = cursor.fetchone()

        is_mock = 1 if settings.get("mock_network", True) else 0
        if always_on:
            if row:
                cursor.execute("""
                    UPDATE clients
                    SET always_on = 1, status = 'whitelisted'
                    WHERE ip = ?
                """, (client_ip,))
            else:
                cursor.execute("""
                    INSERT INTO clients
                    (ip, mac, hostname, first_seen, session_start, session_expires, status, always_on, is_mock, portal_opened_at, auth_count)
                    VALUES (?, ?, ?, ?, ?, ?, 'whitelisted', 1, ?, 0, 0)
                """, (client_ip, mac or self._pseudo_mac_for_ip(client_ip), hostname or "Staff-Device", now, now, now + dur, is_mock))
            conn.commit()
            conn.close()
            network_driver.authorize_client(client_ip, settings)
        else:
            # Remove always_on and set to active for standard session window or expired
            if row:
                cursor.execute("""
                    UPDATE clients
                    SET always_on = 0, status = 'expired', session_expires = 0
                    WHERE ip = ?
                """, (client_ip,))
            conn.commit()
            conn.close()
            network_driver.revoke_client(client_ip, settings)

        return self.get_client_status(client_ip)

    def _window_cutoff(self, settings: Dict[str, Any]) -> tuple[float, str]:
        local_now = datetime.datetime.now().astimezone()
        today_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        stats_reset_at = float(settings.get("stats_reset_at", 0) or 0)
        cutoff = max(today_midnight, stats_reset_at)
        if cutoff <= today_midnight:
            return today_midnight, "Today (since 12:00 AM)"
        dt_str = datetime.datetime.fromtimestamp(cutoff).astimezone().strftime("%I:%M %p").lstrip("0")
        return cutoff, f"Session (since {dt_str})"

    def _fetch_window_data(self, settings: Dict[str, Any]) -> tuple[float, str, List[Any], List[Any]]:
        mock = bool(settings.get("mock_network", True))
        cutoff, window_label = self._window_cutoff(settings)
        now = time.time()

        conn = get_db_connection()
        cursor = conn.cursor()
        mock_filter = "" if mock else "AND COALESCE(is_mock, 0) = 0"

        window_clients = cursor.execute(
            f"""
            SELECT * FROM clients
            WHERE (
                first_seen >= ?
                OR session_start >= ?
                OR COALESCE(portal_opened_at, 0) >= ?
                OR (status = 'active' AND session_expires > ?)
                OR always_on = 1
            )
            {mock_filter}
            ORDER BY first_seen ASC
            """,
            (cutoff, cutoff, cutoff, now),
        ).fetchall()

        events = cursor.execute(
            f"""
            SELECT * FROM auth_events
            WHERE timestamp >= ?
            {mock_filter}
            ORDER BY timestamp ASC
            """,
            (cutoff,),
        ).fetchall()
        conn.close()
        return cutoff, window_label, window_clients, events

    def get_usage_stats(self) -> Dict[str, Any]:
        self.sync_dhcp_leases()
        settings = get_settings()
        now = time.time()
        cutoff, window_label, window_clients, events = self._fetch_window_data(settings)

        guest_clients = [c for c in window_clients if not bool(c["always_on"])]
        joined_wifi = len(guest_clients)
        opened_portal = sum(
            1
            for c in guest_clients
            if (float(c["portal_opened_at"] or 0) >= cutoff) or (float(c["session_start"] or 0) >= cutoff)
        )
        authenticated = sum(1 for c in guest_clients if float(c["session_start"] or 0) >= cutoff)
        wifi_only = max(0, joined_wifi - authenticated)
        active_now = sum(
            1
            for c in guest_clients
            if c["status"] == "active" and float(c["session_expires"] or 0) > now
        )
        whitelisted = sum(1 for c in window_clients if bool(c["always_on"]))

        auth_rate_pct = round((authenticated / joined_wifi) * 100, 1) if joined_wifi > 0 else 0.0
        portal_open_rate_pct = round((opened_portal / joined_wifi) * 100, 1) if joined_wifi > 0 else 0.0
        pin_conversion_pct = round((authenticated / opened_portal) * 100, 1) if opened_portal > 0 else 0.0

        event_grants = sum(1 for e in events if int(e["success"] or 0) == 1)
        total_auth_grants = event_grants if event_grants > 0 else authenticated
        reauth_clients = sum(
            1
            for c in guest_clients
            if float(c["session_start"] or 0) >= cutoff
            and (
                int(c["auth_count"] or 0) > 1
                or (float(c["first_seen"] or 0) > 0 and (float(c["session_start"]) - float(c["first_seen"])) > 60)
            )
        )
        failed_pin_attempts = sum(1 for e in events if int(e["success"] or 0) == 0)

        return {
            "window_start": cutoff,
            "window_label": window_label,
            "joined_wifi": joined_wifi,
            "opened_portal": opened_portal,
            "authenticated": authenticated,
            "wifi_only": wifi_only,
            "active_now": active_now,
            "whitelisted": whitelisted,
            "auth_rate_pct": auth_rate_pct,
            "portal_open_rate_pct": portal_open_rate_pct,
            "pin_conversion_pct": pin_conversion_pct,
            "total_auth_grants": total_auth_grants,
            "reauth_clients": reauth_clients,
            "failed_pin_attempts": failed_pin_attempts,
        }

    def reset_usage_stats(self) -> Dict[str, Any]:
        update_settings({"stats_reset_at": time.time()})
        return self.get_usage_stats()

    def build_session_markdown_report(self) -> str:
        self.sync_dhcp_leases()
        settings = get_settings()
        stats = self.get_usage_stats()
        cutoff, window_label, window_clients, _ = self._fetch_window_data(settings)
        tz = datetime.datetime.now().astimezone().tzinfo
        now_dt = datetime.datetime.now(tz)
        host = socket.gethostname()

        def fmt(ts: float) -> str:
            if not ts or ts <= 0:
                return "-"
            return datetime.datetime.fromtimestamp(ts, tz).strftime("%H:%M:%S")

        lines = [
            f"# TimedWifi Session Usage Report — {now_dt.strftime('%Y-%m-%d')}",
            "",
            f"- **Laptop Hostname:** `{host}`",
            f"- **Generated:** {now_dt.strftime('%Y-%m-%d %H:%M:%S %Z')}",
            f"- **Window:** {window_label}",
            f"- **SSID:** `{settings.get('ssid', '')}`",
            "",
            "## Summary",
            "",
            f"- **Guests Joined Wi-Fi:** {stats['joined_wifi']}",
            f"- **Opened Captive Portal:** {stats['opened_portal']} ({stats['portal_open_rate_pct']}% of Wi-Fi)",
            f"- **PIN Authenticated:** {stats['authenticated']} ({stats['auth_rate_pct']}% auth rate, {stats['pin_conversion_pct']}% portal conversion)",
            f"- **Joined Wi-Fi Only (No PIN Auth):** {stats['wifi_only']}",
            f"- **Currently Active:** {stats['active_now']}",
            f"- **Whitelisted / Staff Devices:** {stats['whitelisted']}",
            f"- **Total Auth Grants:** {stats['total_auth_grants']}",
            f"- **Re-authenticated Guests:** {stats['reauth_clients']}",
            f"- **Failed PIN Attempts:** {stats['failed_pin_attempts']}",
            "",
            "## Devices in Window",
            "",
        ]
        if window_clients:
            lines.append("| # | IP | MAC | Device Name | First Seen | Portal Opened | Last Auth | Status |")
            lines.append("|---|----|-----|-------------|------------|---------------|-----------|--------|")
            for idx, c in enumerate(window_clients, 1):
                lines.append(
                    f"| {idx} | `{c['ip']}` | `{c['mac'] or '-'}` | {c['hostname'] or '-'} | "
                    f"{fmt(float(c['first_seen'] or 0))} | {fmt(float(c['portal_opened_at'] or 0))} | "
                    f"{fmt(float(c['session_start'] or 0))} | {c['status'] or 'unknown'} |"
                )
        else:
            lines.append("_No devices recorded in this session window._")
        lines.append("")
        return "\n".join(lines)

    async def enforcement_loop(self):
        logger.info("Started 5-second background session & PIN enforcement loop")
        while True:
            try:
                settings = get_settings()
                now = time.time()

                # 0. Sync live DHCP leases into DB so Wi-Fi-only connections appear promptly
                if not settings.get("mock_network", True):
                    self.sync_dhcp_leases()

                # 1. Check PIN rotation (keep 60s grace period for automatic rotations)
                interval_sec = max(60, int(settings.get("pin_rotation_minutes", 10)) * 60)
                if now - self.pin_generated_at >= interval_sec:
                    self.rotate_pin_now(grace_seconds=60)

                # 2. Check active sessions for expiration
                conn = get_db_connection()
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT ip, session_expires FROM clients
                    WHERE status = 'active' AND always_on = 0
                """)
                active_rows = cursor.fetchall()
                for row in active_rows:
                    if now > row["session_expires"]:
                        client_ip = row["ip"]
                        logger.info("Session expired for client %s; removing iptables FORWARD rule", client_ip)
                        network_driver.revoke_client(client_ip, settings)
                        cursor.execute("""
                            UPDATE clients SET status = 'expired' WHERE ip = ?
                        """, (client_ip,))
                conn.commit()
                conn.close()
            except Exception as exc:
                logger.exception("Error in enforcement_loop: %s", exc)

            await asyncio.sleep(5)

    def start_background_loop(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.enforcement_loop())


session_manager = SessionManager()
