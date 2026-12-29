# WelcomePi MQTT

WelcomePi subscribes to door arrivals, directory changes and changes to records used by the information cards. The kiosk and its commissioning tools use a **read-only broker account**. Reservation check-in and checkout require **zero MQTT publish permissions**. The station sends its two-card confirmation to Rails over HTTPS. Rails writes MongoDB and the existing change-stream publisher publishes the update. Keep the Pi's MongoDB role collection-scoped to `find`. [Station token provisioning and write scope](README.md#reservation-attendance-and-station-permissions)

If the client cannot start, the kiosk backs off from five seconds to five minutes between attempts. After startup, Paho handles reconnects with a delay of 1–30 seconds. A missing subscription acknowledgement still triggers another subscription request after 20 seconds.

## Configure the Pi

Edit `/etc/welcomepi.env` on the Pi and restart `welcomepi.service` after saving. The installer creates this file with mode `0600`. [Example environment](welcomepi.env.example)

| Variable | Requirement and meaning |
| --- | --- |
| `MQTT_HOST` | Required. Broker hostname, for example `mqtt.example.org`. |
| `MQTT_TLS` | Defaults to `true`. Set to `false` for a plaintext listener. |
| `MQTT_CAFILE` | Optional path to a PEM file containing the trusted CA certificate or bundle for the TLS broker. Unset or empty uses the OS trust store. The kiosk, `check` and `watch-door` use this setting when verifying the broker. |
| `MQTT_INSECURE` | With MQTT TLS enabled, `1`, `yes`, or `true` skips certificate and hostname verification and ignores `MQTT_CAFILE`. Matching ignores case and surrounding whitespace. All other values and unset mean false. The connection still requires a TLS handshake, and the kiosk cannot authenticate the broker when this override is enabled. [Paho TLS options](https://eclipse.dev/paho/files/paho.mqtt.python/html/client.html#paho.mqtt.client.Client.tls_insecure_set) |
| `MQTT_PORT` | Optional integer. Defaults to `8883` with TLS and `1883` with TLS disabled. |
| `MQTT_USERNAME`, `MQTT_PASSWORD` | Set both for the password-authenticated ACL below. The client sends credentials only when a username is configured. |
| `MQTT_CLIENT_ID` | Defaults to `welcomepi-<hostname>`. Each running kiosk needs a unique ID. Commissioning uses a separate generated `wpi-check-…` ID with the same credentials. |
| `MLAB_URI`, `LEDGER_URI` | Both are required at startup, including for commissioning. Provide read-only MongoDB URIs with the Rails and Ledger database names respectively. |
| `WELCOMEPI_LOCATION_PATTERNS` | Optional JSON array of case-insensitive regexes, e.g. `["^Main Entrance$"]`. Unset allows greetings from every door. An empty array disables door welcomes. Matching uses the document's `where`, then `reader`, then the literal `blank:`. A fresh check-in from any location dismisses an open information card. |
| `WELCOMEPI_INFORMATION_REFRESH_SECONDS` | Positive whole seconds between scheduled reads of the open information-card list. Defaults to 300. Tasks shares the hourly bounty feed. |

For a broker signed by a private CA, copy the CA's public certificate to the Pi, for example to `/etc/welcomepi/broker-ca.pem`, and make it readable by the `welcomepi` service account. Set `MQTT_CAFILE=/etc/welcomepi/broker-ca.pem` in `/etc/welcomepi.env`. Use a hostname in `MQTT_HOST` that matches the broker certificate. With verification enabled, an unreadable or invalid CA file causes MQTT startup to fail.

## What crosses the broker

Occupancy sensors publish plain text under the comma-separated roots in
`FLOORPLAN_TOPICS` (default `floorplan/#`). WelcomePi subscribes to each
root and its descendants, with and without a leading slash. Subscription filters
follow MQTT case rules. Within those filters, the first sensor name or alias
that occurs anywhere in the topic wins, ignoring case. Complete strips use
SVG group order. When `FLOORPLAN_TILES` selects individual tiles, WelcomePi
checks all 16 shops in [the sensor table's order](README.md#choose-individual-tiles).
Hiding or moving a tile does not change matching, statistics or activity history.
Letter codes such as `La` are configuration shortcuts only.
For example, `/floorplan/woodshop3/mmwave` selects **wood**, and
`floorplan/welding/motion` selects **metal**. WelcomePi ignores zero-byte payloads on every
subscription, including retained deliveries. Other retained floorplan messages count on receipt.

To brighten the local board from a sensor, set e.g. `LOCATION_NAME="lobby,kitchen|entry"`
in `/etc/welcomepi.env` and restart `welcomepi.service`. WelcomePi looks for those literal
names anywhere in each monitored topic, ignoring case. List each alias you want to match.
A payload of decimal digits from 1 through 100, allowing surrounding whitespace, resets
`WELCOMEPI_DIM_AFTER_MINUTES` on receipt and brightens a dimmed board. This also applies
to retained readings. WelcomePi accepts any valid sensor payload in the table below on a
matching location topic, even without a shop tile. Values such as `0` and `off` count
as parsed and leave the dim timer alone. Only rejected readings appear in
**Recent Unparsed messages**. The four-hour sleep timer still follows its usual scan rules.

The same integer readings can show **Scan fob below for personalized recommendations**
on the awake public board when a local reader is connected. Set
`MIN_SCAN_NFC_REMINDER_INTERVAL` to the minimum seconds after a displayed reminder,
local tap, or displayed welcome before another reading can show the prompt (default 509).
Each new prompt picks a random position inside the HDMI insets. Set
`SCAN_NFC_REMINDER_COVERAGE_PERCENT` to the percentage of that area the box should
occupy, from 10 through 100 (default 20).

| Sensor payload | This topic's contribution |
| --- | --- |
| `0`, `off`, `snow` | Clear this topic's reading |
| `1`–`100` | Original artwork over green at the given opacity percentage |
| `on` | Original artwork over 100% green |
| Other CSS named colors, including `lightgreen`, `lime`, `lawngreen`, `forestgreen`, and `darkgreen` | Original artwork over that color at 100% opacity |

Each exact topic contributes independently, including topic names that differ in case or leading slash.
The shop takes the highest current opacity. An active red shade sets the color even when a stronger
reading sets the opacity. The priority shades are `red`, `darkred`, `firebrick`, `crimson`,
`indianred`, `lightcoral`, `salmon`, `darksalmon`, `lightsalmon`, `tomato`, `orangered`, and `maroon`.
Among active reds, the strongest one supplies the color. Otherwise the strongest topic supplies it.
The latest valid reading wins a tie. For example, red at 40% and green at 90% display red at 90%.

Payload parsing ignores surrounding whitespace and case. After 60 seconds without a valid reading
on a topic, each decay check subtracts 30 percentage points from its opacity. The check interval
is configured with `FLOORPLAN_DECAY_INTERVAL_SECONDS` (default 60). At zero the kiosk forgets that
topic's contribution. A malformed reading updates the shop's latest message and leaves decay running.

If a lamp stays monochrome, follow `sudo journalctl -b -u welcomepi.service -f`
on the Pi. A subscription error names each refused or missing MQTT filter
on stderr and in the configured syslog. If the request fails or times out before
the broker returns individual grants, the error lists the requested filters.
On `/stats.html`, **MQTT subscriptions** lists failed or unconfirmed filters by their exact
names, including leading slashes. The next complete successful acknowledgment clears
the list. Refused filters also appear in commissioning diagnostics. Granted door
and directory subscriptions can still support member welcomes.

For a rejected floorplan message, stderr shows the original topic, the payload
with binary bytes and line breaks escaped, and the reason. For **no matching
shop name or alias**, check the topic against the SVG workshop names. For
**unparsable payload**, check the sensor value against the table above.
On `/stats.html`, **Recent Unparsed messages** shows the six latest rejected floorplan, snapshot or Mongo
change-topic messages, newest receipt first. Repeated deliveries of the same exact topic and full
payload update the existing row's time. Floorplan and Mongo rows show a 24-byte payload preview. Snapshot failures keep the full payload and error. A replay skipped before body parsing receives the usual replay handling.

### Camera snapshot messages

Set `SNAPSHOT_TOPIC=camera/snapshots` to subscribe to `camera/snapshots/#` and `/camera/snapshots/#` at QoS 2. The floorplan filter rules apply. Blank or unset disables this input. Live and retained deliveries use the actual topic. A case-insensitive `test` suffix skips snapshot processing. An overlapping subscription still handles the message normally.

Publish an HTTP(S) URL, optionally followed by a literal comma or space and a timestamp. For example, `https://camera.example.org/entry.jpg,2026-12-07 12:45:32 EST` on `aiqueue/Garage2/SoftMotion` displays **Garage 12-07 12:45 EST** when it fits on one line. On a narrower tile the caption starts with **12-07**. The camera label is the leading letters of the topic level immediately before the event. The first delimiter ends the URL. Without a delimiter, trailing characters illegal in URLs are removed. A missing caption uses the local Eastern receipt date and time in the same short format.

`SNAPSHOT_INSECURE` accepts `1`, `yes`, or `true` to skip certificate and hostname verification for camera HTTPS fetches and their HTTPS redirects. It follows the same parsing rules as `MQTT_INSECURE`, which controls broker verification separately. At startup, every value that resolves to false is logged with its setting name and interpretation to stderr and configured syslog. A missing value appears as `<unset>`.

The QR overlay accepts one download or pending image at a time. The room map can process other cameras independently. The eight-second HTTP deadline includes DNS, redirects, headers and body. The default `SNAPSHOT_MAX_BYTES=1048576` permits an exact fit. The image must also fit a fixed 2,073,600-pixel budget (width × height), checked from its header before decoding. For the QR slot, oversized responses, invalid redirects, HTTP errors and image decoding failures appear with the full original payload and error in **Recent Unparsed messages**. Anyone with access to the kiosk's LAN statistics page can read failed URLs, including query strings and any embedded credentials. A busy QR slot skips that delivery for the QR only. Test topics and timeouts waiting for a QR are ordinary discards.

Every matching delivery writes its actual topic to stderr. Nonempty receipts include a number, payload length and retained flag. Use the number to follow the validation, HTTP fetch and HDMI display outcome, including why the kiosk ignored a delivery or waited for a QR. [Reading snapshot diagnostics on the Pi](README.md#camera-snapshots)

### Room activity map

The [physical floor plan](README.md#room-activity-floor-plan) uses the configured `FLOORPLAN_TOPICS` and `SNAPSHOT_TOPIC` filters. It needs no additional broker grants. Only the snapshot subscription triggers image retrieval. The map preserves the full camera name when matching rooms.

- At startup the kiosk reads the [room IDs, labels and aliases](README.md#edit-the-room-map) from the map SVG. Match the longest name in the topic, ignoring case and spaces. Explicit IDs and aliases take precedence over a conflicting caption. A shared caption such as **Back lot** cannot match an unknown camera number.
- `aiqueue/Garage2/SoftMotion` matches Garage. `Backlot2` keeps its numbered zone. Require the entire number, so `Backlot12` cannot match `Backlot1`. The number in `3dPrinters` is part of its name.
- When the topic has no match, look for a name in the message. A sensor may send `{"room":"Lobby","value":75}` or a boolean `motion` field. Snapshot bodies use the existing URL format. Inspect the decoded path and explicit `room` or `camera` query parameters. Ignore credentials, hosts and unrelated query values.
- The map uses the workshop color and decay rules. A live camera event contributes full green. Only live local readings refresh occupancy. A clear reading removes that source alone. Retained messages cannot open the map on their own.
- Dated Eastern or ISO timestamps start both the photo fade and the live camera occupancy timer at capture. Without a usable timestamp, both run from receipt for live events. A delayed photo can still count for occupancy after the image has faded, or vice versa. Skip retained images without a usable timestamp. The QR window is independent.
- The QR worker shares successful downloads with the map. While the slot is busy, one separate worker processes map images with the same limits, keeping only the newest waiting request per zone. Map-only failures appear in the service journal. Late completions cannot undo a newer result.

| Publisher | Topic or subscription filter | What WelcomePi does |
| --- | --- | --- |
| Door activity publisher | `activity/checkins/#` | Receives activity such as `welcome` and `processed`. The last topic segment identifies the sending reader. A fresh name-only arrival can show a first-name greeting. A card UID lets the kiosk look up the assigned member and check eligibility for the agenda. |
| ChangeStream2MQTT | `checkins/insert` | Receives the inserted check-in. The kiosk reconciles copies of the same tap across both feeds. Arrivals from excluded locations can still update **Recent check-ins**. |
| Legacy ChangeStream2MQTT | Member and card `insert`, `update`, `replace`, `delete` | A conflicting unsequenced notice closes private access pending verification. Legacy consumers continue to receive their usual payloads. |
| Directory publisher | `welcomepi-sync/v1/directory/update` | Applies complete projected member/card batches in revision order. A gap schedules changed-ID recovery. |

When the kiosk is awake and outside a retry delay, a fresh change on one of the following collection topics triggers a read of the open list within 30 seconds. The kiosk reads from the same portal or database source it uses when the card is first scanned. ChangeStream2MQTT already publishes `<collection>/<operation>` for the watched database. Each collection below uses `insert`, `update`, `replace` and `delete`.

| Open information card | Collections that can change its contents |
| --- | --- |
| Eventbrite | `eventbrite_events` |
| Tasks and public opportunities | `volunteer_tasks`, `volunteer_events`, `fix_tickets`, `shops`, `tools` |
| Public volunteer leaders | `volunteer_credits` |
| Today’s Eventbrite agenda | `eventbrite_events` |
| Check-ins | `checkins`, `members`, `cards` |
| Rates | `invoice_options` |
| Reservations | `reservations`, `members`, `shops`, `tools` |
| Skills | `tool_checkouts`, `shops`, `tools` |
| Busy Times | `checkins` |
| Impact | `tool_checkouts`, `volunteer_credits`, `volunteer_tasks`, `volunteer_events`, `eventbrite_events`, `members` |

While **Skills** is open, fresh `tool_checkouts` notices bypass the usual 15-second delay. WelcomePi queues the operation, checkout ID and receipt time. It rechecks the selected period in MongoDB and redraws the cloud. If notices arrive during a read, one follow-up read replaces the stale result. Shop and tool edits keep the ordinary refresh schedule.

Only an `insert` can move a tool into first place. The last eligible checkout received wins, even in a group approval. The kiosk ignores retained or stale messages and deduplicates insert IDs for the visit. An `update`, `replace` or `delete` can remove a revoked or deleted sign-off without promoting an older approval. No new topic grants are needed. [Skills scoring and display](README.md#activity-cards)

For the three shared Rails feeds, insert, update, replace and delete deliveries invalidate the matching RAM entry on every screen. The kiosk reads current JSON over HTTPS and ignores document fields. Delayed deliveries can also invalidate a feed. Each feed combines notifications into a single pending refresh. Changes that arrive during a read invalidate its rows. The next change-driven read waits until at least 15 seconds after the previous start. A failure of both Rails and MongoDB starts a separate retry delay of 5, 10, 20, 40, 80, 160 and finally 300 seconds. New messages preserve that deadline. During dim or sleep the Pi discards the entry and waits for wake. These subscriptions already exist on ChangeStream2MQTT. [Feed lifetimes and fallback](README.md#volunteer-board-and-eventbrite-agenda)

Workshop Activity uses the existing floorplan subscriptions. Each workshop keeps the strongest valid live reading per ten-minute interval in memory. Retained deliveries still update the lamps. History excludes retained deliveries and synthetic decay. See the [card displays](README.md#activity-cards).

The kiosk groups MQTT refreshes for the reservation stripe and individual agenda sections in 15-second intervals. Grant changes disable attendance immediately. Station failures prevent notifications and reconnects from triggering a new station fetch for at least 60 seconds.

The bridge watches makerauth. A fresh `checkout_approvers` change invalidates the current local visitor's approval scope and triggers a fresh read. An open personal agenda refreshes the affected sections on MQTT changes, including tool checkout requests and tool groups. The stripe also refreshes at its configured fallback interval (30 minutes by default) and on reconnect. A provisioned station refetches its grants over HTTPS when its ID appears on `welcomepi_stations/changed` or the legacy `insert`, `update`, `replace`, and `delete` topics under `welcomepi_stations/`. The patched bridge publishes only the ID. A legacy bridge publishes full station documents, including the digest and grants, on the broker. The kiosk discards those fields and ignores legacy updates that repeat its current online revision. The impact card reads kudos and group quest totals directly from Ledger on each data refresh. Its one-minute spotlight rotates locally.

Messages start with an operation and its Unix publication time in seconds, followed by the document body. Change-stream messages use a `{"document": …}` envelope and the operation from the topic. Door activity also accepts a bare check-in document. The kiosk uses both the publication time and the check-in time to decide whether to wake the display. Both must be less than two minutes old and at most ten seconds ahead of the Pi. Retained check-ins do not trigger a greeting. Retained or incomplete directory updates trigger a directory refresh from MongoDB. [Message handling](welcomepi/inputs.py) · [Check-in parser](welcomepi/checkin_payload.py)

A new door arrival on either feed ends an open information-card screen immediately. A welcome-enabled door can then open a greeting. An excluded door returns the display to the public board. If a newly inserted check-in records an older arrival, the open check-ins list can refresh to include it. [Information cards](README.md#information-cards)

The kiosk opens a clean session and requests subscriptions at QoS 2 on each connection. It accepts broker grants of QoS 0, 1 or 2 and retries a missing subscription acknowledgment after 20 seconds. Existing door and directory grants support normal welcomes. If the broker refuses any additional information-card topics, the kiosk logs the missing grants and continues scheduled refreshes. Granted topics can still trigger early reads.

## Minimal Mosquitto ACL

WelcomePi itself requires only read access so it can subscribe to the appropriate set of topics, the simplest set of ACLs covering this would be:

```user welcomepi
topic read activity/checkins/#
topic read welcomepi-sync/v1/directory/update
topic read +/insert
topic read +/update
topic read +/replace
topic read +/delete
topic read floorplan/#
topic read motion/#
```

The following shell snippet prints a Mosquitto ACL fragment for the subscriptions above. Use the deployed broker usernames and replace `reader-01` with the door's actual topic suffix. Add the printed entries to the broker's existing `acl_file` under the corresponding users. This example assumes password authentication and `allow_anonymous false`. [Mosquitto ACL reference](https://mosquitto.org/man/mosquitto-conf-5.html)

```sh
collection_grants() {
    for collection in welcomepi_stations members cards checkins eventbrite_events invoice_options \
                      volunteer_tasks fix_tickets shops tools reservations \
                      tool_checkouts tool_checkout_requests tool_groups checkout_approvers volunteer_credits volunteer_events
    do
        for operation in insert update replace delete
        do
            printf 'topic %s %s/%s\n' "$1" "$collection" "$operation"
        done
    done
}

printf '%s\n' 'user welcomepi' 'topic read activity/checkins/#'
printf '%s\n' 'topic read floorplan/#' 'topic read /floorplan/#'
collection_grants read
printf '%s\n' 'topic read welcomepi_stations/changed' 'topic read welcomepi-sync/v1/directory/update'
printf '\n%s\n' 'user changestream2mqtt'
collection_grants write
printf '%s\n' 'topic write welcomepi_stations/changed'
printf '\n%s\n' 'user welcomepi-directory-publisher' 'topic write welcomepi-sync/v1/directory/update'
printf '%s\n' '' 'user door-reader-01' \
    'topic write activity/checkins/reader-01' \
    'topic write activity/checkins/activeMember/reader-01'
```

The two door rules illustrate a reader that publishes both processed and welcome messages on those paths. Give each door account only the concrete paths it publishes. The change-stream rules cover the collections and operations WelcomePi consumes. A bridge serving additional consumers needs separate grants for their topics.

Configure the bridge credentials on the **ChangeStream2MQTT host** using `MQTT_USER` and `MQTT_PW`. Its connection uses `MQTT_HOST` and `MQTT_PORT` (default `1883`), and its MongoDB source uses `CHANGE_STREAM_DB`. The bridge implementation uses plain MQTT, so its listener or local TLS tunnel must match that transport.

## Verify delivery

At the kiosk's configured syslog destination, **DEBUG** marks receipt on either check-in feed before parsing. **INFO** marks a greeting or accepted scan. **WARNING** explains skipped welcomes. **ERROR** marks a failed member identification. A name-only public greeting may produce both a greeting entry and an identification error. [Kiosk logging](README.md)

1. On the Pi, run `sudo bash setup.sh check` from the transferred WelcomePi directory. The check prints the number of acknowledged subscriptions for the configured roots. Grant any listed missing reads for both spellings of your floorplan roots and rerun the check.
2. Run `sudo bash setup.sh watch-door`, wait for **Listening**, then use a working fob at a matching door. The observer reports any missing information-screen grants and continues listening for a door check-in for up to 90 seconds. It reports the received topic and whether the record included a UID. [Door commissioning procedure](setup-pi0.MD)

## Tool Discovery database grant

Before deploying the `tool` and `wild` cards, add `find` on `locations` to the kiosk's read-only Rails database role. This applies to both station-token and tokenless kiosks. Run in the database that owns the role, substituting the installed role and Rails database names.

```javascript
db.grantPrivilegesToRole("welcomepiReader", [
  {resource: {db: "makerauth", collection: "locations"}, actions: ["find"]}
])
```

Keep existing reads on `tools`, `shops`, `members`, `checkout_approvers`, `cards`, `slack_users` and `tool_checkouts`. The kiosk reads the map when a visit starts. It needs no location change feed or additional broker ACLs. The setup check verifies projected reads and all three packaged SVGs.

## Directory rollout

Use a replica set that supports `snapshot` reads at `atClusterTime` outside a transaction. The Pi reads both collections at the marker timestamp returned by the head so concurrent assignments have a single observation time. [MongoDB snapshot read concern](https://www.mongodb.com/docs/manual/reference/read-concern-snapshot/)

1. Inventory the deployed bridge instances. Prepare the five empty collections and indexes with `docker compose --profile setup run --rm indexes` in the prepared bridge project using the database operator credential. Grant Rails `find` on `welcomepi_directory_head` and `welcomepi_directory_changes`. Give those same two grants only to tokenless kiosk roles. Keep checkpoint, marker and outbox private. Provision tracker and publisher roles as described in the [bridge operations guide](https://github.com/Kv603/ChangeStream2MQTT#welcomepi-directory-workers).
2. Deploy the legacy bridge prefix exclusion on every instance before any worker writes sync data. Keep the normal `changestream2mqtt.py` service running. Start one tracker with `docker compose up -d tracker` and deploy the Rails API. Leave the publisher stopped. Observe two advancing head timestamps in a quiet period with the same generation and revision. A stale or absent head returns 503 after a 60-second freshness window.
3. Before granting publish access or starting the publisher, inspect the broker's effective ACLs and subscriptions. Include durable offline clients, shared subscriptions and wildcard filters such as `#`, `+/+/+/update`, and `welcomepi-sync/#`. A two-level `+/update` filter misses the new four-level topic. Identify the owner of every matching filter and restrict access to trusted directory readers. Review broker logs or management state and client configurations. A new subscription probe cannot enumerate other clients.
4. Capture legacy member and card operations using test identities on the deployed path. Replay the exact topic, payload bytes, QoS and retain flag into an isolated copy of a representative deployed consumer. Check inserts, replacements, updates, key-only deletes and null lookups against its recorded behavior. Store captures with the same restrictions as the source directory. Resolve any unexpected matching client or compatibility difference before proceeding.
5. Grant the dedicated publisher write access to the exact new topic and grant one pilot Pi read access. Start the publisher with `docker compose --profile publish up -d publisher`. Install the kiosk candidate directly on the pilot before publishing a fleet release. In particular, merging changes under `tools/WelcomePi` to Rails master can trigger automatic fleet publication. Use a revisioned test assignment and revocation, disconnect and reconnect the pilot, then dim, sleep and wake it. Over three unchanged awake intervals, verify three head reads and zero directory collection reads. While paused, observe LAN and MQTT updates and use client-side database command counts to verify zero scheduled reads. Wake with a fob before the overdue head check completes and confirm the targeted lookup.
6. After pilot acceptance, publish the fleet release. To roll back, restore the previous kiosk release and run `docker compose --profile publish stop publisher`. The legacy service and its grants stay active. Keep the prefix exclusion on any legacy bridge that can observe sync writes or TTL deletions.

The optional publisher polls only while connected to MQTT. On an empty outbox it waits 0.5, 1, 2, 4 and then 8 seconds between checks. Each acknowledged batch resets the delay, and queued batches drain immediately. If a directory read returns a revision behind the one already announced, the Pi keeps its cache untrusted and retries with the [directory backoff](README.md#directory-retries) until it catches up.

The new publisher uses QoS 2 and retain false. Its envelope is `update <unix-seconds> {"document": …}`. The document includes `generation`, exclusive `after` and inclusive `revision`. A complete batch includes one `changes` entry per revision with `collection`, BSON `id` and projected `record` (null for deletion). An omitted `changes` requests repair. A zero-to-zero announcement introduces a generation. Restart after an acknowledgement can repeat a batch. Readers discard already-applied revisions.

For Atlas Free (M0), provision these grants in **Database & Network Access → Custom Roles**. The [Atlas M0 deployment guide](https://github.com/Kv603/ChangeStream2MQTT/blob/1666f6bc7c051231c509b1d1dee3f599d150fb66/docs/atlas-m0.md) lists each action and collection and includes a read-only checkpoint probe. Its Docker Compose project starts the legacy bridge and tracker by default.

For self-managed MongoDB, run `python directory_sync.py roles` as the database role administrator to create or update the three dedicated roles. In the database where each account authenticates, assign `{role: "welcomepiDirectoryReader", db: "makerauth"}` to Rails and tokenless kiosks, `welcomepiDirectoryTracker` to the tracker and `welcomepiDirectoryPublisher` to the outbox publisher. Keep each kiosk's existing application read grants. Sites managing permissions on an existing tokenless role can apply the equivalent MongoDB grants below in the Rails database. Substitute the installed role name.

```javascript
db.grantPrivilegesToRole("welcomepiTokenless", [
  {resource: {db: db.getName(), collection: "welcomepi_directory_head"}, actions: ["find"]},
  {resource: {db: db.getName(), collection: "welcomepi_directory_changes"}, actions: ["find"]}
])
```
