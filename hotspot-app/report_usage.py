#!/usr/bin/env python3
"""Read-only usage report for TimedWifi (hotspot.db + dnsmasq.leases).

Run this BEFORE starting ./run.sh on a laptop after an event, since
session_manager.purge_mock_clients() may purge synthetic fallback MAC rows
on startup.

Examples:
    python3 hotspot-app/report_usage.py
    python3 hotspot-app/report_usage.py --date 2026-12-05
    python3 hotspot-app/report_usage.py --date 2026-12-05 --save
    python3 hotspot-app/report_usage.py --all --output report.md
"""

import argparse
import datetime
import socket
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_DB = Path(__file__).resolve().parent / "data" / "hotspot.db"
DEFAULT_LEASES = Path("/var/lib/misc/dnsmasq.leases")


def local_tz() -> datetime.tzinfo:
    return datetime.datetime.now().astimezone().tzinfo or datetime.timezone.utc


def read_leases(leases_path: Path, lease_hours: int, tz: datetime.tzinfo) -> Dict[str, Dict[str, Any]]:
    leases: Dict[str, Dict[str, Any]] = {}
    if not leases_path.exists():
        return leases
    lease_delta = datetime.timedelta(hours=lease_hours)
    with leases_path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.strip().split()
            if len(parts) < 4:
                continue
            try:
                exp_ts = int(parts[0])
            except ValueError:
                continue
            mac = parts[1].upper()
            ip = parts[2]
            hostname = parts[3]
            exp_dt = datetime.datetime.fromtimestamp(exp_ts, tz)
            granted_est = exp_dt - lease_delta
            leases[ip] = {
                "ip": ip,
                "mac": mac,
                "hostname": hostname,
                "expires_dt": exp_dt,
                "granted_est": granted_est,
            }
    return leases


