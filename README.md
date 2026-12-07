# Timed Hotspot Controller (`TimedWifi`)

A full-stack local web application (**Python FastAPI** backend + **Vanilla JS/HTML/CSS** frontend) for Ubuntu Linux that manages a temporary, timed guest payment Wi-Fi hotspot so event attendees can complete mobile transactions (Venmo, Cash App, Apple Pay, PayPal) with minimal bandwidth abuse.

---

## Core Network Topologies

Configurable live via the `/admin` dashboard without changing code:

| Mode | Description | WAN (Upstream) | LAN / Hotspot | `hostapd` | `dnsmasq` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Mode A** | **All-in-One Internal AP:** Laptop built-in Wi-Fi (`wlp82s0`/`wlan0`) broadcasts the hotspot; wired or USB Ethernet (`enx*`/`eth0`) provides upstream internet. | `enx*` / `eth0` | `wlp*` / `wlan0` | Enabled (`/tmp/hostapd.conf`) | Enabled (`/tmp/dnsmasq_hotspot.conf`) |
| **Mode B** | **Wi-Fi WAN + External Router AP:** Laptop joins venue Wi-Fi for internet; USB Ethernet (`enx*`/`eth0`) connects to an external router in AP bridge mode. | `wlp*` / `wlan0` | `enx*` / `eth0` | Disabled | Enabled on LAN |
| **Mode C** | **Ethernet WAN + External Router AP:** Built-in Ethernet provides internet; USB Ethernet connects to an external router in AP bridge mode. | `eth0` / `enp*` | `enx*` / `eth1` | Disabled | Enabled on LAN |
| **Mode D** | **Dual Wi-Fi:** Built-in Wi-Fi (`wlp*`/`wlan0`) stays on venue Wi-Fi as WAN; USB Wi-Fi adapter (`wlx*`/`wlan1`) runs `hostapd` in AP mode for guests. | `wlp*` / `wlan0` | `wlx*` / `wlan1` | Enabled (`/tmp/hostapd.conf`) | Enabled (`/tmp/dnsmasq_hotspot.conf`) |

---

## Complete Laptop Setup Guide (Single or Multi-Laptop Event Deployment)

Follow these steps to provision a fresh Ubuntu 24.04+ laptop from scratch in under 5 minutes.

### Step 1: Install Ubuntu System Packages

```bash
sudo apt update
sudo apt install -y git python3 python3-pip python3-venv dnsmasq-base hostapd iptables iw net-tools qrencode

# Ensure any default system-wide hostapd/dnsmasq services are stopped & disabled
# so the TimedWifi controller can manage them dynamically:
sudo systemctl stop hostapd dnsmasq 2>/dev/null || true
sudo systemctl disable hostapd dnsmasq 2>/dev/null || true
```

### Step 2: Configure Passwordless `sudo` for Network Tools

Create `/etc/sudoers.d/hotspot-manager`:

```bash
sudo visudo -f /etc/sudoers.d/hotspot-manager
```

Add this single line (replace `<username>` with the Ubuntu account username on that laptop, e.g., `ryan`):

```text
<username> ALL=(ALL) NOPASSWD: /usr/sbin/iptables, /sbin/iptables, /usr/sbin/hostapd, /usr/sbin/dnsmasq, /bin/systemctl, /usr/bin/systemctl, /usr/bin/pkill, /usr/sbin/ip, /sbin/ip, /usr/sbin/sysctl, /sbin/sysctl, /usr/sbin/tc
```

### Step 3: Clone the Repository & Launch

```bash
git clone https://github.com/rvannos/TimedWifi.git
cd TimedWifi/hotspot-app
chmod +x run.sh

# Launch the controller (creates .venv and installs requirements automatically):
./run.sh
```

> **Note on Screen Sleep / Power Saving:**
> `run.sh` automatically wraps the server in `systemd-inhibit --what=idle:sleep:handle-lid-switch`, and the `/display` page uses the browser **Screen Wake Lock API** silently in the background so the laptop display will never dim or lock while showing the QR code and PIN.

---

## Event-Day Quick Checklist (Start to Finish)

1. **Pre-Event Prep (Before Doors Open):**
   - Pull latest code (`git pull`) on each laptop.
   - Ensure system-wide `hostapd`/`dnsmasq` are stopped (`sudo systemctl stop hostapd dnsmasq 2>/dev/null || true`).
   - Start the controller: `cd hotspot-app && ./run.sh`.
2. **Configure in `/admin` (`http://localhost:8000/admin`):**
   - **Panel 1:** Select the hardware Topology Mode (`Mode A`, `Mode B`, `Mode C`, or `Mode D`) and verify the WAN and LAN interfaces.
   - **Panel 1:** Uncheck **Dry-Run Mock Mode** for live enforcement.
   - **Panel 2:** Set the **Event Header Title**, **Wi-Fi SSID Name**, and **Wi-Fi Channel** (`Ch 1`, `Ch 6`, or `Ch 11`). *(If running 2+ laptops, give each laptop a distinct SSID and non-overlapping channel!)*
   - **Panel 2:** Set **Guest Session Duration** (e.g., `5–10` min) and **PIN Rotation Interval** (e.g., `5–10` min).
   - Click **💾 Save Configuration**, then click **↻ Restart Services** so `dnsmasq`, `hostapd`, and `iptables` reload with the saved settings.
