# WelcomePi

WelcomePi is an entrance kiosk for Raspberry Pi OS Lite **Trixie or Bookworm**. It draws directly to one HDMI display with Pillow and KMS. A successful door check-in or a tap on the local PN532 wakes the display and greets a member. A station configured for reservation attendance can also confirm check-in or release reserved time through Rails.

For a **Pi Zero W at 720p**, follow the [step-by-step setup guide](setup-pi0.MD). It covers the workstation transfer, GPIO wiring, Pi installer and separate first-welcome checks at the kiosk and the door. A working kiosk can [enroll for automatic updates from master](setup-pi0.MD#8-enable-automatic-updates-from-master). With Raspberry Pi OS's read-only root overlay enabled, an enrolled kiosk checks for updates before its first launch and can start the SD-card release offline. [Overlay setup and boot checks](setup-pi0.MD#raspberry-pi-os-read-only-root-overlay)

## Install on a Pi 4 or Pi 5

1. In Raspberry Pi Imager, choose your board and **Raspberry Pi OS Lite (64-bit)** for Debian 13 (Trixie) or the Legacy Lite image for Debian 12 (Bookworm). Both Pi 4 Model B and Pi 5 support this image. Pi 4B can also use 32-bit Lite on either release. Enable SSH and configure networking. With the Pi powered off, connect the monitor to the micro-HDMI socket marked **HDMI0** or **HDMI1**. [Raspberry Pi OS images](https://www.raspberrypi.com/software/operating-systems/)
2. If using a PN532, choose I²C or UART and follow the [40-pin header wiring table](setup-pi0.MD#2-wire-the-pn532-while-power-is-disconnected). For I²C, run `sudo raspi-config nonint do_i2c 0` on the Pi before reboot. For GPIO UART, a fresh install sets `WELCOMEPI_NFC_PORT=/dev/serial0` on Pi 4B and `/dev/ttyAMA0` on Pi 5. Check this setting when reusing an environment file on another board. On a stock Pi 5, `/dev/serial0` points to the dedicated debug header. [Raspberry Pi UART configuration](https://www.raspberrypi.com/documentation/computers/configuration.html#configure-uarts)
3. From the workstation, transfer the kiosk and connect to the Pi. Substitute your SSH login and hostname.

   ```sh
   cd tools/WelcomePi
   bash workstation/setup.sh makeradmin@welcomepi.local
   ssh makeradmin@welcomepi.local
   ```

4. On the Pi, run the installer and edit the service environment. Supply the [site credentials](#configuration-and-access) and set `WELCOMEPI_HDMI_PORT` using the table below. Then run `sudo reboot`. Installation restores automatic KMS resolution on the selected socket by removing a simple resolution override. On first install, connect only the intended monitor if you need to protect the other socket's settings. [Check and change HDMI resolution](#check-and-change-hdmi-resolution)

   ```sh
   cd ~/WelcomePi
   sudo bash setup.sh install
   sudoedit /etc/welcomepi.env
   ```

   | `WELCOMEPI_HDMI_PORT` | Where the kiosk appears |
   | --- | --- |
   | `auto` (default) | First connected HDMI output. With both onboard sockets connected, HDMI0 is first. |
   | `0` | Socket labelled **HDMI0**, Linux connector `HDMI-A-1`. |
   | `1` | Socket labelled **HDMI1**, Linux connector `HDMI-A-2`. |

   A fixed selection keeps member greetings and standby on that socket. If you unplug its monitor, the kiosk waits for it to reconnect. The other socket can still show the Linux console. [Raspberry Pi KMS connector names](https://www.raspberrypi.com/documentation/computers/configuration.html#set-the-kms-display-mode)

5. After reconnecting over SSH, run `cd ~/WelcomePi && sudo bash setup.sh check`, then `sudo systemctl enable --now welcomepi.service`. Confirm the board appears on the intended monitor. Use `kmsprint` to inspect active modes and `grep -H . /sys/class/drm/card*-HDMI-A-*/status` to match connector names to the connected cables. Complete the [local and door welcome checks](setup-pi0.MD#7-verify-each-first-welcome).

To switch sockets later, change `WELCOMEPI_HDMI_PORT` in `/etc/welcomepi.env` and run `sudo systemctl restart welcomepi.service`.

### Check and change HDMI resolution

Run `welcomepi-resolution` over SSH while the kiosk is running. Without a mode option it only inspects the display. Use `sudo` to read the root-only service file and access KMS if needed.

```sh
sudo welcomepi-resolution
sudo welcomepi-resolution --hdmi-port 1
```

A 1080p panel operating at 720p produces this report.

```text
HDMI0 (HDMI-A-1)
Native resolution: 1920x1080
Current resolution: 1280x720
```

The command reads the monitor's EDID and compares it with the active KMS dimensions before rotation. The current resolution appears only when different. If there is no unique native mode, a usable preferred timing is labelled **EDID preferred**. An incomplete inspection exits with an error. Wake the monitor, check its input and cable, and run `kmsprint`.

The command reads `WELCOMEPI_HDMI_PORT` from `/etc/welcomepi.env`. With `auto` or no setting it selects the first connected HDMI output. A fixed port stays selected even when unplugged. If the file is unreadable the command warns and needs exactly one connected display. Add `--hdmi-port 0` or `--hdmi-port 1` to any command to select a socket for one run without changing the service setting.

| Command | At the next boot |
| --- | --- |
| `sudo welcomepi-resolution --use-welcomepi-preferred` | Apply the installer setting. Zero W uses 1280 × 720 at 60 Hz. Pi 4B and Pi 5 use automatic KMS selection. |
| `sudo welcomepi-resolution --reset-to-native` | Remove the selected resolution override on any board. KMS follows a replacement monitor and chooses a supported mode, which may be below the panel's native resolution. |
| `sudo welcomepi-resolution --hdmi-port 1 --reset-to-native` | Restore automatic selection on HDMI1 only. |

Choose one mode option at a time. The command edits the selected port's `video=` argument in `/boot/firmware/cmdline.txt` and retains the first `cmdline.txt.welcomepi-backup`. If the target differs from the active mode, it warns that a reboot is required, even on a repeat run. Run `sudo reboot` when ready, then inspect again. The command never reboots or restarts the kiosk.

If automatic selection would discard rotation or other settings, the command leaves the entry intact. For a rotated mount, set `WELCOMEPI_ROTATION=left` or `right` in `/etc/welcomepi.env`, review and remove the corresponding rotation option from the selected entry in the single-line `cmdline.txt`, then retry. Standalone requests that cannot apply their setting exit with an error.

Each `sudo bash setup.sh install` reapplies the board policy. If KMS or EDID is unavailable, installation warns and continues, applying the policy only to a known socket. With no monitor, the Zero W's sole output or a configured fixed port is sufficient. If selection is ambiguous or an entry is protected, the installer leaves its mode alone. Boot file write failures stop setup.

The installer requires `edid-decode` and DejaVu Sans. It also tries to install `fonts-roboto-unhinted`. WelcomePi prefers Roboto when available and can continue with DejaVu Sans if installation fails. On an existing Pi, repeat the workstation transfer and host installation to get the command and packages. Automatic runtime updates alone do not install them.

### Adjust overscan and text weight

If the monitor cuts off the top and right edges, try these values in `/etc/welcomepi.env`. Restart with `sudo systemctl restart welcomepi.service` and adjust the pixel counts to fit your monitor.

```ini
WELCOMEPI_INSET_TOP=16
WELCOMEPI_INSET_RIGHT=24
WELCOMEPI_FONT_STROKE=1
```

Set `WELCOMEPI_INSET` for a margin on all four sides (default 0). Each of `WELCOMEPI_INSET_TOP`, `WELCOMEPI_INSET_RIGHT`, `WELCOMEPI_INSET_BOTTOM` and `WELCOMEPI_INSET_LEFT` replaces that side's value, including when set to 0. Edges follow the upright picture on a rotated monitor. The kiosk lays out every page inside the remaining space and fills the margins with black.

The occupancy strip fits between the left and right insets, against the top or bottom inset opposite the title bar. The LAN board uses the same pixel margins in either orientation, even when the monitor is disconnected or displaying a member page.

`WELCOMEPI_FONT_STROKE` thickens text on every screen. Start with 1 pixel for small labels. The supported range is 0 (default) through 3 pixels.

## Choosing an older board

| Board on hand | Fit for the kiosk |
| --- | --- |
| Pi Zero W, 512 MB | First choice for a low-power installation. Its 1 GHz single-core ARM11 and memory match the original Zero target, and it has 2.4 GHz Wi-Fi. Use mini HDMI and a populated GPIO header for the PN532. [Zero specifications](https://www.raspberrypi.com/documentation/computers/zero.html) |
| Pi 1, 512 MB | Oldest candidate to try. A later 2012 Model B or a Model B+ has a 700 MHz single-core ARM11 and built-in Ethernet. Start at 1280×720 and measure the greeting on that board. Some Pi 1 revisions have only 256 MB. Look up the value from `grep '^Revision' /proc/cpuinfo` before choosing one. [Board specifications](https://www.raspberrypi.com/documentation/computers/sbcs.html) · [Revision table](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#raspberry-pi-revision-codes) |
| Pi 2 Model B, 1 GB | Wired option with four CPU cores and more room for a 1080p portrait display. [Board specifications](https://www.raspberrypi.com/documentation/computers/sbcs.html) |

Select **Raspberry Pi OS Lite (32-bit)** for Trixie or **Legacy Lite (32-bit)** for Bookworm. The earliest 256 MB Pi 1 boards are experimental for this kiosk. At 720p the two HDMI buffers occupy about 7 MiB, rising to 16 MiB at 1080p, before Pillow's working images, Python, the member cache, and the OS. The 500 ms greeting target and monitor wake behavior require on-device measurement. [Raspberry Pi OS downloads](https://www.raspberrypi.com/software/operating-systems/)

## Install on a Pi Zero or Pi 3B+

1. Connect HDMI and networking. An original Zero needs a network adapter and may need a soldered GPIO header. With power disconnected, select **I²C** or **HSU/UART** on the PN532 breakout. For I²C connect SDA to physical pin 3 and SCL to pin 5. For UART connect breakout TX to pin 10 and RX to pin 8. Connect ground, follow the board's supply specification, and use 3.3 V logic and pull-ups. [Pi Zero wiring guide](setup-pi0.MD#2-wire-the-pn532-while-power-is-disconnected)
2. In `sudo raspi-config` under **Interface Options**, enable **I2C** for an I²C board. For UART, select **Serial Port**, disable the serial login shell and enable serial hardware. Reboot. WelcomePi probes the configured Linux I²C adapter for PN532 firmware, then tries the configured UART. A USB-to-UART adapter can use its stable `/dev/serial/by-id/...` path. With no local reader the kiosk keeps listening for door check-ins and retries discovery. Both transports preserve the ISO 14443-A UID's byte order and leading zeroes. [Linux I²C interface](https://docs.kernel.org/i2c/dev-interface.html) · [nfcpy serial configuration](https://nfcpy.readthedocs.io/en/latest/topics/get-started.html)
3. Use the full `vc4-kms-v3d` graphics driver and dedicate the HDMI output to the kiosk. Check the connected display with `kmsprint`. Keep console blanking disabled (`consoleblank=0` on the existing single kernel command line in `/boot/firmware/cmdline.txt`) so the kiosk owns the standby timer. Detect rotation automatically or set an override below. [Pi display configuration](https://www.raspberrypi.com/documentation/computers/configuration.html#set-the-kms-display-mode)
   To try 720p on a slower Pi with a compatible monitor, append `video=HDMI-A-1:1280x720@60` to the same line and reboot. Use the connector name reported by `kmsprint`.
4. From this tool directory in the checkout, install the system libraries and service. The virtual environment inherits the distribution's Pillow, MongoDB driver, and KMS bindings. This avoids depending on ARMv7 binary wheels on the ARMv6 Zero. [Raspberry Pi KMS Python bindings](https://github.com/raspberrypi/pykms)

```sh
sudo apt update
sudo apt install python3-venv python3-kms++ kms++-utils edid-decode python3-pil python3-pymongo \
  python3-dnspython python3-paho-mqtt python3-qrcode python3-serial python3-usb1 \
  libusb-1.0-0 i2c-tools iproute2 ca-certificates fonts-dejavu-core librsvg2-bin tzdata
sudo apt install fonts-roboto-unhinted || echo 'Roboto unavailable. Using DejaVu Sans.'
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin welcomepi
sudo install -d /opt/welcomepi
sudo cp -R welcomepi requirements.txt /opt/welcomepi/
sudo python3 -m venv --system-site-packages /opt/welcomepi/.venv
sudo /opt/welcomepi/.venv/bin/pip install -r /opt/welcomepi/requirements.txt
sudo install -m 600 welcomepi.env.example /etc/welcomepi.env
sudoedit /etc/welcomepi.env
sudo install -m 644 welcomepi.service /etc/systemd/system/welcomepi.service
sudo systemctl daemon-reload
sudo systemctl enable --now welcomepi
journalctl -t welcomepi -f
```

For an upgrade, replace the code and dependencies under `/opt/welcomepi`, install the updated unit, run `systemctl daemon-reload`, and restart `welcomepi`. Keep the configured environment file. Stop the kiosk with `sudo systemctl stop welcomepi`.

## Configuration and access

Grant the kiosk read-only `find` access on `ledger_checkout_suggestions` in the existing Ledger database. The kiosk ignores missing or expired paragraphs and keeps the usual details when there is no recommendation. Anyone nearby can read a paragraph shown after a local tap. It is also available privately through `/ledger suggestions` in Slack. No additional kiosk environment variable is needed.

Set values in `/etc/welcomepi.env`. Restart the service after edits.

| Variable | Use |
| --- | --- |
| `RAILS_URI` | HTTPS base URL for all WelcomePi requests to Rails. Defaults to `https://members.manchestermakerspace.org` when unset or blank. An explicit port or deployment path is supported. |
| `WELCOMEPI_RAILS_HTTP_HEADERS` | Optional extra HTTP headers for every Rails request, including public feeds, tool artwork, directory sync, station checks and attendance. Unset or blank adds none. See [Rails request headers](#rails-request-headers). |
| `MLAB_URI`, `LEDGER_URI` | Required. Read-only MongoDB URIs including the Rails source and Ledger database names respectively. Use the source database watched by ChangeStream2MQTT, normally `makerauth`. |
| `MQTT_HOST`, `MQTT_PORT`, `MQTT_TLS` | Host required. TLS defaults to `true` with port 8883. Explicit `false` defaults to 1883. |
| `MQTT_CAFILE` | Optional PEM CA bundle for verifying the broker. Leave unset to use the OS trust store. [MQTT configuration](MQTT.MD#configure-the-pi) |
| `MQTT_INSECURE` | Set to `1`, `yes`, or `true` to skip broker certificate and hostname verification on MQTT TLS connections. Matching ignores case and surrounding whitespace. All other values and unset mean false. The kiosk and commissioning commands use the same setting. |
| `MQTT_USERNAME`, `MQTT_PASSWORD`, `MQTT_CLIENT_ID` | Broker credentials if required. The default client ID is `welcomepi-<hostname>`. Give each kiosk a unique ID. |
| `IOTPLOTTER_FEED_ID`, `IOTPLOTTER_API_KEY` | Optional numeric feed ID and matching secret API key. Give each station a separate feed. Leave either blank to disable [hourly reader counts](#hourly-reader-counts). |
| `WELCOMEPI_LOCATION_PATTERNS` | JSON array of case-insensitive regexes for door welcomes. For example, `WELCOMEPI_LOCATION_PATTERNS='["^Main Entrance$","^Lobby Reader-"]'` matches the entire first location or any location with the second prefix. Unanchored expressions match anywhere. Unset allows all locations. `[]` disables door welcomes. A fresh check-in from any door still dismisses an information card. |
| `WELCOMEPI_I2C_BUS`, `WELCOMEPI_I2C_ADDRESSES` | Default `/dev/i2c-1` and `0x24`. For an address translator, list the mapped 7-bit addresses in probe order, separated by commas. |
| `WELCOMEPI_NFC_PORT` | UART fallback after the I²C probe. Defaults to `/dev/serial0`. The Pi 5 installer sets `/dev/ttyAMA0` for the 40-pin header on first install. |
| `WELCOMEPI_SYSLOG_HOST`, `WELCOMEPI_SYSLOG_PORT` | Set both to send application logs directly to a collector's IPv4 or IPv6 address and UDP port. Leave both unset for local syslog. |
| `WELCOMEPI_HDMI_PORT` | Defaults to `auto` for the first connected output. Set `0` for HDMI0 or `1` for HDMI1 on Pi 4B and Pi 5. |
| `WELCOMEPI_IDLE_DISPLAY` | After four hours without a qualifying scan, `black` (default) sends a solid black picture and keeps the HDMI signal active. Set `standby` to put the selected output into HDMI standby. |
| `WELCOMEPI_ROTATION` | `auto` uses the active plane, connector orientation, kernel display settings, or console rotation. `left` rotates the rendered image counterclockwise, `right` clockwise, and `normal` uses no rotation. A monitor without orientation metadata needs an override if mounted sideways. |
| `WELCOMEPI_LAYOUT_INTERVAL_MINUTES` | Positive whole minutes between changes of layout and colors while the public board stays on screen. Defaults to 7. |
| `WELCOMEPI_INFORMATION_REFRESH_SECONDS` | Seconds between reads of an open information-card list, except Tasks, which shares the hourly bounty feed. Defaults to 300 (five minutes). Use a positive whole number. |
| `WELCOMEPI_DIM_AFTER_MINUTES` | Positive whole minutes since the last fresh door check-in, distinct local fob tap or qualifying location reading before the public board dims. Defaults to 15. |
| `LOCATION_NAME` | Optional names to match anywhere in a monitored floorplan topic, ignoring case. Separate names with commas or vertical bars. A matching integer reading from 1 through 100 restarts the dim timer and restores normal brightness to a dimmed board. Unset or blank disables sensor-controlled brightness. |
| `MIN_SCAN_NFC_REMINDER_INTERVAL` | Minimum whole seconds after a displayed reminder, distinct local card tap, or displayed welcome before another qualifying location reading can prompt. Defaults to 509 and must be positive. An explicit value in an existing environment file takes precedence. |
| `SCAN_NFC_REMINDER_COVERAGE_PERCENT` | Percentage of the drawable HDMI area covered by the reminder, from 10 to 100 inclusive. Defaults to 20. A value of 100 fills the area inside the configured insets. |
| `WELCOMEPI_OPPORTUNITIES` | Positive integer, default 5. The generic board lists up to 10. |
| `WELCOMEPI_OPPORTUNITY_MIN_POINTS` | Minimum points per task or event on a member's agenda, default `1.0`. A value of `0.5`, for example, includes half-point opportunities. The cutoff applies before weekday priority and the row limit. |
| `EVENTBRITE_ORGANIZATION_IDS` | Match Rails' comma-separated organization IDs for the member agenda and the impact card’s hosted-event count. Empty permits all synced organizations. The Eventbrite information card uses the portal's public feed. |
| `SLACKIDS_INELIGIBLE` | Match Ledger's Slack exclusions. Accepts a JSON list or its quoted brace-delimited set. Default empty. |
| `WELCOMEPI_SLACK_TOKEN` | For [Tool Discovery](#tool-discovery) DMs, the bot needs `im:write` and `files:write`. For generated avatar artwork, the credential on the Pi needs `files:read` **and access to the Ledger bot's private DM files**. An unrelated bot with the same scope cannot read those files. Without a usable avatar, the character sheet uses a rank icon. [Slack file permissions](https://docs.slack.dev/reference/methods/files.info/) |

Grant MongoDB **find** access on these collections only. Aggregations use the same read privileges. WelcomePi writes no check-ins, claims, acknowledgments, or profile changes.

| Database | Collections |
| --- | --- |
| Rails | `members`, `cards`, `checkins`, `reservations`, `shops`, `tools`, `locations`, `tool_checkouts`, `tool_checkout_requests`, `tool_groups`, `checkout_approvers`, `volunteer_tasks`, `volunteer_events`, `volunteer_credits`, `fix_tickets`, `eventbrite_events`, `slack_users` |
| Rails, tokenless Pi only | `welcomepi_directory_head`, `welcomepi_directory_changes` |
| Ledger | `ledger_participants`, `ledger_catalog`, `ledger_awards`, `ledger_evidence`, `ledger_avatars`, `ledger_checkout_suggestions` |

### Hourly reader counts

Create a separate [IoTPlotter](https://iotplotter.com/) feed for each Pi. Check who can view the feed. Run `sudoedit /etc/welcomepi.env` and enter its numeric `IOTPLOTTER_FEED_ID` and secret `IOTPLOTTER_API_KEY`. Allow outbound HTTPS to `iotplotter.com` and run `sudo systemctl restart welcomepi.service`. The kiosk sends hourly counts and hour-start timestamps only. No card identifiers, member details, tag contents or station names go to the feed.

| Graph | What it counts |
| --- | --- |
| `cards_read` | Every distinct tap on the attached PN532, including failed lookups. A held card counts once. Lift and retap to count again. MQTT door arrivals never count. |
| `cards_member` | Valid member fobs, including repeat taps for personal screens and Tool Discovery claims. |
| `cards_invalid` | Registered cards without a valid eligible member, including expired, unlinked or ambiguous assignments. |
| `cards_unregistered` | An absent UID with a completed inspection that found no recognized command, including blank tags. |
| [Information card commands](#information-cards) | One graph per command, named exactly as listed. A Wildcard tap counts as `wild` even if it opens Rates. A fixed card retap counts again even if the screen stays open. |

An interrupted read or a failed verification can leave a tap in `cards_read` alone. Allow two minutes after the hour for late results. Each point belongs to the hour of the tap. A fully connected quiet hour shows zeros. An hour with incomplete reader coverage appears only if the reader saw taps. Reporting continues while dimmed, asleep or headless.

**Restart recovery.** The installed service supplies `RUNTIME_DIRECTORY=/run/welcomepi`. The kiosk prefers `XDG_RUNTIME_DIR` if it names an existing directory. Otherwise it checks `RUNTIME_DIRECTORY`. The file `welcomepi-iotplotter-<feed-id>.json` holds the current hour and up to 24 completed unsent hours. Without a runtime directory or if writes fail, retries continue in memory. On the default service a restart preserves the cache. A full stop or reboot clears it. An upload interrupted after the server accepted it may be retried.

**Existing installations.** Automatic Python updates leave the host unit in place. Refresh the host [installation](setup-pi0.MD#4-install-on-the-pi) to get the updated service file. Check `systemctl show welcomepi.service -p RuntimeDirectory -p RuntimeDirectoryPreserve` for `welcomepi` and `restart`.

**Commissioning.** On a test feed, tap a test member fob, a blank tag and a Rates card, then generate a door check-in. Expect three reads and one each under `cards_member`, `cards_unregistered` and `rates`. Repeat with the destination unreachable, check that a warm greeting still appears within 500 ms, restart the service and restore connectivity. Confirm that the original hours arrive. Look for IoTPlotter delivery, recovery and cache warnings in the configured syslog. For HTTP 401 or 403 check the feed ID and key together. For 429 allow the automatic backoff to expire.

### Directory retries

A provisioned station reads directory metadata over HTTPS with its existing bearer token. Each directory HTTP 4xx pauses directory reads, member lookups and information cards for ten minutes. The running kiosk retries automatically when awake. A tap after the deadline can start the retry from standby. Another 4xx starts a new ten-minute interval. A 410 schedules a full snapshot.

If MQTT reports a newer revision than the directory returns, the kiosk keeps the cache untrusted. For a lagging revision, network error or server failure, the kiosk retries after 5, 10, 20, 40, 80 and 160 seconds, then every five minutes. Catching up restores the normal five-minute interval. An MQTT reconnect cannot shorten a retry delay. [Directory troubleshooting](setup-pi0.MD#6-check-the-hardware-and-start-the-generic-board) · [Provisioning and commissioning](MQTT.MD#directory-rollout)

### Rails request headers

WelcomePi sends a browser-compatible `User-Agent` identifying the client as `WelcomePi/1.0`. If the portal requires additional headers, set one of these forms in the mode-0600 `/etc/welcomepi.env` file and restart `welcomepi.service`.

```sh
WELCOMEPI_RAILS_HTTP_HEADERS="X-Site: Manchester, X-Kiosk: welcome-pi2"
WELCOMEPI_RAILS_HTTP_HEADERS='["X-Site: Manchester","X-Labels: entry,lobby"]'
```

Each entry splits at the first colon. Use the JSON form for values containing commas. Names are case-insensitive. A custom `User-Agent` overrides the default. Use unique names and nonempty printable ASCII values. The kiosk reserves `Authorization`, `Proxy-Authorization`, `Host`, `Content-Length`, `Transfer-Encoding` and `Connection`. Invalid configuration stops startup. The kiosk redacts header values in logs. Only requests to the configured Rails portal receive these headers.

For the Eventbrite, rates, Tool Discovery and Skills cards, allow outbound HTTPS from the Pi to the host and port in `RAILS_URI` (default `members.manchestermakerspace.org:443`). The public event and signup feeds require no station token. [Eventbrite feed](https://members.manchestermakerspace.org/eventbrite/events.json) · [Membership options feed](https://members.manchestermakerspace.org/api/invoice_options/signup)

If the MQTT client fails to start, the kiosk retries after 5, 10, 20, 40, 80 and 160 seconds, then every five minutes. Once the client starts, Paho handles broker reconnects with its existing 1–30 second delay.

Grant the kiosk subscribe-only access to the door activity, directory and information-card topics in the MQTT guide. Grant the corresponding write access to the trusted door and change-stream publishers. With the original door and directory grants, the kiosk can still refresh each information card on its configured timer. For changes to trigger an earlier read, the broker must deliver the relevant collection topics. ChangeStream2MQTT sends **full member documents**, including sensitive fields. WelcomePi projects identity fields before queuing a directory event and keeps the directory, recent arrivals, agenda, kudos, and private image bytes in RAM. [Topics and broker ACL](MQTT.MD#what-crosses-the-broker)

For check-in topics, the payload starts with `welcome`, `processed` or `insert`, followed by a Unix timestamp in seconds or milliseconds and a record. WelcomePi accepts JSON, MongoDB Extended JSON and Mongo shell records, either directly or inside a `document` object. The final activity topic segment identifies the sending reader, as in `activity/checkins/activeMember/Reader01` or `activity/checkins/Reader01`. The kiosk reads the card UID from the document's `uid` or `cardUID` field. If both are present they must identify the same card to open a personalized agenda. It filters using the document's `where`, then `reader`, then the literal `blank:` even when the topic identifies the sending reader. To welcome a member whose record lacks both location fields, include `^blank:$` in a selective location list.

**Application logs** use syslog's `daemon` facility and `welcomepi` tag. On the Pi the default destination is `/dev/log`. Follow it with `sudo journalctl -b -t welcomepi -f`. On systems without a syslog socket the service writes to the local journal via stderr. A configured remote collector receives UDP datagrams directly with the kiosk hostname. The Pi keeps the delivery queue in RAM. UDP carries member names in clear text, so select a collector and network approved for attendance records.

- **DEBUG** records each MQTT check-in as it arrives, before parsing, with its topic, byte count and retained flag. The raw message body is omitted. Follow these receipts on the Pi with `sudo journalctl -b -t welcomepi -p debug -f` when using local logging.
- **INFO** records a public first-name welcome or an accepted scan. Verified scans include the member's name and the MQTT topic and location or local reader interface. A public first-name welcome can precede the member lookup.
- When the display loses its HDMI connection, a **WARNING** names the socket and cable to check. A missing fixed display also triggers the warning at startup. Reconnecting it produces an **INFO** recovery message. Both messages go to the configured log and to stderr once per transition. A sleeping monitor can drop its connection signal, so the kiosk checks for persistent loss after wake. To watch stderr on the Pi, use `sudo journalctl -b -u welcomepi.service -f`, including with remote syslog enabled.
- **WARNING** gives the reason a check-in was skipped for a welcome, including malformed data, retained or duplicate delivery, timestamps outside the freshness window, a location filter, ineligibility, or a newer arrival. History can still use a valid record. An unverified local tap or unavailable PN532 also produces a warning.
- **ERROR** reports when an MQTT welcome cannot identify a member through the card and member directory, including a failed database lookup. A name-only greeting can still appear on the public display. An error for the missing UID explains why it could not open a personal agenda.
- **ERROR** records MQTT socket/TLS, connection, subscription and keepalive failures, and MongoDB query, server-selection and heartbeat failures with their driver messages. Credentials and echoed MongoDB commands are filtered from application logs.
- At startup, stderr and the configured syslog show each `MQTT_INSECURE` or `SNAPSHOT_INSECURE` value that resolves to false. For example, `MQTT_INSECURE='off' interpreted as false` records the supplied value and `<unset>` identifies a missing setting.
- An MQTT subscription **ERROR** names each refused or missing filter on stderr and in the configured syslog. On `/stats.html`, **MQTT subscriptions** lists the failed or unconfirmed filters from the latest attempt. A full set of grants clears the list. A rejected floorplan message produces a **WARNING** on stderr with the reason, topic and payload. [Troubleshoot MQTT subscriptions](MQTT.MD#what-crosses-the-broker)
- When Slack returns an HTML page for an avatar, look for **Slack returned HTML** in the configured syslog or in stderr with `sudo journalctl -b -u welcomepi.service`. Each entry includes the file ID, HTTP status and HTML source, even if the next download succeeds. Long pages span numbered records such as `body 1/3`. Join the parts in order to recover the JSON-quoted text. The kiosk redacts its Slack token and private Slack file URLs and marks pages that exceed the 2,000,000-byte download limit.
- Ledger records SHA-256 digests of its local upload files in `ledger_avatars.avatar512.sha256` and `ledger_avatars.avatar.sha256`. Slack can re-encode JPEGs and strip metadata. WelcomePi validates the hosted image using the requested file ID and byte count from Slack's authenticated `files.info` response, then fully decodes the JPEG at the expected dimensions (512 × 512 or 1254 × 1254).
- When the character sheet shows a rank icon, look for **Custom Ledger avatar**. For `missing_scope` or a Slack sign-in page, check the kiosk token's `files:read` scope and access to the Ledger DM. A file size mismatch includes the received and expected byte counts. If the 512-pixel file fails content validation, the kiosk tries the other private URL when available and can resize the current revision's full-size JPEG. If both files fail, a Ledger administrator can inspect the pair in `/ledger-admin avatar @member`.

## View the board and daemon statistics on the LAN

Open `http://welcomepi.local:8080/index.html` from a signage browser on the kiosk LAN. Substitute the Pi's hostname or IP address if it uses another name. Anyone who can reach TCP port 8080 can view the public board, including the names and times shown under **Recent check-ins**.

| GET path | What the Pi serves |
| --- | --- |
| `/index.html` | A viewer that fits the entire image to the browser window and reloads every three minutes. |
| `/index.image` | The latest complete public board PNG at normal brightness, 1920 × 1080 landscape or 1080 × 1920 portrait. The first request can return HTTP 503 with a five-second retry hint while the image is being prepared. |
| `/stats.html` | Daemon and system uptime, the modification time of the installed `welcomepi/__main__.py` in Eastern time, door scan and activity times, MQTT subscription and receipt information, the cached image's size and age, and the latest IoTPlotter upload. Reload to see current values. |

**IOTPlotter** shows `unconfigured` when [hourly reader counts](#hourly-reader-counts) are disabled. Otherwise, select **Awaiting first upload** or the latest attempt's Eastern timestamp to open this station's feed. The time shows when the upload started, which can be later than the hour being reported. **Uploading** marks an active request. A timestamp alone means success. On failure, the row shows a timeout, a network error or the HTTP status and up to 1 KiB of response text. The next attempt replaces the previous result. Restarting the service resets this status. Anyone who can read the LAN page can see the feed link and error text.

The LAN board stays upright. `WELCOMEPI_ROTATION=left` or `right` selects portrait even without a monitor. `normal` selects landscape. With `auto`, a detected 90° or 270° rotation selects portrait. The Pi remembers the last detected orientation through standby and disconnection and starts in landscape until the first detection. The HDMI pixel resolution does not limit the LAN image.

The Pi caches the normal public PNG and any current public snapshot PNG in RAM. The public board continues paging and refreshing from a headless start, while the monitor is disconnected or asleep, and throughout personal and information-card sessions. The web image contains the public check-ins, volunteer leaders, volunteer opportunities and, on a scoped station, current and upcoming reservations. During a dimmed board display it uses the same layout at normal brightness. If an image update fails, clients can still read the last completed PNG.

**Last recorded door check-in** uses the scan time from the newest known database record. The daemon starts with its 16-hour history and then observes `checkins/insert`. **Last door activity announcement** uses the scan time reported on the door activity feed. A local fob tap operates the display. Replaying an old scan preserves its original age.

The MQTT rows show when nonempty messages reached this process, including retained or malformed deliveries. WelcomePi ignores zero-byte payloads. The topic table lists the latest receipt on each subscribed Mongo collection/operation topic seen since startup. It contains timestamps and topic names only. Times are shown in Eastern time. If the viewer is unreachable, check `sudo journalctl -b -t welcomepi` for a port conflict. The daemon keeps the kiosk running and retries the listener after 30 seconds.

## Camera snapshots

The kiosk verifies HTTPS camera certificates by default. `SNAPSHOT_INSECURE` accepts `1`, `yes`, or `true` in `/etc/welcomepi.env` to skip verification for the snapshot URL and its HTTPS redirects. It uses the same parsing and startup logging rules as `MQTT_INSECURE`. The camera and broker settings are independent.

To enable snapshot overlays, set `SNAPSHOT_TOPIC=camera/snapshots` in `/etc/welcomepi.env`, grant the kiosk read access to both topic spellings, and restart `welcomepi.service`. Set `SNAPSHOT_MAX_BYTES` to a positive integer to override the default of 1,048,576 bytes. The Pi also checks the dimensions before decoding and accepts up to 2,073,600 pixels, including 1920 × 1080 or 1080 × 1920. If the statistics page reports a pixel-limit error, lower the camera resolution. [Publisher format and filters](MQTT.MD#camera-snapshot-messages)

A verified photo waits up to 30 seconds for the portal QR on the physical public board or the final agenda page. The kiosk stays asleep or disconnected until its usual wake or reconnect. The first display starts a fresh 30 seconds. The captioned photo follows the QR across visits and redraws. HDMI and LAN images use a 12-pixel caption beneath the photo. A timestamp displays as **12-07 12:45 EST**. When the whole label fits on one line, a topic such as `aiqueue/Garage2/SoftMotion` adds **Garage** before the timestamp. The timestamp alone can use up to two lines. Another photo can replace it once that photo reaches HDMI.

Once a photo appears on the physical public board, open `/index.image` or reload `/index.html` during its display window to see it on the LAN. A photo shown only on an agenda stays local. The viewer's automatic refresh is every three minutes. The ordinary QR returns at expiry.

To trace a delivery on the Pi, run `sudo journalctl -b -u welcomepi.service -f`. WelcomePi writes snapshot diagnostics to stderr for every syslog configuration. Follow the receipt number and MQTT topic across the entries.

- **is unparsable** names the URL check that failed, such as a missing host or an invalid percent escape.
- **parsed, fetch failed** gives the HTTP status, timeout or other download error. **parsed and fetched** gives the byte count. If the image then fails validation or decoding, **was fetched but cannot be displayed** gives the reason.
- **display deferred** identifies what is keeping the photo off HDMI, such as a personalized page without a QR, a sleeping display or a disconnected cable. The next entry reports a change in that condition, the first successful display, or expiry after 30 seconds.
- An **ignored** entry identifies an empty payload, a topic ending in `test`, or a busy QR slot with no matching room. **Routed to floor plan only** means the map can process the image while the QR slot is busy.

## Room activity floor plan

Tap a verified unassigned `floorplan` card to open **Room activity** on the physical screen. A second distinct tap refreshes the five-minute occupancy timer. Holding a card in place counts once. Fresh local sensor readings, camera motion and snapshot events also extend the visit. A different card or a fresh door check-in interrupts the map. The map closes when local occupancy expires, even on a card visit. The four-hour sleep rule still applies.

To open the map automatically, set `LOCATION_NAME` to the station's local room names and enable the idle option in `/etc/welcomepi.env`. For example, a station in the Garage could use these settings.

```sh
LOCATION_NAME=Garage
WELCOMEPI_FLOORPLAN_ON_IDLE=true
WELCOMEPI_FLOORPLAN_IDLE_SNAPSHOTS=false
WELCOMEPI_FLOORPLAN_IDLE_MINUTES=10
WELCOMEPI_FLOORPLAN_OCCUPANCY_MINUTES=5
WELCOMEPI_FLOORPLAN_SNAPSHOT_FADE_MINUTES=5
```

Restart `welcomepi.service` after editing. Both switches default to false. All three intervals take positive whole minutes. The automatic map can replace the awake public board after ten minutes without a fresh check-in or local card tap. Motion keeps the room occupied without restarting that delay. For example, a check-in at 2:00 followed by one local motion event at 2:08 displays the map from 2:10 to 2:13.

Room colors use the workshop lamp rules below. For images, configure [camera snapshots](#camera-snapshots). The dedicated card shows available photos. Enable `WELCOMEPI_FLOORPLAN_IDLE_SNAPSHOTS` only where people passing the screen may see camera views. The switch controls visibility on the idle map. The Pi continues to receive and fetch images in the background. The LAN viewer keeps the public board and its usual QR photo behavior.

The newest image covers overlapping areas, fades to white and then clears. A failed download immediately restores the affected room's activity color. See [room matching and snapshot timing](MQTT.MD#room-activity-map).

### Edit the room map

WelcomePi reads [floorplan.svg](welcomepi/floorplan.svg) once at startup, before connecting to MQTT. To keep a station's edits across software updates, copy that file to a location readable by the `welcomepi` service account and set `WELCOMEPI_FLOORPLAN_SVG_PATH=/etc/welcomepi/floorplan.svg` in `/etc/welcomepi.env` using the path to your copy. An empty setting uses the packaged map. Relative paths resolve beside the packaged file.

After saving the SVG, run `sudo systemctl restart welcomepi.service`. A display rotation, MQTT reconnect or service reload reuses the map loaded at startup. The separate `FLOORPLAN_SVG_PATH` setting and reload command control the workshop strip.

- Start with the existing SVG. Each floor has a group marked `data-rooms="true"`. Give each room a unique `id` and draw it as a `polygon` or `rect` directly in that group. Use plain numeric coordinates in the root `viewBox`. Apply any transforms to the coordinates before saving. Keep decorative paths and walls outside the room group.
- Set `data-aliases` to additional space-separated MQTT names. Keep existing IDs and aliases when renaming a display label. Add a `text` element with `data-room` equal to the room ID in the same floor's labels group. Its `x` and `y` mark the center. The kiosk fits and outlines the text over live images. Omit the text for a camera zone that shares a label with another zone.
- Set `data-portrait-viewbox` on the root for a different portrait canvas. Each top-level group's `data-portrait-offset` moves its shapes, labels and walls together by the specified X and Y distances. Omit both attributes to reuse one layout. The legend's `data-hint` places the photo status line.

For example, add this shape to the room group and its text to the labels group of the same floor.

```xml
<rect id="Forge" x="20" y="30" width="44" height="26" data-aliases="Kiln1 Kiln2" />
<text data-room="Forge" x="42" y="43">Hot shop</text>
```

Verify a test topic and both orientations after restarting. If the file is missing or fails validation, check `sudo journalctl -b -u welcomepi.service` for **Cannot load room map**. WelcomePi tries the bundled map. If both fail, the kiosk continues without the map.

## Workshop occupancy lamps

The strip opposite the title bar shows current sensor readings on the public board and nine list and activity screens. Tool Discovery uses the entire HDMI display. Inactive workshops use the page's primary text color. Active workshops show the artwork's original colors at the strongest sensor's opacity. Any active red shade takes color priority. Each exact topic fades independently by 30 percentage points per check after 60 seconds without a valid reading. Member greetings, agendas and details use the full screen. The public board shows the latest values when it returns. The LAN board includes the lamps throughout and its browser viewer refreshes every three minutes.

On `/stats.html`, **Workshop occupancy** lists shops by latest receipt, newest first. Each row shows the combined background color and opacity, receipt time in Eastern time, **Most recent payload**, and **Most recent topic**. A rejected reading can be the latest message while another sensor supplies the lamp value. **Never** means the kiosk has received no matching message since startup or since the shop was added. [Topics, aliases and payloads](MQTT.MD#what-crosses-the-broker)

**Recent Unparsed messages** shows the six latest distinct rejected messages across snapshot, floorplan and Mongo change topics. Snapshot failures show the full original payload and specific error. Receiving the same topic and full payload again refreshes its timestamp and moves its row to the top. Different messages can share the same 24-byte preview. A valid `LOCATION_NAME` reading counts as parsed even without a matching shop tile. Restarting the service clears this history.

### Choose individual tiles

Set `FLOORPLAN_TILES` in `/etc/welcomepi.env` and run `sudo systemctl restart welcomepi`. This example shows Laser, Woodshop and Metalshop from left to right on HDMI and the LAN board.

```ini
FLOORPLAN_TILES=Laser,wood,Mt
```

Mix names, sensor aliases and letter codes. Each comma-separated entry matches a whole name, ignoring capitalization and surrounding spaces. Empty entries are ignored. The first occurrence of each shop wins. For example, appending `,W,Paintt` logs warnings for a repeated Woodshop and an unknown shop. The three valid tiles stay in place.

| Shop | Code | Sensor names and aliases |
| --- | --- | --- |
| Vestibule | V | front, hamshack |
| Lobby | Li | lobby, kitchen, library |
| Classroom | Cl | class |
| Electronics | Es | electronics |
| Lockers | Lr | lockers |
| Metalshop | Mt | metal, weld, grind, machineshop |
| Backlot | Bk | backlot, general |
| Paint | Pa | paint |
| Podcast | Pd | podcast |
| Pool | Po | pool |
| Textiles | Ti | textile, leather |
| Autobay | Au | garage, auto |
| Woodshop | W | wood |
| Laser | La | laser |
| Hall | H | hall |
| Ramp | Ra | ramp |

With at least one recognized shop, WelcomePi builds the strip in memory from [the bundled tiles](welcomepi/shop_tiles/). It centers the group, caps its height at 150% of the standard strip on that screen, and shrinks it to fit. **Workshop Activity** and **Workshop occupancy** on `/stats.html` still cover all 16 shops. This mode uses the sensor names above in table order, even for hidden shops. It ignores any custom SVG aliases. The list leaves MQTT subscriptions, the physical room map and reservation filters unchanged.

If a recognized shop's file is missing or damaged, a labeled placeholder retains its position and shows occupancy. Check `sudo journalctl -b -u welcomepi.service` for the shop, filename and reason. Restore the file and run `sudo systemctl reload welcomepi` to rebuild the current selection without losing readings. A failed rebuild keeps the previous working strip. Restart the service to apply environment changes.

### Use a complete strip

If `FLOORPLAN_TILES` is unset, blank or contains no recognized shops, WelcomePi uses `FLOORPLAN_SVG_PATH` and that file's sensor labels. An unset or empty path selects `shop_indicators_strip_named.svg` in the active `welcomepi/` package. To select other artwork, set one of these in `/etc/welcomepi.env` and run `sudo systemctl restart welcomepi`.

- `FLOORPLAN_SVG_PATH="North Wing.svg"` selects a file beside the bundled default.
- `FLOORPLAN_SVG_PATH="/etc/welcomepi/North Wing.svg"` selects a persistent local file readable by the service account.

Both setup scripts and initial enrollment include regular SVG files directly inside `welcomepi/` and `welcomepi/shop_tiles/`. Adding artwork there on GitHub's `master` branch triggers publication even when only SVGs change. Enrolled Pis install the new files under their original names on their next successful update. Before publishing a filename containing spaces, refresh older enrolled Pis once by transferring the updated scripts and running `sudo bash setup.sh install`. [Update maintenance](setup-pi0.MD#recovery-and-maintenance)

Keep one labeled child group per tile inside the main group. Each label begins with the main name, followed by any aliases separated by `|`. Each tile has a white rounded background rectangle. After editing or restoring the SVG, run `sudo systemctl reload welcomepi`. At startup and on reload, a missing configured file produces an **ERROR** in the configured log and on stderr, and the kiosk tries the bundled default. If loading fails, a running kiosk keeps the previous drawing. Follow stderr with `sudo journalctl -b -u welcomepi.service -f`.

## Operation

- A fresh check-in with a name from a matching door can display the recorded first name immediately in the largest type that fits. A name-only welcome stays public until the kiosk receives the scanned card’s UID, for example in a fuller record of the same tap. The member can also tap their own active fob on the kiosk reader. An open private details screen keeps priority over a name-only arrival.
- To load the agenda, WelcomePi looks up the card UID in its directory or queries MongoDB in the background, then uses the card’s `member_id` to load the member. The card must be active and the linked member must be unmerged, fully active and unexpired. Local taps work independently of the location filter. The large welcome appears immediately. Once the kiosk verifies the member, it adds “Member through” and the Manchester-local expiration date below the name. The welcome stays large for at least three seconds from the first displayed frame, and longer while the agenda is loading. Reservations or volunteer opportunities are enough to open the agenda after that interval. If both are empty, the agenda appears when all three reads finish, including today's Eventbrite listings. Held reservations include pending and unpaid time. The day, weekday and checkout expiration use Manchester time.
- The first tap on the attached reader opens the local agenda, including after a door welcome. Lift the same fob between taps. Whenever another personal screen is available, the **Tap Again** box starts with the current count (for example, **1/2**, **1/3** or **2/3**) and alternates every two seconds with a bright red **Tap for More**. Tap during either message to advance. On a three-screen visit, the second tap opens **Checkouts Requested** and **Checkouts Held**, sorted by shop and name. Requests include open tool and group requests. Held tools include checkouts valid through today. The third tap opens the character sheet or received kudos and tool checkouts. **Suggested next steps** appears with the character sheet for participants and first in the details for other members when The Ledger has a current paragraph. After the initial local agenda finishes displaying, the kiosk also adds the complete paragraph in unused space when it fits. A door greeting or the public LAN board never includes it. When there are no kudos to display, the **Kudos received** section invites the member to send thanks with `/kudos` in Slack. **Everyone nearby can read the full kudos text, including DM-only messages.** The final screen has no box. Another tap clears it.
- Admins, Resource Managers and assigned approvers see **1/2** and reach their character sheet or kudos on the second tap. Board members follow the three-screen sequence unless assigned to a shop or tool. An admin's local screens have a maroon background. **System statistics** on the agenda lists host uptime, IPv4 addresses on active non-loopback interfaces, and the **Main script last updated** timestamp from `/stats.html`. Address lookup uses `ip` from the `iproute2` package.
- After the local agenda appears, **Checkout Requests** replaces volunteer opportunities when there are actionable individual-tool requests in the member's assigned shops or tools. Recent arrivals (past three hours) appear first, newest arrival first. The remaining rows show the oldest requests first. The list ends at the edge of the available space. An empty or unavailable queue leaves volunteer opportunities visible.
- On the Ledger character sheet, the avatar sits flush with the right edge inside the screen insets and is centered vertically. It displays at 512 × 512 pixels when there is room. On smaller screens it scales down so the whole portrait and the character-sheet text fit side by side.
- If the kiosk cannot read approver assignments, the next tap still opens the existing character sheet or kudos. Only independently verified shop assignments can supply requests during that outage. Check the kiosk's collection read grants with `sudo bash setup.sh check`.
- A different local fob takes over immediately. On a secondary page the newest other verified door arrival waits for at most the first 30 seconds after entry. A local dismissal cancels that handoff. Two idle minutes clear personal details. After four idle hours the kiosk enters the configured standby or black-screen mode. Both listeners remain active.
- **Recent check-ins** shows the five most recently seen members across all locations, each with their latest arrival in the past 16 hours. The board shows the actual minute for the first two hours. At two hours it starts rounding to the nearest 15 minutes, at four hours to the nearest half hour, and at six hours to the nearest whole hour (for example, **10 AM**). The kiosk keeps up to ten distinct members in RAM. Multiple cards linked to the same member count as one person. A first-name-only welcome can be matched to a fuller record from the same door within ten seconds. At startup the kiosk reads the window from MongoDB and merges arrivals received during that read. Thereafter it updates the cache from MQTT, ages entries out as time passes, and uses this cache on board refreshes and after reconnecting. A check-in after midnight can appear alongside arrivals from the previous evening.
- The generic board also shows lifetime approved volunteer credits including signed reversals and lists globally claimable work under **Volunteer Opportunities**. Required rows rotate through pages every eight seconds if necessary. When the check-ins and volunteer lists share a page, a spare row separates the two sections if it fits. The portal QR can grow to twice its fitted width and height by extending beyond the colored title bar. It uses only space that is clear on every page, so you can keep your phone aimed at the same spot while the lists cycle. Check-in delivery, cache rebuilds, and page cycling never generate new door records.
- To reduce monitor burn-in, the public board alternates light and dark colors and moves the portal QR through four corners. It advances when it reopens or after seven minutes on screen by default. Greetings, agendas and details each get a different layout on the next visit. Their colors and positions stay steady while you read or wait for more rows.
- A fresh check-in from any door, a distinct local fob tap, or a qualifying `LOCATION_NAME` reading brightens the awake board. It dims again after the configured interval (15 minutes by default). Greetings, personal pages and information cards stay at normal brightness. The PN532 checks for a card about every 160 ms on I²C and UART. Lift the fob between taps so the reader can detect its removal. Once authorized, an NDEF read can start immediately.
- When today’s date is visible on HDMI, a local scan turns the date **blue** while the kiosk checks the card. It turns **red** if the kiosk rejects the card, cannot verify it, or cannot read a recognized NDEF command from an unassigned tag. The next full redraw restores the normal color. Lamp updates leave the color in place. Door check-ins and the LAN board do not show this feedback.
- With a local reader connected, a qualifying location reading can show **Scan fob below for personalized recommendations** on the awake public board. The first reading can prompt immediately. Each new reminder appears at a random position inside the upright HDMI insets. It stays there through lamp updates and clears on the next full redraw or reader disconnect. LAN viewers see the ordinary board.
- The kiosk subscribes before loading both directory collections at one verified snapshot time. It buffers arriving revisions during the load. Every five minutes while awake it checks the head. An unchanged head costs one metadata read. A gap or reconnect fetches the changed IDs and applies updates and deletions through a fixed target. Cold startup, a generation change or expired history requires a full snapshot.
- During dim or sleep, scheduled reads of directory, board, station, reservations, Rails and Ledger pause. Queued periodic work is cancelled. MQTT changes, the fob reader and LAN pages continue from RAM. The same inactivity timers apply headless. Unplugging HDMI by itself leaves the read schedule active. Wake refreshes each overdue source once. Until continuity is verified, a presented fob needs a live UID and owner check before opening a personal page or accepting an unassigned information card.

### Volunteer board and Eventbrite agenda

Each awake kiosk fetches the following JSON from `RAILS_URI` and keeps successful results, including empty lists, in RAM. Member-specific volunteer eligibility is evaluated on demand.

| Screen | Rails request | RAM lifetime | Earlier refresh |
| --- | --- | --- | --- |
| Volunteer Opportunities and Tasks card | `/volunteer/bounties.json?view=welcomepi` | 1 hour | Tasks, volunteer events, repair tickets, shops, tools or Manchester midnight |
| Volunteer leaders | `/volunteer/leaderboard.json?view=welcomepi` | 1 hour | Volunteer credits |
| Today’s Eventbrite agenda | `/api/welcomepi/eventbrite/agenda` | 6 hours | Eventbrite events or Manchester midnight |

The board and Tasks card share one request. Member visits reuse the same Eventbrite agenda, including events that finished earlier today. ChangeStream2MQTT updates invalidate cached rows immediately. The kiosk combines changes to the same feed into one pending refresh, spacing change-driven reads at least 15 seconds apart. A dimmed or sleeping Pi refreshes overdue entries once on wake. A failed read keeps its retry deadline even if more notices arrive. The separate upcoming-events card continues to read the public Eventbrite and Google calendar feed.

Set `WELCOMEPI_RAILS_TOKEN` to this station’s bearer token. A station with zero reservation grants can read all three feeds. Without a token, the Pi tries both volunteer feeds anonymously and reads the Eventbrite agenda directly from MongoDB. A failed Rails request or invalid response triggers the corresponding MongoDB read. The kiosk caches a successful fallback for the usual lifetime and tries Rails first on refresh. If both reads fail, it shows **Temporarily unavailable** and retries with backoff.

Every fallback logs the feed and HTTP status or failure reason to stderr (the service journal) and configured syslog. Check `journalctl -u welcomepi.service` for the feed path. A 401 on the agenda or a 403 on a locked volunteer feed calls for checking the station token. For connection errors, check the kiosk’s HTTPS route to `RAILS_URI`. Deploy Rails first, then verify one pilot kiosk can refresh each feed on an MQTT change before updating the fleet.

## Reservation attendance and station permissions

Set `RESERVATIONS_TIMEFRAME` to the lookahead in hours (default 8). `RESERVATIONS_STRIPE_REFRESH_MINUTES` controls the fallback refresh in positive whole minutes (default 30). A registered station reads its grants and stripe together at startup and on each fallback refresh, about 48 scheduled requests per day. Reservation, catalog, member and station MQTT notices trigger earlier refreshes. A personal agenda loads once and refreshes affected sections on change. Warnings, expiration and paging use the local clock.

The kiosk combines bursts of changes to the reservation stripe and each affected agenda section over 15 seconds. A station grant change disables attendance immediately until the new grants are verified. After a station request fails, MQTT notifications cannot trigger a retry for at least 60 seconds.

For display-only signage set `RESERVATIONS_TOOLS="Table Saw,Lathe"`, `RESERVATIONS_SHOPS="Metal Shop"`, or both. Name matching is case-insensitive and additive. During an HTTPS outage a registered Pi uses its last successful scope, stored per credential in its systemd state directory, or the local lists if no scope was ever received. An empty grant remains empty. Scans resume after successful authentication. A rejected credential clears the scoped display.

The public HDMI and LAN stripe shows the booking title, member's first name and last initial, resources and Manchester times. **Pending** appears in orange and **Unpaid** in red. A bright red start time means the booking has started and the member has yet to check in. A bright red end time means less than 30 minutes remain. Both warnings can appear together. The information card and personal agenda put matching bookings first.

| Principal | Grant needed for reservation attendance |
| --- | --- |
| WelcomePi on the portal | Verified HTTPS to the portal configured by `RAILS_URI`. The Pi reads grants and stripe rows at `GET /api/welcomepi/station`, and uses the reservation display and preview endpoints. Only `POST /api/welcomepi/reservations/confirm` writes attendance. |
| WelcomePi on MongoDB and Redis | Retain the existing collection-scoped MongoDB `find` grants. Rails owns the Redis cache, credentials, audit events and booking writes. |
| WelcomePi on MQTT | Subscribe to the station change topics and the reservation, catalog, checkout and membership changes in the broker guide. WelcomePi accepts both ID-only and full-document station notices. The bridge publishes notifications. [Broker ACLs](MQTT.MD) |

1. Configure the broker ACLs for the installed bridge. Deploy the bridge station filter to keep station documents off MQTT. Create indexes with `bundle exec rails runner 'WelcomepiStation.create_indexes'` and `bundle exec rails runner 'ReservationAttendanceReceipt.create_indexes'`. Deploy Rails with MongoDB transaction support and Redis, install the updated Whenever schedule, and deploy the portal and kiosk.
2. In **Member Portal Settings → WelcomePi Stations** select **Add station**. Enter a unique name and 64 hexadecimal characters or choose **Generate**. Copy the token before selecting **Save**. Install it as `WELCOMEPI_RAILS_TOKEN` in the Pi’s mode-0600 `/etc/welcomepi.env` and restart `welcomepi.service`. MongoDB stores only the SHA-256 digest.
3. Select a shop, then **Entire shop** or individual tools. Choose **Add grant** and **Save**. A station starts with empty grants. Remove individual grants in **Edit station**. **Replace token** immediately invalidates the previous token. Update the Pi’s secret and restart its service after rotation. **Delete station** requires confirmation and revokes access permanently. Changes appear under **Settings & system** in the audit log.

Tap an active member fob and the unassigned **Reservations** NDEF card on the attached PN532, in either order within 30 seconds. The member must own an approved, fee-free or fully paid booking that is ongoing or starts within 30 minutes. Another member's ongoing held reservation for an overlapping resource blocks that booking. Early check-in records arrival. Once a checked-in booking starts, scanning both cards again ends it immediately and releases the rest of its time. The booked fee is retained. A multi-tool reservation releases all of its tools together.

Look for **You have Checked In** with the scheduled end time or **You have Checked Out** with the actual end time. These confirmations appear on HDMI after Rails commits. A failed confirmation calls for checking the current reservation before scanning again. If the stripe appears but scanning offers no action, check the Pi token and the station’s portal grants. Check HTTPS access for service failures. A single fob or a door arrival cannot confirm attendance.

### Information cards

Use a readable ISO 14443-A (Type A) NDEF tag with a UID absent from the member card directory. Write a URI or Text record, then hold the tag steady on the local PN532. The first URI ending in a command below wins. If no URI matches, the reader uses the first NFC Forum Text record whose entire value matches a command. Both checks ignore letter case and preserve record order within each type. For example, the URI `https://example.org/RATES` and the Text value `Rates` both open Membership Options. The Text values `kiosk/rates` and `rates ` fail because of the prefix and trailing space. WelcomePi never follows the URI.

For **MIFARE Classic 1K or 4K**, use an NDEF writer that supports Classic. The kiosk reads the [MIFARE Application Directory](https://www.nxp.com/docs/en/application-note/AN10787.pdf) and follows its [public NFC sector mapping](https://www.nxp.com/docs/en/application-note/AN1305.pdf) on both UART and I²C. It never writes to the card. Private sectors and commands stored as arbitrary block data are unsupported.

| Command | Information on screen |
| --- | --- |
| `tool` | [Tool Discovery](#tool-discovery) shows one tool, its floor and a collectible card. |
| `floorplan` | [Room activity](#room-activity-floor-plan) shows the floor plan and recent camera images until local occupancy expires. |
| `wild` | Each distinct tap picks one of the ten original information screens at random. The same screen can appear twice. The floor plan is excluded. |
| `eventbrite` | Ongoing and upcoming Eventbrite and Google events in the portal’s 31-day public feed. Each row shows its name and time. Eventbrite rows also show ticket availability. A venue of “silent reminder” hides the occurrence. |
| `tasks` | Available volunteer tasks, with task number, title, description, credit value, shop and prerequisite tools where applicable. |
| `checkins` | Recorded door check-ins in the past 24 hours, newest first, including repeat visits. Each row shows the first name, last initial when known, and Manchester-local date and time. |
| `rates` | The signup page’s **Membership Options**, with active promotions first, then regular plans. Includes prices, descriptions, household coverage and promotion end dates when available. |
| `reservations` | Ongoing bookings across shops and starts within `RESERVATIONS_TIMEFRAME` hours (default 8). Shows title, short member name, shop/tools, time range and status. Current bookings are marked **In progress**. |
| `skills` | **What Makers Are Learning**. The word cloud starts with 24 hours and expands automatically to seven or 30 days when few tools have new sign-offs. Lift and retap to look back up to 90 days. |
| `busytimes` | **Busy Times**. A weekday-by-hour heatmap of recorded check-ins that fills from one to seven days. |
| `workshopactivity` | **Workshop Activity**. Two hours of sensor readings by workshop. |
| `impact` | **This Week at the Makerspace** shows community totals for the past seven days. The spotlight at the top cycles through the positive totals and their explanations once a minute. |

The Tasks card uses the shared hourly bounty data. For other lists the kiosk reads the list when it opens and every five minutes by default. To change the interval, set `WELCOMEPI_INFORMATION_REFRESH_SECONDS` in `/etc/welcomepi.env` and restart `welcomepi.service`. A fresh MQTT change relevant to the open list starts a refresh within 30 seconds. For example, a reservation change refreshes the reservations card. Long lists turn pages every eight seconds.

The nine list and activity screens return to the public board after 15 minutes. Holding or retapping a fixed list card preserves its original deadline. A different local card ends the session immediately. A second information card opens its own screen, an eligible member fob opens its welcome, and a blank or unmatched card returns to the board. A fresh check-in on either MQTT feed also ends the session immediately, including one from a door excluded from welcomes. The kiosk then applies its usual greeting rules. Replayed or retained check-ins leave the screen in place.

For a wildcard card, choose **Text** in the writer and enter just `wild`. A standard well-known `T` record with language `en` has seven payload bytes (`02 65 6e 77 69 6c 64`). WelcomePi also accepts an empty language code or just the four ASCII bytes `77 69 6c 64` in a well-known `T` record. A MIME `text/plain` record does not run a command.

To diagnose a tap, run `sudo journalctl -b -u welcomepi.service -f` on the Pi and hold the tag steady.

1. Look for **No matching member card, reading NDEF**. After confirming the same card is still present, the kiosk prints the PN532’s SAK, ATQA and UID length. It omits the UID itself. A skipped read, card removal, activation failure, missing or unreadable data, empty message or decoding error also produces a diagnostic.
2. Check the record types and ID and payload byte counts. The reader lists up to 16 records and checks the entire message. For the first Text record it shows the language and encoding or identifies raw ASCII. It previews up to 80 UTF-8 bytes of that Text value and of the first URI if that URI fails to match. Control characters are escaped. These diagnostics go to stderr only. Check for private content before sharing journal excerpts.
3. Look for `NDEF TEXT matched command 'wild'` and the randomly chosen screen after verification. A matching URI takes priority. If no command matches, check for extra characters in the Text preview. If there is no NDEF data, verify the tag format with a tag reader.

On Classic, a typical 1K card shows `NDEF target SAK=0x08 ATQA=0x0004 UID length=4`, then `Reading MIFARE Classic` and the starting sector or a failure reason. The reader also recognizes 1K SAK `0x88` and 4K SAK `0x18`. If the directory is unavailable, its CRC fails, or it lists no NFC application, check that the writer created a standard, publicly readable Classic NDEF message.

If a phone reports Classic but the Pi reports `Type2Tag`, compare the SAK and ATQA from both devices before rewriting the card. For SAK `0x00` with no NDEF data, the Pi polls once more and prints `NDEF retry target` if the full UID still matches. It checks the new SAK for Classic again. If the card still reports Type 2, the journal distinguishes an unreadable header, a missing or unsupported NDEF mapping and an unreadable message. If no target details appear, check `systemctl show welcomepi.service -p MainPID -p ExecMainStartTimestamp` and compare the PID with a fresh tap in the journal.

An expired or disabled member fob still belongs to the member-card flow. For a list that fails to load, check HTTPS connectivity for events, rates and tasks, the station credential for a locked volunteer feed, Rails database access for MongoDB fallback, check-ins, reservations, Busy Times and Skills, and both database connections for impact. The next refresh retries the read.

#### Tool Discovery

Tap a verified, unassigned `tool` tag. The display shows the full floor for two seconds, highlights the shop for two seconds, zooms into the shop for two seconds and, when mapped, moves closer to the tool over 1.5 seconds. A marker on a parent cabinet or shelf means **Approximate location**. Without a placement you see **Shop location only** or **Location unavailable**. After a five-second hold the collectible pops into view over 0.4 seconds. The LAN viewer stays on the public board.

The 90-second countdown begins when the full card reaches HDMI. Read the tool and shop status before use. Extra details turn every eight seconds. Lift and retap the same tag for another tool. The visit ends on timeout, when no unseen tools remain, on a fresh door check-in, or on a different tag. A member fob during the map opens the normal greeting. A `wild` tag draws a new command on each tap, even after drawing Tool Discovery.

While the collectible is visible, tap your active member fob for a Slack DM with the displayed card image, shop and tool name. When checkout is required and you have no current checkout, open the tool link in the message, sign in and select **Request checkout**. The fob tap grants no checkout. **Card collected!** means Slack confirmed the attachment. The display moves on to a new tool. **Could not send to Slack** returns to the same card with its existing deadline. Check the member's unique active Slack link, configured exclusions and the bot's [DM](https://docs.slack.dev/reference/methods/conversations.open/) and [file upload](https://docs.slack.dev/reference/methods/files.completeUploadExternal/) permissions. No Ledger opt-in is needed. Failed sends have no automatic retry.

Before rollout, [grant the Pi read access to locations](MQTT.MD#tool-discovery-database-grant). The catalog is a read-only snapshot for this visit. Visible tools in visible shops stay eligible when open or out of service. Each tool with at least one eligible assigned approver has three times the selection weight of other tools. The display lists tagged Resource Managers first, then eligible assigned approvers once per person. It shows public descriptions, requestor annotations with shop fallback, and visible prerequisite names. Private notes, contact details, gallery references and checkout records are excluded. Only the delivery worker checks whether the recipient holds this checkout.

The kiosk uses the date-seeded photo on the public Rails tool page, falling back to Rails' short-link QR at `/api/tool/:id/public.svg`. If the shortcode service fails it encodes the full public URL locally. The three `welcomepi/floor-*.svg` files must match `app/assets/images/shopFloorPlans/`. Copy them together when changing the maps. The kiosk rasterizes each floor once into RAM with the installed `rsvg-convert`. Catalog, map, artwork and DM work run off the display thread.

#### Tool Discovery commissioning

From a checkout in `tools/WelcomePi` with the kiosk dependencies installed, generate synthetic examples with `PYTHONPATH=. python3 tests/tool_preview.py --previews /tmp/tool-previews`. The demo uses a drawn tool and an example QR. Run `--desktop --repeats 3` in place of the preview arguments for an offscreen timing check.

On an original Pi Zero W, use a test display at 1280×720, stop the kiosk service for exclusive KMS access and run the following from the checkout with its Pi Python environment. The script uses synthetic data, rotates through both orientations, prints the pulse/zoom and reveal rates and reports current and peak RSS after each tool. It interrupts a zoom with a synthetic warm fob. Restore the service after the run.

```sh
PYTHONPATH=. python3 tests/tool_preview.py --hdmi --repeats 12
```

Target 10 fps, require at least 8 fps per animation measurement and at most 500 ms to the warm greeting. Confirm current memory levels off after all three floors are cached. Repeat with a physical fob during a zoom and check **Welcome frame submitted** in the service log. Verify configured insets and hotplug recovery during the map and card, the unchanged LAN board, a real QR destination, a test member's DM with and without an existing checkout, and an unlinked fob. Confirm a held tag does nothing and the 90-second timer begins after the reveal. Keep this hardware check open until the actual device passes.

#### Activity cards

**Skills** counts new sign-offs for visible tools and workshops. The first tap checks the past 24 hours. If fewer than four different tools have new sign-offs, the kiosk checks seven days, then 30 days if the count is still below four. The automatic search stops at 30 days even if the cloud is empty. Multiple sign-offs for the same tool affect its font size but count as one tool. The kiosk excludes revoked sign-offs, renewals and reinstatements.

The heading shows the selected period. Lift and retap the same Skills card to move to the next longer period among 3, 30, 60 and 90 days. A seven-day cloud advances to 30 days and a 30-day cloud advances to 60 days. Refreshes keep the selected period. Further taps at 90 days leave the cloud in place. Each tool uses its shop color from `GET /api/public/shop_colors`, with the last successful palette or built-in colors available offline.

On each read the kiosk scores each tool by adding up its sign-offs. A sign-off contributes **10 points** through 15 minutes, **4** after 15 minutes through two hours, **2** after two hours through 24 hours, and **1** after 24 hours. These points only affect the word cloud.

While Skills is open, a [live checkout notice](MQTT.MD#what-crosses-the-broker) triggers an immediate database refresh. The last eligible approval received gets a score one point above the highest other tool, including when several tools are approved together. It keeps first place across retaps and refreshes until another eligible approval arrives, that checkout is revoked or deleted, or the visit ends. Revocation recalculates the cloud. A tool with other sign-offs can remain visible.

The cloud stays on one screen. Tools from the same workshop appear together in the shop’s color. Font size follows a logarithmic scale. When space permits, the highest-scoring tool has letters three times as tall as the lowest-scoring one. The layout reserves the top 10% of the maximum font size for a live approval when it fits, so even a one-point lead is visible. Ties receive the same size. The layout leaves more space between workshops than within each group. A color key identifies the workshops.

Long names wrap at spaces. When space is tight, the screen compresses the font-size range, then shortens names by dropping the whole words “station,” “electric,” “metal,” “wood,” and “machine.” Higher scores take priority. Ties favor workshops with fewer displayed tools. A footer counts additional tools that had checkouts.

**Busy Times** counts each recorded door check-in, including repeat visits. The columns show Manchester local hours, and the rows run Sunday through Saturday. The display reads the newest 24 hours first, then adds one day at a time through 168 hours. Pale green means zero recorded check-ins. Slashed cells indicate hours outside the loaded data. A read error keeps completed cells visible until the next retry.

**Workshop Activity** shows the peak sensor signal reported for each workshop in twelve ten-minute intervals ending with the current interval. It refreshes once a minute. A slashed interval means no valid live message was received. A pale interval records an explicit zero. History starts at kiosk startup and uses live MQTT receipts, independent of the current lamp colors and their fade timer.

On a commissioning Pi Zero W at 720p, test both orientations and the configured insets. Watch Busy Times fill, interrupt a history read, and retap Skills rapidly during slow reads. With a dense 90-day cloud open, sample the daemon with `top -p "$(systemctl show -p MainPID --value welcomepi.service)"` over the 15-minute visit. Check CPU and resident memory against the board, and verify a warm fob submits its greeting within 500 ms during a chart read and a LAN image encode.

#### Weekly impact

| Statistic | Records included in the total |
| --- | --- |
| Tool sign-offs | New tool clearances granted during the week. Revoked sign-offs, renewals and administrative reinstatements are excluded. |
| Volunteer points | Approved credits plus signed reversals recorded during the week. |
| Group quests completed | One Ledger completion receipt per verified group quest. |
| Events hosted | Public Eventbrite occurrences that ended during the week and closed volunteer events. Each source counts its own occurrences. Dated volunteer events use the last seven Manchester calendar dates, including today. Undated events use their closure time. |
| Kudos granted | Each accepted Ledger kudos counts once, including private thanks and kudos that earned no XP. Only the total appears. |
| Tours conducted | Verified, completed volunteer tasks whose title contains `tour`, ignoring case. Each completed repeat counts separately, using the time the volunteer submitted completion. |
| New members joined | Members with a start date in the window and the dashboard’s `activeMember` or `pending` status. Merged duplicates and landlord/fob placeholder records are excluded. |

Totals are rounded to the nearest whole number, with halves rounded up. Only positive displayed totals appear. If both sources return no positive totals, the screen reads **No activity recorded in the past seven days.** If a database is unavailable, the screen names the unavailable source and shows any totals it could read.

The one-minute spotlight uses the totals already on screen. Relevant makerauth MQTT changes trigger early reads. Ledger grants and completions appear on the next data refresh. [MQTT topics and grants](MQTT.MD#what-crosses-the-broker)

### Raspberry Pi OS screen blanking

WelcomePi runs directly on KMS. On Raspberry Pi OS Lite, the installer sets `consoleblank=0` for the text console at the next boot. Existing installations with `WELCOMEPI_IDLE_DISPLAY=standby` in `/etc/welcomepi.env` keep that setting after an update. To use the black-screen default, remove the line and run `sudo systemctl restart welcomepi.service`.

If the Pi also runs the Raspberry Pi OS desktop, open a terminal as the desktop user while the session is active. From the updated `~/WelcomePi` setup directory, run `sudo bash setup.sh desktop-blanking off`, then log out and back in. The command uses the OS's `raspi-config` setting for X11 or the running Wayland compositor (labwc, or Wayfire on Bookworm). Use `desktop-blanking on` to enable the OS timer again. WelcomePi needs direct access to the display when its service runs. [Raspberry Pi screen blanking](https://www.raspberrypi.com/documentation/computers/configuration.html#screen-blanking)

## Verification

Run from this directory on a development machine with Python 3.11 or newer. The suite uses synthetic documents, a fake clock, a memory-backed display, and the publisher's wire format. To exercise the queries against a **disposable local MongoDB**, set `WELCOMEPI_TEST_MONGO_PORT` to its loopback port. Each test creates and removes only its randomly named test databases.

The occupancy tests render the bundled artwork. Install `rsvg-convert` on the test machine's PATH (`librsvg2-bin` on Debian).

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-test.txt
.venv/bin/python -m unittest discover -v -s tests
```

On each target model, verify the following using test accounts and fobs.

1. Boot with HDMI connected, then unplug and reconnect it. Check native resolution and landscape, left, and right orientation. Scan the QR at room distance, first while signed out and again with an existing portal session. Both should reach Home, with sign-in when required.
   On Pi 4B and Pi 5, connect both monitors. Test `0` and `1` in turn, restarting the service each time. Check that only the selected monitor shows the kiosk. Unplug it, trigger a welcome, and reconnect it. Check stderr and the configured log for the cable warning and recovery on the same port. Verify that a welcome never appears on the other monitor. Repeat standby and wake on each socket.
2. Compare the PN532 UID against a known door scan through the resulting first-name welcome. Hold the card steady, remove and retap, then dismiss. Repeat starting at the door. Test a second member just before and after the 30-second handoff. Check that a local tap leaves door history unchanged.
   With location patterns configured, try an included and an excluded door. Both should update the member's single **Recent check-ins** entry. Only the included door should open the welcome. Check the log for the excluded location. At the included door, send a name-only check-in and then a fuller record of the same tap containing the UID of an active test fob. Confirm the large first name appears before the UID arrives and the verified expiration date appears underneath it. Confirm the agenda opens only after it is ready and the greeting has been visible for at least three seconds. On a three-screen local visit, watch **1/3** switch to a bright red **Tap for More** after two seconds and back after two more. Retap during the prompt. Check that **2/3** appears first and alternates the same way. Repeat with a **1/2** visit. Check that the box disappears on the last screen of each visit. Repeat with two test members who share a first name and confirm each fob opens its owner’s agenda. With private details open, confirm a name-only arrival leaves that view in place.
3. Verify the first frame with a warm directory and slow agenda reads. Check that a long first name fits the welcome screen in both landscape and portrait, then shrinks into the header as the agenda loads. Repeat with a member who has no reservations. The **Welcome frame submitted** log duration measures scan recognition to frame submission. Target 500 ms or less on the awake screen. Measure the monitor's physical wake delay separately.
4. Check a participant's current private avatar, rank-icon fallback, DM-only delivered kudos, and a checkout expiring today. Exercise I²C, UART and reader-absent boots. Verify a door welcome in MQTT-only mode. Interrupt MongoDB and MQTT individually, check the reported errors, and restore each service. Verify that revoked cards and expired memberships stop opening personal pages.
5. Leave both inputs idle. Inspect the generic board after two minutes. After four hours in `standby` mode the monitor may show **No Signal**. In `black` mode, confirm the entire picture is black and `kmsprint` still shows an active mode on the selected connector. Tap an eligible local fob once and confirm the greeting appears. Repeat from idle with a fresh check-in at a welcome-enabled door. In standby mode, a failed wake retries every two seconds while the monitor reports itself disconnected.
6. On a commissioning kiosk, set `WELCOMEPI_LAYOUT_INTERVAL_MINUTES=1` and `WELCOMEPI_DIM_AFTER_MINUTES=1` in `/etc/welcomepi.env` and restart `welcomepi.service`. On the awake public board watch the QR visit each corner, compare the light and dark layouts, and scan the QR with a phone at room distance on both the bright and dim board. Where there is room, check that the QR extends past the colored title bar and that nearby labels remain fully visible. On a multipage board, keep the phone aimed at the QR through a page change and confirm it stays in place. Use eligible test taps to revisit the greeting, agenda and private details in both orientations. Check that the layout changes across visits, stays at normal brightness while reading, and preserves the required rows across the eight-second page cycle.
7. Let the board dim again between trials. Try a fresh check-in from a history-only door, then a new local presentation of an unrecognized fob. Each should brighten the same page. Repeat with an eligible fob and confirm that the greeting appears at normal brightness. A held fob and replayed arrivals should allow the board to dim. Restore the installation's chosen values and restart the service after the check.

8. On each commissioned reader transport (I²C and UART), use unassigned NDEF test tags. Try all eleven information commands and `wild`, including a mixed-case URI and a text-only tag. With both record types on one tag, verify a recognized URI wins and an unrecognized URI allows an exact Text match. Check that a prefixed Text value fails. Compare the journal’s matched command and launched screen with HDMI, including for `wild`. Repeat with a blank tag and an assigned test fob. Confirm a long list pages and compare events and rates with the public portal. With at least two positive impact totals, watch the top statistic change after 60 seconds on the installed display.
9. From a list screen try a different command tag, an eligible fob, a blank tag, and fresh check-ins from included and excluded doors. In standby or black-screen mode, tap a command tag and verify the list opens. In a quiet 15-minute session, remove and retap that same tag partway through. Check the board returns at the original deadline.
10. On a commissioning kiosk with the information-card MQTT grants, open the tasks card. Edit a visible test task's description and verify the kiosk reloads it within 30 seconds of the change reaching the broker. To check the ordinary information-card timer, set `WELCOMEPI_INFORMATION_REFRESH_SECONDS=20` and restart the service. With the broker disconnected, open the Reservations card and verify that an edit to a visible test booking appears on its next refresh. Restore the connection and the usual interval afterward.

11. On a commissioning Pi Zero, start without HDMI and open the LAN viewer. Reconnect the monitor and reload the viewer during a local greeting, a card session, and after dimming. Confirm the web image always shows the full-brightness public board. During a board page change, repeat the warm-cache fob test in step 3 and check the 500 ms greeting target while the Pi encodes the full-HD image. After a real door scan, compare the two scan times and the MQTT receipt times on `/stats.html`.

For the floor plan, verify landscape and portrait HDMI with test feeds. Check that a fresh floor plan tap reveals images on a station with idle photos disabled. Try a second camera during a QR wait, a failed image, a check-in and an MQTT reconnect. Check that the LAN viewer stays on its board and the Pi remains responsive as images fade.

The [wiki release patch](wiki-release.patch) updates **Check-In Activity**, **Troubleshooting** and **WelcomePi updates**. Release these pages once the entrance display runs the Room activity floor plan and the ten original information screens with the updated Skills ranges and live scoring, the wildcard, the NDEF diagnostics, the **Tap for More** prompt, the board updates and the LAN viewer, the matching setup script and updater are deployed, and the cached Rails feeds are running on the pilot kiosk. In a current WikiPages checkout, fetch `master`, apply the patch on a branch with `git apply --check` then `git apply`, and open the normal wiki pull request.