def read_db_clients(db_path: Path, tz: datetime.tzinfo) -> List[Dict[str, Any]]:
    if not db_path.exists():
        return []
    uri = f"file:{db_path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT ip, mac, hostname, first_seen, session_start, session_expires, status, always_on
            FROM clients
            ORDER BY first_seen ASC
            """
        ).fetchall()
    finally:
        conn.close()

    clients: List[Dict[str, Any]] = []
    for r in rows:
        fs = r["first_seen"] or 0.0
        ss = r["session_start"] or 0.0
        se = r["session_expires"] or 0.0
        clients.append(
            {
                "ip": r["ip"],
                "mac": (r["mac"] or "").upper(),
                "hostname": r["hostname"] or "",
                "first_seen": fs,
                "first_seen_dt": datetime.datetime.fromtimestamp(fs, tz) if fs > 0 else None,
                "session_start": ss,
                "session_start_dt": datetime.datetime.fromtimestamp(ss, tz) if ss > 0 else None,
                "session_expires": se,
                "session_expires_dt": datetime.datetime.fromtimestamp(se, tz) if se > 0 else None,
                "status": r["status"] or "unknown",
                "always_on": bool(r["always_on"]),
            }
        )
    return clients


def fmt_dt(dt: Optional[datetime.datetime], include_date: bool = False) -> str:
    if not dt:
        return "-"
    return dt.strftime("%Y-%m-%d %H:%M:%S" if include_date else "%H:%M:%S")


def build_report(
    target_date: Optional[datetime.date],
    db_path: Path,
    leases_path: Path,
    lease_hours: int,
) -> str:
    tz = local_tz()
    now = datetime.datetime.now(tz)
    host = socket.gethostname()

    leases = read_leases(leases_path, lease_hours, tz)
    clients = read_db_clients(db_path, tz)

    if target_date is not None:
        filtered_leases = {
            ip: info
            for ip, info in leases.items()
            if info["granted_est"].date() == target_date
        }
        filtered_clients = [
            c
            for c in clients
            if (c["first_seen_dt"] and c["first_seen_dt"].date() == target_date)
            or (c["session_start_dt"] and c["session_start_dt"].date() == target_date)
        ]
        scope_label = target_date.isoformat()
        include_date = False
    else:
        filtered_leases = leases
        filtered_clients = clients
        scope_label = "All Dates"
        include_date = True

    auth_clients = [
        c
        for c in filtered_clients
        if c["session_start_dt"] is not None
        and (target_date is None or c["session_start_dt"].date() == target_date)
    ]
    reauth_clients = [
        c
        for c in auth_clients
        if c["first_seen"] > 0 and (c["session_start"] - c["first_seen"]) > 60
    ]
    active_clients = [c for c in auth_clients if c["status"] == "active"]
    whitelisted_clients = [c for c in filtered_clients if c["always_on"] or c["status"] == "whitelisted"]

    auth_ips = {c["ip"] for c in auth_clients}
    lease_only = [
        info for ip, info in sorted(filtered_leases.items(), key=lambda kv: kv[1]["granted_est"])
        if ip not in auth_ips
    ]

    unique_lease_macs = {info["mac"] for info in filtered_leases.values()}

    lines: List[str] = []
    lines.append(f"# TimedWifi Usage Report — {scope_label}")
    lines.append("")
    lines.append(f"- **Laptop Hostname:** `{host}`")
    lines.append(f"- **Generated:** {now.strftime('%Y-%m-%d %H:%M:%S %Z')}")
    lines.append(f"- **Database:** `{db_path}` ({'found' if db_path.exists() else 'missing'})")
    lines.append(f"- **DHCP Leases:** `{leases_path}` ({'found' if leases_path.exists() else 'missing'})")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(f"- **Unique devices with DHCP leases (joined Wi-Fi):** {len(unique_lease_macs)}")
    lines.append(f"- **Unique devices authenticated via PIN portal:** {len(auth_clients)}")
    lines.append(f"  - Currently active: {len(active_clients)}")
    lines.append(f"  - Expired: {sum(1 for c in auth_clients if c['status'] == 'expired')}")
    lines.append(f"  - Whitelisted / Always-On: {len(whitelisted_clients)}")
    lines.append(f"  - Re-authenticated for an additional session: {len(reauth_clients)}")
    lines.append(f"- **Joined Wi-Fi without authenticating via portal:** {len(lease_only)}")

    if filtered_leases:
        earliest = min(i["granted_est"] for i in filtered_leases.values())
        latest = max(i["granted_est"] for i in filtered_leases.values())
        lines.append(
            f"- **DHCP activity window (estimated from {lease_hours}h lease):** "
            f"{fmt_dt(earliest, include_date)} – {fmt_dt(latest, include_date)}"
        )

    lines.append("")
    lines.append("## Authenticated Portal Clients")
    lines.append("")
    if auth_clients:
        lines.append("| # | IP | Lease MAC | Device Name | First Seen | Last Auth | Status |")
        lines.append("|---|----|-----------|-------------|------------|-----------|--------|")
        for idx, c in enumerate(auth_clients, 1):
            lease = leases.get(c["ip"])
            real_mac = lease["mac"] if lease else c["mac"]
            lease_host = lease["hostname"] if lease and lease["hostname"] != "*" else ""
            display_name = lease_host or c["hostname"] or "-"
            lines.append(
                f"| {idx} | `{c['ip']}` | `{real_mac}` | {display_name} | "
                f"{fmt_dt(c['first_seen_dt'], include_date)} | "
                f"{fmt_dt(c['session_start_dt'], include_date)} | {c['status']} |"
            )
    else:
        lines.append("_No authenticated portal clients found for this period._")

    lines.append("")
    lines.append("## Wi-Fi Connected Only (No PIN Auth)")
    lines.append("")
    if lease_only:
        lines.append("| # | IP | MAC | Device Name | Est. Lease Time |")
        lines.append("|---|----|-----|-------------|-----------------|")
        for idx, info in enumerate(lease_only, 1):
            name = info["hostname"] if info["hostname"] != "*" else "-"
            lines.append(
                f"| {idx} | `{info['ip']}` | `{info['mac']}` | {name} | "
                f"{fmt_dt(info['granted_est'], include_date)} |"
            )
    else:
        lines.append("_None._")

    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a read-only TimedWifi usage report.")
    parser.add_argument(
        "--date",
        help="Target date in YYYY-MM-DD format (default: today's local date).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Include all dates found in hotspot.db and dnsmasq.leases.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
        help=f"Path to hotspot.db (default: {DEFAULT_DB}).",
    )
    parser.add_argument(
        "--leases",
        type=Path,
        default=DEFAULT_LEASES,
        help=f"Path to dnsmasq.leases (default: {DEFAULT_LEASES}).",
    )
    parser.add_argument(
        "--lease-hours",
        type=int,
        default=12,
        help="DHCP lease duration in hours used to estimate lease grant times (default: 12).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the Markdown report to this file path.",
    )
    parser.add_argument(
        "--save",
        action="store_true",
        help="Auto-save report to hotspot-app/data/usage_<date>_<hostname>.md.",
    )
    args = parser.parse_args()

    if args.all:
        target_date = None
    elif args.date:
        target_date = datetime.date.fromisoformat(args.date)
    else:
        target_date = datetime.datetime.now(local_tz()).date()

    report = build_report(
        target_date=target_date,
        db_path=args.db,
        leases_path=args.leases,
        lease_hours=args.lease_hours,
    )
    print(report)

    out_path = args.output
    if args.save and out_path is None:
        date_slug = target_date.isoformat() if target_date else "all"
        host_slug = socket.gethostname()
        out_path = Path(__file__).resolve().parent / "data" / f"usage_{date_slug}_{host_slug}.md"

    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
        print(f"Saved report to: {out_path}")


if __name__ == "__main__":
    main()
