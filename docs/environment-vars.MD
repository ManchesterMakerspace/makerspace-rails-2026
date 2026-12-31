# Environment variables

## Portal gift certificates

| Variable | Purpose and default |
| --- | --- |
| `GIFT_CERTIFICATES_ENABLED` | Exact `true` exposes the feature and runs reconciliation. Off by default. Ordinary member access also requires the corresponding [Maintenance switch](gift-certificates.md#maintenance-controls). |
| `GIFT_CERTIFICATE_SALES_PAUSED` | Exact `true` stops new purchases for everyone, including admins and Board members, while existing gifts remain serviceable. Off by default. |
| `GIFT_CERTIFICATE_LOOKUP_KEY` | Secret. Independent random 32 bytes encoded as strict Base64 for keyed code lookups and checkout fingerprints. No default. |
| `GIFT_CERTIFICATE_ENCRYPTION_KEY` | Secret. Different random 32 bytes encoded as strict Base64 for authenticated encryption and PDF reprints. No default. |
| `GIFT_CERTIFICATE_PLAN_1` | Regular individual one-month plan ID. Defaults to `membership-one-month-recurring`. |
| `GIFT_CERTIFICATE_PLAN_3` | Regular individual three-month plan ID. Defaults to `membership-three-month-recurring`. |
| `GIFT_CERTIFICATE_SLACK_CHANNEL` | Purchase and redemption success channel. Blank or absent uses `interface-log`. Additional notices use the existing Treasurer Channel in Portal Settings. |

Purchase readiness requires an HTTP(S) portal origin in `APP_DOMAIN` (HTTPS
in production), `BT_ENV` set to `sandbox` or `production`, and nonblank
`BT_MERCHANT_ID`, `BT_PUBLIC_KEY` and `BT_PRIVATE_KEY`. Each plan must match
one active, unpromoted individual price for its term. A blank override
disables that term. One valid term suffices for sales. Redemption needs
the lookup key but has no price, Braintree or encryption-key dependency.
The private [configuration check](gift-certificates.md#checking-configuration)
returns effective plan IDs and variable names. Keep secrets server-side.

### Gift certificate keys

**First installation only.** If neither key has been provisioned and no
certificates have been issued, run this command once in a private terminal
on the server. It prints two independent keys in `production.env` format.

```sh
ruby -rsecurerandom -e '%w[LOOKUP ENCRYPTION].each { |name| puts "GIFT_CERTIFICATE_#{name}_KEY=#{SecureRandom.base64(32)}" }'
```

Copy both lines into `production.env`, including the trailing `=` on each
value. Use the same pair on all web and worker processes. Restart them
after changing the environment, then select **Recheck configuration** on
`/gift-certificates` as an admin or Board member.

**Preserve both original keys.** Back them up securely, separately from
the database. Never commit them, log them or paste them into tickets.
After issuance, restore the original pair from secure storage if either
key is lost or damaged. Do not regenerate them during redeploys or recovery.
Changing the lookup key breaks redemption of existing codes and uniqueness
checks. Changing the encryption key prevents decryption for PDF reprints.
Rotation requires a [versioned migration](gift-certificates.md#deployment-and-recovery).

The configuration check names the affected variable without showing its value.

- **Missing** means the variable is absent from the Rails process environment.
- **Malformed** means it is present but empty, invalid strict Base64, or
  decodes to a length other than 32 bytes.
- **Must be different** means the two keys decode to the same bytes.

<!-- markdownlint-disable MD013 -->

This inventory is derived from executable environment access in `app/`,
`config/`, `lib/`, `bin/`, `Rakefile`, and the top-level container/process
files. It describes behavior, not merely the entries in `sample.env`.

“Secret” means the value must not be logged or committed. Google document,
folder, spreadsheet, customer, project, and Slack channel/team IDs are treated
as identifiers rather than credentials. An optional variable can still be
required to use the feature or task named in its purpose.

## Member Orientation

`MEMBER_ORIENTATION_URL` is an optional, member-visible HTTP or HTTPS URL without credentials. Use a shareable address with no secrets. A valid nonblank `member_orientation_url` in Portal Settings overrides it. Clearing the setting restores this default. An absent or invalid default leaves orientation as plain text when there is no override.

## WelcomePi entrance kiosk

| Setting | Where to set it | Purpose |
| --- | --- | --- |
| `RESERVATIONS_TIMEFRAME` | Pi or res2mqtt | Positive hours, default 8. Controls the stripe, personal agenda and reservations card. Publisher precedence is CLI, this variable, legacy `WINDOW_HOURS`, YAML, then default. |
| `RESERVATIONS_TOOLS`, `RESERVATIONS_SHOPS` | Pi | Optional comma-separated exact names, case-insensitive. The union scopes display-only signage and offline fallback before the first successful portal scope. Registered stations use portal grants. |
| `RAILS_URI` | Pi, optional | HTTPS base URL for public information feeds and every station API request, including attendance. Unset or blank defaults to `https://members.manchestermakerspace.org`. An explicit port or deployment path is supported. |
| `WELCOMEPI_RAILS_HTTP_HEADERS` | Pi, optional, may contain secrets | Extra headers on all Rails requests, including public artwork and commissioning. Unset or blank adds none. Use comma-separated `Name: value` pairs or a JSON array of those strings for values containing commas. A custom `User-Agent` overrides the default browser-compatible `WelcomePi/1.0` signature. The station bearer and transport headers are reserved. Malformed entries stop startup. [Examples and reserved names](../tools/WelcomePi/README.md#rails-request-headers) |
| `WELCOMEPI_RAILS_TOKEN` | Pi, secret | 64-character hexadecimal station bearer issued in Portal Settings. It authorizes the Eventbrite agenda and protected volunteer JSON even with zero reservation grants. Without it the Pi requests volunteer JSON anonymously and reads the Eventbrite agenda from MongoDB. Rails checks the current token digest on every protected request. [Provisioning and rotation](../tools/WelcomePi/README.md#reservation-attendance-and-station-permissions) |
| `RESERVATIONS_STRIPE_REFRESH_MINUTES` | Pi | Positive whole minutes, default 30. Fallback interval for the combined grants and stripe request or the display-only MongoDB stripe. MQTT changes and reconnects refresh earlier. |

The Pi's systemd service reads `/etc/welcomepi.env`. Its read-only database and
broker accounts are provisioned independently of Rails. See the
[example environment](../tools/WelcomePi/welcomepi.env.example) and
[installation guide](../tools/WelcomePi/README.md).

Automatic updates use anonymous HTTPS on the Pi and require no additional
kiosk environment values. In GitHub Actions, `GITHUB_TOKEN` is the
automatically issued job credential. Only the WelcomePi publishing job requests
`contents: write`. The workflow supplies `TESTED_SHA256` from its verification
job to check the release bytes a second time. Both are workflow-local.

| Variable | Secret? | Requirement and default |
| --- | --- | --- |
| `MLAB_URI`, `LEDGER_URI` | Yes | Both required. Include the Rails source database and Ledger database names in their respective MongoDB URIs. For local checkout screens, the `MLAB_URI` account also needs `find` on `checkout_approvers`, `tool_checkout_requests` and `tool_groups`. |
| `MQTT_HOST` | No | Required broker hostname. |
| `MQTT_TLS`, `MQTT_PORT` | No | TLS defaults to `true` and port 8883. Setting TLS to `false` uses port 1883 by default. Set the port explicitly to override either default. |
| `MQTT_CAFILE` | No | Optional path on the Pi to a readable PEM CA bundle for verifying the MQTT broker. Unset or empty uses system trust. Applies when MQTT TLS and broker verification are enabled. |
| `MQTT_INSECURE` | No | With `MQTT_TLS=true`, `1`, `yes`, or `true` skips broker certificate and hostname verification, including in `check` and `watch-door`. Matching ignores case and surrounding whitespace. All other values and unset resolve to false. Startup logs the supplied false value (or `<unset>`) and its interpretation to stderr and configured syslog. |
| `MQTT_USERNAME`, `MQTT_PASSWORD` | Password | Optional credentials for the broker's subscribe-only kiosk account. |
| `MQTT_CLIENT_ID` | No | Defaults to `welcomepi-<hostname>`. Use a unique ID for each running kiosk. |
| `IOTPLOTTER_FEED_ID` | No | Optional numeric IoTPlotter feed ID, unique per station. Both ID and key must be nonblank after trimming to enable [hourly PN532 counts](../tools/WelcomePi/README.md#hourly-reader-counts). Invalid settings disable reporting. |
| `IOTPLOTTER_API_KEY` | Yes | Optional secret for the matching feed. Used only in the IoTPlotter HTTPS request header. |
| `XDG_RUNTIME_DIR`, `RUNTIME_DIRECTORY` | No | For the IoTPlotter aggregate cache, prefer an existing directory in `XDG_RUNTIME_DIR`. If missing, empty or not a directory, use an existing `RUNTIME_DIRECTORY` (systemd sets `/run/welcomepi`). If neither qualifies or the selected directory cannot be written, use memory only. |
| `SNAPSHOT_TOPIC` | No | WelcomePi snapshot MQTT root or subtree filter. Blank or unset disables it. Uses floorplan filter expansion, both leading-slash spellings, and QoS 2. |
| `SNAPSHOT_MAX_BYTES` | No | Positive whole-number HTTP image size limit in bytes. Defaults to 1,048,576. The independent decoded-image limit is fixed at 2,073,600 pixels. |
| `SNAPSHOT_INSECURE` | No | `1`, `yes`, or `true` skips certificate and hostname verification for snapshot HTTPS requests and redirects. Uses the same case, whitespace, default-false and startup logging rules as `MQTT_INSECURE`. |
| `FLOORPLAN_TOPICS` | No | Comma-separated MQTT roots or subtree filters. Defaults to `floorplan/#`. Each root includes its descendants and both leading-slash spellings. An empty list disables floorplan subscriptions. |
| `FLOORPLAN_DECAY_INTERVAL_SECONDS` | No | Positive whole seconds between lamp decay checks, default 60. Each check subtracts 30 percentage points from each topic that has gone at least 60 seconds without a valid reading. |
| `FLOORPLAN_TILES` | No | Ordered [occupancy tiles](../tools/WelcomePi/README.md#choose-individual-tiles), for example `Laser,wood,Mt`. Match comma-separated names, aliases or codes exactly, ignoring case and surrounding spaces. Empty items are ignored. WelcomePi logs and skips duplicates and unknown entries. With any recognized shop, it uses the bundled sensor aliases for all 16 shops, including hidden ones. Missing or invalid tile files get labeled placeholders. Unset, blank or entirely unknown lists use `FLOORPLAN_SVG_PATH`. Restart after configuration changes. Reload to retry artwork. |
| `FLOORPLAN_SVG_PATH` | No | Complete workshop strip when `FLOORPLAN_TILES` selects no shops. A bare filename selects artwork beside the bundled `shop_indicators_strip_named.svg`. A full path selects a local file readable by the service. Unset or empty uses the bundled default. A missing file produces an error in the configured log and on stderr and the kiosk tries the default. Restart after changing the setting. Run `sudo systemctl reload welcomepi` after editing or restoring the file. |
| `WELCOMEPI_FLOORPLAN_SVG_PATH` | No | [Physical room map](../tools/WelcomePi/README.md#edit-the-room-map) read once at startup. Unset or blank selects the packaged `welcomepi/floorplan.svg`. An absolute path selects a service-readable local SVG. Relative paths resolve beside the packaged map. An unreadable or invalid override logs an error and falls back to the packaged map. If neither loads, only the map is unavailable. Restart the service after changing the file or path. |
| `WELCOMEPI_FLOORPLAN_ON_IDLE` | No | Enable the [physical room activity map](../tools/WelcomePi/README.md#room-activity-floor-plan) on the awake public board while locally occupied and idle. Defaults to false. Accepts `1`, `true` or `yes` ignoring case and surrounding spaces. All other values disable it. The dedicated NDEF card works independently. |
| `WELCOMEPI_FLOORPLAN_IDLE_SNAPSHOTS` | No | Show photos on the automatic map. Same boolean rules, default false. The card view displays available photos. This switch does not disable background downloads, existing QR photos or room colors. |
| `WELCOMEPI_FLOORPLAN_IDLE_MINUTES` | No | Positive whole minutes since startup, the last fresh check-in or local tap before automatic display. Default 10. |
| `WELCOMEPI_FLOORPLAN_OCCUPANCY_MINUTES` | No | Positive whole minutes of local occupancy per live local sensor reading, camera event or distinct floor plan card tap. Default 5. The map closes when all sources expire or clear. |
| `WELCOMEPI_FLOORPLAN_SNAPSHOT_FADE_MINUTES` | No | Positive whole minutes for a map image to fade to white. Default 5, independent of occupancy and QR timing. |
| `WELCOMEPI_LOCATION_PATTERNS` | No | Optional JSON array of case-insensitive regular expressions. A fresh MQTT arrival can trigger a welcome if any expression matches anywhere in its document location (`where`, then `reader`, then the literal `blank:` even when the activity topic identifies a sending reader). Unset allows all locations. An empty array `[]` disables door welcomes. Any fresh check-in still dismisses an open information card. Local fob taps work independently. |
| `WELCOMEPI_I2C_BUS` | No | Linux I²C adapter to probe for a PN532 when present. Defaults to `/dev/i2c-1`. |
| `WELCOMEPI_I2C_ADDRESSES` | No | Comma-separated 7-bit addresses in probe order. Defaults to the standard `0x24`. Set additional addresses only for a known mapping. |
| `WELCOMEPI_NFC_PORT` | No | PN532 UART device path, tried after I²C. The application default is `/dev/serial0`. A fresh Pi 5 install sets `/dev/ttyAMA0` for the 40-pin header. |
| `WELCOMEPI_SYSLOG_HOST`, `WELCOMEPI_SYSLOG_PORT` | No | Leave both unset for local syslog. Set both to a collector IPv4 or IPv6 address and UDP port 1–65535 for direct remote application logs. HDMI cable loss and recovery, MQTT subscription failures, custom Ledger avatar errors, and missing floorplan artwork also appear on stderr in either mode. Rejected floorplan messages go to stderr only. |
| `WELCOMEPI_HDMI_PORT` | No | Defaults to `auto`, the first connected HDMI output. On Pi 4B and Pi 5, `0` selects the socket marked HDMI0 (HDMI-A-1) and `1` selects HDMI1 (HDMI-A-2). A fixed setting waits for that socket if its monitor disconnects. Restart the kiosk service after editing. Installation and [`welcomepi-resolution`](../tools/WelcomePi/README.md#check-and-change-hdmi-resolution) read this setting directly. The command accepts `--hdmi-port 0` or `--hdmi-port 1` for one run. Without an explicit port, an unreadable file requires exactly one connected display. |
| `WELCOMEPI_ROTATION` | No | Defaults to `auto`. Accepted overrides are `left`, `right`, and `normal`. The LAN PNG is upright at 1080 × 1920 for `left`, `right` or an automatic quarter-turn and 1920 × 1080 otherwise. `auto` starts in landscape and remembers the last detected orientation while disconnected. |
| `WELCOMEPI_INSET` | No | Margin in whole pixels on all four edges of the upright HDMI picture and the LAN board in either orientation, including the occupancy strip. Defaults to 0. Use nonnegative values that leave room for content on both. |
| `WELCOMEPI_INSET_LEFT`, `WELCOMEPI_INSET_TOP`, `WELCOMEPI_INSET_RIGHT`, `WELCOMEPI_INSET_BOTTOM` | No | Each replaces the global inset for that edge. An explicit 0 removes that edge's margin. |
| `WELCOMEPI_FONT_STROKE` | No | Extra stroke width on all kiosk text, in whole pixels from 0 (default) to 3. |
| `WELCOMEPI_LAYOUT_INTERVAL_MINUTES` | No | Positive whole minutes between layout and color changes while the public board stays visible. Defaults to 7. Greetings, agendas and details change layout on successive visits. |
| `WELCOMEPI_INFORMATION_REFRESH_SECONDS` | No | Positive whole seconds between reads of an open NFC information card, including impact totals, Skills and Busy Times. Defaults to 300 (five minutes). Tasks shares the hourly bounty feed. Workshop Activity redraws local history once a minute. A relevant MQTT change refreshes an open list within 30 seconds. The impact spotlight rotates every minute independently. A fresh door check-in dismisses the screen immediately. |
| `WELCOMEPI_DIM_AFTER_MINUTES` | No | Positive whole minutes since the last fresh door check-in, distinct local fob tap or qualifying location reading before the public board dims. Defaults to 15. Personal pages and information cards use normal brightness. The four-hour idle timer uses its own activity rules. |
| `LOCATION_NAME` | No | One or more literal substrings to match case-insensitively in topics received through `FLOORPLAN_TOPICS`. Separate names with commas or vertical bars and list any desired aliases explicitly. An integer payload from 1 through 100 resets the dim timer and brightens a dimmed board. The room map also uses these aliases for live local sensor and camera events, including room hints in message bodies when the topic has no matching room. Unset, blank or an empty list disables sensor and camera occupancy at this station. A floor plan card still starts the occupancy timer. |
| `MIN_SCAN_NFC_REMINDER_INTERVAL` | No | Positive whole seconds after a displayed reminder, local card tap, or displayed welcome before another location reading can prompt. Defaults to 509. The first qualifying reading can prompt immediately on the awake public board with a connected reader. |
| `SCAN_NFC_REMINDER_COVERAGE_PERCENT` | No | Percentage of the upright HDMI area inside the configured insets occupied by the scan prompt. Accepts 10 through 100, including fractions. Defaults to 20. Each new prompt picks a position that fits the entire box. |
| `WELCOMEPI_IDLE_DISPLAY` | No | After four hours without a qualifying scan, `black` (default) displays solid black with HDMI active. Set `standby` to put HDMI into standby. A qualifying welcome or local information card wakes the screen in either mode. |
| `WELCOMEPI_OPPORTUNITIES` | No | Positive integer. Defaults to five opportunities on the member agenda. |
| `WELCOMEPI_OPPORTUNITY_MIN_POINTS` | No | Inclusive minimum credit value for volunteer tasks and events on the member agenda. Defaults to `1.0`. Accepts finite nonnegative numbers, including fractions. The public board lists opportunities of any value. |
| `EVENTBRITE_ORGANIZATION_IDS` | No | Comma-separated organization IDs for the kiosk’s member agenda and the impact card’s hosted-event count, matching the Rails sync configuration. Empty includes public occurrences from all synced organizations. The Eventbrite information card reads the portal’s public feed. |
| `SLACKIDS_INELIGIBLE` | No | Match Ledger's excluded Slack user IDs. Accepts a JSON array or quoted brace-delimited set. Defaults to empty. |
| `WELCOMEPI_SLACK_TOKEN` | Yes | Optional. Reading the private Ledger avatar files requires `files:read` and access to the Ledger DM. The kiosk uses the 512-pixel JPEG or a verified full-size copy from the same revision. Without a usable image it draws the rank icon. Tool Discovery uses the same bot to [open a DM](https://docs.slack.dev/reference/methods/conversations.open/) and [attach the collectible](https://docs.slack.dev/reference/methods/files.completeUploadExternal/) with `im:write` and `files:write`. Without this credential the map and card still work, and the kiosk reports a failed send. |
| `WELCOMEPI_TEST_MONGO_PORT` | No | Test suite only. When set, run synthetic data tests on a disposable loopback MongoDB instance using randomly named test databases. Omit for in-memory tests. |

## Mandatory variables

Checkout Required sheet generation also consumes the existing `APP_DOMAIN`
through `ShortUrl.base_url`. The configured origin takes precedence; absent or
blank configuration uses the validated request authority. Invalid/loopback origins
prevent sheet generation with 503; the UI never substitutes a long URL. This
adds no environment variables and changes no requirements, defaults or fallbacks.

| Variable | Secret? | Development | Test | Production | Purpose | Source |
| --- | --- | --- | --- | --- | --- | --- |
| `APP_DOMAIN` | No | Optional for application/mail URLs; absent uses `http://localhost:${PORT:-3002}`. Public shortcode resolution can use the validated request host. Volunteer reviewer DMs require a valid configured non-loopback domain because their background link builder has no request-host fallback. | Same application/mail and shortcode behavior; reviewer-link tests must provide a valid non-loopback domain. | **Required** by `ENV.fetch`; no default. The image build argument defaults to `members.manchestermakerspace.org`, but that build-time value is not persisted as a runtime variable. | Canonical application/mail URL and allowed host. Public shortcode resolution can fall back to the validated request host when absent/blank. Proposed shop RM review DMs build absolute `/volunteer?task=:id` or `/volunteer?event=:id` links through `ShortUrl.base_url`; missing/invalid configuration makes these background deliveries fail and remain retryable, with no localhost or request-host fallback. | [production config](../config/environments/production.rb), [shortcode resolver](../app/controllers/shortcode_resolutions_controller.rb), [short URL service](../app/services/short_url.rb), [volunteer reviewer notifications](../app/services/volunteer_approver_notification.rb) |
| `MLAB_URI` | Yes | Required for the default Mongoid client; no application default. | Required for the default client; `TEST_ENV_NUMBER` is appended to the database name, preserving URI query options. | Required for the default Mongoid client; no application default. | MongoDB connection URI, including the backup task. It also overrides `mongo.uri` for the checkins extraction tool; that tool needs neither when reading `--input-file`. | [checkins extraction tool](../tools/analysis/checkins-extract.py) |
| `SECRET_KEY_BASE` | Yes | Optional; defaults to the literal development key in `config/secrets.yml`. | Optional; defaults to the literal test key. | Required for secure Rails signing; the configuration supplies no fallback. `SECRET_KEY_BASE_DUMMY=1` is used only while Docker precompiles assets. | Rails cookie/message signing key. | [secrets config](../config/secrets.yml) |

## Optional variables

Unless a row says otherwise, an unset value has the same behavior in
development, test, and production: the named integration or override remains
unconfigured. “No default” means Ruby receives `nil`/an empty string; it does
not imply that the feature will work without the value.

| Variable | Secret? | Development | Test | Production | Purpose | Source |
| --- | --- | --- | --- | --- | --- | --- |
| `BACKUPS_FOLDER` | No | No default; required when the backup task uploads its archive. | Same. | Same. | Google Drive destination folder for database backups. This is the consumed spelling; `BACKUP_FOLDER` in `sample.env` is not read. | [Google Drive service](../app/services/service/google_drive.rb) |
| `BGCOLOR` | No | Untinted if unset, blank, grayscale or unsupported. | Same. | Same. | Optional hue for light and dark portal backgrounds. Accepts CSS color names, `#RGB`, `#RRGGBB` and bare `RRGGBB`. Quote values starting with `#` in env files, e.g. `BGCOLOR="#336699"`. Only the hue in degrees reaches clients. The theme controls saturation and lightness. | [PortalBackground](../app/services/portal_background.rb), [runtime configuration](public-resources.MD#public-runtime-configuration) |
| `BT_ENV` | No | No gateway default; absent also marks the UI as development. | Same. | Same; normally `production` for the live gateway/UI label. | Braintree SDK environment. | — |
| `BT_MERCHANT_ID` | No | No default; required for Braintree operations. | Same. | Same. | Braintree merchant identifier. | [Braintree gateway](../lib/service/braintree_gateway.rb) |
| `BT_PRIVATE_KEY` | Yes | No default; required for Braintree operations. | Same. | Same. | Braintree private API key. | [Braintree gateway](../lib/service/braintree_gateway.rb) |
| `BT_PUBLIC_KEY` | No | No default; required for Braintree operations. | Same. | Same. | Braintree public API key. | [Braintree gateway](../lib/service/braintree_gateway.rb) |
| `BUNDLE_GEMFILE` | No | Defaults via `\|\|=` to the repository `Gemfile`. | Same. | Same. | Bundler Gemfile path used by boot and generated executables. | — |
| `CHANNEL_NEW_SIGNUPS` | No | No default; absent gives invitees full-member behavior. | Same. | Same. | Slack signup channel name/ID; when set, invitees start as single-channel guests. | [Slack connector](../lib/service/slack_connector.rb) |
| `CODE_CONDUCT_FOLDER` | No | No default; required by the document workflow. Non-production Google Drive code substitutes `SIGNATURES_FOLDER` for destination IDs. | Same. | No default; used as given. | Destination for signed code-of-conduct documents. | — |
| `CODE_CONDUCT_ID` | No | No default; required by the document workflow. | Same. | Same. | Google Drive source document ID for the code of conduct. | — |
| `CONTRACT_ID` | No | No default; required by the document workflow. | Same. | Same. | Google Drive source document ID for membership contracts. | — |
| `EMAIL`, `MEMBER_ID`, `NAME` | No | No defaults; the member-access Rake task selects the first supplied selector in this order. | Same. | Same. | Select a member for access audit/revocation tasks. | [member-access task](../lib/tasks/member_access.rake) |
| `ENVIRONMENT` | No | Docker build argument defaults to `production`. | Same. | Same. | Sets image `RAILS_ENV` and `RACK_ENV`; it is also an `AppDomainUrl` environment hint if supplied at runtime. | — |
| `FIREBASE_API_KEY` | No | Empty string when absent. | Same. | Same. | Browser Firebase configuration; needed for Firebase sign-in. | [client config](../app/controllers/client_config_controller.rb) |
| `FIREBASE_AUTH_DOMAIN` | No | Defaults to `<FIREBASE_PROJECT_ID>.firebaseapp.com` when project ID is set; otherwise empty. | Same. | Same. | Browser Firebase auth domain. | [client config](../app/controllers/client_config_controller.rb) |
| `FIREBASE_AUTH_TYPE` | No | Defaults to `signInWithPopup`. | Same. | Same. | Browser Firebase authentication method. | [client config](../app/controllers/client_config_controller.rb) |
| `FIREBASE_PROJECT_ID` | No | Empty when absent, disabling usable Firebase configuration. | Same. | Same. | Firebase project used by browser config and server token verification. | — |
| `GDRIVE_INVITES_ENABLED` | No | Enabled only for the exact string `true`; otherwise Drive invite/revoke calls are skipped. | Same. | Same. | Feature flag for Google Drive member permissions. | — |
| `GMAIL_PASSWORD` | Yes | No default; needed with `GMAIL_USERNAME`. | Not read by test mail config. | No default; needed with `GMAIL_USERNAME`. | Gmail SMTP password. | — |
| `GMAIL_USERNAME` | No | Selects Gmail when present (after Mailtrap); absent falls through to generic/local SMTP. | Not read by test mail config. | Selects Gmail when present; absent falls through to generic SMTP or disables delivery. | Gmail SMTP account. | — |
| `GOOGLE_CUSTOMER_ID` | No | Blank or absent defaults to `my_customer`. | Same. | Same. | Google Workspace customer selector. | [Workspace service](../app/services/service/google_workspace.rb) |
| `GOOGLE_EVENTS_CALENDAR_ID` | No | Empty disables Google events. | Same. | Same. | Literal calendar ID, including any `@group.calendar.google.com` suffix. Confirmed public and default-visibility occurrences are eligible for the anonymous events feed. The existing Workspace OAuth account needs writer access for holds, publication, privacy changes and cleanup. | [Staff calendar](eventbrite.md#staff-events-calendar) |
| `GOOGLE_ID` | No | No default; required by Google Drive/Workspace features and document/upload tasks. | Same. | Same. | Google OAuth client ID. | — |
| `GOOGLE_RESERVATIONS_CALENDAR_ID` | No | No default. When blank, every reservation still enqueues a calendar-sync job; synchronization raises immediately, is attempted up to five times (the initial attempt plus four retries), and marks the reservation's calendar sync as failed. | Same. | Same. | Google Calendar ID for reservations. It is required for successful synchronization; a missing ID does not skip the sync. | [reservation calendar](../app/services/service/reservation_calendar.rb), [sync job](../app/jobs/reservation_calendar_sync_job.rb) |
| `GOOGLE_SECRET` | Yes | No default; required with the other Google OAuth credentials. | Same. | Same. | Google OAuth client secret. | — |
| `GOOGLE_TOKEN` | Yes | No default; required with the other Google OAuth credentials. | Same. | Same. | Google OAuth refresh token. | — |
| `GOOGLE_TRANSFER_SHARE` | No | No default; needed when Drive invitations/access management are enabled. | Same. | Same. | Google Drive folder to which members receive writer access. | — |
| `HONEYBADGER_API_KEY` | Yes | No default; absent leaves Honeybadger without an API key. | Same. | Same. | Honeybadger error-reporting credential. | [Honeybadger config](../config/honeybadger.yml) |
| `HONEYBADGER_REPORT_DATA` | No | Defaults to `true` in the Honeybadger configuration. | Same default. Rails CI sets `false` for Playwright so errors stay in the job logs. | Same as development. | Controls whether Honeybadger sends reports. | [Honeybadger config](../config/honeybadger.yml), [Rails CI](../.github/workflows/ci.yml) |
| `ITEMS_PER_PAGE` | No | Unset, blank, nonnumeric, or less than `2` defaults to `50`; otherwise the positive integer is used. | Same. | Same. | Default pagination size. | [pagination concern](../app/controllers/concerns/fast_query.rb) |
| `LOG_TESTS` | No | Not read. | Unset keeps the normal test logger; `true` logs to stdout, any other nonempty value is a log-file path. | Not read. | Test logging destination. | [test config](../config/environments/test.rb) |
| `MAILTRAP_ACCOUNT_ID` | No | Mailtrap is selected only when this and `MAILTRAP_API_TOKEN` are present. If inbox lookup fails, the error is logged; Gmail and generic SMTP are **not** selected afterward. | Not read. | Not read. | Mailtrap account used to discover an inbox. | [development config](../config/environments/development.rb) |
| `MAILTRAP_API_TOKEN` | Yes | Required with the account ID to select Mailtrap; no default. If inbox lookup fails, the error is logged and execution does **not** fall through to another mail provider. | Not read. | Not read. | Mailtrap API credential. | [development config](../config/environments/development.rb) |
| `MAILTRAP_WEBHOOK_SIGNATURE` | Yes | Unset or blank disables signature validation, so unsigned webhook payloads are accepted and processed. | Same. | Same. | Mailtrap webhook signing secret; set it to require valid signatures. | [Mailtrap controller](../app/controllers/mailtrap_controller.rb) |
| `MEMBER_CONTRACT_FOLDER` | No | No default; required by the document workflow, with `SIGNATURES_FOLDER` substituted as the non-production destination. | Same. | No default; used as given. | Destination for signed membership contracts. | — |
| `NODE_ENV` | No | Webpack executables set it to `development` with `\|\|=`. | Same when those executables run. | Same unless supplied. | JavaScript build environment. | — |
| `NPM_TOKEN` | Yes | No default; required only by the publish task's npm step. | Same. | Same. | npm publishing credential interpolated by the shell. | [publish task](../lib/tasks/publish.rake) |
| `OPEN_HOUSE_SCHEDULE` | No | No default; produces a blank external-template placeholder. | Same. | Same. | Text supplied to email-template `open_house_schedule`. | [email template](../lib/service/email_template.rb) |
| `OTP_SECRET_KEY` | Yes | No default or credentials fallback; TOTP encryption/decryption raises when absent. | Same. | Same. | TOTP encryption key, decoded from Base64 and truncated to 32 bytes. | [TOTP service](../app/services/totp_service.rb) |
| `PASSPHRASE` | Yes | No default; required by the publish task. | Same. | Same. | GitHub password/token embedded in authenticated clone URLs. | [publish task](../lib/tasks/publish.rake) |
| `PAYPAL_CLIENT_ID` | No | Defaults to `sandbox_client_id`. | Defaults to `sandbox_client_id`. | No default; required for working live PayPal operations. | PayPal REST client ID. | [PayPal config](../config/paypal.yml) |
| `PAYPAL_SANDBOX` | No | No default. | No default. | Not read by the production PayPal section. | Sandbox payer email address. | [PayPal config](../config/paypal.yml) |
| `PAYPAL_SECRET` | Yes | Defaults to `sandbox_client_secret`. | Defaults to `sandbox_client_secret`. | No default; required for working live PayPal operations. | PayPal REST client secret. | [PayPal config](../config/paypal.yml) |
| `PIDFILE` | No | No pidfile directive when absent. | Same. | Same. | Puma PID file path. | [Puma config](../config/puma.rb) |
| `PORT` | No | Puma defaults to `3000`; Rails development/test URL helpers default to `3002`; Procfile defaults to `3000`. | Same URL-helper and Puma defaults. | Puma/Procfile default to `3000`. | Listening port and local URL-helper port. | — |
| `RACK_ENV` | No | PayPal loader and Procfile default to `development`; webpack uses it as a fallback for `RAILS_ENV`. | No general default outside the launching process. | Docker sets it from `ENVIRONMENT` (whose build default is `production`). | Rack/process environment and an application URL environment hint. | — |
| `RAILS_ENV` | No | Rails tooling normally supplies it; webpack falls back to `RACK_ENV`, then `development`. | Rails test tooling supplies `test`. | Docker sets it from `ENVIRONMENT` (build default `production`). | Rails environment selection and URL environment hint. | — |
| `RAILS_LOG_TO_STDERR` | No | Presence sends Rails logs to stderr and enables error-handler stderr output. | Presence sends Rails logs to stderr. | Only the shared error handler reads it. | stderr logging switch; any present value enables it. | — |
| `RAILS_LOG_TO_STDOUT` | No | Presence sends Rails logs to stdout (and wins after stderr config). | Same. | Presence sends Rails logs to stdout. | stdout logging switch; any present value enables it. | — |
| `RAILS_MAX_THREADS` | No | Defaults to `3`. | Same. | Same. | Puma minimum and maximum thread count. | [Puma config](../config/puma.rb) |
| `RAILS_SERVE_STATIC_FILES` | No | Development already enables public files, so the fallback check normally has no effect. | Test always enables public files. | Presence enables Rails public-file serving; Docker images set it to `true`. | Static-file serving switch. | — |
| `REACT_BRANCH` | No | Docker build argument defaults to `master`. | Same. | Same. | UI repository branch cloned while building the image. | [Dockerfile](../Dockerfile) |
| `REACT_COMMIT` | No | Integration task defaults to `fc1c252d42add1e85f913c19c6df2fb50d8d3d63`. | Same. | Same. | UI commit checked out by the integration Rake task. | [integration task](../lib/tasks/integration.rake) |
| `REACT_REPO_URL` | No | Required Docker build argument; no default. | Same. | Same. | UI Git repository cloned while building the image. | [Dockerfile](../Dockerfile) |
| `REQUIRE_MONGO_TRANSACTIONS` | No | Not used by the application. | Exact `true` fails RSpec suite startup unless MongoDB supports transactions; otherwise tagged examples may skip on standalone. CI sets `true`. | Not used by the application. | Required transaction coverage in CI. | [MongoDB test setup](testing-mongodb.md) |
| `REDIS_URL` | Yes | Initializer/cable defaults to `redis://localhost:6379/0` and `/1`; the Rails cache config passes an absent value through to the store. | Same; parallel tests replace the initializer URI path with `TEST_ENV_NUMBER`. | Same defaults in initializer/cable; production cache config passes an absent value through. | Redis connection for application data, Action Cable, caching, and external templates. | — |
| `RENTAL_AGREEMENT_FOLDER` | No | No default; required by the document workflow, with `SIGNATURES_FOLDER` substituted as the non-production destination. | Same. | No default; used as given. | Destination for signed rental agreements. | — |
| `RENTAL_AGREEMENT_ID` | No | No default; required by the document workflow. | Same. | Same. | Google Drive source document ID for rental agreements. | — |
| `RESERVATION_TOKEN` | Yes | Used only as a fallback when the `reservation_token` SystemConfig value is blank. The endpoints are public only when both values are blank. | Same. | Same. | Optional bearer-like query token protecting reservation agendas; Admin Settings/SystemConfig takes precedence over this environment variable. | [reservation agendas](../app/controllers/reservation_agendas_controller.rb) |
| `RESOURCES_FOLDER` | No | No default; needed when Drive invitations/access management are enabled. | Same. | Same. | Google Drive member-resources folder. | — |
| `SECRET_KEY_BASE_DUMMY` | No | Docker supplies `1` only to the asset-precompile command. | Same. | Same. | Allows Rails asset precompilation without exposing a real production signing key. | [Dockerfile](../Dockerfile) |
| `SIGNATURES_FOLDER` | No | No default; substitutes for each signed-document destination folder. | Same. | Ignored for destination selection. | Safe non-production Google Drive destination. | — |
| `SKIP_EMAILVALIDATION` | No | Presence bypasses email deliverability validation. | Same. | Same. | Email-validation bypass flag. | [email validator](../app/validators/email_deliverability_validator.rb) |
| `SLACK_ADMIN_TOKEN` | Yes | No default; used for privileged Slack calls and as fallback when no bot token exists. | Same. | Same. | Slack user/admin OAuth token. | — |
| `SLACK_BOT_TOKEN` | Yes | No default; preferred for ordinary Slack API calls. | Same. | Same. | Slack bot OAuth token. Required for tool and repair ticket photo uploads and reads with files:write and files:read. No admin token fallback for these files. | [Slack connector](../lib/service/slack_connector.rb), [photo files](../app/services/tool_photo_file.rb) |
| `LEDGER_TOOL_PHOTO_SECRET` | Yes | Unset denies imports. | Same. | Same. | Dedicated high-entropy HMAC key shared only with the Ledger integration. Direct uploads are independent. Keep Rails SECRET_KEY_BASE stable for gallery decryption. | [Ledger imports](../app/controllers/ledger_tool_photos_controller.rb) |
| `SLACK_ENV` | No | Anything except `production` redirects new messages to `test_channel` and marks the UI as development. | Same. | Must equal `production` for real channels and production UI labeling. | Slack safety environment. Volunteer reminder receipts retain the returned conversation ID and production/test destination mode; in-place edits and duplicate cleanup use that ID only when the saved mode matches the current mode. | [Slack connector](../lib/service/slack_connector.rb) |
| `SLACK_INVITES_ENABLED` | No | Enabled only for exact `true`; also requires an admin token. | Same. | Same. | Slack member-invitation feature flag. | — |
| `SLACK_PROFILE_STATUS` | No | Blank/absent defaults to `Xf084350PJ8K`. | Same. | Same. | Slack custom-profile field ID synchronized by the profile task/service. | [profile sync](../lib/service/slack_profile_sync.rb) |
| `SLACK_SIGNING_SECRET` | Yes | When blank, slash commands fail open and accept unsigned requests, events fail closed, and interactions accept unsigned requests only in development. | When blank, slash commands fail open and accept unsigned requests, while events and interactions fail closed. | When blank, slash commands fail open and accept unsigned requests, while events and interactions fail closed. Unsigned commands can enqueue checkout or volunteer jobs, so configure this secret in every deployed environment. | Signing secret for Slack command, event, and interaction requests; the three endpoints do not have identical missing-secret behavior. | [commands](../app/controllers/slack/commands_controller.rb), [events](../app/controllers/slack/events_controller.rb), [interactions](../app/controllers/slack/interactions_controller.rb) |
| `SLACK_TEAM_ID` | No | No default; the connector can discover/store the team ID through other flows. | Same. | Same. | Explicit Slack workspace/team ID. | [Slack connector](../lib/service/slack_connector.rb) |
| `SMTP_ADDRESS` | No | No default; used only when `SMTP_USERNAME` selects generic SMTP. | Not read by test mail config. | Same as development. | Generic SMTP host/address. | — |
| `SMTP_FROM` | No | Defaults to `contact@manchestermakerspace.org`. | Same. | Same. | Default sender address for application and Devise mail. | — |
| `SMTP_PASSWORD` | Yes | No default; used only with generic SMTP. | Not read by test mail config. | Same as development. | Generic SMTP password. | — |
| `SMTP_PORT` | No | Defaults to `587` when generic SMTP is selected. | Not read by test mail config. | Same as development. | Generic SMTP port. | — |
| `SMTP_USERNAME` | No | Selects generic SMTP when present after Mailtrap/Gmail; absent falls back to localhost SMTP. | Not read by test mail config. | Selects generic SMTP after Gmail; absent disables production delivery. | Generic SMTP username. | — |
| `TEST_ENV_NUMBER` | No | When present, changes the Redis database path. | Numeric suffix appended to the MongoDB database name (not URI options); also selects the Redis database. | Same Redis behavior if supplied. | Parallel-test database suffix. | — |
| `TEST_MAIL` | No | Presence selects the test mailer path in application/Devise setup. | No special behavior. | No special behavior. | Development mail-testing switch. | — |
| `TURNSTILE_SECRET` | Yes | Unset or blank bypasses verification. When configured, an outer or Faraday timeout also fails open and accepts the registration; other request/response failures fail closed. | Same. | Same. | Cloudflare Turnstile server secret. Configuring it normally enables challenge verification, but registrations are still accepted whenever the verification request times out. | [Turnstile verifier](../app/services/service/turnstile_verifier.rb) |
| `TURNSTILE_SITE_KEY` | No | Empty/blank disables client Turnstile configuration. | Same. | Same. | Public Cloudflare Turnstile site key. | [client config](../app/controllers/client_config_controller.rb) |
| `USERNAME` | No | No default; required by the publish task. | Same. | Same. | GitHub username for authenticated publish-task clones. | [publish task](../lib/tasks/publish.rake) |
| `VOLUNTEER_BOUNTY_TOKEN` | Yes | Defaults to an empty string. Used when volunteer token protection is enabled. | Same. | Same. | Shared query token for volunteer bounty and leaderboard feeds. JSON also accepts an issued WelcomePi station bearer. | — |
| `VOLUNTEER_BOUNTY_TOKEN_ENABLED` | No | Defaults to `false`. The portal setting `volunteer_bounty_token_enabled` takes precedence. Only exact `true` enables protection. | Same. | Same. | Protects bounty and leaderboard feeds. The virtual tour still shows affected-task titles to guests and omits board links when protection is enabled. | [Feed access](../app/controllers/concerns/volunteer_feed_access.rb), [tour](../app/services/tour_catalog.rb) |
| `VOLUNTEER_TASK_MAX_CREDIT` | No | Defaults to `2.0`; portal setting `volunteer_task_max_credit` takes precedence. | Same. | Same. | Existing fallback for the maximum credits when creating an ordinary volunteer task, exposed numerically as `volunteer_task_max_credit` in public `/api/config` for form guidance. Existing task edits and volunteer events are uncapped; linked repair-bounty creation uses separate `ticket_bounty_max_credit`. No variable, default, or precedence change. | [volunteer task model](../app/models/volunteer_task.rb), [client config](../app/controllers/client_config_controller.rb) |
| `WIKI_URL` | No | Blank/absent defaults to `https://wiki.manchestermakerspace.org`; trailing slashes are removed. | Same. | Same. | Public wiki base URL. | [wiki URL builder](../app/services/wiki_url_builder.rb) |

### External email-template document IDs

The following optional, non-secret Google document IDs are looked up
dynamically through `ENV[env_key]` from
[`TEMPLATE_ENV_KEYS`](../lib/service/email_template.rb). Each has no default.
It is required only when its named externally editable template is refreshed,
rendered without a cached copy, populated, or restored. Callers that request a
fallback can use the repository template when retrieval fails.

| Variable | Variable | Variable |
| --- | --- | --- |
| `EMAIL_PASSWORD_CHANGED_ID` | `EMAIL_WELCOME_ID` | `EMAIL_WELCOME_MANUAL_ID` |
| `EMAIL_MEMBER_REGISTERED_ID` | `EMAIL_NEW_SUBSCRIPTION_ID` | `EMAIL_FAILED_PAYMENT_ID` |
| `EMAIL_CANCELED_SUBSCRIPTION_ID` | `EMAIL_HOUSEHOLD_DISBANDED_PRIMARY_ID` | `EMAIL_HOUSEHOLD_DISBANDED_SECONDARY_ID` |
| `DOC_RESERVATION_REMINDER_ID` | `DOC_VOLUNTEER_CREDIT_AWARDED_ID` | `DOC_VOLUNTEER_CREDIT_DISCOUNT_EARNED_ID` |
| `DOC_VOLUNTEER_CREDIT_DISCOUNT_PROGRESS_ID` | `DOC_VOLUNTEER_CREDIT_REVERSED_ID` | `DOC_VOLUNTEER_BRAINTREE_REVIEW_ID` |
| `DOC_VOLUNTEER_DISCOUNT_APPLIED_MEMBER_ID` | `DOC_VOLUNTEER_DISCOUNT_APPLIED_ADMIN_ID` | `DOC_VOLUNTEER_DISCOUNT_NO_SUBSCRIPTION_ID` |
| `DOC_VOLUNTEER_DISCOUNT_ERROR_ID` | `DOC_HOUSEHOLD_DISBANDED_PRIMARY_ID` | `DOC_HOUSEHOLD_DISBANDED_SECONDARY_ID` |
| `DOC_HOUSEHOLD_DISBANDED_ADMIN_ID` | `DOC_MEMBER_REVIEW_ORIENTATION_ID` | `DOC_MEMBER_REVIEW_NO_PURCHASE_ID` |
| `DOC_MEMBER_REVIEW_PAYPAL_ID` | `DOC_MEMBER_REVIEW_MISSING_CONTRACT_ID` | |
| `EMAIL_MEMBERSHIP_EXPIRING_SOON_ID` | `EMAIL_MEMBERSHIP_EXPIRED_ID` | |
| `EMAIL_FOB_REMINDER_ID` | `EMAIL_SIGNUP_REMINDER_ID` | |
| `EMAIL_HOUSEHOLD_INVITATION_ID` | `EMAIL_HOUSEHOLD_JOINED_ID` | |

Comment-only environment examples are intentionally excluded because
executable code does not retrieve them.

## Repair ticket channel

| Variable | Secret | Required/default | Behavior |
| --- | --- | --- | --- |
| `SLACK_TICKETS_CHANNEL` | No | Optional; blank disables central publication | Initial channel ID or name, overridable under System settings → Slack (stored as `slack_channel_tickets`). A saved blank override disables publication even when this environment variable is set; no default channel is used. Channel for every new ticket and threaded updates, including full notes. Bounties broadcast replies. Independent of public visibility and per-ticket shop announcements. Bot must be able to post/read its messages. Existing `SLACK_ENV` development redirection applies. Picture attachments use `SLACK_BOT_TOKEN` with file read/write permissions even when central sharing is disabled. Signed channel messages require the configured or discovered `SLACK_TEAM_ID`. Direct photo replies match the configured ticket channel. Forward invitations and the Open Tickets canvas require production message routing and distinct, resolvable ticket and RM channel IDs. The canvas includes private ticket descriptions. A shared destination gets a single central post in place of duplicate RM alerts. |

`ticket_open_limit` is a positive-integer SystemConfig setting, default 10, editable only by admins; it is not an environment variable. /fix always requires SLACK_SIGNING_SECRET, including development.

## Eventbrite integration

`EVENTBRITE_WEBHOOK_PATH` is an optional private receiver path (blank disables it),
with a leading `/`, no trailing `/`, hostname or query string, and a final segment
of at least 32 random letters, digits, `_` or `-`. Reserved prefixes are `/api`,
`/assets`, `/billing`, `/slack`, `/members` and `/rails`. Invalid paths disable the
receiver with a nonfatal warning that omits the value; Rails and scheduled tasks
continue booting. A valid configured path requires
`EVENTBRITE_API_KEY` (private OAuth bearer token). `EVENTBRITE_ORGANIZATION_IDS`
is an optional comma-separated organization allowlist: blank/unset allows any
organization accessible through the token; a nonempty value restricts imports,
signup choices and staff history to those IDs. Backfills discover organizations
through the API when the allowlist is blank and snapshot the IDs for that run.
No credential or receiver URL is public
runtime configuration. Restart Rails for route changes and redact upstream access
logs. API/backfill use requires the token even with webhooks disabled.
Manual task inputs: `NAME_INCLUDE`/`NAME_EXCLUDE` are optional case-insensitive
literal event-name substrings for Events/Orders; `CHANGED_SINCE` is an optional UTC
ISO8601 timestamp or `last` for Attendees (omitted means full); `RESUME_RUN_ID`
resumes persisted criteria. See [Eventbrite operations](eventbrite.md).

### Eventbrite Slack consumers

`EVENTBRITE_MEMBER_DISCOUNT_CODE` is optional (blank/unset disables it). When any
current ticket class name or description contains `member`, case-insensitively,
Slack event registration links include the URL-encoded `discount` query parameter.
Series overflow links include it when any represented public occurrence qualifies.
Existing query parameters and fragments are retained; an existing `discount` is
replaced. The code is read server-side by web/worker/task processes and is shared
in those Slack links, never through public `/api/config`. Configure the matching
discount in Eventbrite; this does not create or validate provider discount codes.
Restart the affected processes after changing their environment; existing messages
receive the new link when refreshed, rather than immediately on an environment change.

Existing SLACK_BOT_TOKEN/SLACK_ADMIN_TOKEN token selection and SLACK_ENV test-channel
redirection also apply to Eventbrite messages. The destination override is the
SystemConfig key slack_channel_upcoming_events (blank/unset: upcoming-events).
The Rake horizon is a positional days argument, not an environment variable.