3. **Pre-Doors Verification:**
   - Confirm the top daemon status pills (`DNS/DHCP`, `Hostapd` if Mode A/D, `NAT`) are green and mode shows `LIVE IPTABLES`.
   - Test once with your own phone: scan the QR code on `/display`, confirm the splash page pops up, enter the 4-digit PIN (auto-submits), and verify internet access.
   - Click **↺ Reset Session Stats** in `/admin` so test activity is excluded and event KPIs start clean at `0`.
   - Open `http://localhost:8000/display` and click **⛶ Fullscreen** (`F11`).
4. **Post-Event Wrap-Up:**
   - In `/admin`, click **⬇ Download Report** to save a Markdown summary of the session, and optionally run `python3 hotspot-app/report_usage.py --save` from the terminal.
   - Click **⏹ Stop Hotspot** in `/admin` (or press `Ctrl+C` in the terminal—shutdown automatically stops `dnsmasq`/`hostapd`, clears `iptables`, and runs `nmcli dev set <LAN_IFACE> managed yes` to restore normal laptop Wi-Fi).

---

## Running Two Laptops Simultaneously at an Event

If you deploy **2 laptops** at the same event (e.g., **Concessions / Admissions Gate A** and **Merch / Gate B**):

1. **Use Distinct SSIDs per Station (Important!):**
   - In `/admin` on **Laptop 1**, set SSID to e.g. `Event_FastPay_1` (or `Concessions_Pay_WiFi`).
   - In `/admin` on **Laptop 2**, set SSID to e.g. `Event_FastPay_2` (or `TicketGate_Pay_WiFi`).
   - **Why this matters:** If both laptops broadcast the same SSID, a phone that joined Laptop 1 can silently roam to Laptop 2's radio without noticing it moved to a separate `192.168.4.1` gateway that still needs PIN authorization. Distinct SSIDs ensure each QR code pairs cleanly with the screen in front of the guest.
2. **Avoid Wi-Fi Channel Overlap (Mode A / Mode D):**
   - Each laptop runs an independent `192.168.4.1/24` NAT subnet behind its own WAN connection, so IP ranges will **not** conflict between the two laptops.
   - Select different non-overlapping 2.4 GHz **Wi-Fi Channels** in `/admin` under **Panel 2** (e.g., `Ch 1` on Laptop 1, `Ch 6` or `Ch 11` on Laptop 2) to prevent radio interference.

---

## External Router AP Bridge Setup (For Mode B & Mode C)

If you use an external Wi-Fi router connected via USB Ethernet (`enx*`) in **Mode B** or **Mode C**:
1. Set the external router to **Access Point (AP) Bridge Mode** (or disable its built-in DHCP server and plug the laptop's USB Ethernet cable into one of the router's **LAN** ports, *not* its WAN/Internet port).
2. Set the external router's Wi-Fi SSID to match the **Wi-Fi SSID Name** configured in `/admin` (so the QR code on `/display` joins the external router's Wi-Fi).
3. `TimedWifi` will automatically assign `192.168.4.1/24` to the USB Ethernet adapter and serve DHCP (`192.168.4.10–200`) and Captive Portal DNS/HTTP redirection to all wireless clients joining that external router.

---

## Web Interfaces & Operations

1. **Public Display Screen (`http://localhost:8000/display` or `/`):**
   - Faced toward attendees (click **`⛶ Fullscreen`** in the top bar or press `F11` for kiosk view).
   - Displays the 2-step instructions (including the manual fallback URL `192.168.4.1:8000/portal` if a phone does not auto-open the popup), dynamic Wi-Fi QR code (`/api/qr.svg`), and the 72pt+ 4-digit rotating PIN inside a circular countdown progress ring.
   - Timed PIN rotations automatically include a **60-second grace period** where the previous PIN still works, so guests typing the code right as the timer resets are not rejected. (Manual **🎲 Rotate PIN Now** in `/admin` invalidates the old PIN immediately.)
