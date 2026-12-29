# Bring up WelcomePi on a Pi Zero W at 720p

For a dual-HDMI board, follow [Install on a Pi 4 or Pi 5](README.md#install-on-a-pi-4-or-pi-5).

Use the original Raspberry Pi Zero W, Raspberry Pi OS Lite **32-bit (Trixie or Bookworm)**, a PN532 in I²C (IIC) or UART mode, and an HDMI monitor that accepts **1280×720 at 60 Hz**. Allow access from the Pi's network to your existing MongoDB databases and MQTT broker. Have a consenting member with a working door fob available for the two acceptance checks. You can also run the display from door check-ins alone.

| Where | What to run |
| --- | --- |
| Workstation with the Rails checkout | Raspberry Pi Imager, then [workstation/setup.sh](workstation/setup.sh) to copy the kiosk files over SSH. |
| Pi Zero W | [setup.sh](setup.sh) installs the software, builds the virtual environment and configures the next boot. It also checks the installation, observes a real MQTT arrival, and enrolls a working kiosk for automatic updates. |

## 1. Flash the microSD card on the workstation

1. Install **Raspberry Pi Imager**. The transfer script needs Bash, OpenSSH and tar. On Windows, use **Git Bash** from Git for Windows. On macOS or Linux, use a terminal with those commands available. Check with `bash --version`, `ssh -V` and `tar --version`. [Raspberry Pi Imager](https://www.raspberrypi.com/software/) · [Git for Windows](https://gitforwindows.org/)
2. Insert a microSD card. A 16 GB card gives the OS, virtual environment and package updates room. In Imager select the **Zero W** or Zero family, then **Raspberry Pi OS Lite (32-bit)** for Debian 13 (Trixie) or **Legacy Lite (32-bit)** for Debian 12 (Bookworm). Confirm the description says **no desktop**. [Official OS images](https://www.raspberrypi.com/software/operating-systems/)
3. In OS customisation, use hostname **welcomepi**, create the operator login **makeradmin**, and set a password. Enable SSH and select your public key or password authentication. Reserve the separate username `welcomepi` for the installed service. Configure your **2.4 GHz** Wi-Fi SSID and password, the correct wireless country, and timezone **America/New_York**. Substitute your chosen operator name and hostname in the commands below. [Imager setup](https://www.raspberrypi.com/documentation/computers/getting-started.html) · [Zero W networking](https://www.raspberrypi.com/documentation/computers/zero.html)
4. Select the microSD by **capacity and device name**. Writing erases that card. Write the image, let Imager verify it, and eject it.

## 2. Wire the PN532 while power is disconnected

Set the breakout's switches or jumpers to **I²C** or **HSU / UART** using the markings for that exact board. Wire only the chosen interface. Use a soldered GPIO header on the Zero W. Pin numbers below are **physical header pins**.

| Pi Zero W | PN532 breakout | Connection |
| --- | --- | --- |
| Pin 6, GND | GND | Common ground |
| Pin 3, GPIO2 / SDA | SDA | I²C data |
| Pin 5, GPIO3 / SCL | SCL | I²C clock |
| Pin 8, GPIO14 / TXD | RX / RXD | UART, Pi transmits to reader |
| Pin 10, GPIO15 / RXD | TX / TXD | UART, reader transmits to Pi |
| Pin 1, 3V3 | 3.3 V supply input | Use this connection only on a breakout rated for 3.3 V supply and within the Pi's supply budget. |

Use **3.3 V logic** for both interfaces, including any SDA/SCL pull-ups. If the breakout specifies a different VIN, follow its manual for power and level shifting. Connect the monitor to the Zero's **mini HDMI** socket, select that input, insert the microSD, then connect the regulated 5 V supply to the micro-USB port marked **PWR IN**. [Pi GPIO specifications](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#gpio) · [Zero W ports and header](https://www.raspberrypi.com/documentation/computers/zero.html)

## 3. Copy the kiosk from the workstation

Let the first boot finish. From the workstation, connect once to confirm the SSH login. If `.local` does not resolve, substitute the Pi's DHCP address in both commands.

```sh
ssh makeradmin@welcomepi.local
```

At the Pi prompt, run `cat /proc/device-tree/model; echo`, `grep VERSION_CODENAME /etc/os-release` and `dpkg --print-architecture`. Expect **Raspberry Pi Zero W**, either **trixie** or **bookworm**, and **armhf**. Run `exit` to return to the workstation.

From the **makerspace-rails-2026 checkout containing this guide**, run the transfer. It places the deployable sources, scripts and example configuration in the operator's `~/WelcomePi` on the Pi. You can repeat it to send an updated checkout.

```sh
cd tools/WelcomePi
bash workstation/setup.sh makeradmin@welcomepi.local
ssh makeradmin@welcomepi.local
```

## 4. Install on the Pi

At the **Pi's SSH prompt**, start the installer.

```sh
cd ~/WelcomePi
sudo bash setup.sh install
```

The installer installs the full KMS bindings, `kmsprint` and `edid-decode`, Pillow, PyMongo and DNS support, Paho MQTT, QR generation, I²C tools, serial and USB libraries, DejaVu Sans, CA certificates, time-zone data and Python venv support. It creates the service account, installs the unit with I²C and UART access, and creates a mode-0600 `/etc/welcomepi.env` on first install. MongoDB, ChangeStream2MQTT and the broker run on their existing hosts. It tries to install Roboto separately. If this fails a warning appears and DejaVu Sans remains available.

**For an I²C reader**, run `sudo raspi-config nonint do_i2c 0` before the reboot in step 5. After reboot the default header bus appears as `/dev/i2c-1`. WelcomePi gets the chip's firmware identity at Linux address `0x24`. Some breakout manuals print the equivalent wire bytes `0x48` (write) and `0x49` (read). Linux configuration takes the 7-bit address. A UART-only or door-only installation can leave I²C disabled. [Raspberry Pi interface settings](https://www.raspberrypi.com/documentation/computers/configuration.html#i2c) · [NXP PN532 manual](https://www.nxp.com/docs/en/user-guide/141520.pdf)

These are the virtual environment and dependency installation commands the installer runs from the staged source directory.

The installer also provisions `rsvg-convert` from `librsvg2-bin` and the service's artwork reload command. For an enrolled Pi, transfer the updated installer and run `sudo bash setup.sh install` during host maintenance before rolling out the occupancy lamps. Allow read access to both floorplan topic spellings. During commissioning, check a sensor reading on the board and in `/stats.html`, then tap a fob while readings are arriving and check the welcome frame timing in the log. [Workshop lamps](README.md#workshop-occupancy-lamps)

To [choose individual tiles](README.md#choose-individual-tiles), set `FLOORPLAN_TILES=Laser,wood,Mt` in `/etc/welcomepi.env` and restart the service. Check that all three icons appear. If you see only labeled placeholders, verify that the active package contains the SVGs in `welcomepi/shop_tiles/`. Use the updated transfer and install scripts for a fresh Pi. Enrolled Pis get the tiles with the runtime update.

```sh
sudo /usr/bin/python3 -m venv --system-site-packages /opt/welcomepi/.venv
sudo /opt/welcomepi/.venv/bin/python -m pip install -r requirements.txt
```

The venv inherits the Pi distribution's **python3-pil** (Pillow) and **python3-kms++** (pykms). Pip installs the remaining requirements, including **nfcpy 1.0.4**. The installer prints the imported Pillow version. You can confirm which interpreter and Pillow version the service uses with the following command.

```sh
/opt/welcomepi/.venv/bin/python -c 'import sys, PIL, pykms, nfc; print(sys.prefix, PIL.__version__)'
```

For the next boot, the installer enables the GPIO UART and full KMS, gives HDMI mode selection to the kernel, removes the GPIO serial login console and normally sets `video=HDMI-A-1:1280x720@60 consoleblank=0`. It keeps the first copies of `config.txt` and `cmdline.txt` beside the originals in `/boot/firmware`, with suffix `.welcomepi-backup`. On a stock Zero W, `enable_uart=1` stabilizes the mini UART clock and Bluetooth keeps its existing assignment. [KMS display mode](https://www.raspberrypi.com/documentation/computers/configuration.html#set-the-kms-display-mode) · [Primary UART configuration](https://www.raspberrypi.com/documentation/computers/configuration.html#configure-uarts)

Run `sudo welcomepi-resolution` to see the panel's native resolution and the active resolution if different. To try the monitor's own mode, run `sudo welcomepi-resolution --reset-to-native`. To restore 720p60, run `sudo welcomepi-resolution --use-welcomepi-preferred`. Reboot when prompted and verify the new mode. Reinstalling reapplies 720p60 even on a headless Zero W. A combined setting such as a resolution with rotation may require review. [HDMI selection, backups and warnings](README.md#check-and-change-hdmi-resolution)

## 5. Configure the site connections and reboot

```sh
sudoedit /etc/welcomepi.env
```

Replace the sample hostnames and every `REPLACE` value with site-provisioned settings. Enter secrets in the editor. The file is read by systemd and can contain characters with special meaning to an interactive shell.

| Setting | What to supply |
| --- | --- |
| `RAILS_URI` | HTTPS base URL for the public events and rates feeds, station grants, reservation displays, and check-in/out. Unset or blank uses `https://members.manchestermakerspace.org`. To use another portal, set e.g. `RAILS_URI=https://portal.example.org:8443` in `/etc/welcomepi.env` and run `sudo systemctl restart welcomepi.service`. The Pi must trust the portal’s TLS certificate. |
| `WELCOMEPI_RAILS_HTTP_HEADERS` | Optional comma-separated list such as `"X-Site: Manchester, X-Kiosk: welcome-pi2"` for every portal request. Unset or blank adds none. For values containing commas, use a JSON list. [Format and reserved names](README.md#rails-request-headers) |
| `MLAB_URI` | Read-only Rails MongoDB URI. Include the database watched by ChangeStream2MQTT in the URI path, commonly `/makerauth`. |
| `LEDGER_URI` | Read-only MongoDB URI with the actual Ledger database in its path. Include the correct `authSource` and TLS options where required in each URI. Percent-encode reserved characters in URI usernames and passwords. |
| `MQTT_HOST`, `MQTT_PORT`, `MQTT_TLS`, `MQTT_USERNAME`, `MQTT_PASSWORD` | Broker and subscribe-only credentials for this Pi. The example uses TLS on port 8883 with the OS trust store. |
| `IOTPLOTTER_FEED_ID`, `IOTPLOTTER_API_KEY` | Optional [hourly reader counts](README.md#hourly-reader-counts). Use a separate feed per Pi. Leave either value empty to disable. The installed unit supplies `RUNTIME_DIRECTORY` for restart recovery. An existing directory in `XDG_RUNTIME_DIR` takes precedence. |
| `MQTT_CAFILE` | For a private CA, set the path to its public PEM certificate or CA bundle on the Pi, readable by `welcomepi`. [MQTT configuration](MQTT.MD#configure-the-pi) |
| `MQTT_INSECURE`, `SNAPSHOT_INSECURE` | Use `1`, `yes`, or `true` (case-insensitive) to skip certificate and hostname verification for the corresponding connection. Other values and unset resolve to false and appear in the startup log. |
| `WELCOMEPI_LOCATION_PATTERNS` | To welcome only selected doors, set a JSON list of case-insensitive regexes, e.g. `WELCOMEPI_LOCATION_PATTERNS='["^Main Entrance$"]'`. Matching uses `where`, then `reader`, then `blank:`. Leave unset to welcome all locations. An empty list disables door welcomes. A fresh check-in from any location dismisses an information card. |
| `WELCOMEPI_NFC_PORT`, `WELCOMEPI_ROTATION` | Use `/dev/serial0` and `auto` for the initial setup. If the pixels need rotating for the physical mount, choose `left` or `right`. Either direction also lays out the LAN board upright at 1080 × 1920. |
| `WELCOMEPI_IDLE_DISPLAY` | Defaults to `black`, which displays solid black and keeps HDMI active after four idle hours. Set `standby` for HDMI standby. The installer disables console blanking on Lite. A Pi with a desktop also has a [desktop screen blanking setting](README.md#raspberry-pi-os-screen-blanking). |
| `WELCOMEPI_INFORMATION_REFRESH_SECONDS` | Positive whole seconds between ordinary information-card reads. Defaults to 300 (five minutes). Tasks shares the hourly volunteer feed. A relevant MQTT change starts an earlier refresh within 30 seconds. |
| `WELCOMEPI_RAILS_TOKEN` | Enter the token issued for this kiosk in Portal Settings to use protected volunteer feeds and the cached Eventbrite agenda. [Feed lifetimes and recovery](README.md#volunteer-board-and-eventbrite-agenda) |
| `WELCOMEPI_I2C_BUS`, `WELCOMEPI_I2C_ADDRESSES` | Defaults to `/dev/i2c-1` and `0x24`. For an address translator, enter its documented 7-bit addresses in probe order, separated by commas. |
| `WELCOMEPI_SYSLOG_HOST`, `WELCOMEPI_SYSLOG_PORT` | Leave both unset for local syslog. For direct UDP delivery set both, for example `WELCOMEPI_SYSLOG_HOST=192.0.2.10` and `WELCOMEPI_SYSLOG_PORT=514`. Substitute your collector's IPv4 or IPv6 address and listening UDP port. |
| `EVENTBRITE_ORGANIZATION_IDS`, `SLACKIDS_INELIGIBLE`, `WELCOMEPI_SLACK_TOKEN` | Match the site's Eventbrite organizations and Ledger exclusions. The optional Slack token enables private avatars when it can read the Ledger DM file. Grant the bot `im:write` and `files:write` for Tool Discovery DMs. |

Give the kiosk MongoDB **find** access on the collections in the [access table](README.md#configuration-and-access). Apply the broker ACLs for door activity, directory updates and information-card changes. The kiosk and the diagnostic use subscribe-only credentials. The diagnostic uses a separate client ID beginning with `wpi-check-` so it can run alongside the display. If broker policy binds credentials to one client ID, verify the live kiosk with the actual door scan and its journal. [MQTT topics and ACLs](MQTT.MD#what-crosses-the-broker)

```sh
sudo reboot
```

Before installing a revision-enabled Pi, finish the [directory rollout checks](MQTT.MD#directory-rollout). A tokenless kiosk needs collection-scoped read access to the head and changed-ID journal. A provisioned kiosk uses its station token at the two directory endpoints.

## 6. Check the hardware and start the generic board

Reconnect from the workstation with `ssh makeradmin@welcomepi.local`. Check the clock, available interfaces, display and connections before starting the service.

```sh
cd ~/WelcomePi
timedatectl status
i2cdetect -l
readlink -f /dev/serial0
cat /sys/class/drm/card*-HDMI-A-1/status
sudo welcomepi-resolution
kmsprint
sudo bash setup.sh check
```

Look for a synchronized clock, **connected**, and an active **1280×720** mode. If `kmsprint` reports permission denied, run `sudo kmsprint`. The check prints the provisioned reader, for example `local PN532 I2C /dev/i2c-1@0x24` or `local PN532 UART /dev/serial0`. If both probes fail it reports **No PN532 found. Running MQTT-only** and continues checking the Rails and Ledger reads and MQTT subscriptions. While the kiosk is running it owns the reader. Verify it with the local tap in step 7.

If the PN532 registers a tap but the journal reports a directory hold, check **Verified directory head and journal access**. The diagnostic uses the installed kiosk and its service environment. It identifies the failing directory endpoint and HTTP status.

| Directory result | Operator check |
| --- | --- |
| HTTP 401 | Verify `RAILS_URI` and the station’s `WELCOMEPI_RAILS_TOKEN` in `/etc/welcomepi.env` against **Member Portal Settings → WelcomePi Stations**. Restart the service after correcting the configuration. |
| HTTP 403 | Earlier releases can log this as **MongoDB snapshot failed** and **station credential rejected**. Check the installed kiosk’s `WelcomePi/1.0` user agent and any headers required by the portal proxy. A proxy can deny a request before Rails checks the token. |
| HTTP 410 | The next directory read rebuilds the snapshot because the requested history expired. |
| HTTP 503 | Check the directory tracker, Rails access to directory metadata, and the clocks on the MongoDB primary, Rails host and Pi. |

Each directory 4xx starts a ten-minute hold in the running kiosk. The journal reports the seconds left when a tap is skipped. A manual diagnostic runs independently. The kiosk retries at expiry while awake, or on the next wake-up. A fresh 4xx starts another ten minutes. A directory revision behind MQTT, other directory failures and MQTT client startup failures use increasing delays from five seconds to five minutes. After **Verified directory head and journal access** passes and the hold expires, lift and retap an active fob.

```sh
sudo systemctl enable --now welcomepi.service
sudo systemctl status welcomepi.service --no-pager
sudo journalctl -b -t welcomepi -f
```

The monitor should show today's date, the public board and the portal QR. Look for **HDMI HDMI-A-1: 1280x720** with the detected rotation and the PN532 provisioning result. With remote syslog selected, follow the receiver's `welcomepi` records for this Pi. HDMI cable warnings and recovery messages also go to stderr. Follow them on the Pi with `sudo journalctl -b -u welcomepi.service -f`. UDP delivery is best effort. Use a second SSH session for the MQTT check below.

From a workstation on the kiosk LAN, open `http://welcomepi.local:8080/index.html`
and `http://welcomepi.local:8080/stats.html`. The viewer can display the public
board before a monitor is connected. During the tests below, reload the viewer
while the kiosk is showing an agenda and confirm the web image still shows the
public board. [LAN viewer and statistics](README.md#view-the-board-and-daemon-statistics-on-the-lan)

## 7. Verify each first welcome

Use a fob with one active card record linked to an unmerged **activeMember** whose `expirationTime` is in the future. Start each test on the **generic board** so a same-member arrival is visibly a first welcome.

For a station that also checks members into reservations, provision its Rails credential and configure the tool or shop names before testing the two-card flow. [Reservation attendance and station permissions](README.md#reservation-attendance-and-station-permissions)

1. **Local PN532.** Starting at the generic board, present the fob to the kiosk reader. Look for a large welcome with the member's first name. Confirm that “Member through” and the actual expiration date appear below the name. Even with cached data, the welcome should stay large for at least three seconds before the agenda opens. Check the active status and today's date. Hold the fob still briefly. The agenda should stay visible. Remove it. This local tap controls only the display. Look for **Welcome frame submitted in … ms** in the selected log. The warm-cache target is 500 ms from recognition to frame submission. The time for a sleeping monitor to light up is a separate measurement.
2. **Return to the generic board.** Allow two minutes without eligible arrivals. To clear it sooner with a test member's consent, lift and present the same fob to advance through the screens indicated by **Tap Again**. The last screen can include private kudos. One more tap clears it.
3. **Real door check-in via MQTT.** In the second SSH session run the following. Wait for **Listening** before presenting the fob at the **door reader**. Leave the kiosk reader untouched.

```sh
cd ~/WelcomePi
sudo bash setup.sh watch-door
```

The reader checks for a UID about every 160 ms. Present a test fob until the greeting appears, keep it in place and verify that it counts once. Lift it clear for at least half a second and tap again. Verify a separate tap advances the display. Test one unassigned NDEF information card as well.

With today’s date visible on HDMI, tap a blank unassigned tag. The date should turn blue on detection and red on rejection. A lamp update should leave it red. The next full redraw should restore the normal date. Verify the LAN board keeps its usual colors. A valid fob or information card can replace the blue date almost immediately.

At a door included by the kiosk's location settings, the observer should report **Received a fresh door check-in from a matching location**. From the generic board, confirm the large first-name greeting on HDMI. The observer prints the received MQTT topic and reports whether the document included a card UID. On an activity topic, the final segment identifies the sending reader. A name-only arrival shows the large first name immediately. When the check-in includes the card UID, or a fuller record of the same tap supplies it, confirm that the agenda opens for the member assigned to that card. A member can also open their agenda by tapping their active fob on the kiosk reader. A name-only arrival leaves an open private details page in place. In the selected log, look for the member's name and the local I²C/UART interface for the first tap, then the MQTT source and resolved location for the door scan. If you configured a location filter, a scan at an excluded door should be logged and update **Recent check-ins** without opening a welcome. Broker and database failures appear at **ERROR** with the driver reason. The observer omits member names and card IDs.

For information cards, allow outbound HTTPS to the host and port in `RAILS_URI`. Tap an unassigned NDEF tag containing the Text record `rates` and compare the list with **Membership Options** on the portal signup page. Tap an `impact` tag to see the past seven days of community activity. With two or more positive totals, the top statistic changes every minute. Tap a different blank tag to return to the board. Test the [three activity cards](README.md#activity-cards), all ten information commands, `wild`, both reader transports in use and the 15-minute list timeout during commissioning. [Information-card commands](README.md#information-cards) · [Hardware checks](README.md#verification)

Follow `sudo journalctl -b -u welcomepi.service -f` while tapping a test tag with the URI `https://example.org/home` and the Text value `RaTeS`. Check for both record previews, a Text match for `rates` and the launch of **Membership Options**. Change the URI to `https://example.org/tasks` and verify that **Available volunteer tasks** opens instead.

For a MIFARE Classic 1K or 4K test, use an unassigned card formatted for public Classic NDEF with a Text record containing `wild`. Compare the SAK and ATQA in `NDEF target` with the writer’s report. If `NDEF retry target` appears, compare both readings. Check for `Reading MIFARE Classic`, the NFC application sector, `NDEF TEXT matched command 'wild'` and the randomly chosen screen. Repeat on each installed PN532 transport. Then present a registered test fob and check that it follows the member flow without an NDEF target log or a Classic read.

Before enabling Tool Discovery, [grant read-only access to locations](MQTT.MD#tool-discovery-database-grant) and rerun the setup check. Confirm **Tool discovery floorplans** and **Tool locations and member Slack links** both pass. If the catalog fails, verify the read grants. If art fails, verify all three floor SVGs and `rsvg-convert`. Run [Tool Discovery commissioning](README.md#tool-discovery-commissioning) at 720p in both orientations, including the 90-second countdown, retaps, test Slack delivery and an interrupted zoom.

## 8. Enable automatic updates from master

Complete both welcome checks first. For an existing kiosk, use the workstation transfer in step 3 once to bring over the current setup scripts. The hosted **Publish WelcomePi** workflow must be on `master` in `ManchesterMakerspace/makerspace-rails-2026`. In GitHub, open **Actions → Publish WelcomePi** and check for a successful publication. **Run workflow** on **master** also performs the first publication or retries a failed run. The publishing job needs `contents: write` and permission under the repository's rules to advance `welcomepi-deploy`. Treat write access to that branch as permission to distribute kiosk code. [Publishing workflow](../../.github/workflows/publish-welcomepi.yml)

The original Zero W uses ARMv6. GitHub runs the tests and packages the release. The kiosk reads the public release over outbound HTTPS to `api.github.com` and `raw.githubusercontent.com`. A dependency change also needs access to the Pi's configured Python package index. The Pi needs no GitHub login, Actions runner, or inbound deployment port. [Zero W hardware](https://www.raspberrypi.com/documentation/computers/zero.html) · [.NET hardware support](https://learn.microsoft.com/en-us/dotnet/iot/intro)

From the **Pi's SSH prompt**, enroll the kiosk and inspect its first check.

```sh
cd ~/WelcomePi
sudo bash setup.sh enable-updates
systemctl list-timers welcomepi-update.timer
sudo systemctl start welcomepi-update.service
readlink /opt/welcomepi/current
systemctl show welcomepi.service -p InvocationID
sudo journalctl -b -u welcomepi-update.service --no-pager
```

Enrollment saves the installed code as the first rollback copy, adopts the existing virtual environment and enables a timer. The timer polls about two minutes after boot, then about five minutes after each check finishes. Enrolled kiosks with an active root overlay also check before their first launch. Starting the update service checks immediately. An unchanged release should leave both the `readlink` result and the kiosk's `InvocationID` unchanged, including on repeated checks. Diagnostics in steps 6 and 7 follow the active release.

**Updating the updater on an enrolled Pi** requires a one-time transfer of the current scripts using step 3. Run `sudo bash setup.sh enable-updates` again from `~/WelcomePi` on the Pi. This refreshes the updater and its units, preserves the selected release and enables the timer. The runtime ZIP excludes these host files. For a persistent change on a read-only root overlay, disable the overlay and reboot before maintenance.

| Change reaching master | Expected result |
| --- | --- |
| Rails-only edit | The push skips the WelcomePi workflow. |
| Kiosk guide, tests, installer or unit only | The workflow compares runtime files and leaves the published release alone. Apply host provisioning changes during maintenance. |
| Kiosk Python package (including new SVGs) or `pi0/check.py` | GitHub tests the runtime and publishes a new checksum. The Pi installs the files under their Git names, reuses its venv, and restarts the display once. Before publishing SVG filenames with spaces, refresh older host updaters once using the maintenance procedure below. |
| `requirements.txt` | The Pi builds a separate native venv as the unprivileged `welcomepi-build` account. The working venv stays available during the build. After activation, repeat the local tap and door check. |

GitHub publishes only the runtime ZIP and manifest, together in one commit. A daily comparison at 05:17 UTC also picks up changes from very large merges that can exceed GitHub's path-filter limits. The Pi fetches both files by that immutable commit. Normal polls keep their HTTP cache in `/run`. The archive is verified in memory, unchanged files are hard-linked, and the Pi retains the current and previous managed releases. The original installer venv remains at its commissioning path. The updater holds a lock shared with the installer and leaves a deliberately stopped display in maintenance.

### Reading the update journal

Run `sudo journalctl -b -u welcomepi-update.service --no-pager` on the Pi. Compare the entries for a single check.

| Journal entry | What it means |
| --- | --- |
| `Installed WelcomePi` | The `sha256` is the directory name at the end of `readlink /opt/welcomepi/current`. |
| `Latest WelcomePi` | The published runtime has this `sha256`. Compare `source` to the merge commit on `master`. The `deployment` commit belongs to `welcomepi-deploy` and identifies the release in retry and rejection records. |
| `HTTP 304, cached` or `unchanged deployment` | The published revision is unchanged. Check the following line for an up-to-date kiosk or an outstanding hold. |
| `Update skipped` | The message explains why. An inactive kiosk stays in maintenance. A failed dependency build shows the remaining wait in seconds. A pending first launch is handled by `welcomepi-update-verify.service`. |
| `Update rejected` | Imports, startup or first launch verification failed. Check the error from that attempt and the `welcomepi.service` logs. Later checks repeat the failure stage while that deployment is held. |
| `Activated WelcomePi` or `Restored the last working WelcomePi release` | The checksum identifies the selected runtime after activation or rollback. |

If the channel or manifest cannot be read, the journal reports the latest release as unavailable. A failed archive check is retried. Older cached or held records can show `unknown` for metadata that was never saved.

### Recovery and maintenance

- A network or checksum failure leaves the working release available for the next check. A dependency build failure during the pre-launch check can retry on the regular timer. If a timer-driven build fails, the Pi waits an hour before retrying that revision. A newer revision can proceed on the next poll.
- Failed imports hold the candidate before activation. If the restarted kiosk fails its 12-second startup check, the updater selects the previous release, restarts it and holds the failed revision. An interrupted switch also restores the last working release on the next check, even offline.
- Inspect `sudo journalctl -b -u welcomepi-update.service -u welcomepi.service`. The Pi picks up a corrected release on `master` automatically. To retry the same held revision **after repairing its cause**, clear its retry records and start a check.

  ```sh
  sudo flock /run/lock/welcomepi-setup.lock rm -f /opt/welcomepi/update-rejected.json /run/welcomepi-update/dependency-retry.json
  sudo systemctl start welcomepi-update.service
  ```

- Pause future checks with `sudo systemctl disable --now welcomepi-update.timer`. Let an in-progress update finish. To maintain OS packages, boot settings, units or the updater itself, transfer the current scripts using step 3 and run `sudo bash setup.sh install`. On an enrolled kiosk this refreshes the host components and preserves the selected runtime. Reboot for boot changes. Resume with `sudo systemctl enable --now welcomepi-update.timer`.

### Raspberry Pi OS read-only root overlay

Install and enroll on the writable SD-card root. For an existing overlay kiosk, disable the overlay with `sudo raspi-config`, reboot, and confirm `findmnt -n -o FSTYPE /` reports the underlying filesystem. Make the boot partition writable during host maintenance if it is separately protected.

Transfer the current scripts, run `sudo bash setup.sh install` and confirm the update timer is enabled. Run a normal update, check the working release with `readlink /opt/welcomepi/current`, and verify the board and a local tap. This release is the offline baseline. Enable the root overlay, select the desired boot partition protection, and reboot. [Raspberry Pi OS overlay settings](https://www.raspberrypi.com/documentation/computers/configuration.html#enable-or-disable-overlay-file-system)

With an active overlay, `welcomepi-update-boot.service` gets up to 60 seconds for the shared lock, network and release preparation before the kiosk's first launch. When a new release is ready, the kiosk launches it directly and `welcomepi-update-verify.service` checks that the same process stays up for 12 seconds. On a failed launch, the verifier selects the previous release and restarts the kiosk. When GitHub is unreachable or staging runs out of time, WelcomePi launches the SD-card baseline and the timer retries. The overlay discards downloaded releases, dependency builds and held-revision records at reboot. To refresh the offline baseline or persist a configuration change, repeat maintenance with the overlay disabled.

On a test Pi, check the root mount, selected release and journal after an online boot with a newer published release.

```sh
findmnt -n -o FSTYPE /
readlink /opt/welcomepi/current
sudo journalctl -b -o short-monotonic -u welcomepi-update-boot -u welcomepi -u welcomepi-update-verify
```

Look for `overlay`, the selected release, and the first kiosk launch after the boot check. Restart the service and verify there is one boot attempt in this boot's journal. Reboot with GitHub unreachable and confirm the kiosk starts the recorded SD-card baseline within the boot check's budget. Restore connectivity and verify the timer installs the published release. Disabling the timer pauses both checks. Change timer enablement on the writable root to persist it across reboots.

### Optional RAM journal for a dedicated kiosk

You can keep the **whole host's journal** in RAM, including systemd's routine timer messages. Entries in this journal disappear at reboot. Enable this only if that retention suits the site. [Bookworm journald settings](https://manpages.debian.org/bookworm/systemd/journald.conf.5.en.html)

```sh
sudo install -d -m 0755 /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=8M\n' | sudo tee /etc/systemd/journald.conf.d/60-welcomepi-volatile.conf >/dev/null
sudo systemctl restart systemd-journald
```

To return to the host's previous policy, remove that drop-in and restart `systemd-journald`.

To commission camera overlays, configure the optional topic in `/etc/welcomepi.env` and restart the service. Send a small image URL while the board QR is visible. Confirm the caption on HDMI, reload the LAN PNG during the next 30 seconds, and check that the QR returns. For a failed download, open **Recent Unparsed messages** on `/stats.html`. [Camera snapshots](README.md#camera-snapshots)

## If a check fails

| Symptom | What to check |
| --- | --- |
| Cannot reach the Pi | Check power at PWR IN, the 2.4 GHz SSID, wireless country, SSH settings and the DHCP lease. |
| Package or Python import fails | Confirm the codename is `trixie` or `bookworm` and the architecture is `armhf`. Check package availability with `apt-cache policy python3-kms++ python3-pil` and confirm the venv interpreter under `/opt/welcomepi` is in use. Fix the package source or network and rerun `install`. |
| Blank HDMI or wrong mode | Connect the powered monitor and select its input. Check `sudo welcomepi-resolution`, `kmsprint`, the journal, and `grep -o 'video=HDMI-A-1:[^ ]*' /proc/cmdline`. The live kernel should report 720p after a standard install. Automatic mode selection removes that override. For boot recovery, the workstation can copy the two `.welcomepi-backup` files back over their respective originals on the microSD boot partition. |
| **No Signal** after four idle hours | Tap an eligible fob once or check in at a welcome-enabled door. Allow a few seconds for the monitor to wake. If it stays dark, look for the accepted scan and **Welcome frame submitted** in the configured log. Check the cable and selected input if the journal reports a disconnected HDMI port. For a monitor that struggles to wake, set `WELCOMEPI_IDLE_DISPLAY=black` and restart `welcomepi.service`. |
| I²C reader falls back to UART or MQTT-only | Check the breakout's mode and power, 3.3 V SDA/SCL wiring, `i2cdetect -l`, and `ls -l /dev/i2c-1`. On an existing installation, repeat steps 3 and 4 to install the updated service group permissions. A PN532 can stretch SCL during wake-up. If the hardware adapter times out, the serial fallback or a Linux `i2c-gpio` adapter on separate pins can be used. Set `WELCOMEPI_I2C_BUS` to the resulting device. [PN532 I²C driver](https://github.com/nfc-tools/libnfc/blob/master/libnfc/drivers/pn532_i2c.c) · [Pi overlay parameters](https://github.com/raspberrypi/firmware/blob/master/boot/overlays/README) |
| UART reader fails or the fob does nothing | Check power, common ground, crossed TX/RX, HSU mode and `readlink -f /dev/serial0`. A UART listed in `/proc/consoles` is still a kernel console. For either transport, stop `welcomepi`, run `sudo bash setup.sh check`, then restart the service. If the handshake works, check the scan warning and member eligibility. [nfcpy serial reader setup](https://nfcpy.readthedocs.io/en/latest/topics/get-started.html) |
| No application logs on the remote collector | Check that both syslog settings are present, the address belongs to the collector, its UDP input is enabled, and its firewall accepts the configured port from the Pi. Restart `welcomepi` and look for the PN532 provisioning record at the collector. Remove both settings and restart to restore local app logging. |
| Database read fails | Check the database name in each URI, credentials, `authSource`, DNS, network access and CA trust on the Pi. The diagnostic names the failed read and omits the URI. |
| Local works but the door does not | Check the Pi's clock, TLS and broker ACLs for both `activity/checkins/#` and `checkins/insert`. Compare the document location in the log (`where`, then `reader`, then `blank:`) with `WELCOMEPI_LOCATION_PATTERNS`, then run `watch-door` and scan at a matching door. Retained, stale and duplicate records do not wake the kiosk. If the large first name stays on screen, check for a check-in record carrying the card UID and for a card or member lookup error in the journal. Confirm the fob is assigned to an active, unexpired member. The member can also tap their own eligible fob locally to open the agenda. If the kiosk stays on the board, check membership eligibility, the kiosk's broker client ID and its service journal. |

After editing `/etc/welcomepi.env`, run `sudo systemctl restart welcomepi.service`. For manually managed kiosks, repeat the workstation copy and Pi install for an update. The installer keeps the configured environment and the original boot backups, and restarts a previously running instance. Reboot to activate any new boot settings.
