# Production jobs, tasks, and services

## Member Orientation links

`SystemConfig.member_orientation_url` resolves the saved URL and then the optional environment default for Home and message rendering. The existing setting update records an audit entry. `Service::EmailTemplate` formats the [orientation placeholder](email.MD#member-orientation) as an HTML anchor or a Slack link when sending, including the member review task. Unconfigured links remain plain text. Saving a URL does not send messages, change schedules, or rewrite Google Docs.

## Portal gift certificates

See [rollout, settings and recovery](gift-certificates.md#deployment-and-recovery).
These jobs run through the queue outside the admin job picker.

- `GiftCertificates::Readiness` runs synchronously on the private staff
  status endpoint, gift flag activation, Home, public signup configuration,
  gift options, sales and claims. It reads only the applicable
  [requirements](gift-certificates.md#checking-configuration), including
  MongoDB index metadata and price records, and pings Redis. Results are
  reused only within a request. An unverifiable prerequisite blocks the
  affected action or term. Home omits unavailable actions. Diagnostics are
  staff-only. They distinguish missing, malformed and identical
  [gift certificate keys](environment-vars.MD#gift-certificate-keys)
  without returning key values. No switches, invoices or gift records
  change during a check.
- In requests, `GiftCertificateActions` checks feature availability and
  provides scoped responses. The member purchase list groups all of the
  signed-in purchaser's certificates by status for the `Gift-Status-Counts`
  header and returns a page from the same query. It sorts by purchase time
  (creation time when absent), then certificate number, both descending.
  Staff lists retain their filtered available count.
  `GiftCertificates::Policy` checks status, billing,
  plan pricing and account/source limits in Redis. It enforces the two
  [Maintenance switches](gift-certificates.md#maintenance-controls) before
  purchase or redemption. Admins and Board members alone can bypass them.
  `Purchase` reserves the
  invoice and certificate atomically before a single gateway sale. `Code`
  generates and authenticates 14-digit codes. `Printable` renders a private
  PDF using the locally bundled logo and QR. Rails filters code, payment
  method and legacy reference parameters from request logs.
- `GiftCertificates::Settlement` handles verified transaction webhooks and
  polling. `Refund` reserves the same certificate before issuing a full
  refund. A dispute, mismatch or uncertain refund freezes an unredeemed gift.
  `Redemption` and `GiftMembership.apply_certificate!` atomically spend the
  gift and create a held or applied paid credit. `Events` audits success in
  that transaction and records failures separately. Billing audit events
  contain public references only.
- Every five minutes, `GiftCertificateReconciliationJob.perform_later`
  checks up to 100 eligible gifts, oldest `checked_at` first. This includes
  pending orders over two minutes old, refund requests, refunds, reviews
  with sale IDs, available gifts every six hours and recent redemptions
  daily for 120 days. An unchanged review result advances `checked_at`
  without duplicating the audit event, keeping newer gifts in rotation.
  The job searches by order ID after a lost response and never resubmits
  payment. Missing sales go to review after one day. Errors log the public
  number and exception type.
  The job also requeues up to 100 pending deliveries. It returns when disabled.
- `GiftCertificateDeliveryJob.perform_later(number)` claims persisted events
  after commit. It sends [buyer mail](email.MD#payments-subscriptions-refunds-and-disputes)
  and successful purchase and redemption notices to the configured Slack
  channel. Independent events notify the Treasurer Channel when a sale
  settles and when a gift is redeemed. They include the buyer, price and term.
  Redemption adds the recipient and the expiration captured at application.
  For a held credit, `GiftMembership.release_held!` queues the dated follow-up
  when the first fob releases the credit. A pending hold notice is skipped
  if the date is already known. Refund requests also alert the member relations channel. The
  ready event first renders the actual PDF privately. A failed preparation
  returns to the queue. A send with an unknown outcome stays claimed.
  Check any stale `sending`
  marker against mail and Slack delivery records before retrying a claim
  interrupted by a crash. Queued jobs receive only the public index.
- Run `bundle exec rake db:gift_certificate_indexes` before rollout. This
  creates the indexes for both models without issuing certificates. Index
  errors must be resolved before enabling sales. The separate
  `db:gift_certificate_fixture[buyer_email,months]` task requires enabled
  test mode and a safe disposable database. It writes a synthetic paid gift
  and returns the test code to the browser harness. Never run it on real data.

## Gift certificate renewals

`Admin::MembersController#update` invokes `GiftMembership.redeem!` synchronously
for the [gift renewal reason](gift-certificates.md). It serializes against card
assignment and calls `GiftRedemption.claim!` in a retryable paid-credit transaction.
Invalid terms, household membership, reused references and failed audit writes
abort the operation. A held gift reserves its ID and records an audit event.
On application, the expiration, `gift_certificate` attribution in `ActiveFobs`,
`MembershipPaidCredit.credit_gift!` ledger entry and audit commit together.
Normal renewal Slack notifications follow commit and omit the reference.

After card assignment commits, `Card#perform_assignment_effects!` runs
`GiftMembership.release_held!` before settling open invoices. A failed application
stays held for [manual review and retry](gift-certificates.md#applied-and-held-gifts).
Held-credit release has no separate schedule.

The `GiftTransactionHistory` controller concern combines `GiftTransaction` rows
with scoped processor results, applying filters and a shared result limit.
Gift details are local. Both refund paths reject the prefix before contacting
the processor. Billing access and existing session gates still apply.

### Admin member billing history

`BillingHistoryRange` resolves inclusive creation dates for the admin invoice,
transaction and subscription lists at request time. An admin or Board member
filtering invoices by member, transactions by member or customer, or subscriptions
by a current member subscription ID or customer gets midnight 181 calendar days
ago through the end of today in America/New_York when both dates are omitted.
Either bound replaces the default and leaves the other side open. Calendar dates
use Eastern day boundaries, including daylight saving changes. ISO and HTTP
timestamps retain their supplied instants. Invalid or reversed dates return 422.
Unscoped lists have no server-imposed default dates.

Invoice dates refer to creation, including unpaid invoices. Filtering precedes
pagination and the orphan check. Processor and local gift transactions share
the same date bounds. Manage Subscription searches the linked subscription ID
and prior membership subscription IDs from that member’s invoices. An unmatched
search returns no rows. Older subscriptions can be found by clearing just the
start date. These reads have no billing writes, background work or status records.

## Active fobs and expiration changes

On demand, `ActiveFobs` selects active cards once for both analytics distributions. Its holder lookup applies the same eligibility and Eastern day boundaries to Members. Reason filtering classifies each eligible fob with the same evidence as the snapshot, including estimates, before deduplicating member IDs. `FobExpirationReasons` reads projected member and household records, matching payment coverage and audit history in batches. It prefers recorded reasons for that expiration, then exact events, then estimates from payment history, active earned membership, subscription or nonmember validity. A shared expiration follows the primary. Applied subscription invoices count as `subscription`. Other applied invoices count as `braintree_prepaid` when they have a transaction ID and `cash_check` otherwise. A historical offline invoice without a confirmation marker counts as estimated. Older `paid` reasons use matching invoice history. Missing payment methods without invoice evidence remain unrecorded. Ambiguous or missing evidence can remain unrecorded. These reads never update access or billing.

`MembershipExpirationChange` validates admin renewal and date edits before saving. A missing reason or blank Other explanation returns 422. The member write and dedicated audit event share a MongoDB transaction and roll back together on failure. The explanation stays in the audit snapshot, outside Slack field changes. The paid lifecycle stores the reason alongside the expiration and clears stale attribution on changes. Applied invoices and earned renewals provide their own reason. No recurring job or backfill is needed.

## Virtual makerspace tour

[TourController](../app/controllers/tour_controller.rb) invokes
[TourCatalog](../app/services/tour_catalog.rb) synchronously for the
[map and tool details](public-catalog.md#virtual-makerspace-tour). The map
reads shops, locations and tools in batches. It uses the cached calendar
palette and built-in fallback colors. Details resolve the daily photo URL
with `ToolPhotos`, the member's valid checkout with `ToolCheckout.valid_at`
and the local Drive status with `Service::MemberProvisioning`. The request
does not download photos, provision accounts or contact Google or Slack.
Missing or hidden resources and basement tools return 404. Pending TOTP
returns 401. Successful responses are private and never stored.

[VolunteerTaskAvailability](../app/services/volunteer_task_availability.rb)
matches affected tools to available parent tasks in the same shop. The
tour and authenticated task detail capability use current Eastern weekday,
cooldown, membership, prerequisite, reusable-claim and linked-ticket rules.
Only active linked tickets qualify. The tour reads live data separately
from the cached public volunteer feeds. For guests,
[`VolunteerFeedAccess.token_protected?`](../app/controllers/concerns/volunteer_feed_access.rb)
checks the same setting and environment fallback as the public board to
decide whether to link bounty names. These reads create no claims, status
records, scheduled work or administrator job entries.

## Tool photo storage and validation

[ToolPhotoPolicy](../app/services/tool_photo_policy.rb) checks member and
shop scope. [ToolPhotos](../app/services/tool_photos.rb) uses short Redis
locks and durable per-tool receipts to deduplicate uploads. It records
add/remove/invalidation audit events and serves the [daily image](public-catalog.md#daily-tool-photo).
[ToolPhotoFile](../app/services/tool_photo_file.rb) decodes bounded JPEG/PNG
input via [Python 3 and Pillow](../scripts/tool_photo.py) and uploads a
metadata-free JPEG up to 1920 pixels per side via the portal bot, privately.
The decoder returns exit code 2 for unreadable images, 3 for images over
25 megapixels and 4 for multiple frames. Rails uses these codes without
exposing the decoder's stderr.
Install python3-pil on non-container hosts and allow 14 MiB JSON requests.
Use files:read and files:write and subscribe to file_deleted on the signed
Slack Events route. Keep the bot and Rails encryption key stable.
Only a confirmed missing or deleted Slack file is unlinked. A temporary
error, token failure or unreadable key leaves gallery data intact.
The existing Slack connector sends one warning per removal to the configured
interface log channel (`slack_channel_logs`, default `interface-logs`).

[ToolPhotoValidationJob](../app/jobs/tool_photo_validation_job.rb) first
retries outstanding warnings and checks up to 100 tools in ID order per
hour with a Redis cursor. On provider failure it logs and advances, leaving
the tool for a later pass. Deletion events and uncached reads also check
references. No admin job entry or separate job status record is created.
Configure the production scheduler explicitly. Monitor the Rails log,
pending `photo_alerts` and interface log. A manual retry uses
`bundle exec rails runner 'ToolPhotoValidationJob.perform_now'`.

[LedgerToolPhotosController](../app/controllers/ledger_tool_photos_controller.rb)
accepts only JSON POSTs to `/api/integrations/ledger/tools/:id/photos`
with `questId`, `submissionId`, `shopId`, `imageBase64`. The
`X-Ledger-Timestamp` is Unix time within five minutes. Sign the timestamp,
POST, full path and exact body joined by LF with `LEDGER_TOOL_PHOTO_SECRET`
using HMAC-SHA256 hex in `X-Ledger-Signature`. Keep clocks synchronized.
A moved, hidden or unavailable tool is rejected. Successful requests and
retries return 201 with the same opaque `photoId`. Lost responses can be
retried using the same submission ID. An interruption after Slack accepts
bytes but before MongoDB commits can leave an unlinked private Slack file.
No Slack file is deleted by Rails.

## ESP32 workshop occupancy lamps

The [ESP32OccupancyLamps sketch](../tools/ESP32OccupancyLamps/README.md) starts
on the device at power-up. It subscribes to `floorplan/#` and `/floorplan/#`
and drives WS2812B lamps from in-memory sensor readings. The installer sets
the lamp order, output, Wi-Fi and MQTT settings in a local `Config.h` and
uploads the sketch from Arduino IDE. It runs independently of Rails and WelcomePi.

The device sends non-retained JSON to `health/ESP32OccupancyLamps/<Wi-Fi MAC>`
by default at each connection and every 17 minutes. The broker publishes the
offline last will on unexpected disconnects. During outages sensor readings
continue to decay. The first LED of each lamp flashes blue once for Wi-Fi or
amber twice for MQTT. See the [diagnostic guide](../tools/ESP32OccupancyLamps/README.md#outages-and-diagnostics)
for serial logging, counters, recovery and memory limits.

## WelcomePi entrance display

`VolunteerFeeds` builds the public and kiosk bounty and leaderboard JSON. `VolunteerFeedAccess` checks the volunteer gate and current station credentials on each protected JSON request. `VolunteerFeedCache` keeps versioned, environment- and database-scoped Redis entries for two hours. Readers share entries across Rails restarts. Bounties get a new key at Manchester midnight. `VolunteerFeedSource` marks the affected feed before a relevant save, atomic set or destroy. Request and transaction batches coalesce writes. The final writer rebuilds from committed MongoDB data, including after rollback or partial failure. Readers bypass an active writer. Redis publication checks the generation so an older read cannot replace newer data. Redis errors are logged and MongoDB supplies the projection while Redis is unavailable.

`SlackVolunteerJob` groups the writes from each slash command into the same cache batch, including recurring claims that update both a parent and a child task. The development/test reset marks both feeds before bulk deletion and regenerates them after seeding. The E2E volunteer credit seed groups its awards into one leaderboard rebuild.

`EventbriteIntegration::Agenda.today` reads the current Manchester day through `EventbriteIntegration::EventListCache` for the station-authenticated agenda. MongoDB supplies an incomplete or unavailable index and the last hour of a 25-hour date when early rows may have expired. The service returns event name and start time. [Display feeds](volunteer-public-resources.MD#welcomepi-display-feeds)

The Rails reservation cache subscriber records durable revisions across save, destroy, atomic field updates, invoice failure cleanup and reservation status normalization. Read-only portal, calendar, Slack and station consumers share unexpired records. Readers bypass incomplete writes and use MongoDB during a Redis outage. Station authorization and final booking mutations revalidate in MongoDB. [Reservation caching](reservation-performance.MD#station-and-reservation-reads)

Every ten minutes `ReservationAttendanceReceipt.retry_pending!` retries checkout receipts whose external updates could not be enqueued. Operators may run `bundle exec rails runner 'ReservationAttendanceReceipt.retry_pending!'` after a queue outage. A per-receipt lock serializes replay with this recovery pass. Failed handoffs log the receipt ID and retain the pending work. Deploy the updated Whenever schedule with Rails.

`ReservationAttendance` serves the station-authenticated preview and confirm requests. Preview reads the fob, current scope, booking fees and resource overlaps. Confirmation revalidates under the member/shop locks, commits the reservation changes and a replay receipt in one MongoDB transaction, then queues the existing Calendar, Slack reminder, canvas and announcement synchronization for released bookings. Replaying the confirmation can finish interrupted synchronization. The Pi refreshes the stripe on collection changes and updates time warnings locally. The Pi uses read-only database credentials and subscribes to ID-only station changes. [Station grants and rotation](../tools/WelcomePi/README.md#reservation-attendance-and-station-permissions)

WelcomePi combines repeated MQTT updates for the same reservation stripe, agenda section or shared feed over 15 seconds. Changes invalidate shared rows immediately. A station grant change disables attendance until verification. Notifications preserve the one-minute minimum after a station failure and the five-second to five-minute exponential retry delay after both a feed and its MongoDB fallback fail. An obsolete response cannot restore invalidated rows.

After WelcomePi presents a complete agenda for a local fob tap on HDMI, it reads the latest unexpired checkout suggestion in the background. An answer belongs to the current card and screen generation. If the entire paragraph fits, the agenda redraws without a tap, displacing no existing content. The local details screen also reads the suggestion alongside the character sheet or above kudos and current checkouts. An unavailable suggestion leaves those views unchanged. Only the separate Ledger recommendations worker generates paragraphs and handles requested Slack DMs. No Rails job or cron entry runs that worker.

When `SNAPSHOT_TOPIC` is configured, the MQTT callback reserves one slot for the QR photo. A background worker runs a cancellable HTTP(S) GET with an eight-second deadline and byte cap. It checks the image header against the Pi’s fixed 2,073,600-pixel budget before verification and decoding with Pillow. A decoded image can wait 30 seconds for a physical QR. Its first HDMI presentation starts a separate 30-second overlay and frees the slot. Later public-board presentations enable a full-brightness LAN overlay for the remainder of that window. Expired and superseded PNG encodes are discarded. All image data stays in RAM. [Snapshot operation](../tools/WelcomePi/README.md#camera-snapshots)

The service writes each matching snapshot topic to stderr. For nonempty deliveries, a receipt number ties the topic to the failed URL check, fetch error or downloaded byte count, and any image rejection. For a decoded image, the log identifies the first HDMI presentation, any reason the kiosk is waiting for a QR, and whether the wait expired. Ignored deliveries also record their reason. Operators can follow these entries with `journalctl -b -u welcomepi.service -f` even when a remote collector handles syslog.

Snapshot HTTPS requests verify the certificate and hostname by default. `SNAPSHOT_INSECURE=true` skips those checks in the snapshot download process, including after redirects.

At startup and on an artwork reload, [shop_strip.py](../tools/WelcomePi/welcomepi/shop_strip.py)
resolves `FLOORPLAN_TILES` against the bundled shop catalog. A recognized list takes
priority over `FLOORPLAN_SVG_PATH`. The kiosk assembles one SVG in memory and
displays the selected shops in order on HDMI and the LAN board. It centers short
strips and limits their height to 150% of the standard strip. All 16 shops still
contribute to activity and statistics in the catalog's fixed sensor order.
Unknown and duplicate entries produce warnings. A damaged or missing tile produces
a warning and a labeled placeholder that still shows the sensor state.
When no shop is recognized, the configured complete strip and its aliases apply.
Restart after setting changes. Reload to retry the art with the same selection.
[Choosing tiles](../tools/WelcomePi/README.md#choose-individual-tiles)

The kiosk tracks workshop occupancy in RAM from its configured floorplan MQTT
subscriptions. It updates the strip on the public board and all public information
cards, and the independently cached LAN board. Decay continues during member visits
and sleep. The default check subtracts 30 percentage points each minute from each
topic with no valid reading for at least 60 seconds and drops readings at zero. The
highest remaining value sets opacity, and active reds take color priority. On
`/stats.html` each shop retains its latest topic and 24-byte payload preview, even
after decay. The kiosk also keeps the six most recent failures across Mongo changes, floorplan messages and camera snapshots. A valid `LOCATION_NAME` reading counts as parsed even
without a matching shop tile. An identical topic and full payload
share one entry with the latest receipt time. The kiosk skips zero-byte MQTT
deliveries before updating statistics or dispatching events. Startup loads the local SVG through `rsvg-convert`. A SIGHUP
reload replaces the artwork after successful rendering and retains matching shops'
state. Each load retries the configured artwork. If a configured complete strip is missing, the service logs
an error to the configured log and stderr and tries the bundled default. An initial
artwork failure leaves the other kiosk functions available.
The service logs reload errors and retains the last working strip.
Subscription failures identify each refused or missing MQTT filter on stderr
and in the configured syslog. **MQTT subscriptions** on `/stats.html` lists the
failed filters. A batch submission failure or acknowledgment timeout lists the
unconfirmed filters. A fully successful acknowledgment clears the list.
For messages with an unknown shop or an unparsable payload,
stderr includes the reason, topic and payload.
[Workshop occupancy lamps](../tools/WelcomePi/README.md#workshop-occupancy-lamps)

The `welcomepi.service` process also listens on all IPv4 interfaces on TCP port 8080.
LAN clients can read `/index.html`, the cached PNG at `/index.image`, and daemon
statistics at `/stats.html` without signing in. **Main script last updated**
shows the installed `welcomepi/__main__.py` file's modification time. The public board refreshes its
data once a minute while awake, including without HDMI and during personal or
information-card sessions. After the directory loads, the volunteer leaderboard and direct
reservation polls resolve display names from its cached members. Dimmed and sleeping
kiosks continue LAN rendering from RAM.
A background worker encodes the current public page
at full brightness after HDMI presentation when a monitor is showing the board.
The board is upright at 1080 × 1920 for either quarter-turn and 1920 × 1080
otherwise. Automatic rotation retains the last detected orientation through
standby and cable loss. A matching full-brightness public frame can be reused.
An encoding failure keeps the last complete image available and retries after
five seconds. If the port is occupied, the display continues operating and the
listener retries after 30 seconds. Restarting the service clears the image and
receipt statistics. [LAN viewer and statistics](../tools/WelcomePi/README.md#view-the-board-and-daemon-statistics-on-the-lan)

[WelcomePi HDMI setup](../tools/WelcomePi/README.md#check-and-change-hdmi-resolution)
installs `edid-decode`, attempts Roboto with DejaVu Sans as fallback, and installs
`welcomepi-resolution` separately from runtime updates. Run it on the Pi to compare
the selected monitor's EDID with active KMS dimensions. `--hdmi-port 0` or
`--hdmi-port 1` overrides the configured selection for one run. With sudo,
`--use-welcomepi-preferred` reapplies the installer policy of 720p60 on Zero W
and automatic KMS selection on Pi 4B/5. `--reset-to-native` removes a simple
resolution override on any board. Both use the installer lock, back up the original
`cmdline.txt`, and warn when reboot is needed. A missing display reading does
not block a known socket's boot setting. Ambiguous selection or conflicting
options leave the mode intact and fail a standalone change. Installation warns
and continues in those cases. A boot write failure stops either operation.
The command reports directly to the terminal and never restarts the service.

The standalone [WelcomePi systemd service](../tools/WelcomePi/welcomepi.service)
runs `python -m welcomepi` on the entrance Pi. Install, start, stop, and inspect
it on that host with `systemctl`. Follow local application logs with
`journalctl -t welcomepi` or use the configured remote syslog collector.
It subscribes to door check-ins and to directory and information-card collection changes, reads the
local PN532, renders Pillow frames, and controls standby on the selected HDMI
output. On dual-HDMI boards, `WELCOMEPI_HDMI_PORT` in `/etc/welcomepi.env`
selects a socket by its board label (`0` or `1`), or `auto` for the first
connected output. When a fixed socket loses its monitor, the service keeps
listening for scans and resumes on that socket after reconnection. Cable loss
produces one warning naming the port. Reconnection produces an INFO entry.
Both also go to stderr, visible in `journalctl -b -u welcomepi.service`,
including when syslog goes to a remote collector. Local taps control the display
and paired reservation scans can confirm attendance over HTTPS. The Pi's direct database access is read-only. The optional Slack credential
reads the current Ledger avatar into RAM. When the 512-pixel download fails
content validation, the kiosk tries Slack's other private URL if available,
then the same revision's 1254-pixel JPEG. For either size, the kiosk checks
the requested file ID against Slack's authenticated file metadata, requires
the exact reported byte count, and fully decodes a JPEG of the expected dimensions.
It rechecks consent and the current revision before display.
For each image request that receives HTML, stderr and
the configured syslog record the Slack file ID, HTTP status and HTML source
before any fallback. Long responses span numbered records up to the existing
download limit. The character sheet centers the avatar vertically against the
right inset and lays out text in the column to its left. The avatar displays
at 512 × 512 pixels and scales down on smaller displays to keep both visible.
The character sheet uses its rank icon when the private image is unavailable.

The kiosk lays out every page within the configured `WELCOMEPI_INSET` margins,
with individual edge overrides for monitor overscan. The LAN image uses the same
pixel margins for the board and its occupancy strip, including when HDMI is disconnected. `WELCOMEPI_FONT_STROKE`
adds weight to text on every page. [Display adjustments](../tools/WelcomePi/README.md#adjust-overscan-and-text-weight)

The service starts on the public board. It seeds a rolling 16-hour arrival
history from MongoDB at startup, merging MQTT arrivals received during the
read. It keeps each member's latest check-in, up to ten members in RAM, and
displays the newest five. Minute refreshes read this history from RAM.
After startup MQTT supplies arrivals, including after broker reconnects.
Door locations use `where`, then `reader`, then `blank:`.
A location excluded by `WELCOMEPI_LOCATION_PATTERNS` is logged and contributes
to history. A fresh check-in there brightens an awake board or dismisses
an information card. A fresh, matching
check-in with a name displays the first name in large type before the card lookup.
To load the agenda, the kiosk uses the card UID from the check-in (`uid` or
`cardUID`) or local fob tap to find the active card, then looks up the card’s
`member_id` in its directory or queries MongoDB in the background. The linked
member must be unmerged with an active, unexpired membership. A name-only
greeting stays public while the kiosk waits for a fresh UID-bearing check-in
or a local tap.
An open private details page takes priority over a name-only arrival. Opening
private details from an agenda requires the member's own eligible local fob tap.
In MQTT logs, the final activity topic segment identifies the
sending reader. The numeric prefix after the operation is its publication timestamp.
The service uses only the document's location fields for location matching.
The kiosk presents the large name first, then adds the verified member's expiration
date beneath it in Manchester time. Automatic transition to the smaller header waits
for at least three seconds from the first submitted welcome frame and for reservations
or volunteer opportunities to show, or completion of all three reads for an empty agenda.
Personal volunteer listings apply `WELCOMEPI_OPPORTUNITY_MIN_POINTS` (default 1.0)
before reserving weekday slots and limiting the results. Local taps advance the
personal pages. The attached reader starts its own tap sequence. Most members see their
open tool and group requests beside their current checkouts on tap two and Ledger details
on tap three. Admins, Resource Managers and assigned reviewers reach details on tap two.
When another personal screen follows, the **Tap Again** box starts with the
current count (such as **1/2** or **2/3**) and alternates every two seconds
with a bright red **Tap for More**. The final screen has no box.
Only the box redraws, leaving the inactivity timer and eight-second content
paging unchanged. After a local agenda reaches HDMI,
a worker reads actionable individual-tool requests within the member's
assigned shops and tools. Missing or failed results leave volunteer opportunities visible.
Assignment changes invalidate cached results. Admins have maroon local screens and see
host uptime, IPv4 addresses on active non-loopback interfaces and the installed script timestamp on their agenda.
HDMI and LAN snapshot captions use the same 12-pixel font beneath the photo. Both shorten
timestamps to month, day, hours and minutes, preserving the supplied time zone. Each tile
adds the camera's leading name from the MQTT topic when the entire label fits on one line.

An unassigned local NFC tag can open a public information screen. WelcomePi
selects the first NDEF URI ending in a command. If no URI matches, it uses the
first NFC Forum Text record whose full value matches a command. Both checks
ignore case. A well-known `T` record can also carry an empty language code
or just the ASCII command. Only a confirmed directory miss permits an NDEF read.
The kiosk reports unmatched local taps, skipped reads, missing or unreadable
messages and decoding failures on stderr. It lists types and ID and payload
lengths for up to 16 records while checking the entire message. The first Text
record includes language and encoding or a raw ASCII label. Previews of that
value and of the first URI (if it fails to match) are limited to 80 UTF-8 bytes
each. These diagnostics stay out of the configured syslog feed. The kiosk reports
the matched command and, after verification, the screen opened or retained.
For `wild` the launch message names the randomly selected screen.

On UART and I²C, [the reader](../tools/WelcomePi/welcomepi/reader.py) confirms
the full UID on reselection and logs the PN532 SAK, ATQA and UID length to
stderr without the UID. If a Type 2 selection with SAK `0x00` yields no NDEF
data, it polls once without a UID filter. It rejects a missing or different
card before reading data. It checks the new SAK for Classic and, for another
Type 2 response, diagnoses the public NDEF mapping before retrying the read.

[The Classic reader](../tools/WelcomePi/welcomepi/classic.py) handles MIFARE
Classic 1K (SAK `0x08` or `0x88`) and 4K (SAK `0x18`) with 4- or 7-byte UIDs.
It uses the PN532 to read the MIFARE Application Directory and only the NFC
sectors it identifies, using the standard public read keys. It verifies each
directory checksum, skips sector trailers and stops at the first complete NDEF
message. A denied read, invalid directory or truncated message rejects the tap
with a local diagnostic. The kiosk never writes to the card or tries other keys.

`eventbrite` and `rates`
read the public portal’s HTTPS event and signup feeds. `tasks`, `checkins` and
`reservations` use the shared bounty feed, MongoDB and the station display
endpoint respectively. MongoDB fallbacks use the kiosk’s existing
read grants. The check-in screen lists individual visits from the last 24 hours
with first name, last initial and local date/time. Reservations include
ongoing bookings and starts within `RESERVATIONS_TIMEFRAME` (default eight hours). The kiosk pages long lists
every eight seconds and reads the active list every five minutes by default,
retrying failed reads. Set `WELCOMEPI_INFORMATION_REFRESH_SECONDS` in
`/etc/welcomepi.env` to change the interval. A relevant MQTT change starts a
read within 30 seconds when awake and outside a retry delay. Periodic reads continue when the broker is unavailable.
[MQTT subscriptions and grants](../tools/WelcomePi/MQTT.MD#what-crosses-the-broker)

The [Room activity floor plan](../tools/WelcomePi/README.md#room-activity-floor-plan) runs in the same kiosk process. A verified, unassigned `floorplan` NDEF card opens the map and refreshes occupancy on each distinct tap. The optional idle view replaces the awake public board after ten minutes without a fresh check-in or local tap while the local room is occupied. The [occupancy timer](../tools/WelcomePi/welcomepi/floorplan.py) defaults to five minutes per local source. A different card, a fresh arrival or loss of occupancy ends the view. Existing directory checks and sleep rules still apply. The dedicated card has an hourly graph on stations using IoTPlotter. Automatic openings do not count as taps.

Before starting MQTT, the [room map loader](../tools/WelcomePi/welcomepi/floorplan_svg.py) reads [floorplan.svg](../tools/WelcomePi/welcomepi/floorplan.svg) or `WELCOMEPI_FLOORPLAN_SVG_PATH` once. Both the MQTT matcher and the [HDMI renderer](../tools/WelcomePi/welcomepi/floorplan_render.py) use the same room geometry, names and labels until restart. Read or validation errors are logged. The kiosk tries the packaged map and disables only the map if that also fails. The strip reload remains independent.

The room map uses the workshop colors. Existing MQTT subscriptions supply sensor readings and snapshot URLs. The map shares the QR fetch when possible. A separate worker handles matched deliveries when the QR slot is busy, with the same time, size and TLS limits and one waiting request per zone. The newest image covers older ones where rooms overlap. Images fade to white over five minutes by default. A failure immediately restores the room color and records the error in the journal. The map keeps thumbnails in RAM. The LAN viewer continues to show the public board. No Rails endpoint, database write or recurring job is involved.

The [Tool Discovery card](../tools/WelcomePi/README.md#tool-discovery) runs inside the kiosk service. A verified unassigned `tool` tag starts a visit. `wild` randomly chooses one of the ten original screens on each tap. The `discovery` worker loads a projected catalog and map geometry with the [additional locations grant](../tools/WelcomePi/MQTT.MD#tool-discovery-database-grant). A visit draws without replacement and gives eligible assigned-approver tools triple weight. `blueprint` caches the three packaged floor rasters. `tool_tour` drives the HDMI-only zoom and `tool_card` rotates details at eight-second intervals. The 90-second deadline starts on first full presentation. A failed catalog or map load shows **Tool catalog unavailable** and returns to the board. No job schedule, admin action or database write is involved.

`tool_delivery` reads the public Rails tool page and selected photo, falls back to the Rails shortcode SVG and finally encodes the long public URL locally. A valid fob during the collectible requests a Slack DM with the visible image. The worker verifies ownership and the unique Slack link, checks checkout status for that member and tool, opens the DM, uploads a PNG and confirms sharing with Slack. It rechecks the owner and link before sharing. A successful receipt leads to **Card collected!** and the next tool. Errors leave the original deadline in force. There is no automatic retry or persistent receipt. Operators can [run the offline preview and Pi benchmark](../tools/WelcomePi/README.md#tool-discovery-commissioning).

The `skills` card groups new sign-offs by public tool. Its opening read checks 24 hours, expanding to seven days and then 30 days while fewer than four distinct tools qualify. Each retap selects the next longer period among 3, 30, 60 and 90 days. Refreshes keep that period. A read failure shows **Sign-off data temporarily unavailable** and the kiosk retries on refresh. The single-screen cloud groups tools by workshop. The kiosk reads the palette over public HTTPS and uses its last successful colors or the bundled palette offline.

For Skills, MongoDB sums 10 points per sign-off through 15 minutes, 4 through two hours, 2 through 24 hours and 1 thereafter. These display scores leave weekly impact totals unchanged. Fresh `tool_checkouts` MQTT events trigger an immediate background read while Skills is open. The last eligible insert received takes first place by one point through retaps and refreshes. A newer qualifying approval replaces it. Revoking or deleting the winning checkout clears its lead, and a new visit starts without a winner. The kiosk discards superseded reads and renders. [Live checkout updates](../tools/WelcomePi/MQTT.MD#what-crosses-the-broker)

The `busytimes` card reads only door timestamps, one 24-hour window at a time. It preserves completed slices on read failure and retries the missing slice on refresh. The `workshopactivity` card collects twelve ten-minute peaks per workshop from live MQTT and refreshes its view once a minute. All three run inside the existing kiosk daemon. [Activity card operation](../tools/WelcomePi/README.md#activity-cards)

The `impact` card combines makerauth sign-offs, net volunteer points, hosted events,
verified tour tasks and new members with Ledger group quest completions and kudos.
It displays positive, rounded seven-day totals and highlights one statistic every
60 seconds using the data already loaded. A read failure identifies the affected
source and leaves available totals visible. [Metric definitions](../tools/WelcomePi/README.md#weekly-impact)

The nine list and activity screens return to the board after 15 minutes. A different local UID or a fresh MQTT check-in
from any door ends the screen earlier. Holding or retapping the same tag
preserves the original deadline. [Information cards and reader checks](../tools/WelcomePi/README.md#information-cards)

Two idle minutes clear personal content. After four idle hours the default
`black` mode displays solid black and keeps HDMI active. It redraws black if a
monitor reconnects while idle. Setting `WELCOMEPI_IDLE_DISPLAY=standby` puts
the selected HDMI output in standby, retaining its video mode. If the first
wake frame fails while the monitor reports itself disconnected, the kiosk
retries every two seconds using the current page and the saved mode.
Either mode resumes the welcome on a qualifying local tap or door check-in.
To reduce monitor burn-in, the public board alternates light and dark colors
and cycles the portal QR through four corners. Pages with room add one blank row
between check-ins and volunteer lists. The QR can grow to twice its fitted width and
height, extending beyond the colored title bar into space that is clear on every page.
It holds its size and position as pages advance. The board advances to the next layout
when it reopens or after seven minutes on screen by default. Each greeting,
agenda and details page also cycles layouts across visits. Its colors and positions
stay fixed while the member reads. Only the public board dims, by default after
15 minutes without a fresh check-in, distinct local fob tap or qualifying floorplan reading.
A whole-number reading of 1–100 on a monitored topic containing a configured
`LOCATION_NAME` substring resets the dim timer, including on retained delivery.
With a connected local NFC reader, that reading can also show a scan reminder
on the awake public board. The first reading is eligible immediately. A displayed
reminder, local tap, or displayed welcome starts the cooldown again (509 seconds
by default). Each reminder covers `SCAN_NFC_REMINDER_COVERAGE_PERCENT` of the
drawable HDMI area (10–100%, default 20%) at a random position inside the
configured insets. The HDMI overlay lasts until the next full redraw. The cached LAN
image continues to show the underlying public board.
These readings, a fresh arrival at any door, or a local tap (including an unrecognized fob)
restore normal brightness on the awake board. Background refreshes and replayed arrivals
leave the dimming timer alone. A recognized information card can also wake
HDMI from standby and open its public list.
While awake, the board refreshes every minute and at Eastern midnight. The kiosk
subscribes first, loads members and cards at the same verified MongoDB snapshot, and
applies buffered batches. Each five-minute check reads only the head when unchanged.
Gaps and reconnects use the fixed-target changed-ID journal. A new generation or
expired journal requires a new snapshot. Dim and sleep pause scheduled database
and Rails reads, including retries and fallbacks. An overdue first tap uses one
live snapshot lookup to verify the UID and owner or confirm an unregistered card.

`WelcomepiDirectory` serves synchronous, no-store reads to authenticated stations.
The kiosk sends a browser-compatible `WelcomePi/1.0` user agent and any configured
`WELCOMEPI_RAILS_HTTP_HEADERS` on every Rails request. The service and commissioning
check report the directory endpoint and HTTP status. Each directory 4xx pauses
directory reads and card lookups for ten minutes using the running process’s
monotonic clock. Taps and MQTT reconnects preserve that deadline. The first tap
after expiry can trigger the retry in standby. A 410 requires a fresh snapshot
on retry. Other failures use exponential backoff from five seconds to five minutes.
The same backoff applies if the verified head trails a revision already announced
on MQTT or the buffer of pending directory changes overflows. The cache stays
untrusted until repair. Reconnects preserve the outcome of a running request
for retry scheduling and discard superseded rows. Catching up resets the delay.
[Kiosk setup](../tools/WelcomePi/setup-pi0.MD#6-check-the-hardware-and-start-the-generic-board)
Operators run `python directory_sync.py indexes` to create the five collections and their indexes.
Provision the reader, tracker and publisher roles using Atlas custom database roles on M0 or
`python directory_sync.py roles` on self-managed MongoDB.
The independent ChangeStream2MQTT tracker commits the source marker, resume token,
revision and changes before its optional publisher sends to MQTT. While connected,
the publisher checks an empty outbox after 0.5, 1, 2, 4 and then 8 seconds. It drains
queued batches without waiting between acknowledgements. A head older
than 60 seconds yields HTTP 503. A missing revision or replaced generation yields
410. Both workers can restart independently of legacy forwarding. See the
[rollout and rollback procedure](../tools/WelcomePi/MQTT.MD#directory-rollout).

The optional [IoTPlotter worker](../tools/WelcomePi/README.md#hourly-reader-counts) starts with the kiosk when both feed settings are valid. It reports local PN532 taps, eligible and ineligible member cards, unmatched tags and each display command to the station's feed via HTTPS. It sends only counts and hour-start timestamps, even during display sleep. Full quiet hours produce zeros. Incomplete hours with no taps leave gaps. After a two-minute verification allowance, the worker batches completed hours with any backlog. A five-second request timeout, network error, HTTP 408, 429 or server error triggers exponential retries from one minute to one hour. Other rejections retry hourly. HTTP 200 clears the submitted rows. Delivery failures, recovery, expiry and cache failures go to the kiosk log.

The worker atomically saves current counts and up to 24 hours of pending history per feed in the first existing runtime directory (`XDG_RUNTIME_DIR`, then `RUNTIME_DIRECTORY`). Without one or on write failure the worker runs in memory. The installed systemd service preserves its private `/run/welcomepi` directory across restarts until a full stop or reboot. Existing stations need the updated host unit for this default. No Rails job or database write is involved.

The worker updates **IOTPlotter** on `/stats.html` in memory. When configured, the latest attempt time links to the feed. Failures show a timeout or network reason, or the HTTP status and up to 1 KiB of response text with the API key redacted. An empty or unavailable body falls back to the HTTP reason. The next attempt clears the prior error. The LAN handler reads this state without contacting IoTPlotter. Restarting resets the displayed result and leaves the retry cache subject to the retention rules above.

Reader discovery probes the enabled I²C adapter for PN532
firmware, then tries UART. If neither responds it logs a warning and retries
while the display handles door check-ins. The reader targets 160 ms between
UID polls, including transport time. Authorized NDEF reads can start immediately.
When today’s date is visible, the local tap redraws its text in blue on HDMI.
A rejected member lookup, failed verification, directory hold or unrecognized
NDEF result turns it red. The reader reports a blank tag or removal so an
unassigned card cannot stay pending after it leaves the field. A newer tap
supersedes late results. The next full paint restores the palette. Lamp-only
updates and the LAN board remain independent of this feedback.
Failed MQTT client startup attempts back off from five seconds to five minutes.
Once started, Paho handles reconnects with a 1–30 second delay.
Syslog records reader selection,
frame submission latency and each scan's verified member name and source.
Each MQTT check-in emits a DEBUG receipt before parsing. Acted-on welcomes and
verified scans log at INFO. Skipped welcomes log their reason at WARNING, and
failed MQTT member identification logs at ERROR. Unverified local taps log at
WARNING. MQTT and MongoDB errors and timeouts
include driver details at ERROR. Failed sections retry on refresh.
See the [operator guide](../tools/WelcomePi/README.md)
for installation, permissions, and on-device acceptance.

The [Pi Zero W guide](../tools/WelcomePi/setup-pi0.MD) and
[Pi 4B and Pi 5 guide](../tools/WelcomePi/README.md#install-on-a-pi-4-or-pi-5)
use `workstation/setup.sh` to transfer the deployable files by SSH. On the Pi,
`sudo bash setup.sh install` installs packages and the unit, builds the venv,
and backs up and edits the two boot files. The Zero W uses 720p.
The installer sets `consoleblank=0` for the text console. On a Pi with a desktop,
an operator can run `sudo bash setup.sh desktop-blanking off` or
`sudo bash setup.sh desktop-blanking on` from the active desktop user's account.
This calls `raspi-config` for the running Raspberry Pi OS desktop, verifies
the saved setting, and takes effect at the next desktop login.
The Pi 4B and Pi 5 use the monitor's advertised mode or its configured kernel
mode. The installer preserves existing credentials
and restarts an already running service. After configuration and reboot,
`sudo bash setup.sh check` reports HDMI connection status and the selected
reader or MQTT-only operation, then tests database reads and broker
subscriptions. The database probes close their clients after reading. They suppress
heartbeat cancellations during that shutdown and report live heartbeat failures.
`sudo bash setup.sh watch-door` waits up to 90 seconds for a
fresh door event at a matching location after subscribing. Both diagnostics use the service account
and a separate MQTT client ID. The kiosk and both diagnostics verify TLS brokers
using the CA bundle specified by `MQTT_CAFILE` or the OS trust store by default.
Setting `MQTT_INSECURE=true` skips broker certificate and hostname verification
on TLS connections for all three clients.
Both `MQTT_INSECURE` and `SNAPSHOT_INSECURE` accept `1`, `yes` or `true`,
ignoring case and surrounding whitespace. For each other value, startup logs
the setting name, original value and false result on stderr and in the configured
syslog. An absent setting appears as `<unset>` and also resolves to false.
They print results to the operator's terminal
and exit unsuccessfully on a failed check.

The workstation transfer, fresh install and first enrollment preserve regular
SVGs under `welcomepi/shop_tiles/` alongside the top-level artwork. This keeps
the tiles available in the initial rollback copy.

The [Publish WelcomePi workflow](../.github/workflows/publish-welcomepi.yml)
runs on GitHub for changes under `tools/WelcomePi/**` on `master`, on manual
dispatch for `master`, and daily at 05:17 UTC. It compares committed runtime
bytes with the published checksum and tests changed releases. An SVG-only change
under `tools/WelcomePi/welcomepi/` also publishes a release. Enrolled kiosks
install the new artwork on their next successful update. Refresh older host
updaters once before publishing artwork with spaces in its filename. The publisher
rechecks the runtime on `master` before advancing `welcomepi-deploy` with an
archive and manifest in one commit. Pull requests touching the kiosk or its
workflow run the same Linux tests with read-only permissions. The GitHub Actions
run on master records publication.

On a commissioned Pi, `sudo bash setup.sh enable-updates` installs the
[update service](../tools/WelcomePi/deploy/welcomepi-update.service) and
[timer](../tools/WelcomePi/deploy/welcomepi-update.timer). It polls the public
GitHub ref two minutes after boot and five minutes after each check finishes.
On an enrolled Pi with an active root overlay and enabled timer, a
[boot check](../tools/WelcomePi/deploy/welcomepi-update-boot.service) also runs
once before the kiosk's first launch. It has 60 seconds to prepare a verified
release. On timeout or download failure, the kiosk starts the SD-card baseline.
A [verifier](../tools/WelcomePi/deploy/welcomepi-update-verify.service)
checks a newly selected release for 12 seconds and rolls back a failed launch.
The overlay discards runtime updates on reboot.
`sudo systemctl start welcomepi-update.service` checks immediately. Equal
checksums skip activation. A changed release reuses the venv or builds new
dependencies as `welcomepi-build`. After a successful import check it switches
the active release and restarts the kiosk. Startup failures roll back and hold
the failed revision. Wi-Fi failures retry and interrupted activation recovers
locally. Each poll logs the installed and published runtime checksums, the
source and deployment commits when available, and the reason for a skip,
rejection or retry. Conditional GitHub responses reuse cached metadata. Holds
retain the failure stage across polls. The updater and unit are host files.
Refresh them on an enrolled Pi by transferring the updated scripts and running
`sudo bash setup.sh enable-updates` again. Inspect `journalctl -b -u welcomepi-update.service`.
See the
[update journal guide](../tools/WelcomePi/setup-pi0.MD#reading-the-update-journal) and the
[maintenance procedure](../tools/WelcomePi/setup-pi0.MD#recovery-and-maintenance).

## Daily reservation channel announcements

`ReservationSlackAnnouncementJob` calls `Service::ReservationSlackAnnouncements`
and records the admin status key `reservation_slack_announcements`. The synchronous
task is `RAILS_ENV=production bundle exec rake reservations:announce_today`;
configure it in the external scheduler every ten minutes, including the 7-AM
Eastern boundary. It does nothing before 7 AM in `America/New_York` or for a
queued date that is no longer today. `config/schedule.rb` remains an inert
template, not activation of this new schedule. **Daily Reservation
Announcements → Run Now** uses the same cutover gate.

The service creates or updates one dated Slack summary per actual resolved
channel, local date, and destination mode. Approved, pending, and unpaid bookings
beginning today appear; tool users channels take precedence over shop fallback,
and whole-shop bookings fan out to the shop plus all configured tool users
channels. Entries are deduplicated within shared channels.
Before building the summary, started unpaid bookings still overlapping today
are reconciled through `ReservationFeeService`, applying its existing overdue
cancellation rules. Future unpaid bookings remain listed as unpaid.
The common `ReservationService.enqueue_external_syncs` hook requests current-day refreshes
after reservation/fee/member-lifecycle changes; shop/tool routing, names,
availability, the shop's empty flag, and blackout mutations also request a
refresh. Periodic reconciliation recovers dropped enqueues and updates persisted
destinations even after the last routed booking disappears.
If all shops represented by an existing current-day message have been deleted,
reconciliation deletes that message using its saved channel and `ts`. Confirmed
deletion or `message_not_found` records `deleted_at` and clears obsolete shop,
canvas, and fingerprint context; failures retain the receipt for normal retry.
Shared-channel messages keep their remaining shops. If a new shop later uses the
same channel that day, it receives a fresh post and timestamp.
Saved shop context is retained only while a current shop/tool channel binding
still serves that destination. Deleting or moving the last tool, or changing or
clearing its users channel, removes an abandoned message using the same receipt
cleanup. Shared channels retain their remaining tools and shops; a moved tool
that keeps its channel can update the same post with its new shop's context.
Failed channel lookups preserve existing messages and report a retryable error
instead of treating an unresolved destination as retired. Today's earlier bookings
for deleted or moved tools use their original reservation shop's channel, never
the moved tool's new shop/channel.
The `enqueue_today` helper reports auxiliary queue errors without failing a
completed catalog write; the periodic task recovers the missed refresh.

`ReservationAnnouncementLease` uses the shared `SlackDeliveryLease` under its reservation key, with a
120-second lifetime and 30-second heartbeat. Linked today canvases refresh under
the lease before the final message fingerprint is compared. Overnight carryover
edits and cancellations therefore update the live agenda even when today's
starting rows and canvas ID are unchanged, including tool-users-only shops with
no shop Slack channel. Unchanged fingerprints skip only message writes. MongoDB
`reservation_slack_announcements` records string Slack `ts`, channel, represented
shops/canvases, and retry state. `chat.update` always receives full text and blocks
before any replacement is considered. Only `message_not_found` permits reposting.
Definite API rejections permit retry; ordinary backoff is exponential up to ten
minutes and rate limits honor `Retry-After`. An ambiguous initial post leaves
`sending_at` populated and stops automatic reposts. Inspect Slack for the post,
reconcile its channel and `ts` into the receipt, and clear the send marker only
after establishing the outcome; do not erase receipts and retry blindly.
Individual channel failures are collected while others continue, then the run
reports failure. Historical receipt records have no TTL.

`ReservationDisplayQuery` supplies explicit read projections for summaries and
canvases. Destination discovery omits member names; each channel refresh scopes
bookings to its current/retained shop bindings, retaining uncertain bindings for
safe resolution. Member names are plucked in one query without running Member
initialization callbacks. Canvas member/tool lookups are batched per render, and
blackout candidates are restricted by shop/date before the existing Ruby
overnight/DST expansion. Routing, availability and reservations are read again
after canvas I/O; no reservation snapshot or final payload is cached in Redis.
Started unpaid reconciliation still reloads the full reservation under its lock.

Before creating today's first post, the service checks the saved receipt for
yesterday's local date in the same channel and destination mode. When its last
successful message was an empty agenda (promotion or neutral summary), it first
attempts `chat.delete` with that receipt's `ts`. Confirmed deletion or an already
missing message sets `deleted_at`; the receipt and historical `ts` remain. A
failed delete is logged/reported but does not block today's post. Nonempty
yesterday summaries, older dates, and other channel/mode receipts are untouched.

The `Shop.slack_announce_empty_reservations` flag is false by default. It allows
empty invitations only in channels whose relevant whole-day agenda is empty;
overnight bookings, blackouts, and unavailable resources suppress invitations.
Both new posts and edits use current availability: hidden or out-of-service
tools lose promotional reserving text, while their existing booked rows remain.
An existing emptied post in a still-associated channel becomes a dated neutral
summary when invitations are disabled/ineligible; no new empty post is created
with the flag off. Every post includes live today-canvas links and shop-context
reservation-modal buttons.
The signed `reservation_open` message action resolves the clicking linked active
member and reuses existing reservation authorization. It deliberately omits the
message `response_url` from modal metadata, keeping final outcomes in a DM.

`Service::ReservationSlackCanvas.ensure_today_for_announcement!` synchronously
refreshes a current-day canvas and grants destination read access on each eligible
channel reconciliation, including when no message write is needed. Canvas failures
preserve the existing post and follow the receipt's normal retry deadline; a
successful refresh clears retry state even when the message is unchanged.
It supports a tool-users destination without a configured shop channel.
Production reuses `canvas_today`; other destination modes use isolated
`announcement_test_canvas_today`, without production canvas writes or shop-channel
grants. `Service::SlackConnector.slack_canvas_url` uses cached team metadata and
the docs URL form; the existing `team:read` bot scope is needed, with no new scope
or environment variable. Existing `chat:write` and canvas scopes still apply.

Install the model's unique `(day, mode, channel_id)` index using the existing
`data:ensure_unique_indexes` release task before scheduling. Deploy Rails before
the companion React shop-editor setting. No environment-variable inventory
changes and no generated API-client publication are needed. See
[reservation behavior and rollout](reservations.MD#daily-channel-announcements).

## Continuous paid membership accounting

`MembershipPaidCredit` synchronously coordinates paid duration application,
confirmed refunds, settlement reversals, conditional resets and audited Admin
increases with decimal arithmetic, source identities, revisions and MongoDB
transactions. Up to five attempts use bounded transient backoff; generic saves
use one attempt and return a conflict. Raw writes explicitly attach the session.
`MembershipPaidLifecycle` intercepts expiration/status updates; `Group` guards raw
propagation and roster edits. Earned/admin extensions add no paid credit.
`MembershipPaidDeferredEffects` postpones provider/queue callbacks until commit;
processor calls stay outside retries. Relation caches clear before session end.
Refund and reversal accounting follows saved recipient credits even when a
recipient has since been soft-deleted; ordinary member reads and new credit
application still exclude deleted accounts.
Audit failure rolls an Admin increase back. There is no standalone fallback.
When invoked inside an existing card/ticket transaction, lifecycle accounting
joins its session; that caller keeps its existing commit/retry/notification
policy. Paid first-fob release remains after the card assignment commits.
Confirmed offline held receipts have their own invoice marker. Card release
recognizes it, serializer/list filters show the receipt as paid, processor invoice
matching/cancellation excludes it, and due analytics excludes it. A repeated
processor settlement request is rejected before a processor call. A confirmed
receipt left unapplied by an accounting failure can retry application without
another payment. A new charge after a settlement decline uses a distinct ledger
source; refunds and reversal target that attempt. `Group.paid_invoice?`
recognizes the receipt for household standing without crediting months early.
Recurring offline receipt application and next-cycle creation share one
transaction; a saved next-invoice ID prevents duplicate cycles on retry.

`MembershipPaidResetJob.perform_now` is installed every minute by Whenever,
independent of nondurable queue delivery. Its indexed sweep rechecks expiration,
status, streak and revision transactionally. Failures raise; later invocations
retry. GET reports zero at the exact 240-hour boundary. Reset counts/transaction
failures are logged. The job is not exposed through the admin job API.

`MembershipPaidHistory` raw-reads invoices, audit transitions, legacy payments and
live entries without invoking `Payment` initialization callbacks. Historical
household recipients require snapshots/audits for either group-addressed or
primary-addressed household-plan invoices; today's roster adds no old credit.
Applications recorded on a revoked streak remain zero-credit during replay even
after restoration, and their later refunds do not reduce a new paid streak.
`MembershipPaidBackfill` persists a fixed cutoff, resumable checkpoints, evidence
and per-member review reports. Default dry run writes reports only; explicit
apply initializes each baseline/source history atomically, replays later live
activity and preserves admin corrections. Failed/conflicted records retry.
Neither service contacts processors or sends notifications. See
[operator instructions and monitoring](continuous-paid-membership.md).

## Checkout Required sheet services

`CheckoutRequiredSheetsController#create` synchronously authorizes a shop/tool
sheet with `CheckoutRequiredSheetPolicy`, then allocates/reuses its public HTML
shortcode and calls `CheckoutRequiredSheet` to produce an SVG attachment.
The policy is also used by authenticated catalog serializers, with batched shop
and approver lookups for tool lists. The renderer embeds the repository-owned
round red-and-white logo and QR vectors and prints one or two signs on Letter
landscape paper, inside 0.25-inch margins. The 2.4-inch logo and 2.3-inch QR flank
the centered burgundy heading; “Operation & Safety” follows the centered resource
name, with a QR caption and matching-size name/channel labels. The cleaned logo
asset contains only vector geometry; the renderer always generates the QR from
the resource shortcode. See [layout and printing](checkout.MD#printable-checkout-required-sheets).
No Slack API lookup, mail, queue job, persisted sheet, or status mutation occurs.
Shortcode allocation is the sole database/cache write, using its existing
permanent mapping and advisory Redis behavior. Missing channels warn; forbidden,
hidden/open resources and shortcode failures produce no attachment. Responses
are private/no-store. See [contracts and permissions](checkout.MD#printable-checkout-required-sheets).

`bundle exec rails runner scripts/ci/checkout-sheet-fixtures.rb` is a manual
development/test validation helper. It writes ten example SVGs beneath
`tmp/checkout-sheets/` for the companion browser/QR check: `double`, `single`,
`long`, `long-single`, `long-channel`, `long-channel-single`, `unbroken`,
`unbroken-single`, `blank`, and `blank-single` (each with the `.svg` extension).
They use a fixed example short URL and make no database changes. This is not
recurring production work.

## Tool group services

- `CatalogMutationLock` serializes physical-tool and group catalog mutations by
  shop, also coordinating checkout approval and reservation expansion.
- `ToolGroupCatalog` validates revisions, archives requests and extends persistent
  individual approver grants when a group's membership changes. Under the shop
  catalog lock it acquires assigned members' approver locks in sorted order before
  opening the MongoDB transaction, rechecks revoked checkouts, and holds the locks
  through commit so revocation cannot race grant propagation.
  Membership edits also lock open checkout-request holders' approver records to
  coordinate with revocation, then reconcile only that group's newly satisfied
  requests in the same transaction. These closures reuse existing checkouts and
  create no credit. Post-commit delivery uses edited catalog details with the
  pre-edit announcement channel, so a simultaneous channel edit does not move an
  existing message timestamp. Failed or retried transactions do not deliver stale
  notification intents; archival takes precedence over reconciliation.
  Archival and the `ToolGroup` destruction callback share request cleanup: open
  checkout requests become `deleted`, open volunteer requests become `revoked`,
  and terminal history is retained. Shop deletion runs this callback for each group
  before destroying its physical tools. Destruction captures announced open
  requests and their group name/channel before removing the target, then updates
  their Slack posts through `remove_announcement` after group destruction. Slack
  failures are best effort and do not abort deletion or skip subsequent posts.
- `ToolGroupCheckoutNotificationJob` runs on the Slack queue after Slack-sourced
  group approvals commit. It receives committed checkout/request IDs and the batch
  ID plus a catalog snapshot captured inside the approval transaction and catalog
  lock (group name/revision, included IDs, child details and delivery channels).
  Delivery uses that snapshot even after catalog edits; current member DM suppression
  still applies. Older queued five-argument jobs remain supported using their legacy
  current-catalog lookup; drain those jobs before catalog edits during deployment.
  It then delivers audit, deduplicated users-channel invitations, announcements,
  member DMs, canvas scheduling, and reconciled request announcement updates.
  All-held resolutions use the queued snapshot for the approved group's existing
  message, including its channel and group/child names after edits or destruction.
  Other reconciled requests retain their own target's announcement details.
  Batch delivery updates only a same-group request present in that approval's
  reconciled request IDs. It sends a fresh group post when no such request exists;
  older closed requests and their timestamps are never selected from history.
  Both stateful and signed group modals use it. Enqueue errors are reported without
  rolling back approval or falling back to synchronous Slack delivery. Repeated
  approvals with no new checkouts or reconciled requests do not enqueue again.
- `ToolGroupCheckout` reviews and atomically grants physical checkouts, records
  batch provenance, reconciles requests and issues one credit before post-commit
  Slack delivery. `ToolGroupVolunteering` revalidates complete membership at decision.
- `SlackGroupApprovalModal` signs the reviewed group revision and Slack identity
  for manual `/checkout @member group-name` approvals and rechecks both on submit.
- `ReservationGroupExpansion` expands selections and preserves historical snapshots.
- `CheckoutNotificationJob` accepts either request target for request/cancellation
  and volunteer delivery. Both Slack request modals enqueue group request announcements
  and requestor DMs only after persistence, so these sends do not delay acknowledgement.
  `SlackCheckoutRequestJob` resolves tool or group names.
- `data:ensure_unique_indexes` creates group indexes and replaces the open
  volunteer-request unique key with its tool/group-aware version. Run before
  deploying clients that select groups; no checkout backfill task is required.
  Run `data:ensure_checkout_indexes` as well to install the nonunique group-request
  lookup index; the unique-index task does not install `ToolCheckoutRequest` indexes.

## Shop outage announcements

`ShopAvailabilityService` lets admins, board members, and assigned resource managers
mark a shop out of service with a required reason, or restore it. The shared
reservation service blocks new shop and tool bookings during an outage.
`ShopOutageSlackJob` posts the shop name and reason to its configured Slack channel
on the default queue, retrying failures up to five attempts. It stores Slack's
message timestamp in the shop's `ts_oos` field. Each outage has an `outage_id` used
as Slack's stable client message ID; completed deliveries and superseded outages
are skipped. A new outage clears the prior receipt; restoration retains it.
The job also sends each assigned resource manager with a linked Slack account a
direct message containing the actor's name, shop name, and outage note, even when
the shop has no channel. Member IDs and actor name are captured when the flag
is set; suspended/revoked members are excluded. Before each DM, delivery rechecks
the member's current assignment, notification suppression and active Slack link.
It skips outage DMs after restoration or a newer outage. Legacy raw-Slack-ID
recipient lists are not used to send private outage messages. Per-member receipts
prevent completed DMs from being resent on retry.
The same admin/board/assigned-RM authorization applies to restoring service.
Restoration never clears tool flags. It queues a reply to the original `ts_oos`
in the original channel with `reply_broadcast: true`, recording `ts_in_service`.
If restoration precedes root delivery, the delivery job sends the root first,
then the recovery reply. Failed destinations retry independently of successful
deliveries, up to the job's retry limit.
Setting or clearing a shop outage also queues `ReservationSlackCanvasSyncJob`
for today and tomorrow. Both reservation canvases show a prominent shop-outage
banner above the agenda while the flag is set; restoration removes the banner
without removing bookings or tool flags. Scheduled rebuilds include unavailable
shops even when they have no reservations or existing canvases.

Unscoped repair-ticket creation and note events capture an explicit staff-channel
notification intent. `FixTicketDelivery` sends those events to the configured
`slack_channel_rm` (**RM Channel**), defaulting to `resource_managers` when the
setting is absent or blank. The separate **Members Relations Channel** uses
`slack_channel_admin`, defaulting to `members_relations`.
When both destinations resolve to one channel and central delivery is enabled
for the event, the central root or reply covers the staff notification. A
disabled central feed still allows RM alerts. Scoped tickets retain their
RM/approver routing. Delivery receipts and retry handling still apply.

<!-- markdownlint-disable MD013 -->

This is the production operator's inventory of recurring background work. It
covers every job returned by `GET /api/admin/system_configs` or accepted by
`POST /api/admin/system_configs/run_job`, the recurring work configured in
`config/schedule.rb`, and other Rake tasks whose source says they are intended
to recur in production.

Run commands from the application root with the production environment and
production credentials available. Examples below use:

```sh
RAILS_ENV=production bundle exec rake TASK_NAME
```

`data:ensure_checkout_indexes` is a manual deployment task, not recurring work.
It creates only the nonunique checkout performance indexes on
`members(status, expirationTime)`, `tool_checkouts(member_id, revoked_at, tool_id)`,
`checkout_approvers(member_id)`,
`tool_checkout_requests(member_id, status, request_date, _id)`,
`tool_checkout_requests(tool_id, status, request_date, _id)`,
`tool_checkout_requests(tool_group_id, status)`, and
`tools(shop_id, name, _id, disabled, open)` (case-insensitive collation),
using their model declarations. It can be
rerun and never drops indexes or modifies documents. Unrelated legacy identity
index conflicts do not block it; conflicts on one of its targets are
reported as errors for operator review.

`data:ensure_unique_indexes` runs in the release phase for both buildpack and
container deployments. In addition to the core identity constraints, it installs
the additive reservation `(status, end_at, start_at)` global read index and the
Eventbrite attendee `(organization_id, order_id, member_id)` relationship index.
The reservation addition creates only that declared nonunique index, preserving
other reservation indexes. The task also installs
the partial unique indexes that permit only one open checkout-approver request
per member/tool and only one volunteer credit per tool checkout, plus the
nonunique reminder indexes on `volunteer_tasks(status, completed_at)` and
`volunteer_events(status, event_date)`. These two indexes are installed from
their individual model declarations; this does not install the unrelated unique
task/event number indexes on legacy data. For an existing deployment that has
not run the updated release task, run
`RAILS_ENV=production bundle exec rake data:ensure_unique_indexes` before relying
on the reminder age indexes. Deployments stop for operator review when existing
duplicate data prevents either constraint from being created.

The Rails startup check warns when it cannot verify the case-insensitive unique
Tool index on `(shop_id, name)` or when that index is missing. An asset-only
`bundle exec rails assets:precompile` skips this database read. The release
task and normal Rails startup still check the index.

The Tool index keeps the equality-scoped shop and case-insensitive name ordering
before the availability inequalities. A test-database `executionStats` comparison
with 6,000 synthetic tools across ten shops returned the same 343 tools with both
indexes and no blocking sort. Adding `open` reduced fetched documents from 514
to 343; both plans examined 601 keys. These fixture results justify the additional
availability field, but are not a production workload benchmark.

`SlackCheckoutRequestJob` handles named `/checkout request` commands and
resolves shops from either the Slack channel ID or normalized channel name. It uses
an exact, case-insensitive tool-name match so similarly named tools cannot be
selected ambiguously, then applies the same checkout-request eligibility service
as the Member Portal and Slack
modal. When the member already holds a current, unexpired checkout on a named tool (not a
group), it creates no request and instead re-sends the tool's notes by DM via
`ToolCheckout#send_notes_slack_notification`, replying that the notes were re-sent only if a
DM was actually sent. Otherwise it rechecks tool/shop availability, membership, prerequisites, existing
checkouts, and open requests immediately before creating a request. Creation is
serialized per member and tool so concurrent Slack deliveries cannot announce
duplicate open requests.
`SlackCheckoutMember` resolves linked target members locally by Slack mention,
username, or email. `/checkout MEMBER GROUP` opens its signed review synchronously
in `Slack::CommandsController`, before the trigger expires, with email recovery
for unlinked targets. No modal trigger is passed to `SlackCheckoutJob`.

`SlackCheckoutJob` handles approver-driven physical `/checkout MEMBER TOOL` commands and
resolves the shop from the channel ID or normalized name. It delegates to
`CheckoutCreation`, the same operation as the portal and modal. Authority,
member eligibility, availability, prerequisites, duplicates and selected-request
state are rechecked under the shared per-member/tool lock. `ToolCheckout` closes
the selected request in its callback and retains users-channel invitations;
notifications and audit logging are best effort after creation.
A failed step is reported as `Checkout notification failed` with the error class
and, where known, the checkout ID, request ID and step. Only Slack's error code is
included as a message; other exception messages are left out because they can
quote member details.

`ToolCheckoutReinstatement` is a synchronous request-time service (no job or task) behind
`POST /api/admin/tool_checkouts/:id/reinstate`. Under the same per-member/tool lock it creates a new
checkout in a transaction, leaving the revoked record unchanged; the member DM, users-channel
invitation, canvas-sync enqueue and `tool_checkout_reinstated` audit entry are best effort afterwards.
See [checkout.MD](checkout.MD#reinstating-a-revoked-checkout).

`SlackCheckoutActiveJob` serves `/checkout active [all]` and its `/checkout list
[all]` alias. In a configured shop channel, the command without `all` lists
that shop and omits the redundant shop-name line. With `all`, or when Slack's
channel cannot be resolved to a shop, it lists checkouts across enabled shops
and includes each shop name.
It uses `CheckoutInteractionQuery.listed_active_checkouts` and `CheckoutDisplay`,
the same availability, alphabetical sorting, bulk association loading and detail
content policy as the modal. Disabled resources and revoked checkouts are
excluded. Long messages direct the user to the portal instead of exceeding Slack
limits. Its result is delivered by `SlackCheckoutOutcomeJob`.

`CheckoutNotificationJob` runs on the `slack` queue for modal mutations. It takes
an action (`request`, `approval`, `cancellation`, `approver_volunteer`, or
`approver_volunteer_decision`) and persisted record ID. Approver-volunteer
actions deliver shop-reviewer DMs and requester decision DMs after Slack has
acknowledged the interaction.
The modal saves the mutation under the existing lock, closes the selected request
for approvals, and enqueues side effects before clearing. Request confirmation DMs
(including the tool requestor annotation or shop fallback, plus a linked
**Checkout training plan** next step when the requested tool/group has a URL), request announcements,
cancellation announcement updates, users-channel invitations, checkout DMs,
success announcements and creation audit logging do not call Slack in the
interaction acknowledgement path. Legacy request-modal submissions also defer
their announcements. Portal and textual-command creation retain their existing
notification behavior through the shared services.

Approval delivery invites the member before building its success announcement,
preserving the manual-invitation fallback text. Each approval side effect is
best effort so one failure does not prevent subsequent notifications or audit.
Deleted records and request announcements whose requests are no longer open are
ignored. After a request announcement returns its Slack timestamp, the sender
atomically records its timestamp only if none exists, then reloads the request.
Approval sends use the same first-timestamp-wins operation. If approval or
cancellation completed during the send, the retained message is updated to the
final status. A sender whose timestamp lost the race deletes its redundant post
after updating the retained message, so a late request cannot overwrite an
existing success timestamp or leave a second success announcement behind.
Slack update/delete failures remain best-effort reported notification failures. Slack calls remain outside the
member/tool mutation lock and the interaction acknowledgement path.
Enqueue errors or aborted enqueues are reported without reversing the
saved mutation. This job is separate from final ephemeral/DM outcome delivery;
a working `slack` queue consumer is required for both.

`SlackCheckoutOutcomeJob` runs on the `slack` queue. Checkout modal submissions
queue it after saving request creation, note editing, cancellation or approval,
and before acknowledging success with `response_action: clear`. Legacy
checkout, request and active-list jobs also delegate final delivery to it. It
first posts `replace_original: true`, `response_type: "ephemeral"`, and final
text to the original slash-command response URL. Open/read/write timeouts are
0.5/1/0.5 seconds. Non-2xx responses, invalid URLs and exceptions trigger a
separate replacement-failure report, followed by a DM to the submitting Slack
user. DM failures are reported separately and never escape back into persistence.
Enqueue failures do not undo saved records or become validation errors.

Outcome URLs are encrypted before job enqueueing using the application key
generator. Argument logging is disabled for all four checkout jobs. Reports
contain fixed messages and error class/status only, never raw exceptions, URLs
or outcome bodies. HTTP logging filters response_url and Slack's JSON payload.
No response-URL HTTP request occurs in the interactions controller.

`ToolCheckoutSlackCanvasSyncJob` incrementally updates an extant shop checkout
canvas when one member's checkout is added or revoked. It locates the affected
Canvas section with `canvases.sections.lookup`, applies the member and last-updated
timestamp changes with `canvases.edit`, and falls back to rebuilding the complete
canvas if an incremental lookup or edit fails. Ambiguous member-section matches
also trigger a rebuild rather than deleting a checkout from the wrong tool, and
incremental additions omit inactive or expired members just as full rebuilds do.
Calls that do not identify one
checkout continue to perform a complete canvas rebuild.
Failure to enqueue an added checkout's canvas update is reported without changing
the saved checkout or its closed request into a failed approval.

After a checkout's `revoked_at` value is first persisted, its model callback
synchronously removes the member's tool-specific checkout-approver access,
revokes open volunteer requests, and reverses any checkout-approver credit before
returning. If cleanup fails, including from contention on the member's approver
record, the revoked checkout retains the durable `revocation_cleanup_pending`
marker that was written in the same database update as `revoked_at`. A subsequent
update retries every idempotent cleanup step and clears the marker only after they
all succeed; the checkout remains revoked throughout so a partial failure cannot
restore tool authority. Credit reversals use an ID derived from the original
credit, preventing a retry after a partial failure from inserting a second
negative credit. A successful resumed cleanup also enqueues the checkout-canvas
removal that the failed callback did not reach. The hourly
`MemberProvisioningReconciliationJob` automatically sweeps pending revocations;
failures are reported and isolated per checkout so later pending records are
still attempted and failed records remain marked for the next sweep.

Changing a tool's out-of-service (`disabled`) state enqueues
`ReservationSlackCanvasSyncJob` for today and/or tomorrow when an active
individual-tool reservation overlaps those dates. This keeps operational
reservation canvases synchronized with tool outages and restorations.

The admin endpoint **enqueues** an Active Job and returns before it completes.
Its `key` parameter is the value in the **Admin key** column below. The
application must have a working Active Job queue consumer for those requests.
The direct Rake commands run synchronously in the invoking process.

Document uploads run asynchronously as `DocumentUploadJob` on the `slack`
queue. Its Active Job lifecycle log suppresses arguments because the first
argument contains the complete base64-encoded signature. A separate safe log
entry identifies the resource, member, and document type. If post-upload Drive
verification fails, the retry log includes the member, resource, expected
filename, and destination folder ID that were used for the unsuccessful
lookup. Before uploading, the job checks for the expected file in the
destination folder. If it is already present (for example, when a successful
upload is retried after delayed Drive search indexing), the job does not upload
a duplicate; it reads that archived file back from Drive for the
signed-document email instead of re-rendering it, so the attachment always
matches the exact bytes on file. This retry check -- and the read-back
download -- both use the Active Job ID stored in the Drive file's application
properties, rather than filename alone, so a contract signed earlier on the
same date cannot be mistaken for the current signing attempt.

Slack reservation submissions and modal closures enqueue
`SlackReservationOutcomeJob` on the `slack` queue before acknowledging the
interaction. The job first replaces the original slash-command response with
an ephemeral outcome, using short HTTP connection/read/write timeouts, and
falls back to a direct message to the submitting Slack user. Its arguments are
suppressed from Active Job lifecycle logs because the response URL is a private,
short-lived Slack credential. Delivery failure never rolls back a reservation.

## Admin-triggerable recurring jobs

`SystemConfig::JOB_KEYS` is the source for the list shown by the admin API. A
job wrapper records `job_status_<admin key>` with a completion time and
`success` or `failure`; direct task behavior differs where noted.

| Admin key | Task displayed by API | Manual command | Purpose and effect |
| --- | --- | --- | --- |
| `google_events_sync` | `google_events:sync` | `bundle exec rake google_events:sync` | **Sync Google Calendar** runs `GoogleEventsSyncJob`, expires old holds and imports the configured calendar. Records success/failure, snapshot time and refresh errors. See [staff events](eventbrite.md#staff-events-calendar). |
| `reservation_slack_announcements` | `reservations:announce_today` | `RAILS_ENV=production bundle exec rake reservations:announce_today` | Synchronously runs `ReservationSlackAnnouncementJob`, recording status; maintains each channel's dated reservation summary after 7 AM Eastern, updates saved Slack receipts, and recovers current-day changes. Optional empty invitations follow each shop's setting. Requires an external ten-minute schedule; see [delivery and recovery](#daily-reservation-channel-announcements). |
| `slack_sync` | `slack:sync_users` | `RAILS_ENV=production bundle exec rake slack:sync_users` | Reads the Slack workspace user list and creates or updates local `SlackUser` identities by matching email addresses to members. It reports created, updated, and unmatched counts to the logs channel. When `slack_sync_enabled` is true, both the task and job wrapper record status. When it is false, the direct task skips and leaves the previous admin-visible status untouched; the job wrapper records the skipped invocation as a success. |
| `slack_profile_sync` | `slack:sync_profiles` | **No Rake task currently exists.** Use `RAILS_ENV=production bundle exec rails runner 'SlackProfileSyncJob.perform_now'`. | Performs an expiration-only incremental sync. It selects members whose `expirationTime` is after the saved `slack_profile_sync_last_run_at` checkpoint and at or before the run time, randomizes that materialized list to distribute calls across members, then attempts to write `Expired` to their Slack custom-profile field. A Slack 429 response pauses the affected update for its `Retry-After` duration and is retried up to five times. On the first run, the lower bound is the Unix epoch. It does **not** reconcile active members or unrelated member-status changes. `slack_profile_sync_enabled` can skip the work. The API-displayed `slack:sync_profiles` task does not exist. See the partial-success warning below before relying on its count or status. |
| `slack_channel_cache` | `slack:refresh_public_channel_cache` | `RAILS_ENV=production bundle exec rake slack:refresh_public_channel_cache` | Rebuilds Redis lookups for active public Slack channels, atomically promotes the staged cache, removes stale live entries, and stores cache metadata. The task calls the job synchronously, so it records status. |
| `member_review` | `member_review` | `RAILS_ENV=production bundle exec rake member_review` | On Sunday in production, compiles membership exceptions (orientation, no purchase, PayPal, missing contracts, and members whose membership has ended but who still have an active rental, via `RentalLapseNotifier`), notifies affected members where applicable, queues contract emails, and posts a report to Member Relations. Recipients of held gifts are excluded from the no-purchase report and its Slack reminder. On other production days it exits successfully without a report. Only the job wrapper records status. |
| `invoice_review` | `invoice_review` | `RAILS_ENV=production bundle exec rake invoice_review` | Posts the [weekly invoice review](#weekly-invoice-review) to the treasurer's Slack channel on Sundays in production. On other production days it exits successfully without a report, including when queued with **Run Now**. Only `InvoiceReviewJob` records status. |
| `garbage_collect` | `gc` | `RAILS_ENV=production bundle exec rake gc` | Deletes invoicing Redis cache entries older than 30 days and reports success or failure to the logs channel. This does not invoke Ruby's memory garbage collector. Only the job wrapper records status. |
| `db_backup` | `db:backup` | `RAILS_ENV=production bundle exec rake backup` | Runs `mongodump` against `MLAB_URI`, writes a dated archive below `dump/`, uploads it to the configured Google Drive backup folder, removes the temporary MongoDB config file, and reports to the logs channel. The API-displayed and Whenever-scheduled name `db:backup` does not currently exist; the working task is `backup`. Only the job wrapper records status. |
| `card_expiration_check` | `card_on_file_expiration_check` | `RAILS_ENV=production bundle exec rake card_on_file_expiration_check` | Finds active subscribers whose Braintree cards expire in the current Eastern-time month, caches the affected count and card types in Redis until next month, DMs members who have Slack identities, and reports every affected member to Member Relations. Only the job wrapper records status. |
| `reservation_canvas_rebuild` | `reservations:rebuild_slack_canvases` | `RAILS_ENV=production bundle exec rake reservations:rebuild_slack_canvases` | Processes every shop, but rebuilds today's and tomorrow's reservation canvases only when the shop already has either canvas or has a blocking reservation/blackout in that two-day window. Thus it does not provision empty reservation canvases for an inactive shop. It creates a missing daily canvas when the shop qualifies, refreshes agendas and owner access, and stores its ID. Slack does not attach a newly created canvas to the shop channel header; after its first build, a channel manager must manually attach each daily canvas to its respective shop channel with Slack's **+** button. For every shop, including shops skipped by the reservation path, the command calls volunteer-canvas synchronization with `create_if_needed: true` and owner-access synchronization. That call still leaves a shop unchanged when it has no Slack channel (or the channel cannot be resolved), and it creates a missing volunteer canvas only when the shop has at least one claimable top-level task or active event dated today or later. The command also rebuilds every recorded checkout canvas; it warns the interface-log Slack channel and writes an audit entry for a failed checkout canvas before continuing to the next shop. The final step fully rebuilds Open Tickets when production ticket and RM channels are distinct. It retries reservation Slack rate limits and reports collected reservation, volunteer and Open Tickets failures. Only the job wrapper records status. |
| `membership_expiration_notice` | `membership_expiration_notice` | **No Rake task currently exists.** Use `RAILS_ENV=production bundle exec rails runner 'MembershipExpirationNoticeJob.perform_now'`. | Finds active, non-landlord members with no Braintree subscription (`subscription` not true and `subscription_id` blank) and no active Earned Membership whose `expirationTime` falls exactly 3 days out, and emails each a renewal reminder; separately finds the same population whose `expirationTime` fell exactly 1 day ago and emails an expired notice. Each email is sent at most once per expiration -- the sent state is keyed to the exact `expirationTime` value, so it resets automatically once the member renews to a new date. Only the job wrapper records status. |
| `member_reminders` | `member_reminders` | **No Rake task currently exists.** Use `RAILS_ENV=production bundle exec rails runner 'MemberReminderJob.perform_now'`. | Sends the two member reminder emails, each only while its flag is on (`fob_reminder_enabled`, `signup_reminder_enabled`; both off by default, so nothing is sent until an admin enables them). The fob reminder goes to members who paid but have no fob; the signup reminder goes to `pending` members who signed up and have not paid or been issued a fob. A held gift counts as payment on the recipient’s redemption date and suppresses the signup reminder. The first payment across held gifts and member invoices sets the fob reminder date. Both send on day 8 (the `fob_reminder_days` / `signup_reminder_days` setting, default 7, plus one) and again 14 days later, never after 30 days, at most one per member per run, with a matching Slack DM when the member has a linked Slack account. Sent state is kept on the member (`fob_reminder_count`, `fob_reminder_last_sent_at`, `signup_reminder_count`, `signup_reminder_last_sent_at`). Each member is handled separately, so one failure is reported and the rest continue. Only the job wrapper records status. |
| `volunteer_event_reminder` | `volunteer_event_reminder` | **No Rake task currently exists.** Use `RAILS_ENV=production bundle exec rails runner 'VolunteerEventReminderJob.perform_now'`. | Updates claimant DMs for unfinished work older than five hours and sends/retries eligible task-reviewer or event RM DMs; posts or updates Members Relations Channel reminders after more than five days and retries saved final-outcome updates. See the volunteer approval reminder workflow below. Individual delivery failures do not fail the complete scan. |
| `checkout_request_reminder` | `checkout_request_reminder` | Use `RAILS_ENV=production bundle exec rails runner 'CheckoutRequestReminderJob.perform_now'`. | Posts grouped reminders to the configured Resource Managers Slack channel (`slack_channel_rm`, default `resource_managers`) for requests open 5, 10 and 15 days. Each request records its own delivery history. Five days after its third reminder, the job automatically declines an outstanding request, records the decision and DMs the requester. It updates existing posts as requests close and retries interrupted sends and edits. |
| `checkout_request_digest` | `checkout_request_digest` | **No Rake task currently exists.** Use `RAILS_ENV=production bundle exec rails runner 'CheckoutRequestDigestJob.perform_now'`. | Sends each resource manager and assigned approver one Slack DM rolling up every open checkout request they can act on, grouped by requester with each tool, its shop, and its age in calendar days. A recipient is messaged only when there is a request new since their last digest, or an open request that is exactly 5, 10, 15, ... days old, and at most once a day; nothing is sent otherwise. Not sent to a requester about their own request, or to members without a linked Slack account or with suppressed notifications. Redis keys (`checkout_request_digest:MEMBER_ID:DATE`, `checkout_request_digest_last:MEMBER_ID`) prevent duplicates and track the last digest, and `checkout_request_digest_message:MEMBER_ID` remembers the last digest's Slack message so the next digest can edit it into a "replaced" stub; the daily key is released after a failed send. Individual failures are reported without stopping the run. Also posts one daily list to Members Relations of open requests nobody would receive a digest for, until someone is assigned. |
| `rental_vacating_check` | `rental_vacating_check` | **No Rake task currently exists.** Use `RAILS_ENV=production bundle exec rails runner 'RentalVacatingCheckJob.perform_now'`. | Reminds staff, in one Members Relations post, about rentals still `vacating` after their end date and rentals a member says they have vacated (`awaiting_verification`). It never changes a rental and posts nothing when none are waiting. Records its run status. |
| `weekly_membership_report` | `weekly_membership_report` | **No Rake task currently exists.** Use `RAILS_ENV=production bundle exec rails runner 'WeeklyMembershipReportJob.perform_now'` (any day), or add `(scheduled: true)` for the Saturday-only form. | Posts the [weekly membership report](#weekly-membership-report) to the membership and Members Relations channels, only while `weekly_membership_report_enabled` is on (off by default). Run now posts on any day but also needs the switch. Records its run status, except for a scheduled run on a day other than Saturday, which does nothing. |
| `weekly_usage_report` | `weekly_usage_report` | **No Rake task currently exists.** Use `RAILS_ENV=production bundle exec rails runner 'WeeklyUsageReportJob.perform_now'` (any day), or add `(scheduled: true)` for the Wednesday-only form. | Posts the [weekly usage report](#weekly-usage-report) to the membership channel, only while `weekly_usage_report_enabled` is on (off by default, separate from the membership report's switch). Run now posts on any day but also needs the switch. Records its run status, except for a scheduled run on a day other than Wednesday, which does nothing. |

### Weekly invoice review

The `invoice_review` task sends one **Weekly Invoice Review** to `slack_channel_treasurer` (default
`treasurer`). **Created** and **Settled** count invoices by their respective dates in the last seven days.
**Past due** includes older outstanding invoices for current members in good standing. All three totals
appear even when zero. **Paid, awaiting settlement** and **Refund requests awaiting response** appear
only when there are matching invoices, regardless of age. Gift purchase invoices are excluded from **Past due**
(including the dashboard count) and **Paid, awaiting settlement**. Review those payments in **Billing** →
**Gift Certificates**. Gift refund requests still appear in **Refund requests awaiting response**.

Each issue shows the invoice count and dollar total, followed by linked members with their counts and
subtotals, largest first and then alphabetically. The final line combines deleted accounts by distinct
member ID without displaying those IDs. Invoices with no member ID appear separately. As in invoice
analytics, an invoice with a missing amount counts once and contributes $0.00. An invoice can appear
in more than one section. The task reports errors to the logs channel and re-raises them.

Hold the [Portal Settings wiki update](wiki-invoice-review.patch) until the report is deployed.

### Weekly membership report

`WeeklyMembershipReportJob` runs `Service::WeeklyMembershipReport`, which replaces the Slack posts of the old
AWS Lambda reminder bot. It posts to two channels, sends no DM or email to a member, and changes no record. Turn
it on with **Weekly membership report** in Portal Settings, Jobs.

| Post | Channel setting (default) | Contents |
| --- | --- | --- |
| **Renewal Reminders** | `slack_channel_membership` (`membership`), an open channel | Members and rentals due for renewal: names, rental numbers and dates only. |
| **Weekly Membership Report** | `slack_channel_admin` (`members_relations`) | Recent expirations, totals and rentals past their expiration. |

The portal bot must be a member of both channels. Each post is built and sent on its own: if one channel refuses
it (for example `not_in_channel`), the other is still posted, then the run is recorded as failed and the error is
reported. Running the job again posts both again, including the one that had succeeded.

The scheduled form (`perform_now(scheduled: true)`) does anything only on Saturdays in `America/New_York`; **Run
now** posts on any day. Both need the switch. Running either twice posts twice.

Each section is left out when empty, and a post with no sections is not sent. Names link to the portal profile
(`/members/:id`), and the `Landlord Fob` system record is excluded. Organization and shared accounts are
included, because nothing marks them.

**Renewal Reminders.** Add nothing about billing or status to this post: the channel is open.

1. **Renewals due in the next 14 days**: `activeMember` and `pending` members whose `expirationTime` falls within
   14 days, with no subscription (their own, or their household's) and no Earned Membership that is not suspended.
2. **Rental renewals due in the next 14 days**: `active` rentals without a `subscription_id` expiring within 14
   days. While every rental is billed by subscription this section is normally absent. No rental reminder goes to
   the member.

**Weekly Membership Report.**

1. **Expired in the last 14 days**: memberships whose `expirationTime` passed within 14 days, whatever the status
   except `revoked` and `suspended`; soft-deleted accounts are left out. Each is marked `no subscription` or
   `subscription (check payment)`.
2. **Totals**: active members, on subscription, and past month gained and lost, exactly as the admin dashboard
   counts them (`Service::Analytics::Members.summary_counts`); renewing soon (the number of members in the renewal
   list); and prepaid (active, no subscription of their own, more than 14 days left, which includes household
   secondaries and Earned Memberships). When those three groups do not add up to the active total, because earned
   or household-covered memberships expire within 14 days, the remainder is shown on its own line.
3. **Rentals past expiration**: `active` rentals past their expiration, marked `subscription issue` when they have
   a `subscription_id`. Vacating and awaiting-verification rentals belong to `RentalVacatingCheckJob` and are not
   repeated.

A long list is split into several section blocks, and into further messages if one would pass Slack's limits. A
record that cannot be rendered (for example a rental whose member no longer exists) is left out and reported
through `Service::ErrorReporter`.

### Weekly usage report

`WeeklyUsageReportJob` runs `Service::WeeklyUsageReport`, which replaces the old "north star" Lambda. It posts one
message to the membership channel (`slack_channel_membership`, default `membership`, an open channel; the portal
bot must be a member): "We have had N members actively using the makerspace the past 1 month", followed by a link,
**View the analytics**, to `/admin/analytics` built from the configured base URL. That page opens only for admins
and board members, whatever the channel can read. The message holds a count only, never a name, and it sends
nothing to any member. Turn it on with **Weekly usage report** in Portal Settings, Jobs.

N is the number of check-in names with three or more counted check-ins in the past month (one month before the
run, not a calendar month). Check-ins come from the `checkins` collection (read directly, never written), grouped
by `name`. For each name, in time order, the first check-in counts and each later one counts only if it is more
than 24 hours after the last one that counted, so several door taps in a day are one visit. A check-in's time is
`timeOf`, else `time`, whether stored in seconds or milliseconds (`CheckinTimeHelper`, as the space-usage page
does). Names that are not people are left out, ignoring case: `Landlords Fob`, `Landlord's Fob 2` and the
portal's `Landlord Fob`; so are check-ins without a name. A count of zero is still posted. The old Lambda's Slack
commands (activity and inactive lists) were not ported.

The scheduled form (`perform_now(scheduled: true)`) does anything only on Wednesdays in `America/New_York`; **Run
now** posts on any day. Both need the switch. A failed post records a failed run and raises.

### Triggering through the admin API

An authenticated admin can enqueue one of the keys above:

```sh
curl -X POST "$APP_URL/api/admin/system_configs/run_job" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  --data '{"key":"member_review"}'
```

The `200` response means the job was enqueued, not that its effects completed.
Inspect the corresponding job status returned by `GET
/api/admin/system_configs` and the application/error-reporting logs.

## Inert Whenever schedule template

`config/schedule.rb` is only a template of intended schedules. The reviewed
production setup does not include the Whenever gem in `Gemfile` or
`Gemfile.lock`, and neither `Procfile` nor `heroku.yml` installs or consumes the
file. Consequently, `whenever --update-crontab` is unavailable in the deployed
bundle and **none of the entries below is activated by this repository**.

Operators must translate each desired entry into an external platform scheduler
or first add and configure a scheduling mechanism. Times below are template
values and would use the chosen scheduler's timezone.

| Template frequency | Template expression | Manual equivalent | Purpose and effect |
| --- | --- | --- | --- |
| Daily at 02:00 | Rake `db:backup` | `RAILS_ENV=production bundle exec rake backup` | Intended to perform the database backup described above. **The configured task name is currently invalid**, because only `backup` is defined. |
| Daily at 07:00 | `SlackProfileSyncJob.perform_later` | `RAILS_ENV=production bundle exec rails runner 'SlackProfileSyncJob.perform_now'` | Performs the Slack profile synchronization described above. The scheduled form enqueues it. |
| Monthly at 03:15 | Rake `slack:refresh_public_channel_cache` | `RAILS_ENV=production bundle exec rake slack:refresh_public_channel_cache` | Refreshes the public-channel Redis cache described above. Whenever's `1.month` interval is translated by Whenever; verify the generated crontab when deploying. |
| Hourly | `ToolPhotoValidationJob.perform_now` | `RAILS_ENV=production bundle exec rails runner 'ToolPhotoValidationJob.perform_now'` | [Validate private file references and retry interface alerts](#tool-photo-storage-and-validation). Configure the external scheduler at deployment. |
| Hourly | `MemberProvisioningReconciliationJob.perform_now` | `RAILS_ENV=production bundle exec rails runner 'MemberProvisioningReconciliationJob.perform_now'` | First retries durable pending checkout-revocation cleanup, isolating and reporting failures per checkout, then reconciles initialized members with live Slack state, promotes eligible Slack guests, and periodically revalidates/provisions Google Drive access when Drive invitations are enabled. Provisioning errors are isolated per member and reported without aborting the complete scan. |
| At 08:00 on the first of each month | `CardExpirationCheckJob.perform_later` | `RAILS_ENV=production bundle exec rake card_on_file_expiration_check` | Runs the monthly card-expiration workflow described above. The Rake command performs the service but does not update the admin job status. |
| Daily at 08:00 | `VolunteerEventReminderJob.perform_later` | `RAILS_ENV=production bundle exec rails runner 'VolunteerEventReminderJob.perform_now'` | Updates claimant DMs for unfinished work older than five hours and sends/retries eligible task-reviewer or event RM DMs, then posts or updates Members Relations Channel reminders after more than five days and retries saved final-outcome updates. The job records success after the scan completes even if individual Slack deliveries fail; inspect error reporting to confirm delivery. Also exposed as `volunteer_event_reminder` in the admin jobs list. |
| Daily at 09:00 | `MembershipExpirationNoticeJob.perform_later` | `RAILS_ENV=production bundle exec rails runner 'MembershipExpirationNoticeJob.perform_now'` | Runs the membership-expiration-notice workflow described above. |
| Daily at 09:30 | `MemberReminderJob.perform_later` | `RAILS_ENV=production bundle exec rails runner 'MemberReminderJob.perform_now'` | Runs the member-reminder workflow described above. |
| Daily at 11:00 UTC | `WeeklyMembershipReportJob.perform_later(scheduled: true)` | `RAILS_ENV=production bundle exec rails runner 'WeeklyMembershipReportJob.perform_now(scheduled: true)'` | Posts the weekly membership report on Saturdays (Eastern) while switched on. Also exposed as `weekly_membership_report` in the admin jobs list. |
| Daily at 11:00 UTC | `WeeklyUsageReportJob.perform_later(scheduled: true)` | `RAILS_ENV=production bundle exec rails runner 'WeeklyUsageReportJob.perform_now(scheduled: true)'` | Posts the weekly usage report on Wednesdays (Eastern) while switched on. Also exposed as `weekly_usage_report` in the admin jobs list. |
| Daily at 12:30 UTC | `CheckoutRequestReminderJob.perform_later` | `RAILS_ENV=production bundle exec rails runner 'CheckoutRequestReminderJob.perform_now'` | Runs the checkout-request reminder scan described above. Also exposed as `checkout_request_reminder` in the admin jobs list. |
| Daily at 14:30 UTC | `CheckoutRequestDigestJob.perform_later` | `RAILS_ENV=production bundle exec rails runner 'CheckoutRequestDigestJob.perform_now'` | Sends the checkout-request approver digests described above. Also exposed as `checkout_request_digest` in the admin jobs list. |

## Production schedule (Heroku Scheduler)

Pending deployment: add `bundle exec rake reservations:announce_today` every ten
minutes, including the 7-AM Eastern boundary. Its application-timezone guard
handles daylight saving. This requirement is not evidence that the dashboard
entry has already been installed; update the recorded production table only
after configuring the scheduler.

Pending deployment: add `bundle exec rails runner 'WeeklyMembershipReportJob.perform_now(scheduled: true)'`
daily at 11:00 UTC (7:00 am Eastern during daylight saving time, 6:00 am otherwise). It does anything only on
Saturdays and only while the **Weekly membership report** switch is on. This is not evidence that the entry has
been installed; add it to the table below after configuring the scheduler.

Pending deployment: add `bundle exec rails runner 'WeeklyUsageReportJob.perform_now(scheduled: true)'` daily at
11:00 UTC. It does anything only on Wednesdays and only while the **Weekly usage report** switch is on. Like the
entry above, it is not installed until it appears in the table below.

Production work is scheduled in the **Heroku Scheduler** add-on of `makerspace-interface-prod`,
not by Whenever. The dashboard is the source of truth; this table records it as of
2026-11-01 (all times UTC, Basic dyno). Change the dashboard first, then update this table.
A job that is in this repository but not in this table is not running in production *yet*.
That does not make it dead: recent work often lands before its schedule entry is added, so
check the job's age and author (`git log -S<name>`) and ask whoever added it before treating
an unscheduled job as unused.

| Command | Frequency | Notes |
| --- | --- | --- |
| `rake member_review` | Daily 00:00 | Built-in production Sunday guard, so it only does work on Sundays. |
| `rake backup` | Daily 04:00 | Dumps the Mongo database with `mongodump` and uploads the archive to Google Drive (`Service::GoogleDrive.upload_backup`). |
| `rake gc` | Daily 23:30 | Cleans up old invoicing Redis keys. Skips unless today is the day of month set by `SystemConfig::GARBAGE_COLLECT_DAY`. |
| `bundle exec rake card_expiration_check` | Daily 03:00 | |
| `bundle exec rake reservations:rebuild_slack_canvases` | Daily 05:30 | Reconciles reservations and refreshes reservation, volunteer and checkout canvases, then Open Tickets. |
| `rake invoice_review` | Daily 06:30 | Built-in production Sunday guard, so it only does work on Sundays. |
| `bin/rails runner "SlackProfileSyncJob.perform_now"` | Daily 07:00 | Only does work while `slack_profile_sync_enabled` is on. |
| `bin/rails runner "VolunteerEventReminderJob.perform_now"` | Daily 08:00 | |
| `bundle exec rake slack:sync_users` | Daily 05:00 | Only does work while `slack_sync_enabled` is on. |
| `bundle exec rake slack:refresh_public_channel_cache` | Daily 08:30 | |
| `bundle exec rails runner 'CheckoutRequestReminderJob.perform_now'` | Daily 13:00 | |
| `bundle exec rails runner 'CheckoutRequestDigestJob.perform_now'` | Daily 14:30 | |
| `bundle exec rails runner 'MemberReminderJob.perform_now'` | Daily 15:00 | Sends the fob and signup reminder emails, each only while its switch is on in Portal Settings, Jobs. Added 2026-10-31. |
| `bin/rails runner "MemberProvisioningReconciliationJob.perform_now"` | Hourly at :20 | |
| `bundle exec rails runner "MembershipExpirationNoticeJob.perform_now"` | Daily 11:30 | |
| `bundle exec rake fix_tickets:recover_deliveries` | Every 10 minutes | Runs `FixTicketDeliveryRecoveryJob`. |
| `bundle exec rails runner "FixTicketAssigneeExpirationJob.perform_now"` | Daily 23:00 | |
| `bundle exec rake checkout_expiration_notice` | Daily 23:00 | Runs `CheckoutExpirationNoticeJob`. |
| `bundle exec rails runner "RentalVacatingCheckJob.perform_now"` | Daily 13:30 | The staff reminder about vacating and awaiting-verification rentals. It never changes a rental, but before the vacated-verification change was deployed this class cancelled expired vacating rentals itself. Added 2026-11-01. |

Use `perform_now` in these commands, not `perform_later`: a Scheduler process exits when its script
ends. `Service::JobDrain` (see "Scheduled processes wait for queued jobs") now keeps work a job queues
from being lost, but `perform_now` also records the run and surfaces errors at the point they happen.
The profile sync and the volunteer reminder used `perform_later` until 2026-11-01 and never ran
unattended: their last recorded runs were manual.

### Scheduled processes wait for queued jobs

Scheduled work runs in short-lived `rails runner` and rake processes. Production uses Active Job's default
in-process queue, so a job that calls `deliver_later` or `perform_later` only queues it on a thread pool, and the
process could exit before it ran, silently dropping an email or follow-up job. `config/initializers/job_drain.rb`
registers an `at_exit` hook (not in the test environment) that calls `Service::JobDrain.wait!`: for the in-process
adapter it waits for the pool to finish, giving up after 25 seconds, and for any other adapter it does nothing.
This also makes a web dyno finish queued jobs when it shuts down, within the same 25 seconds. Code that sends
with a direct Slack post (the checkout digest and reminder, for example) was never affected.

The retired `volunteering:*` tasks (the volunteer spreadsheet) were never in this schedule
and have been removed from the repository.

## Recurring production Rake tasks not installed by Whenever

These tasks describe recurring production use in their source, but this
repository's Whenever schedule does not invoke them. Where one is in the Heroku
Scheduler table above, production runs it; otherwise configure it in the deployment
scheduler only after choosing appropriate times and considering the side effects.

| Task | Manual command | Intended cadence, purpose, and effect |
| --- | --- | --- |
| `member_review` | `RAILS_ENV=production bundle exec rake member_review` | Scheduled daily in Heroku Scheduler (see above); its built-in production Sunday guard makes other days a no-op, so it acts weekly. See the admin-job table for notifications and effects. |
| `invoice_review` | `RAILS_ENV=production bundle exec rake invoice_review` | Scheduled daily in Heroku Scheduler (see above); its built-in production Sunday guard makes other days a no-op, so it acts weekly. See the admin-job table for report effects. |

`RentalVacatingCheckJob` is a daily reminder to staff and never changes a rental. It used to cancel
expired `vacating` rentals itself, which freed a spot without anyone checking the space was empty. A spot is now
released only by a person. A rental the member marks vacated (their own **Mark Vacated** click, or "Yes, I Have
Vacated" in the cancel dialog) becomes `awaiting_verification` and still holds the spot; staff (resource manager,
board member or admin, never the rental's own member) then check the space and use **Verify Vacated**
(`POST /api/rentals/:id/verify_vacated`), which cancels the rental, sends the member the rental-ended notice and
writes a `rental_vacated_verified` audit entry. Staff marking another member's `vacating` rental vacated is the
same verification and releases it at once. `vacating` and `awaiting_verification` rentals both keep their spot
unavailable (`RentalSpot#available?`). The job posts one Members Relations message listing rentals awaiting
verification (with how long each has waited, from `vacated_reported_at`) and vacating rentals past their end date,
and repeats daily until someone acts. Invoke it with `RAILS_ENV=production bundle exec rails runner
'RentalVacatingCheckJob.perform_now'`; it is also the `rental_vacating_check` admin job.

## Manual operator Rake tasks

These tasks are run by hand and are not installed by Whenever or the admin job API.
The paid-month backfill defaults to dry run; other tasks below have no built-in
dry run. Run production commands only when the task's effect is wanted.

| Task | Manual command | Purpose and effect |
| --- | --- | --- |
| `membership:ensure_paid_indexes` | `bundle exec rake membership:ensure_paid_indexes` | Creates additive ledger/report unique and lookup indexes and the member expiration/balance index. No data rewrite. |
| `membership:backfill_paid_months` | `bundle exec rake "membership:backfill_paid_months[dry_run,RUN_ID,100]"` (omit arguments for a new dry run) | Reports/checkpoints by default. Explicit `[apply,RUN_ID,100]` initializes balances and source history with revision protection; resume using the returned ID. Review estimates/conflicts/failures before release. |
| `membership:record_paid_refund` | `bundle exec rake "membership:record_paid_refund[INVOICE_ID,REFUND_ID,AMOUNT,USD]"` | Records a confirmed offline refund idempotently. Stable ID and this refund's amount required. Does not send money, email or change expiration. |
| `membership:reconcile_paid_refunds` | `bundle exec rake "membership:reconcile_paid_refunds[INVOICE_ID]"` | Read-only Braintree requests record successful refunds through the common service. No processor refund or email. Errors raise; reruns are idempotent. |
| `membership:record_paid_source_refund` | `bundle exec rake "membership:record_paid_source_refund[SOURCE_KEY,REFUND_ID,AMOUNT,USD]"` | Records a confirmed refund against seeded legacy/deleted-invoice source entries. Stable identity, original currency and explicit evidence required. Uses the common decimal/transaction rules; no money, email or expiration changes. |
| `member_access:revoke` | `RAILS_ENV=production bundle exec rake member_access:revoke EMAIL=user@example.com` (or `MEMBER_ID=` or `NAME='First Last'`) | Offboarding for one member. Calls `Service::MemberAccess.revoke`, which removes the member's Google Drive resource access and Drive transfer share (including a share under their previous email address) and removes their Slack access, then prints a status line per system. It changes remote access immediately and aborts if the member is not found or no selector is given. |
| `members:reconcile_provisioning` | `RAILS_ENV=production bundle exec rake members:reconcile_provisioning` | Calls `Service::MemberProvisioning.backfill!`, which backfills the local Slack and Google Drive provisioning state **without changing remote access**, then prints counts (Slack invited, Slack live, Drive resources, Drive transfer). Used after provisioning changes or when the local state has drifted. |
| `reservations:normalize_cancelled_status` | `RAILS_ENV=production bundle exec rake reservations:normalize_cancelled_status` | One-time normalization of legacy spelling: sets reservations with status `canceled` to `cancelled` and prints the count. Safe to re-run; it can be removed once production has no `canceled` reservations. |
| `documents:download` | `RAILS_ENV=production bundle exec rake documents:download` | Downloads the Member Contract and Code of Conduct Google Docs and overwrites their HTML template files in the repository. A developer task; it does not touch member data. |
| `documents:send_update_notice` | `RAILS_ENV=production bundle exec rake documents:send_update_notice` | Sends `MemberMailer.contract_updated` (with the amended Code of Conduct attached) to every member returned by `Service::Analytics::Members.query_total_members`, synchronously with `deliver_now` and no confirmation step. This is the only production caller of that mail. Household secondary members receive it too; `contract_updated` is on the secondary exemption list in `ApplicationMailer`. |

## Browser tests and API client releases

[GitHub Actions CI](../.github/workflows/ci.yml) runs Playwright from the React
checkout against Rails with disposable test data. See [local test setup](../README.md#testing)
for the same prerequisites. The [review app](../app.json) has no postdeploy
test or database reset hook.

`bundle exec rake rswag:specs:swaggerize` regenerates `swagger/v1/swagger.json`.
Rails Rake tasks no longer tag repositories or publish npm packages. Coordinate
[client releases](../README.md#swagger) separately.

## Supporting services

[`PortalBackground.hue`](../app/services/portal_background.rb) runs synchronously
for the React HTML shell and `GET /api/config`. It derives the rounded HSL hue
(0–359) of [`BGCOLOR`](environment-vars.MD) using ChunkyPNG. Missing, invalid or
achromatic colors return `nil`, so both responses omit the hue. This service has
no database writes, network calls, scheduled work or status records.

The [content security policy initializer](../config/initializers/content_security_policy.rb)
generates a nonce per request for the shell's shortcode and appearance scripts.
Rails shares it within the response. This adds no new policy directives or jobs.

When a Slack SDK operation such as `chat.update` or `chat.delete` resolves a
`#name`, both shared clients request public and private channels from
`conversations.list` by default. Slack otherwise lists only public channels.
Results depend on the calling token's visibility (`channels:read` for public
channels and `groups:read` for private channels the caller belongs to).
An explicit SDK `id_types` filter takes precedence. Channel IDs bypass this
lookup. Separately, `SlackChannelCache` scans only public channels during
refresh and rebuild. The admin fallback in `SlackChannelAssignment` can also
cache the ID and name of an individually resolved private channel.

`Service::SlackConnector::ChannelErrorLogging` covers the Slack SDK's HTTP
requests and channel-name lookup for both `SlackConnector.client` and
`admin_client`, including direct SDK calls. Each `channel_not_found` error,
including a generic `SlackError` with that code, writes a `[SlackChannelNotFound]`
JSON diagnostic to stderr and Rails logs with the API operation, destination mode,
and actual channel arguments (`channel`, `channel_id`, `channels`, `channel_ids`).
The `channel` field is explicitly null when absent or nil. Names and IDs appear
as submitted after any test-mode redirection. Other request fields are omitted
and provider error details are filtered for credentials.

The connector also alerts the configured Slack Logs Channel (default
`interface-logs`) with the error code, operation, mode and channel arguments.
For example, a rejected checkout announcement edit identifies both `chat.update`
and the original name or ID passed to the SDK, even when name lookup fails
before Slack receives an edit request. Message text and provider response bodies
are omitted from this alert. Posting retries and bot/admin channel lookups
finish their fallback before alerting. Channel lookups and invitations use
their existing, more specific failure notices. If the logs channel is
unreachable, the original failure remains in stderr and Rails logs. Diagnostic
posts cannot trigger another alert.

Repair ticket delivery jobs accept integer sequence IDs (including their string
form in queued arguments) and legacy ObjectId ticket IDs. Their persisted queue
reservation and recovery behavior is unchanged.
Delivery skips members whose direct notifications are suppressed before Slack
lookup, preserving progress past revoked or suspended recipients.

`ReservationSlackCanvasMemberAccessJob` synchronizes a member's current Slack
canvas access for the supplied shops. Member edits enqueue it when RM shop
access changes. Shop-side RM assignment edits also enqueue it once per added
or removed member, after saving all assignment changes, for that shop only.
Each enqueue failure is logged and does not interrupt the remaining enqueues
or turn the completed shop save into a failed request. Unchanged or omitted
assignments do not enqueue access synchronization.

Recurring jobs should normally be invoked through their job or Rake entry
point, because wrappers provide status tracking and error reporting. The table
below identifies the service that performs each recurring workflow and gives a
synchronous diagnostic invocation where one is useful.

| Service | Manual invocation | Purpose and effect |
| --- | --- | --- |
| `Service::ReservationSlackAnnouncements` and `ReservationAnnouncementLease` | Use `RAILS_ENV=production bundle exec rake reservations:announce_today`. | Reconciles channel/date/mode receipts and content under renewable Redis leases, prepares live canvas access, and posts or edits messages; see [delivery and failure semantics](#daily-reservation-channel-announcements). |
| `Service::ReservationSlackCanvas.ensure_today_for_announcement!` and `Service::SlackConnector.slack_canvas_url` | Job-time only; use `reservations:announce_today`. | Refresh a successfully shared live today canvas, with isolated nonproduction state, and build its workspace URL from cached team metadata. |
| `Service::SlackUserSync.sync_all` | `RAILS_ENV=production bundle exec rails runner 'pp Service::SlackUserSync.sync_all'` | Implements bulk Slack identity synchronization. It observes `slack_sync_enabled`; use the Rake task for normal operations and Slack reporting. |
| `Service::SlackProfileSync.sync_all` | `RAILS_ENV=production bundle exec rails runner 'pp Service::SlackProfileSync.sync_all'` | Performs the checkpointed expiration-only Slack profile update described above and observes `slack_profile_sync_enabled`. Eligible members are materialized and shuffled before updates begin, and each profile update honors Slack's `Retry-After` delay for rate-limit responses, retrying up to five times. It is not a full profile-status reconciliation, and its returned count includes selected members whose Slack update failed after retries. This is currently the only direct implementation behind the admin profile-sync job. |
| `Service::SlackChannelCache.rebuild!` | `RAILS_ENV=production bundle exec rails runner 'pp Service::SlackChannelCache.rebuild!'` | Rebuilds and swaps the Redis public-channel cache. Prefer the Rake task, which also records admin-visible status through its job. |
| `Service::MemberProvisioning.reconcile_all!` | `RAILS_ENV=production bundle exec rails runner 'Service::MemberProvisioning.reconcile_all!'` | Implements hourly Slack/Drive reconciliation. It can change remote Slack membership and Google Drive permissions; it is not a read-only audit. |
| `Service::CardExpirationCheck.run!` | `RAILS_ENV=production bundle exec rails runner 'pp Service::CardExpirationCheck.run!'` | Performs the Braintree query, Redis cache update, member DMs, and Member Relations notifications. Prefer the job if admin-visible status is required. |
| `Service::ReservationSlackCanvas.rebuild_all!` | `RAILS_ENV=production bundle exec rails runner 'Service::ReservationSlackCanvas.rebuild_all!'` | Rebuilds the two rolling reservation canvases only for shops with an existing daily canvas or relevant blocking reservation/blackout; it does not create empty canvases for other shops. It calls volunteer-canvas synchronization for every shop, but a shop needs a resolvable Slack channel, and a missing volunteer canvas is created only when a claimable top-level task or current/future active event exists. Newly created reservation canvases require manual attachment to their Slack shop-channel headers. It also rebuilds checkout canvases and finally calls `Service::FixTicketSlackCanvas.rebuild!`. Prefer the Rake task or job for the normal operational path. |
| `Service::GoogleDrive.upload_backup` | Do not call alone; use `RAILS_ENV=production bundle exec rake backup`. | Uploads the archive created by the backup task to Google Drive. Calling it directly requires an existing archive filename and does not create a database dump. |
| `Service::MembershipExpirationNotice.run!` | `RAILS_ENV=production bundle exec rails runner 'pp Service::MembershipExpirationNotice.run!'` | Performs the daily membership-expiration-notice scan and email sends described above. Outside production, it logs each candidate date window and the comma-delimited names (or `nil`) in the expiring-soon and expired lists. Prefer the job if admin-visible status is required. |
| `Service::MemberReminders.run!` | `RAILS_ENV=production bundle exec rails runner 'pp Service::MemberReminders.run!'` | Performs the fob-reminder and signup-reminder scans and sends the emails and Slack DMs described above, returning the number sent for each (`{ fob: n, signup: n }`); a reminder whose flag is off is skipped. Prefer the job if admin-visible status is required. |
| `Service::InvoiceReviewReport.new.lines` | Called by `invoice_review`. | Builds the [weekly invoice review](#weekly-invoice-review) from invoice analytics and a bulk member lookup. Returns Slack text lines with decimal sums formatted to two places. It performs no writes or sends and propagates errors to the task. |
| `Service::WeeklyMembershipReport.run!` | `RAILS_ENV=production bundle exec rails runner 'Service::WeeklyMembershipReport.run!'` | Builds and posts the [weekly membership report](#weekly-membership-report) to the membership and Members Relations channels and returns the number of messages sent (0 when there is nothing to show). A failed channel does not stop the other; `DeliveryError` is raised afterwards. It ignores the switch and the Saturday guard; prefer the job. Read-only apart from the Slack posts. |
| `Service::WeeklyUsageReport.run!` | `RAILS_ENV=production bundle exec rails runner 'Service::WeeklyUsageReport.run!'` | Counts the active check-in names and posts the [weekly usage report](#weekly-usage-report) to the membership channel, returning the count. It ignores the switch and the Wednesday guard; prefer the job. Reads `checkins` only. |
| `Service::MemberSoftDelete.delete!` and `.restore!` | Request-time only (**Delete Account** / **Restore Account** on a member profile: `POST /api/admin/members/:id/soft_delete` and `/restore`); no manual command. | Soft-deletes a duplicate or abandoned account: sets `merged_at`, which hides it from ordinary member queries and frees its email. It refuses deletion for an active unexpired membership, a live subscription, an open invoice (unsettled and not refunded, including a payment held for a fob) or a held gift certificate or pending or unclaimed gift purchase. A held gift blocks deletion before access removal even without an invoice or expiration date. A temporary member marker prevents concurrent gift activity during access removal. See [marker recovery](mongodb-collections.MD#gift-certificates). Manual removal confirmation cannot override this check. It then calls `Service::MemberAccess.full_deprovision(member, alert: false)`, which cancels the subscription, removes the member from Slack (`users.admin.setInactive`) and from the Resources and Transfer Share Drive folders (including a share under `google_previous_email`), turns on `silence_emails` and rotates the session token. If a Slack or Drive removal errors, or was skipped for a member who has that access, the delete stops with HTTP 422 and `manual_removal_required: true`; the admin removes them by hand and repeats the request with `manual_removal_confirmed=true`, which is recorded in the audit entry. On success the status becomes `inactive` (`revoked` and `suspended` are kept) and a `member_soft_deleted` audit entry is written and posted to the logs channel. Restore clears `merged_at` only; it does not change the status or re-provision access. Mail to a soft-deleted member is dropped by `ApplicationMailer` (see `email.MD`). |
| `Service::MemberAccess.revoke` and `.full_deprovision` | Used by the `member_access:revoke` task, by setting a member's status to `revoked`, and by the soft delete. | `revoke` removes Drive (Resources and Transfer Share, under the current and previous email) and Slack access and returns a status per system; `full_deprovision` also cancels the subscription, turns on `silence_emails` and rotates the session token, and returns the per-step results. A failed removal posts an `@channel` alert to the admin channel unless the caller passes `alert: false` (the soft delete does, because it reports the failure to the admin instead). |
| `Service::VolunteerApprovalReminder` | Use `RAILS_ENV=production bundle exec rails runner 'VolunteerEventReminderJob.perform_now'`. | Owns pending-approval Slack message content, saved delivery receipts, in-place age updates, final-outcome updates, retirement of rescheduled event reminders, and recovery of failed final updates. Task/event lifecycle methods invoke it after approval, rejection, event closure, or rescheduling; use the job for recurring scans and status tracking. |
| `VolunteerApproverNotification` | Use the task completion flow or `RAILS_ENV=production bundle exec rails runner 'VolunteerEventReminderJob.perform_now'`. | Delivers one DM per eligible reviewer per task submission, or per shop RM per scheduled event date ready for closure. Stores per-recipient delivery state and retries failed/stale attempts. Direct links select the task claim or event on the authenticated React Volunteer page. |
| `CheckoutRequestDigest` | `RAILS_ENV=production bundle exec rails runner 'CheckoutRequestDigestJob.perform_now'` | Builds each approver's daily digest (recipients: the shop's resource managers and approvers assigned to the tool, shop, or group) and sends it with a per-recipient, per-day Redis key. |
| `HouseholdSetupReminder.notify(member, trigger:)` | Request-time only; no manual command. Called from `Card#perform_assignment_effects!` (key fob registered, `trigger: :fob`) and `Admin::MembersController#update` when an admin renews a membership (`trigger: :renewal`). | Queues one Slack message to the members relations channel when `Member#household_setup_needed?` is true: the member is active or pending, not expired, not in a household (`household_role` is empty, so legacy `groupName` labels do not count), and their most recent member invoice is on a household plan (plan id contains `household`, the same test `Admin::GroupsController#create` requires). The message tells staff to open the profile, choose Create Household, then Manage Household > Add Secondary Member. It never raises; failures are logged and the triggering fob or renewal still succeeds. The same rule is exposed to admins and board as `householdSetupNeeded` on the member profile payload, which drives the profile banner and toast. No status, schedule, or stored state; the message is queued through the existing Slack queue keyed by request id, member and trigger. |
| `FobIssuanceNotifier.notify(member, issuer)` | Request-time only; no manual command. Called by `FobIssuanceController#create` after a fob issuer (a volunteer with the fob-issuer checkout) issues a member's first key fob. | Queues a Slack direct message to the member (only when a `SlackUser` is linked) and a note to the members relations channel, each keyed by request id and member. It never raises; failures are logged and the issued card stands. No status, schedule, or stored state. |
| `RentalLapseNotifier` (`notify_event`, `weekly_line`, `notify_member_weekly`) | Request-time only; no manual command. `notify_event` is called by `Admin::MembersController#update` when a member is revoked (`:revoked`) or suspended (`:suspended`) and by `Invoice#send_cancellation_notification` when a membership subscription is cancelled (`:cancelled`, including Braintree auto-cancellation). The Sunday `member_review` (Heroku Scheduler, see above) uses `weekly_line` for its staff report and `notify_member_weekly` for the member. | Messaging only: it never cancels a rental, changes billing, or frees a space (#276). For a member with a rental still marked `active`, it posts "<name>'s membership has expired / subscription was cancelled / was revoked / was suspended, but they still have an active rental: <number (description)> _(still billing)_" to the members relations channel (followed by " — note: <the rental's Notes text>" when it has one, shortened to 140 characters and escaped for Slack, so staff see things like "contains facilities cleaning supplies" before telling anyone to vacate; the note is never put in the member's message), and tells the member that the rental stays active and keeps billing until they cancel it (or renew first), how to cancel it (profile > Rentals > Cancel Rental), that a board member confirms the space is empty before it can be rented again, and a link to the wiki's "End a rental" steps. At the moment of the event the member gets a Slack DM (when linked) and `RentalMailer#membership_lapsed`; weekly, a Slack DM when linked and otherwise the email, so each member is reached one way per week. Revoked and suspended members receive nothing, because their email is suppressed and their Slack access is removed; the staff post says they must be contacted another way. Vacating rentals are not reported. Best effort: failures are logged and never interrupt the revocation, cancellation, or review. No status or stored state; Slack messages go through the existing queue keyed by member and reason. |
| `CheckoutRequestDecision` | Called by `POST /api/admin/tool_checkout_requests/:id/decline` and the Slack decline action. | Declines an open request under the approval/cancellation locks with a required reason, then queues the requester DM. |
| `CheckoutRequestReminder` | Use `RAILS_ENV=production bundle exec rails runner 'CheckoutRequestReminderJob.perform_now'`. | Owns the five-day reminder message, its per-reminder receipts, and the resolution edit. |
| `Service::SlackMessageLog.record` | Request-time and job-time only; no manual command. Called by `Service::SlackConnector.send_slack_message` after every post (except inside `Service::SlackMessageLog.without_logging`, which `Service::AuditLogger` uses for its own Slack posts because its entry already records them), and by the two senders that still post directly, `FixTicketDelivery` and `ShopOutageSlackJob`. `SlackMessagesJob` passes the labels of the code that queued each combined post as its source. | Writes one `audit_logs` entry per Slack message: log type `slack`, `slack_message_sent` or `slack_message_failed`, the destination, the member for a DM, the text (shortened past 4,000 characters, Block Kit reduced to its visible text) and the sending code, Slack receipt or error. It never raises: a failed write is logged and reported to Honeybadger and the message is unaffected. It is off in the test environment (`Service::SlackMessageLog.enabled`). Not recorded: ephemeral and `response_url` replies to slash commands, edits of existing messages, and incoming Slack commands. |
| `MobileSessionClient` and mobile session persistence support | Invoked synchronously by password/provider login, TOTP completion/enrollment, and Devise/Warden remember-cookie hooks; no manual job or Rake command. | Classifies phone clients and gates persistent authentication. See [Mobile session persistence](#mobile-session-persistence) for lifecycle, side effects, and failure behavior. |

### Mobile session persistence

[`MobileSessionClient.phone?`](../lib/mobile_session_client.rb) is the shared
server-side phone classifier. It accepts iPhone or Android-with-Mobile user
agents and rejects iPad/Tablet identifiers, desktops, and missing or unknown
agents. It reads only the supplied user-agent string and has no storage or
network side effects. Classification is not hardware attestation.

[`mobile_rememberable.rb`](../config/initializers/mobile_rememberable.rb) installs
Devise/Warden hooks at boot. During requests they use the classifier to gate
remember-cookie issuance, authentication through that cookie, and its idle-timeout
exemption. The logout hook clears pending persistence. Unsupported clients retain
ordinary session behavior; copying a phone cookie to a desktop does not enable
remember-cookie restoration or its timeout exemption.

[`MobileSessionPersistence`](../app/controllers/concerns/mobile_session_persistence.rb)
coordinates password and Firebase login with TOTP challenge/enrollment completion.
It suppresses Devise's initial remember flag, then, after successful authentication
and CSRF checks, clears the current browser's old remember cookie and replaces
the pending choice. Phone opt-in stores the member ID, authentication salt, and
ten-minute expiry in the encrypted session. Completion consumes that state and
issues persistence only for the matching, still-eligible member after any required
TOTP step. Successful opt-out clears an earlier pending opt-in. Failed credential
retries preserve the original pending choice and expiry and any existing remember
cookie; invalid TOTP codes do not grant persistence. Missing, expired, mismatched,
or salt-invalid pending state grants no remember cookie. Logout and expired
challenges clear pending state through the authentication controllers/hooks.

Devise writes signed, HttpOnly remember cookies and uses the existing member
`remember_created_at` field. The configured two-week window renews on successful
remember-cookie restoration. Password changes/resets and `session_token` rotation
invalidate remembered credentials; logout retains the existing global invalidation
policy. This support has no scheduled work, admin job status, external integration,
or background retry. Unexpected errors follow the enclosing authentication
controller's error handling. No new environment variables, collections, indexes,
or backfills are required. See [authentication](authentication.md) for endpoint
contracts and [member field lifecycle](mongodb-collections.MD) for persistence.

### Checkout request notifications

Approvers are told about open checkout requests by a roll-up DM, not per request.
`CheckoutRequestDigestJob` runs daily at 14:30 UTC (about 10:30 am Eastern) and as the `checkout_request_digest` admin job.
`CheckoutRequestDigest` rolls up (leaving out requests the approver could not act on, such as one from an expired member or with unmet prerequisites), for each resource manager assigned to a request's shop and
each approver assigned to the tool, its shop, or the requested group (an admin or board member only
when tagged to that request's shop as its resource manager, or assigned as an approver, so never every admin or
board member, and never the requester), every open request they can act on, grouped by requester with
the tool, shop and age in calendar days. It sends only when a request is new since that
person's last digest, or when some open request is exactly 5, 10, 15, ... days old, and at
most once a day. Recipients with no linked Slack account or suppressed direct notifications
(`revoked` or `suspended`) receive nothing. The new digest is always a fresh message (Slack does not notify on edits); the recipient's previous digest, tracked by a Redis key holding its channel and `ts` (30-day expiry), is then edited into a "Replaced by a newer digest below." stub, best effort. Redis keys per recipient track the day's send
(36-hour expiry) and the time of the last digest (90-day expiry). There is no email fallback.

Each run also looks for open requests an approver could act on but that nobody would receive a digest for (the shop
has no resource manager tagged, and no approver is assigned to the tool, shop or group, or those people have no
Slack link). It posts one list of them (tool, shop and age, up to 10) to the Members Relations channel, at most once
a day (Redis key `checkout_request_digest:unassigned:<date>`, 36-hour expiry), and repeats daily until somebody is
assigned. A failed post releases the key, is reported, and is retried by the next run; it never stops the digests.
The tool's announce-channel post for a new request is unchanged and immediate.

`CheckoutRequestReminderJob` runs daily at 12:30 UTC (about 8:30 am Eastern) and as the
`checkout_request_reminder` admin job. A request open for 5 calendar days gets a message in the
Resource Managers channel (`slack_channel_rm`). `CheckoutRequestReminder` processes request
dates oldest first, grouping by requester and shop IDs and warning deadline. A shared post lists
the pending tools alphabetically. A tool group appears once with the label “(tool group)”.
Reminders recur at 10 and 15 days. The third gives the automatic decline date.

`CheckoutReminderSender` saves a pending `CheckoutReminderDelivery` before sending under
a renewable per-member `SlackDeliveryLease`. `SlackConnector.send_slack_message` passes its
stable UUID to Slack. After an interrupted send, `SlackConnector.find_post_receipt` checks the
destination's message history for that UUID before retrying. Recovery needs the bot to be able
to read history in that channel. A failed history lookup leaves the delivery pending. A known
Slack timestamp lets recovery finish writing request receipts directly. Once all represented
requests hold the receipt, the pending delivery is removed. Only confirmed posts count toward
the cap. Errors are reported and the daily scan retries.

The same run declines (`CheckoutRequestDecision.time_out!`) any open request that has had all
three reminders posted and whose last reminder is at least 5 calendar days old, counting
reminders actually posted so an already-old request still gets all three first. The request
becomes `declined` with no `decided_by_id`, the audit log records `tool_checkout_request_timed_out`,
and `CheckoutNotificationJob` (`decline` action) DMs the requester and edits the announcement. When the
request closes, a shared reminder is rebuilt from the still-open participants in that exact post.
It retains the final-warning date until all requests close, then reports none still waiting.
Single-request reminders show the outcome. Failed or contended edits stay eligible for the
daily scan through `reminder_open`. A post deleted in Slack (`message_not_found`) is the
exception: it is marked finalized and not retried.

### Email bounce alerts

`EmailBounceNotificationJob` is enqueued by `MailtrapController` (the `POST /mailtrap_listener`
webhook) the first time Mailtrap reports a `bounce`, `reject` or `suspension` for a member's
address. A later failure for the same member and address is ignored, so the alert fires once per
address. The job runs in-process (Async adapter) and is not scheduled, not in the admin job list
and has no status tracking; a failure is logged and the webhook still answers 200.

The job does nothing if the member no longer exists, has direct notifications suppressed
(`revoked` or `suspended`), or has since changed to a different email address. Otherwise:

- For a `bounce` or `reject`, it sends the member a Slack DM (only when they have a Slack link that
  is not invalidated) saying an email to that address could not be delivered and linking to their
  profile to update it.
- It always posts to the member relations channel (`members_relations_channel`) naming the member,
  the address, the failure and Mailtrap's reason text, and whether the member was told. A
  `suspension` is a sending-side problem, so the member is not messaged and the channel message says
  so. A member with no usable Slack link is reported as "not been told" so the board can contact
  them another way.

There is no email fallback and no retry. Both messages are recorded in the audit log as Slack
messages (source `email bounce`). The members list shows `mailtrap.status` `sent` ("Sent, no
delivery report yet") when an email went out for the current address but Mailtrap has reported
nothing, `unknown` when none did.

### Slack identity conflicts page

`GET /api/admin/slack_identity_conflicts` (`Service::SlackUserSync.detect_conflicts_for_page`)
lists the Slack accounts that cannot be linked because the member already has another. It combines
a live scan of Slack's whole user directory with the conflicts saved earlier in
`slack_identity_conflicts`. A whole scan does not fit in one web request (Heroku's limit is 30
seconds and a large workspace took longer), so each request runs one **piece** and the page asks
again until it is done:

- A piece reads Slack's directory from where the last one stopped, for at most 12 seconds or
  `slack_conflict_scan_size` accounts, whichever comes first (always at least one account). The setting
  is an admin/board portal setting (10 to 500, default 200, edited on the page itself with
  `PUT /api/admin/system_configs/update_setting`; anything else is a 422). It is also the page size asked
  of Slack, fixed when a scan starts so the saved position stays valid if the setting changes mid-scan.
  Saving it clears the scan in progress and the cached result so the next request starts over with the
  new number. Lower it when pieces still time out.
- Progress lives in Redis (`slack_identity_conflicts:scan`, 15 minutes): the Slack cursor, how many
  accounts of that page are done, the conflicts found so far and a failure count. A Redis lock
  (`slack_identity_conflicts:scan_lock`, 30 seconds) stops two requests from running the same piece.
- A finished scan is cached (`slack_identity_conflicts:live`, 5 minutes) and its account count is kept
  30 days (`slack_identity_conflicts:last_total`) as the estimated total for the progress display.
- Slack answering "too many requests" is not a failure: the piece waits as long as Slack asked
  (`progress.waiting_seconds`) and carries on. Three failed pieces in a row give up with
  `live_check: "unavailable"` (`slack_identity_conflicts:live_failed`, 60 seconds, stops every reload
  from retrying a failing scan) and the request still succeeds with the saved conflicts only.
- The response is `{ conflicts, live_check, scan_size }` plus `progress` (`checked`, `estimated_total`,
  `waiting_seconds`) while scanning. `live_check` is `fresh` (a scan just finished), `cached`,
  `scanning` (conflicts found so far plus the saved ones) or `unavailable`.

Reassigning or dismissing a conflict clears the cached result, the scan in progress and the lock. The
scan itself does not write anything. Without the pieces, a slow Slack response exceeded Heroku's 30
second limit and the page failed with a 503.

### Household invitations

`HouseholdInvitations` (request-time; expiry is by time, 14 days from the last send) lets the primary of a household plan
invite a second adult. There is no manual command or schedule. Rules, all enforced on the server: only the primary invites;
the household payment must be accepted (`Group.payment_accepted_for?`: the most recent household-plan invoice that was applied or
held until the first fob is not refunded or disputed and the paid time has not run out; a held payment whose settlement was
declined does not count); an open invitation holds one of the plan's seats (`InvoiceOption#household_size`, blank counts as 2), so a
household never exceeds its size, including when an admin uses Add Secondary. The size comes from the same paid invoice the
payment check uses (`Group.paid_household_invoice_for`), so an invoice for a larger plan that has not been paid adds no seats; the
newest invoice's size is only used to show "covers up to N adults" before anything is paid; the invited person must be signed in with exactly the
typed email; an active subscription or unexpired paid time blocks joining (the date is shown only to that person); the address must
match (`Service::AddressMatch`: forgiving about case, punctuation, St/Street style words and a unit, strict about the street number,
street name and postal code; an admin can override with a typed reason that goes in the audit log). The household is created when the
first invitation is sent. A reversed payment blocks new invitations and acceptance, and secondaries keep following the primary's
expiry: `Group#update_expiration` moves the household and every secondary card together.

Two existing behaviors changed with it. `Group#update_expiration` no longer rewrites members' `groupName` as a String (that made Mongoid's
household lookups, and so later renewals, miss secondaries); a household member's lookup now matches both forms. And a settlement
declined for a payment that was held until the first fob (`Invoice#reverse_invoice_operation`) no longer subtracts months from an
expiry that never existed, and `Card#settle_open_member_invoices` no longer applies it at the first fob. The member reminders skip a second
adult who joined a household or has an open invitation, and the staff Slack message about a household plan with no household now says the
primary can invite from the portal.

The invitation email is sent by `HouseholdInvitationMailJob` (queue `mailers`, enqueued with `perform_later`, it calls
`MemberMailer#household_invitation` with `deliver_now`). The link's secret token is the job's argument because only its digest is
stored, so the job sets `log_arguments = false`: Active Job would otherwise write the token to the log when the job is enqueued and
again when it runs. The queue adapter is the in-process default, so the token is not persisted by the queue either. The token also
never appears in a request path or query string: the link is `/household/join#token=...` (a URL fragment, which the browser does not
send to the server) and the lookup and preview endpoints take it in a POST body.

`HouseholdInviteLimit` limits sends, on both paths that send the email (inviting an address that already has an open invitation, and
Resend), before the link is replaced, so a refused send changes nothing and does not invalidate the link already emailed. One Redis
Lua script checks and counts atomically: a 60 second cooldown for the same sender and recipient, 10 emails per sender per day, and 5
emails per recipient address per day (all senders). Keys are `household_invite_cooldown/...`, `household_invite_sender/...` and
`household_invite_recipient/...`; the email address is hashed in the key. A refused send answers 429 (`Error::TooManyRequests`) with a
plain message and is not counted. Audit events: `household_invitation_sent`, `household_invitation_resent`,
`household_invitation_revoked`, `household_created` (also when created by the first invitation) and `household_member_added` (with
`source: invitation`).

### Pay now (past-due membership payments)

`PayNow`, `PayNowLimit` and `PaymentFailure` are request-time services behind `POST /api/billing/subscriptions/:id/pay_now`
(`Billing::SubscriptionsController#pay_now`); there is no job, schedule or Rake task. A failed recurring charge does not extend the
membership, so a member whose card fails would otherwise wait for Braintree's own retry while their access can lapse. Pay now charges the
past-due balance at once.

- `PayNow.attempt!` reads the live subscription from Braintree and refuses unless it is Past Due (422), finds the subscription's oldest unpaid
  invoice, makes sure the reason for the last failure is known, refuses a hard decline (422, "update your payment method first"), claims an
  attempt from `PayNowLimit`, then calls `BraintreeService::Subscription.retry_charge`, which is Braintree's retry-charge with **no amount**
  and `submit_for_settlement` true (Braintree charges what is owed and sets the balance to $0 on success whatever amount a retry names). Only the
  subscription's owner can use it: the controller's `verify_own_subscription` allows the member's own subscription and a household
  primary's household subscription, never a secondary's, and board members have no endpoint for paying another member's subscription. Any Braintree subscription of the
  member (membership, rental, shop) works while Past Due.
- **Success** hands the transaction to the existing `BraintreeService::Notification.process_subscription_charge_success`, so the invoice is
  paid and the expiration moves forward at once; it then marks the transaction in Redis (`pay_now_handled/<transaction id>`, one day) so
  Braintree's own "charged successfully" notification for it returns early and quietly. The invoice claim and lifecycle make that path
  idempotent in any case, so a late webhook cannot extend the membership twice.
- **A decline** is stored on the invoice (`PaymentFailure.record!`); Braintree's `processor_response_type` of `hard_declined` disables the
  button until `Billing::SubscriptionsController#update` changes the payment method (`PaymentFailure.clear!`), while `soft_declined` keeps it.
  The member sees the reason in the response (422 `payment_declined`); board members get a members-relations Slack note with the type and the bank's
  response; the audit event is `subscription_pay_now` (`outcome` paid or declined). No email or direct message goes to the member.
- `PayNowLimit` (one atomic Redis Lua script, like `HouseholdInviteLimit`): a **1 hour cooldown** and **3 attempts a day** per
  subscription (the day counts from the first attempt, 24 hours). Keys `pay_now_cooldown/<subscription id>` and `pay_now_day/<subscription
  id>`. A refused attempt never reaches Braintree and answers 429 with `nextPayNowAt`. An attempt Braintree never decided (the call raised) is
  given back with `PayNowLimit.release`.
- `PaymentFailure` keeps why a charge failed (see `mongodb-collections.MD`). `process_subscription_charge_failure` stores it from the
  Braintree transaction already in hand. A failure from before this existed has only `last_failed_transaction_id`, so the first time the member's
  screen (`GET /api/billing/subscriptions/:id`) or Pay now needs a reason, the transaction is read from Braintree once and saved
  (`PaymentFailure.ensure_recorded`; a look-up that fails is not saved and is tried again; a transaction Braintree no longer has is saved
  as `unknown`).
- `BraintreeService::SubscriptionSerializer` adds `canPayNow`, `payNowBlockedReason` (`hard_decline`, `cooldown`, `daily_cap`,
  `unavailable`), `lastFailureMessage` and `nextPayNowAt`, computed read-only by `PayNow.info_for` (a lookup only for Past Due subscriptions).
- Failure behavior: a Braintree error before an answer raises to the caller and gives the attempt back; if success handling cannot
  settle the invoice (for example a held payment before the first fob) the charge still went through and the audit/Slack note say so, and
  Braintree's notification, which is then not marked handled, processes it as usual.

### Slack re-invite after an email change

When a member's email changes, `Member#handle_successful_email_change` resets their Slack tracking
and sets `slack_manual_action_required: "invite"` (the old Slack account is recorded as the
previous identity and is only deactivated when staff use the Slack button on the profile, which
runs `MemberProvisioning.invite_slack`). The same step now writes a `slack_manual_invite_required`
audit entry that posts to the admin channel (`SlackConnector.admin_channel`), naming the old and
new address, so the pending step is not only a red icon. It is skipped for members Slack
provisioning ignores (not active or pending, or already expired) and a failure to post is logged,
never raised. The provisioning payload (admin and board only) also returns the reason:
`slack.lastError` and `slack.lastAttemptAt`, which the members list tooltip uses to say why the
Slack indicator is red.

### Volunteer approval reminders

`VolunteerEventReminderJob` keeps its daily 08:00 schedule template and
`volunteer_event_reminder` admin key. It now considers submitted task completions
whose `pending` state has lasted **more than five elapsed days** from
`completed_at`, and open dated events whose `event_date` is **more than five
calendar days** before today. A task still being worked on (`claimed`) is not
awaiting approval; an undated event has no date from which to age a reminder.
There is one event reminder for the event, regardless of attendee count.

Overdue tasks and events use separate status/date queries supported by the
compound indexes installed by `data:ensure_unique_indexes` during release.
Saved final-delivery retries run in separate queries for current and archived
receipts, without a pending/open status restriction. Those receipt queries can
still scan a collection; their unindexed predicates are never combined with the
overdue range query. Retry processing only synchronizes closed messages, so an
overdue record also selected for retry does not receive a second pending-age
refresh.

The proposed shop-reviewer notification rollout requires deploying the Rails
changes that provide `VolunteerApproverNotification` together with React's
`/volunteer?task=:id` and `/volunteer?event=:id` selection handling. The preceding
Rails revision `5789f76b051490c20ad283771b115048ba727662` includes the five-day
reminder workflow but not these reviewer DMs or the renamed channel defaults.

Task completion submission invokes `VolunteerApproverNotification` immediately
in both portal and Slack flows. The daily job retries all shop-assigned pending
submissions, and sends/retries event DMs once an open dated event's date is
before today in the application time zone. This event DM is independent of the
five-day escalation threshold. Shop RMs receive task and event DMs. For a task with prerequisites, checkout approvers eligible for every required tool are also recipients. Recipients are deduplicated by member ID and need a current non-invalidated linked Slack identity;
the task claimant is excluded. Events without a shop/date and tasks without a
shop send no RM review DMs. Membership expiration is not an additional DM
eligibility filter for shop RMs. Checkout approvers must remain eligible to sign off the required tools. Managers whose direct notifications are suppressed
(`revoked` or `suspended`) are skipped both before taking a delivery lease and
when eligibility is rechecked before sending.

Each recipient is tracked in the task/event's private `approver_notifications`
hash, keyed by task submission time or scheduled event date and manager ID. A successful Slack
post stores its `ts`, returned channel, destination mode, and sent time. A
five-minute tokenized sending lease prevents concurrent attempts from sending
the same manager again; failed attempts and expired sending leases are retried
by later runs, while `sent` receipts are not repeated. Before sending, delivery
reloads both the activity and the recipient, then rechecks the same submission,
current shop or tool authority and recipient notification
suppression. Deleted managers, terminal tasks/events, and superseded task
submissions have their attempts marked `obsolete` without a DM. Temporary
suspension/revocation, removal of the manager's role or shop assignment, a
changed/missing activity shop, or the manager becoming the task claimant leaves
the receipt `failed` without posting. Later scans skip ineligible recipients;
when eligibility is restored while that submission still awaits review, the
same receipt can be retried without repeating successful recipients. If an open
event is rescheduled to today or a future date, or loses its date after leasing, delivery
sends no DM and leaves the receipt `failed` for retry. Later scans wait until
the scheduled date is before today; a restored date uses the same rule. A closed
event remains obsolete. Event buckets use `event_YYYYMMDD` keys: a successful
`sent` receipt suppresses repeats only for that scheduled date. Rescheduling
through the normal event update creates a separate review cycle; after the new
date passes, eligible managers receive a fresh DM. Old date buckets remain for
audit, and restoring a previously notified date reuses its successful receipts.
Pre-versioning `event` buckets are atomically renamed to the existing date on
the first scan or before a model update changes the date, preserving successful
notices and active delivery leases. Missing old dates use `event_undated`.
The rename checks the stored date and refuses to overwrite an existing date
bucket; a conflict is reported and blocks that date update rather than losing
either set of receipts. Before deploying date-versioned notifications, drain
or stop workers running the preceding implementation. An old worker still
sending through the legacy `event` path cannot save its acknowledgment after
that bucket is renamed, and lease recovery could then repeat the DM. Workers
using date keys can finish their original schedule's delivery normally.
Delivery also queries the manager's active `SlackUser`
again after acquiring the lease and verifies its ownership, active state, and
nonblank Slack ID. A replacement identity found then receives the DM. If the
link has disappeared, been invalidated or reassigned, or lost its Slack ID,
the attempt sends no message and remains `failed` so a later scan can retry
after relinking. Managers missing a Slack link before leasing are skipped.
Individual errors are reported without aborting the remaining recipients.

An accepted Slack post whose receipt cannot be saved is reported as uncertain
delivery and retains its sending lease rather than immediately reposting.
If that lease later expires, or a worker crashes between Slack acceptance and
receipt persistence, recovery can send a duplicate DM. Successful durable
receipts prevent repeats during normal scans; this is not an absolute
exactly-once guarantee across remote-post/database failures.

The daily job calls `VolunteerClaimReminder` for unfinished claims strictly older than five hours. It posts to the linked claimant with the task title, number, elapsed time and Slack done/release commands. The claim stores Slack's conversation and timestamp. Subsequent runs update that message. A definitive deleted-message response permits a replacement. Other failures retain the receipt for retry and are reported individually. Submission and release close an existing claimant reminder. Deleting an unlinked task retires its claimant DMs before removing the receipts. Deletion shares the reminder sender's lease. If delivery is busy or finalization fails, the admin can retry deletion. The daily scan retries open receipts on cancelled tasks.

`VolunteerClaimReview` coordinates task decisions and publishes release availability to the originating Slack channel, or the configured pending-volunteer channel for portal/DM actions. Release announcements omit the reason. A recurring release clears the cooldown belonging to the released child. Slack completion notices and overdue task notices include **Review claim**. `SlackVolunteerReview` handles button clicks and modal submissions on the signed Slack interactions endpoint. The modal checks the linked actor, current approval scope, and exact submission on open and save. Release and rejection require a reason.

The DM contains the activity/claimant summary and an absolute review link built
by `ShortUrl.base_url` from `APP_DOMAIN`. The link selects the exact child claim
when applicable; it does not grant review authority or bypass login. This
background path has no validated-request-host fallback: missing/invalid
`APP_DOMAIN` makes delivery fail and remain retryable. These review links do not
allocate shortcodes or create public endpoints. No email fallback is sent.

The first reminder goes to `Service::SlackConnector.admin_channel`, the retained
helper alias for **Members Relations Channel**: `slack_channel_admin`, default
`members_relations` when absent or blank. **RM Channel** remains the separate
`slack_channel_rm` setting, default `resource_managers` when absent or blank.
This is separate from the pending-volunteer channel used when a member submits
task completion. The job persists the wait start and subject before making the
Slack request, then saves Slack's message `ts`, returned channel, and
`destination_mode` (`production` or `test`) with that intent when Slack
acknowledges the post. Subsequent runs update that same message with the current
elapsed wait instead of posting another reminder. Pending text uses the current
title and attendee count; final text retains the claimant or event/attendee
subject snapshot from the original intent.

Updates use the saved conversation ID even if the configured Members Relations Channel later
changes. Normal post redirection to `test_channel` still applies outside
production. A saved receipt is edited only when its `destination_mode` matches
the running Slack environment; a mismatch is reported and retained for retry
in the original environment. This prevents changing destinations when a saved
message is processed under a different production/test mode.

Task approval or denial and event closure save closure metadata in the same
MongoDB update as the lifecycle transition. Cancellation and generic task
status edits use the same mechanism. Genuine dotted receipt fields preserve
concurrently registered Slack timestamps, channels and destination modes;
normal Mongoid validation and callbacks still run. The transition saves
`finalized: false`, so the existing final-delivery scan can recover even if a
later metadata write or Slack update fails. Sync finalizes a closed snapshot
without a timestamp without posting; late receipt registration reopens delivery.
Recorded reminders are then updated in place with the outcome and total wait.
Task approval first saves a `Credit award not confirmed` outcome with the
completed status, and changes it to approved only after credit creation returns
successfully. If creation raises, it instead saves a `Credit award failed`
outcome and updates the existing message with a warning to verify the saved
credit and correct the award manually. The task remains completed and cannot
be approved again through the normal completion flow. Check credits linked to
the task before correcting it: a write can have succeeded before the exception,
so blindly awarding another credit can duplicate it. A later notification or
billing failure after successful creation retains the approved outcome.
Failed delivery of the warning uses the normal final-message retry scan; the
job retries message delivery, not credit creation. If the later outcome write
also fails, error reporting records that failure and the original creation
error is preserved for the caller. The initial unconfirmed warning remains
durable whenever the completed-status write succeeded, including when credit
creation actually succeeded but recording its confirmation failed. Verify the
saved credit before manual correction; the job cannot infer the award outcome.
Event closure saves a `Credit award not confirmed` warning atomically with its
closed status before processing attendees. After processing, it confirms closure
only if no attendee operation raised. Member lookup failures (other than deleted
members), credit creation, award notification, and membership discount processing
failures produce a warning identifying the affected member IDs and processing
stage, counting each affected attendee once even if multiple stages fail. An
award DM or template failure is recorded independently; discount processing
still runs for that attendee's saved credit. Other attendees are still processed; deleted and inactive members are
skipped as before. Verify saved credits and follow-up processing before correcting
an award, since a credit can have been saved before the failure. Event closure
opts into error propagation from the credit notification and discount helpers;
those helpers only propagate the original error in this mode. Event closure
owns its single error report and, for discount-processing failures, a single
logs-channel discount error notice. Other callers retain their existing
rescued-error behavior. Failure to deliver the error notice itself is reported
as a separate notification failure. A failed outcome
write leaves the original unconfirmed warning durable. A delivered warning can
be `finalized: true`: this confirms message delivery, not correction of the credit
problem. The job retries warning delivery, not attendee credit operations. No final message is
created if that activity never had an overdue reminder. An outcome snapshot can
exist before a posted-message receipt; if an in-flight post finishes after
review, its returned `ts` is attached to the matching snapshot and finalized.
A failed final update leaves durable state for a future job run to retry,
including a rejected task that is available again. If that task is claimed
again, its old intent or receipt is retained in `approval_notification_history`
so the old outcome can still be delivered without overwriting the new claim's
reminder. Conditional MongoDB writes guard against concurrent receipt/review
changes; competing posts retain the first registered message and attempt to
delete duplicates. A failed duplicate cleanup is reported.

Rescheduling an open event retires its Members Relations Channel reminder as
well as versioning the separate RM DM receipts. The new date and archival of
the live channel intent are saved in one guarded database write, preserving a
Slack timestamp that arrived after the event was loaded. The old reminder is
updated immediately to show `Rescheduled from ... to ...` and the elapsed wait
for its previous schedule; this does not close the event or issue credits. Its
current `approval_notification` is cleared, and failed updates remain retryable
in `approval_notification_history` even while the new date is in the future or
absent. After the new date becomes more than five days overdue, a fresh channel
message starts its wait clock at that date. A unique intent `generation_id`
keeps in-flight posts attached to their archived reminder even after a date is
changed back to its previous value. Legacy receipts without IDs are still
supported. Changes without a channel intent do not manufacture old reminders.
Validation failures leave the date and reminder unchanged; a concurrent
schedule/status change aborts the guarded reschedule, so reload before retrying.

Proposed task cancellation and generic status edits also finalize an outstanding
review reminder with the actual outcome. Setting a task to completed through a
generic edit does not issue credits, and the final notice states that distinction.
Before destroying an unlinked task, its model callback withdraws pending review
(saving cancelled status and a deletion-requested outcome together), closes any
outstanding historical reminders, and synchronizes final Slack text. Subject
generation uses `Unknown member` when the claimant record has been deleted,
including when deletion must build an outcome without a saved reminder subject.
If a known
posted message cannot be finalized, destruction raises `Error::ServiceUnavailable`
and `DELETE /api/admin/volunteer_tasks/:id` returns HTTP 503 with the usual
`status`, `error: service_unavailable`, and retry-guidance `message` JSON fields.
It preserves the cancelled record and retry receipts; the daily job can finish delivery, then deletion can be
retried. Existing approved/denied outcomes are preserved. A post or age update
already in flight when the task disappears removes its message best effort;
the worker first verifies absence of the task/event document on the MongoDB
primary. A missing claimant uses the subject fallback and retains the Slack
message; a failed existence check retains the message and reports the error.
Cleanup failures are reported. Low-level `delete`/`delete_all` bypass model
callbacks. Event destruction still removes its receipt without finalizing the
Slack message; an actually deleted event cannot be retried by this job.

Individual post/update failures are reported and the scan continues. The job's
`success` status means its scan completed, not that every reminder was delivered.
It does not approve claims, close events, award credits, or change the monthly
processing policy. No new collection, environment setting, or public API field
is introduced; these receipts remain internal task/event data.

## Operational cautions

- Slack API errors from an individual profile update are rescued inside
  `Service::SlackProfileSync.sync_one`. Despite that failure, `sync_all` counts
  the member as synced, advances `slack_profile_sync_last_run_at`, and allows the
  wrapper job to record success. The member is then outside later incremental
  runs even though Slack was not updated. After correcting the Slack error,
  retry that member directly with `RAILS_ENV=production bundle exec rails
  runner 'pp Service::SlackProfileSync.sync_one(Member.find("MEMBER_ID"))'` and
  confirm that it returns the member rather than `nil`. Rate-limit responses
  are first retried up to five times using Slack's requested delay; this warning
  applies if those retries are exhausted. Rewinding the global
  checkpoint is an alternative only when deliberately replaying all expirations
  in that interval and accepting duplicate updates.
- Manual Rake invocations of `member_review`, `invoice_review`, `gc`, `backup`,
  `card_on_file_expiration_check`, and
  `reservations:rebuild_slack_canvases` do not update their admin-visible job
  status. Invoke the corresponding Active Job synchronously when status history
  must reflect the manual run.
- Several workflows send Slack messages, email, or mutate remote Slack, Google,
  Braintree-derived caches, and Google Drive state. A manual run is not a dry
  run, and repeated runs can repeat notifications.
- A reservation canvas rebuild also attempts volunteer-canvas synchronization
  for every shop and can create missing volunteer canvases or change their owner
  access. A missing canvas is created only if the shop has a resolvable Slack
  channel and at least one claimable top-level task or current/future active
  event; shops that fail those prerequisites remain unchanged. Do not treat the
  command as a reservation-only operation. It skips reservation synchronization for
  shops with no existing daily canvas and no relevant blocking reservation or
  blackout, and Slack requires a channel manager to attach each newly created
  daily canvas manually to its shop channel header.
- `VolunteerEventReminderJob` records success when its task/event and final-update scan completes,
  not when its Slack messages are delivered. Each delivery error is rescued and
  reported separately, so check error reporting when delivery confirmation
  matters even if `job_status_volunteer_event_reminder` says `success`.
- The database backup task writes a credentials-bearing config file in `/tmp`
  only for the duration of the run and removes it in `ensure`; protect process
  output and the generated archive as production data.
- Review worker, Redis, MongoDB, Slack, Google, Braintree, and environment
  configuration before enabling scheduler entries. Failures are generally sent
  to the central error reporter and/or Slack logs channel, but per-record rescue
  behavior can allow a job to complete after partial failure.

## Repair ticket delivery

`FixTicketSlackCanvasSyncJob` runs on the default queue with polynomial
backoff and up to five attempts. `FixTicketService` queues a ticket ID after
commit, including IDs whose priority shifted during creation.
`Service::FixTicketAssigneeExpiration` also queues changed tickets.
Saving either channel in Admin Settings queues a full refresh. Enqueue
errors log the exception class. Canvas failures leave ticket writes and the
notification queue intact. The daily rebuild repairs missed updates.

`Service::FixTicketSlackCanvas` checks production routing, a configured
ticket destination, distinct resolved RM and ticket channel IDs and the
workspace ID. Under a renewable `FixTicketDeliveryLease` it reads current
ticket data without attribution fields. It attaches a channel-readable
**Open Tickets** tab via [canvases.create](https://docs.slack.dev/reference/methods/canvases.create/)
and stores the ID per workspace and channel in `system_configs`. A change
of destination leaves old tabs untouched. See [visibility and setup](fix-tickets.MD#open-tickets-in-slack).

For incremental updates, [canvases.sections.lookup](https://docs.slack.dev/reference/methods/canvases.sections.lookup/)
locates the exact ticket marker. [canvases.edit](https://docs.slack.dev/reference/methods/canvases.edit/)
inserts missing active entries at the start, replaces one matching section
or deletes a closed entry. A deleted tab is recreated. Ambiguous sections,
incomplete builds and edit conflicts trigger a full refresh. Full builds
replace content newest first, appending additional batches as needed.
**Reservation Canvas Rebuild** invokes the full refresh synchronously after
checkouts and includes failures by exception class in its status.

`FixTicketDeliveryJob` delivers each ticket's pending events in revision order under a renewable per-ticket Redis lease (`FixTicketDeliveryLease`). It creates/repairs central Slack roots, posts threaded/broadcast updates, optional shop summaries and recipient DMs. Stable per-event delivery IDs and persisted receipts support retries; failures do not roll back committed tickets. Retry policy: polynomial backoff, eight attempts. A MongoDB reservation (delivery_job_id and delivery_job_until on the ticket) admits only one queued/running/retrying job chain per ticket. Enqueue failure, success, or exhausted retries release it by matching job ID. Every enqueue and running lease heartbeat renews the reservation for 24 hours beyond the current/scheduled time; an abandoned reservation can then be replaced, and stale job IDs stop without spawning retries. Events arriving during delivery are rechecked after release. Reservation writes never advance the ticket update timestamp.

`FixTicketDeliveryRecoveryJob` runs every ten minutes in config/schedule.rb; it re-enqueues tickets with undelivered events, including events whose original queue enqueue failed. External schedulers may run `bundle exec rake fix_tickets:recover_deliveries` every ten minutes instead. `data:ensure_unique_indexes` creates repair ticket, event, and reveal indexes alongside the core indexes during deployment. `fix_tickets:ensure_indexes` remains a compatibility alias for that task. FixTicketService owns transactional mutations/outbox creation; FixTicketPolicy owns scopes/capabilities; FixTicketDelivery owns notification content and routing.

The signed `POST /slack/events` controller queues `FixSlackMessageJob` on
`slack` for workspace message candidates. The job suppresses argument logging,
checks channel IDs and retries errors up to four attempts with polynomial backoff.
There is no schedule or manual run. `FixSlackDraft` retrieves an exact Slack
message or uses its verified partial preview. Only top-level forwards into a
different channel from RM can prompt the original eligible author in production
message mode. A per-original encrypted Redis record and signed author-bound
buttons expire after 24 hours. Repeated shares, dismissals and uncertain DM
results retain the reservation. Review and submission recheck identity and
eligibility. `FixSlack` handles photo inputs and consent for named file links.

`FixTicketPhotos` validates selected files, imports human photo replies with
one caption, checks deletion digests and sends private failure notices.
`FixTicketPhotoUpload` stages normalized JPEGs with expiry and one-use
transactional claims. The deployment index task also creates the staging
indexes and the event deletion lookup. `ToolPhotoFile` shares the existing
Pillow processor and bot storage with ticket photos. It checks Slack input
ownership, MIME type and size before processing. A signed `file_deleted`
event or confirmed missing bot file marks affected ticket photos unavailable.

`FixTicketPhotoFailure` writes a portal `ticket_photo_upload_failed` audit
directly, avoiding automatic actor and IP capture. There is no channel post.
It records browser-reported codes, staging and selection failures (after
rollback for a rejected claim), skipped Slack reply images and definitive
transfer failures, independently of DM availability. `ToolPhotoFile`
maps validation, configuration, transport and known Slack errors to safe
messages. Raw exceptions and signed URLs never become failure details.
The API returns a staging reason privately and the ticket presenter limits
later reasons to the uploader. Browser-only reports require a connection
and an authenticated session. The portal retries on reconnect if still open.

`FixTicketPhotoTransfer` runs under the existing ticket delivery lease.
It records an encrypted Slack allocation before sending bytes, shares files in
the central thread or stores them privately and updates each photo separately.
Direct replies are already shared, so their independent copies stay private.
An uncertain completion triggers a file lookup with a thread check for shared
uploads. Temporary lookup failures can retry within the event's first ten
minutes without reposting. Failed photos release their staging data and leave
successful files and written updates intact. A linked sender can receive a
private resubmission notice. Follow [the rollout checks](fix-tickets.MD#deployment-checks).

`FixSlack` checks workspace identity, the Slack user ID, its current portal
link and membership status. `FixTicketService.capacity!` explains inactive,
missing-expiration, expired and capped reporting eligibility. Failures
from slash commands are ephemeral and leave list access rules unchanged.

`FixSlack` builds the private `/fix new` and `/fix-tickets new` report modals at
request time. Their Shop dropdown embeds all non-hidden shops in alphabetical
order, with **No Shop Selected** first. A matching non-hidden channel shop is
selected by default, otherwise the default is no shop; opening the dropdown
needs no options-search callback. Submission
removes that empty-shop choice before calling `FixTicketService.create!`.
Selecting a catalog tool still uses its shop, and channel-based ticket list
filters retain their scope. Modal construction writes no ticket; submission
uses the existing transactional service and validation/error handling.

`AvailableShopCache` is a synchronous display-list service. `fetch` stores only
string `id`, `name`, and the persisted `slack_channel` (including null/blank) for
shops whose `disabled != true`; out-of-service shops remain included. It never
resolves Slack channels. JSON entries retain MongoDB's English strength-2
collation order by name then ID. Empty lists are valid hits. Keys include schema
version, Rails environment and effective MongoDB database. The fixed lifetime is
10,800 seconds from snapshot start; reads never extend it. Generation tokens and
atomic conditional publication reject snapshots overtaken by invalidation or
older than three hours. Generation keys are retained to fence in-flight readers.

Shop save/destroy callbacks refresh before post-save integration callbacks on
creation, name/channel changes, hide/unhide and successful destruction. Invalid
saves and aborted destruction do not refresh; unrelated fields do not refresh.
These are Mongoid save/destroy callbacks, not transaction commit callbacks.
Future transactional shop writes must arrange refresh after the outer transaction
commits; never publish an uncommitted snapshot. `with_bulk_changes` invalidates
before callback-bypassing imports/deletes and refreshes in ensure, including
partial failure. `db:db_reset` uses it around clearing and seeding. Raw `set`,
`update_all`, `delete_all` or direct database changes to cached fields must use
this wrapper or explicitly refresh afterward. Existing raw canvas, Google-resource
and outage-receipt updates do not change cached fields.

`load_all` and `load_visible` own full MongoDB queries, return fresh Shop records,
and warm from those same records without a second query. Complete shop/workshop
indexes and reservation/checkout canvas and Google-resource maintenance scans
use them. Restricted indexes, search, pagination and projections never warm the
cache. Fix-ticket creation, ordinary-member catalog/suggestions, Slack checkout
selectors and non-hidden shop-channel enumeration consume display entries.
Privileged hidden-shop scopes, authorization, routing decisions and reservation
eligibility continue querying MongoDB. Public response fields are unchanged.
`Service::ShopSlackChannels.associated?` checks live non-hidden shops when the
cached channel association is absent, using the same normalized name/ID matching.
This preserves checkout routing for newly created or reassigned channels after
Redis recovers with a snapshot whose invalidation failed. Cache hits retain the
fast path; channel enumeration and public-channel resolution remain unchanged.

Redis read/write failures are logged and do not fail successful shop edits;
reads fall back to MongoDB. Later reads and relevant writes retry maintenance.
A failed invalidation may leave stale entries until their original expiration
(at most three hours). MongoDB remains authoritative. `refresh!` is strict for
operators; `refresh` logs maintenance failures after successful persistence.
Run `bundle exec rake shops:refresh_cache` after restores or out-of-band changes,
with the target Rails environment, MongoDB database and Redis configuration.
It rebuilds synchronously and exits unsuccessfully on failure or a superseded
refresh (retry in that case). It is manual, not scheduled, and has no job-status
record. No new environment variable, collection or index is required.

Central repair-ticket delivery allowlists status, confirmation, assignments, and announcement-note changes plus new discussion notes/bounties. Unrelated field updates do not create central replies or roots.

FixTicketService maps MongoDB `TransactionsNotSupported` to an actionable HTTP 503 error; it never retries ticket writes outside a transaction. Local single-node replica-set setup is documented in `fix-tickets.MD`.

Ticket mutations enqueue `VolunteerSlackCanvasSyncJob` for the linked shop after commit when creating a bounty or cancelling an available bounty through ticket closure/withdrawal. Rolled-back mutations do not enqueue canvas updates.

Linked bounty release/rejection defers its claimant Slack notification and `VolunteerSlackCanvasSyncJob` until after assignment and event writes commit; transaction aborts/retries do not publish those effects.

Linked bounty claims also suppress the superclass canvas enqueue inside the transaction. One canvas sync (with the claimed task ID struck) is enqueued only after the claim, assignment, and event writes commit; aborted claims enqueue none.

Checkout canvas catalog synchronization includes out_of_service changes. Visible unavailable tools show an Out of service - do not use warning; Hidden remains independent.

`SlackVolunteerJob` filters personalized bounty listings through `VolunteerTask#eligible_for?` for every role, before the 15-task limit. Linked-ticket reporter and prerequisite restrictions apply; ordinary-task privileged exemptions remain.

Slack task-claim and event-check-in confirmations, completion acknowledgments,
and `/volunteer myclaims` (including an empty list) show the shared
`VolunteerCreditMessaging` timing and review guidance. Event check-in DMs use the
same guidance, including when staff add an attendee. It explains the manually
managed policy that credits from activity in one month are reflected in the next
month's totals (for example, April activity in May), and asks members to wait
patiently for unpaid volunteer approvers. Pending task rows await volunteer
approver review rather than asking members to submit completion again. This is
member-facing guidance for approvers' manual workflow; it does not add a monthly
job, defer automatic credit creation, or change ledger or discount calculations.

Repair-ticket delivery skips missing optional shop destinations, and scopes central reply receipts to the current Slack thread so recovery can republish pending events after root deletion.

### Volunteer Home recommendations and form validation

`MemberHome#available_volunteer_opportunities` is a synchronous, read-only
current-member query. For `activeMember` members it ranks up to five eligible,
unclaimed multi-use tasks matching today's weekday in `America/New_York`, then
up to five other eligible tasks and future volunteer events. Each group sorts
by credits descending, then case-insensitive title and ID. The response is one
flat list, with every weekday-priority candidate excluded from the second group
before either five-item limit is applied. Existing reusable-claim history,
in-progress claims, checkouts, repair-ticket restrictions, event attendance, and
shop redaction still govern eligibility. Other member statuses receive no
recommendations. The reader neither claims work nor enqueues notifications.

`VolunteerValidationErrors` is the controller concern used by the admin task
and event forms. Mongoid validation failures return HTTP 422 with the existing
`status`, `error: unprocessable_content`, and `message` envelope; `message`
contains the human validation messages, and additive `errors` contains field
message arrays. The existing validation-alert logging/queue path remains in
place. No credit is awarded and failed form values are not persisted.
Ordinary task creation retains its configured credit cap; existing task edits
and volunteer events retain their uncapped credit rules. These synchronous
helpers add no recurring job, admin job key, or schedule.

The portal and Slack both allow an authorized reviewer to reject their own pending
task with a reason. Verification requires another reviewer. Releasing an approved
one-time task reopens it for another claim and preserves its issued credit.
New or edited task point values round upward to the next tenth before validation.

Recurring tasks become claimable at Eastern midnight on their saved availability
date, subject to their weekday restriction. **Sunday or Monday** accepts new
claims on either Eastern day with one shared cooldown. Each new claim adds the
recurrence interval to its Eastern calendar date.
`Service::VolunteerSlackCanvas` uses the same weekday-aware claimable scope
when rebuilding its saved Slack canvas. An already published canvas is a
snapshot and adopts a weekday change on its next existing refresh; no new
midnight refresh schedule is introduced. Direct claim requests always recheck
the live Eastern weekday, even when a saved canvas still shows an older row.

### Volunteer task and repair-ticket visibility

`FixTicketService.bounty!` accepts affected tool IDs when creating a linked
task in the ticket's shop. Ordinary and linked task writes validate newly
assigned tools against that shop and reject invalid selections with 422.
`VolunteerTaskVisibility` omits missing, moved and hidden tools from
`affectedToolIds` and `affectedToolNames` and respects shop visibility.
Multi-use claims copy current affected tools onto the child claim. These
associations are independent of prerequisite checks and trigger no new
credit or notification behavior.

Volunteer task Slack listings and claim-error messages apply the viewer's catalog
visibility; shared volunteer canvases omit hidden task prerequisite names. Hidden-shop
canvases use a generic header and rename existing titles on refresh.
Stored prerequisites continue to govern eligibility. Repair-ticket announcements
also run when shop or tool references change, selecting the current tool/shop
channel and retaining per-event delivery receipts to prevent duplicate sends.

Tool availability updates queue `ReservationSlackCanvasSyncJob` for each affected active, unexpired reservation overlapping today or tomorrow in the reservation time zone. Tool restoration also refreshes these dates. Reservation canvases retain bookings and label individually booked out-of-service tools as unavailable.
# NFC card assignment and release

`CardManagement` performs assignment and eligible release in MongoDB transactions
(replica set required). Assignment defers the existing card provisioning/invoice
callbacks until commit; release enqueues `MemberProvisioningJob` for the prior
member after committing deletion and its audit. Release also clears the matching
rejection-card holder so the UID can be imported again. The member write within
the transaction detects concurrent renewals/revocations; a stale version returns
409. Card operations create no recurring job.

Recipient repair-ticket DMs use a linked **Ticket #N** portal label and an
**Open ticket in Slack** button (`fix_view`). The existing interaction handler
rechecks workspace identity and ticket permission before opening the private
detail modal. Only the first message chunk contains the button; delivery receipts,
reconciliation, and central/shop message formatting remain unchanged. Wiki changes
for this and roster recovery are held in `docs/wiki-ticket-notifications.patch`,
prepared against WikiPages master `7c1a7f1316bd12d30da43ce9af09b40e92602ff3`.
Publish after the Rails deployment; refresh the patch against current wiki first.

## Checkout expiration

`SlackReservationModal` uses `ReservationReadContext.valid_through_tool_ids` for
each duration and the final computed end. `ReservationPolicy.eligible_tools`
accepts an optional `through` time for end-aware choices; existing today-only
callers retain their behavior. All checks share cached current checkout records
within a single operation. Slack date/time/duration block actions refresh the
preview, with no writes or notifications. No valid duration yields **Review
selection** and a prerequisite warning. Final submission still revalidates with
fresh data under the reservation locks. No environment variables changed.

**CheckoutExpirationNoticeJob** is registered as checkout_expiration_notice
(**Checkout Expiration Notices**) in the portal job inventory.
`bundle exec rake checkout_expiration_notice` performs the same job synchronously;
admin Run Now queues it. This new job and its advance-days setting are admin-only
(the existing board access to other jobs is unchanged). It records success/failure
through SystemConfig.record_run. No recurring schedule was added. Run against
the intended application environment; it sends real email and Slack DMs.

**CheckoutExpirationNotice** scans dated current non-revoked checkouts, serializes
delivery per member using a Redis ownership-token lock, rechecks current dates
and member eligibility before each channel/group, and sends the highest due
stage. Upcoming and newly expired records are separate groups. State is stored
per channel on the checkout and guarded by date/revision when marking success.
Missing Slack identity skips Slack only. Failures are reported while other
channels/members continue; partial failure raises and marks the job failed.
Retry resumes unrecorded channels. Provider acceptance followed by acknowledgment
failure can cause duplicates; delivery is not exactly-once.

After the delivery scan, the service queues one full
`ToolCheckoutSlackCanvasSyncJob` rebuild per shop with newly expired current
checkouts. This runs even after partial delivery failures and is independent of
member eligibility, email availability, and Slack linkage. The checkout's
`expiration_notice_state.canvas_completed` is set to 3 only by a successful full
publish in `Service::ToolCheckoutSlackCanvas.sync!`, including calls from the
canvas job. The service snapshots expired checkout dates/revisions before
rendering, then marks only unchanged current rows after Slack accepts the publish.
Skipped or failed publishes leave rows eligible for later notice scans, even
after the canvas job exhausts its five retries. Enqueue failures fail the notice
job while other shops continue. Date changes clear completion with notice state.
Legacy `canvas` enqueue markers are ignored, so the next scan repairs those
rosters without a backfill. Repeated scans before completion can enqueue duplicate
rebuilds; completion-write failures also retry safely through a full rebuild.

**CheckoutExpirationManagement** is the synchronous, scoped date-management
service: strict ISO dates, future-only bulk dates, catalog then member/tool locks for individual edits,
MongoDB transactions, revision conflicts, audit persistence, and canvas refresh
after commit. It never grants checkout credit. **CheckoutExpiration** centralizes
current/valid scopes, Eastern date boundaries, initial policy dates, renewal
linkage, and effective training links. **CheckoutTrainingPlan** normalizes and
validates tool/group URLs. ReservationReadContext/ReservationService now apply
valid-through-end checks in previews and mutations; checkout eligibility readers
use the shared valid scopes. CheckoutMailer uses local HTML/plain templates.

`bundle exec rake data:ensure_checkout_expiration_indexes` is a manual repeatable
deployment operation creating the expiry query index only. It neither sends
messages nor backfills dates. See [collection inventory](mongodb-collections.MD).

### Bulk expiration locking and recovery

Bulk date updates use CatalogMutationLock.with_persistent on the existing
checkout_request_lock/catalog/<shop-id> Redis key. CheckoutMutationLock acquires
it with SET NX and no expiry, releases it only when its ownership token matches,
and supplies an ownership check used before writes and before transaction commit.
Only one lock is held regardless of roster size. Renewals, approvals, catalog
edits, and individual date edits already contend on this same catalog key.
The bulk transaction streams the current records without a recursive member-lock
chain. Concurrent revocations cause MongoDB write conflicts; each transaction
retry requeries the current records. A failed/too-long transaction rolls back
its dates and audits, rather than allowing a lease to expire during writes.

An exception releases the key normally. A killed worker or failed Redis release
can leave an orphan key: stop/confirm termination of the owning request/worker
and confirm no transaction can still commit before recovering it. Read the
exact key's token and remove it with the same compare-token-and-delete Lua used
by CheckoutMutationLock; never clear a live lock or delete unrelated keys.
Do not add a TTL to an in-progress persistent lock to work around contention.
No new environment variables, schedules, or collections are introduced.

CheckoutCreation queues a full shop checkout canvas rebuild for renewals
(renewed_from_id present). The rebuild renders current valid members once,
replacing stale expired predecessor lines. Initial checkouts retain incremental
adds. Neither path sends notices inside its approval transaction.

## Eventbrite ingestion and manual imports

`EventbriteIntegration::HistoryQuery` filters staff lists before counting and
paging. Date bounds and title exclusions use the parent event in the same
organization for orders and attendees. `OrderHistoryQuery` adds attendee-link
conditions for order history. Global orders sort by Eastern event day then
case-insensitive buyer email, and global attendees by case-insensitive email.
Both sorts apply before paging. Cached staff event summaries include the start
and end times for rendering date ranges. Invalid date filters return 400.
`EventbriteIntegration::PublicEvents` reads allowed organizations' public
occurrences and stored inventory for the [HTML/JSON/XML feed](volunteer-public-resources.MD#eventbrite-events).
It validates query parameters and returns the public field projection. `EventListCache`
and `EventListIndex` serve the public feed and date-bounded staff Events lists
from Redis, rebuilding incomplete indexes from MongoDB. Event saves and deletes,
inventory updates and bulk changes fence concurrent reads until publication or repair.
Public HTTP freshness is four hours for HTML and two hours for JSON/XML.
`PublicEventbriteEventsHelper` formats the weekday, date and time in the event's timezone for HTML, using Eastern time when the timezone is missing or unrecognized.

`EventbriteDeliveryJob` hydrates persisted receiver pointers through the API token,
enforces the optional organization allowlist when nonempty, and idempotently
synchronizes domain records. A blank/unset allowlist accepts any organization the
token can read. `EventbriteRecoveryJob`
runs every minute (`perform_now` in the production schedule): it reconciles pending
member email links and processes due/abandoned deliveries synchronously, avoiding
loss of an async queue when the cron runner exits. Failures retain
their state; completed notifications expire after 30 days. Rate-limit waits are
persisted deadlines; retryable errors have eight attempts. No mail is sent;
Slack announcements are described below.

Supporting synchronous modules under `EventbriteIntegration`: `Configuration`
validates server settings, disabling the webhook route with a nonfatal, value-free
warning for invalid receiver paths so Rails and scheduled tasks can boot (valid
paths and API/backfill use still require credentials); `Resource` parses pointer URLs; `Client` performs bounded,
token-throttled requests and captures only bounded, redacted provider error
descriptions in API exceptions (persisted by backfills/webhook jobs as `last_error`;
see the [redaction and retry guide](eventbrite.md#manual-tasks)); `Lease` coordinates workers; `Synchronizer` updates
events/orders/attendees/tickets; `MemberLinker` preserves member ownership;
`Presenter` allowlists staff output; `Backfill` checkpoints manual imports. New
backfills use configured organization IDs when present, otherwise discover them
through paginated `users/me/organizations/` calls with the shared throttled client.
Resume retains the run's organization snapshot without rediscovery and checks it
against the current allowlist only when that allowlist is nonempty.
`PresentationContext` batches parent/ticket metadata and groups order member IDs
with MongoDB aggregation. `OrderHistoryQuery` uses organization-and-order
existence joins for member/link filters before count/pagination. Recovery selects
IDs when child jobs reload documents. Expanded order imports reuse their parent,
saved order and one ticket existence batch; announcement dirtying increments
revisions and schedules eligible due work in bulk without shortening backoff.

`DisplayCache` caches shared event names, start and end times, timezones, ticket names and
public signup choices for at most five minutes. Keys include schema version,
environment, MongoDB database and organization configuration. Batched misses use
projected MongoDB reads; missing records/empty choices are cached too. Each hit
reads the current generation and all requested payloads in one atomic Lua call,
rejecting payloads from older generations. Event and ticket semantic save/destroy
hooks change generation tokens; inventory, receipts
and sync bookkeeping do not. Lua publication fences stale in-flight fills, and
Redis failures/corrupt entries fall back to MongoDB. Signup choices also expire
at the next Eastern midnight. Callback-bypassing content imports/deletes must use
`DisplayCache.with_event_changes` / `with_ticket_class_changes` outside an outer
transaction; partial batches invalidate in `ensure`. Redis and MongoDB have no
shared commit, so failed invalidation can leave display metadata stale until TTL.
Member links, signup validation, inventory/delivery decisions and durable outbox
state remain live. No environment variables or public response fields change.
`EventbriteWebhookPrivacy` rewrites valid secret ingress paths before Rails logging;
invalid configured paths cannot intercept existing application routes.
Member save hooks persist pending reconciliation; signup validation snapshots
eligible event metadata without external calls. Receiver, signup, and staff
controllers are described in [public resources](public-resources.MD).

`Client::InvalidPathError` retains only bounded structural path diagnostics in the
exception and in backfill/webhook `last_error`; it never sends a rejected request
or exposes raw IDs, authorities, query values, credentials, or private receiver paths.

Manual operator Rake tasks: `eventbrite:backfill_events`, `eventbrite:backfill_orders`,
`eventbrite:backfill_attendees`, `eventbrite:retry_failed`. They modify local MongoDB
data and maintain Redis list entries for event changes. They share Redis throttles with live ingestion. None is exposed through
the admin run-job API. Invocation, filters, resume, errors, credentials and
deployment requirements: [Eventbrite operator guide](eventbrite.md).

Order backfills use an unfiltered order listing with attendee/refund expansions.
Event-scoped order rows with omitted/null/blank `event_id` reuse the listing's
known parent, including expanded attendees. Explicit different IDs still resolve
the moved order's destination; missing IDs without a parent fail locally before
an empty API path can be requested. Existing failed runs resume through
`RESUME_RUN_ID` without clearing records or successful page checkpoints.
`Synchronizer` uses provider refund/changed timestamps for `refunded_at`, including
attendee-driven refund evidence, leaving it nil when the provider date is unknown.
Local invalidation and evidence persist independently; replay preserves a known
refund timestamp and can fill a missing one without recording import time as a refund.
Backfills do not send the rejected `status=both` argument. A query-version marker resets
legacy order continuation tokens on resume while preserving event-page progress
and filters. See the operator guide for live historical-completeness checks.

## Staff calendar services

`EventsCalendar::Provider` uses the Workspace calendar OAuth client. `Sync` stages expanded
pages in memory and commits the complete occurrence window and snapshot timestamp in a MongoDB
transaction. `Matching` runs on refresh and Eventbrite changes. A saved link survives title
or time edits. An unavailable linked event triggers an occurrence-specific privacy update.
Failed updates remain pending for subsequent syncs. A linked occurrence that moved outside
the sync window still gets an identity-specific privacy check when its Eventbrite record disappears.

`Admin::StaffEventsController` uses `Browser` for stored staff views, `Timing` for Eastern
wall times and `Advisories` for shop-scoped conflicts. `Drafts` serializes creation, updates,
publication, deletion and expiry with sync using a per-calendar Redis lease. It verifies
private portal markers and sends Google ETags on mutations. Cleanup runs before a configured
manual sync or upcoming announcer run and retains failed deletions for retry.

`eventbrite:announce_upcoming[days]` refreshes Google before reading Eventbrite. On Google
refresh failure it reports the age and timestamp of the last complete snapshot. `Reminders`
uses that snapshot for confirmed public/default unlinked occurrences. On each run it compares
posted reminders, including earlier days, with the current Slack message for their original
occurrences. The worker edits the saved message when the title, date, location or link changes,
even when an occurrence moves outside the new reminder window. It removes ineligible occurrences
and withdraws the message when none remain. No successful Google snapshot means Eventbrite-only reminders.

`EventsCalendar::SilentReminders` checks the whole venue on each occurrence and its linked
copy for “silent reminder”, ignoring case and surrounding whitespace. Staff list/detail and
public HTML, JSON and XML apply the same suppression. The public feed admits confirmed,
public/default Google occurrences and applies ticket minimums only to Eventbrite-backed rows.
The upcoming task and publication webhook filter dates before requesting Slack delivery.
The worker rechecks before sending, including retries. Google sync and the upcoming task
reconcile earlier posts, including pre-existing receipts. Portal changes flag affected receipts
for the recovery worker. Mixed messages retain eligible dates. An empty posted message gets a
neutral withdrawal in its original channel. An empty unsent delivery expires.

## Eventbrite Slack announcements

EventbriteDeliveryJob invokes EventbriteIntegration::Announcements after resource
synchronization and before completing its durable inbox entry. The service hydrates
public event details, resolves series, refreshes admission inventory, and records
publication/update intent. `EventListReconciliation` reuses the inventory reader
in both the events backfill and upcoming announcer to verify every current and
future occurrence, including those outside the task's name filters or Slack window.
It stages the complete local index after provider pagination succeeds, retries
local publication if a writer wins the race, and logs the outcome, provider
request count and duration. Readers log cache hits, refills and MongoDB fallbacks.
The events backfill uses the silent refresh path. AnnouncementMessage produces
escaped accessible Block Kit and fallback text without attendee or buyer data.
`TicketSales` derives the earliest future admission opening when none is on sale
and the case-insensitive `member` ticket-name/description flag from the complete
inventory response. `Announcements` persists that metadata with counts, preserving
the prior snapshot on failed/incomplete fetches. `AnnouncementMessage` includes
`Tickets go on sale <DATE>` in the event timezone until the saved opening time,
and adds the URL-encoded optional `EVENTBRITE_MEMBER_DISCOUNT_CODE` to qualifying
event/series registration links, preserving other query parameters and fragments.
Publication, reminders and edits share this behavior. Each sold-out or started occurrence links
with **View Event**. A reminder becomes **Archived:** on an update when all its dates have started.
See eventbrite.md for sale
eligibility, series and refresh details; backfills still send no Slack messages.
EventbriteSlackDeliveryJob posts or edits durable outbox records, saves receipts on
events, and repairs interrupted receipt mirroring. It preserves actual destinations
and SLACK_ENV isolation; ambiguous sends require operator reconciliation.
EventbriteInventoryRefreshJob processes five-minute post-order reconciliation.
EventbriteRecoveryJob now processes both kinds of pending work every minute.
Manual task eventbrite:announce_upcoming[days] defaults to 24 hours, groups series,
updates same-day reminders, and exits nonzero on incomplete delivery. It is not
registered in Portal Jobs or automatically scheduled. See eventbrite.md for retry,
expiry, count semantics and console repair instructions.

`eventbrite:announce_upcoming` prints per-delivery failure/deferral details to stderr,
including whether the record was already terminally failed before the invocation.
It first prints the current mode, configured channel and effective channel for new
posts without contacting Slack; existing messages retain their saved destinations.
Terminal failures remain stopped until corrected and explicitly reset by
`eventbrite:retry_failed`; ambiguous sends still require receipt reconciliation.
EventbriteSlackDeliveryJob handles the SDK's separate TooManyRequestsError class
as Retry-After deferral (no attempt consumed), clears send markers for definite
invalid-block-format rejections, and stores/logs bounded, filtered error diagnostics
with Slack validation details instead of only the exception class.

Publication selection and Slack sending share a lease, and duplicate notifications
do not bypass existing Slack retry deadlines. Fresh publications with no visible
occurrences defer within the five-minute consistency window. Series inventory work
is limited to represented occurrences and the first new announcement. Hydrated
series candidates are rechecked and re-sorted before selecting the first date;
publication intent is persisted before inventory requests so a ticket endpoint
failure cannot discard a successfully hydrated announcement. Hydrated
availability changes dirty saved messages before inventory work; unpublishing
therefore removes registration actions even when inventory or series APIs fail.
Listings preserve omitted venue/logo expansions. Reminder windows are rechecked
after hydration. Inventory subtracts pending purchases from event and pool capacity,
honors ticket-class limits, and displays known sold counts when capacity is unknown.
Order processing persists reconciliation for the previous occurrence before an
import can replace its event ID; transfers refresh both dates and reconcile again
after five minutes. No API contract or environment-variable changes accompany these fixes.