2. **Mobile Captive Portal (`http://localhost:8000/portal`):**
   - Triggers reliably across iOS, Android, Windows, and macOS using:
     - **RFC 8910 / 8908 Captive Portal API:** `dnsmasq` advertises `dhcp-option=114,http://<gateway_ip>:8000/api/captive-portal` (`application/captive+json`), reporting `captive: true` until authenticated and `seconds-remaining` afterward.
     - **iCloud Private Relay & DoH Bypass:** `dnsmasq` returns NXDOMAIN for `mask.icloud.com`, `mask-h2.icloud.com`, and `use-application-dns.net` so captive detection is not stalled.
     - **Fast-Fail Firewall Rules:** Unauthenticated TCP/UDP port `443` and TCP port `853` are immediately rejected (`tcp-reset` / `icmp-port-unreachable`) instead of silently dropped, prompting mobile OSes to fall back to the splash page right away.
     - **Expanded OS Probes & Catch-All:** Handles `/hotspot-detect.html`, `/generate_204`, `/gen_204`, `/ncsi.txt`, `/connecttest.txt`, `/canonical.html`, `/success.txt`, `/redirect`, external `Host` requests to `/`, and unknown GET paths by redirecting `302` to `/portal`.
   - Features a numeric keypad (`type="tel"`, `inputmode="numeric"`), **auto-submit** as soon as the 4th digit is typed, automatic clear-and-refocus on error, `iptables` authorization (`-I FORWARD 1 -s <CLIENT_IP> -j ACCEPT`), and a **Done** button that fires `/generate_204` and `/hotspot-detect.html` so phones immediately mark the Wi-Fi as connected.
3. **Admin & Operations Dashboard (`http://localhost:8000/admin`):**
   - Protected by the Admin Password (default: `admin`; configurable under **Panel 3 -> Admin Dashboard Password**; lockable via **Lock Admin** in the top bar).
   - **Session Usage & PIN Auth Conversion:** Live KPI cards showing **Joined Wi-Fi**, **Opened Portal**, **PIN Authenticated** (with overall auth rate % and portal conversion %), **Active Now** (+ whitelisted count), **Wi-Fi Only (No Auth)**, and **Re-Auths / Failed PINs** (+ total sessions). Includes **↺ Reset Session Stats** (starts a fresh event window without deleting historical DB rows) and **⬇ Download Report** (downloads a Markdown report).
   - **Topology & Interfaces (Panel 1):** Switch between **Mode A**, **Mode B**, **Mode C**, and **Mode D**, and select your detected WAN and LAN interfaces with readable hardware labels.
   - **Dry-Run Mock Mode Toggle (Panel 1):** When checked, simulates `iptables`/`hostapd`/`dnsmasq` and seeds sample test devices (`is_mock = 1`). Unchecking **Dry-Run Mock Mode** and saving automatically purges only mock/demo devices and switches to live hardware enforcement while preserving real client records.
   - **Theme Colors & Timers (Panel 2):** Customize the Event Header Title, Wi-Fi SSID, Wi-Fi Channel, **Primary & Secondary Theme Colors** (defaults to Deep Maroon `#580f1a` & Athletic Warm Gold `#f2a900`), Guest Session Duration (3–30 min), and PIN Rotation Interval.
   - **Live Connected Clients & Whitelist:** Revoke/disconnect active guests or toggle **Always-On / Staff Whitelist** for POS iPads and staff devices.

---

## Post-Event Usage Reports

You can download a live session report directly from **⬇ Download Report** in `/admin`, or run the read-only CLI script in `hotspot-app/report_usage.py` after the event (live guest rows are preserved across restarts; only explicitly flagged mock rows are purged when disabling Dry-Run Mock Mode, though `dnsmasq` will eventually prune expired leases from `/var/lib/misc/dnsmasq.leases`):

```bash
# Print today's usage summary and save to hotspot-app/data/usage_<date>_<hostname>.md
python3 hotspot-app/report_usage.py --save

# Pull usage for a specific past event date
python3 hotspot-app/report_usage.py --date 2026-12-05 --save

# Show all dates currently in hotspot.db and /var/lib/misc/dnsmasq.leases
python3 hotspot-app/report_usage.py --all
```

The script reads `hotspot-app/data/hotspot.db` in read-only mode alongside `/var/lib/misc/dnsmasq.leases` and reports total Wi-Fi DHCP connections, portal opens, PIN-authenticated guests, **PIN Auth Rate (%)**, re-authentications, failed PIN attempts, and Wi-Fi-only devices.

---

## Troubleshooting & Event Recovery

- **Restoring Normal Laptop Wi-Fi After the Event:**
  Click **⏹ Stop Hotspot** in `/admin` or stop `./run.sh` with `Ctrl+C` (both flush `192.168.4.1`, clear `iptables`, and run `nmcli dev set <LAN_IFACE> managed yes` to hand the Wi-Fi card back to Ubuntu NetworkManager). If the app was force-killed (`kill -9`) or crashed without stopping, run (replacing `<LAN_IFACE>` with your LAN interface such as `wlp82s0` or `wlx...`):
  ```bash
  sudo pkill -f /tmp/hostapd.conf
  sudo pkill -f /tmp/dnsmasq_hotspot.conf
  sudo iptables -F FORWARD
  sudo iptables -t nat -F PREROUTING
  nmcli dev set <LAN_IFACE> managed yes
  ```
- **Resetting Settings or Forgotten Admin Password:**
  All settings and client sessions are stored in `hotspot-app/data/hotspot.db`. Deleting that file (`rm hotspot-app/data/hotspot.db`) and restarting `./run.sh` resets all settings and the admin password back to `admin`.
