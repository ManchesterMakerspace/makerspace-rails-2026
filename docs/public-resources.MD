# Public Resources

## Gift signup links

Public `GET /signup` serves the portal shell. A certificate QR opens
`/signup#gift=<14 digits>`. The fragment stays in the browser and is cleared
on capture. After account creation or sign-in, agreements and explicit
confirmation, React submits the code in the authenticated redemption POST body.
Only the purchaser can GET the private PDF for an available gift. There is no
public validity lookup. When the feature is enabled, public `GET /api/config`
returns `gift_certificates_enabled: true` and the boolean
`gift_certificate_redemption_enabled` for ordinary signup, which defaults to
false and remains false when redemption requirements are missing. Rails
checks the signed-in actor separately on redemption. Authenticated Home
includes only the acting member's `giftCertificates.canPurchase` and
`giftCertificates.canRedeem` booleans. Links to `/gift-certificates#buy`
and `/gift-certificates#redeem` focus the corresponding panel. Configuration
diagnostics and plan IDs are restricted to admins and Board members.
See [Gift certificates](gift-certificates.md).

## Member Orientation

Authenticated `GET /api/home` includes `memberOrientationUrl` (web URL or null). The portal links it on signup completion and on later visits while awaiting activation. `GET /api/admin/system_configs` includes the effective `member_orientation_url` or null. Admins can `PUT /api/admin/system_configs/update_setting` with key `member_orientation_url` and a string value. Blank restores the environment default. Success returns the key and effective value (empty string if unset). Invalid addresses return 422 and a board member without admin access receives 403. Authentication and TOTP requirements are unchanged.

## Tool photographs

- Public tool HTML, including `GET /tool/:id/public.html`, ends with the
  [daily photograph](public-catalog.md#daily-tool-photo) when available.
  Anonymous `GET /api/tool/:id/public/photo/:key` takes a tool ID and
  selected opaque photo ID. It serves JPEG, redirects to a replacement on
  confirmed loss, or returns 404/503. Only successful images are cacheable
  for up to seven days. Public JSON and SVG do not expose gallery data.
- Signed-in `/workshops?findTool=<tool-id>` opens the gallery and map.
  See [member API and controls](checkout.MD#tool-galleries).
- Machine-only `POST /api/integrations/ledger/tools/:id/photos` takes
  signed JSON and returns a photo ID. [Signing and retries](jobs-tasks-services.MD#tool-photo-storage-and-validation)
  do not use member sessions.

## Ticket photographs and Slack events

`POST /slack/events` accepts signed Slack `file_deleted` and channel
`message` events, including private groups. Workspace and channel checks
restrict ticket imports and forward invitations. See [the Slack flow](fix-tickets.MD#direct-replies-and-forwarded-messages).
`POST /api/fix_tickets/photos` stages an authenticated member's base64 photo
with an upload ID. An unsuccessful selection returns a safe `failureReason`.
Authenticated `POST /api/fix_tickets/photo_failure` accepts a JSON `code`
(`read`, `network`, `response`, `too_large` or `session`) to audit a browser
failure without collecting any file or diagnostic text. It returns 204 on
success, 401 without a session or 422 for an unknown code.
`GET /api/fix_tickets/:id/photos/:photo_id` returns a
non-cacheable inline JPEG only after checking current ticket access.
Ticket photos are excluded from the public catalog and volunteer feeds.

## Reservation announcement interactions and shop settings

`POST /slack/interactions` additionally accepts signed message `block_actions`
with action ID `reservation_open` and a shop ID value. Slack signature and replay
checks remain mandatory; the server resolves the clicking Slack user to an active,
unexpired linked member before opening the existing reservation modal. Invalid
or ineligible attempts receive private modal guidance. No reservation is created
by the button itself. The announcement's response URL is not used for outcome
replacement; later outcomes are delivered by DM.

Authenticated shop JSON adds Boolean `slackAnnounceEmptyReservations`, default
false. Existing `/api/admin/shops` create and `/api/admin/shops/:id` update accept
`slack_announce_empty_reservations` (JSON camel input is transformed normally).
Omitting it during update preserves the saved value. Existing shop-scoped RM,
admin/board authorization, session/TOTP, and CSRF requirements are unchanged.
`GET /api/admin/system_configs` lists `reservation_slack_announcements`, accepted
by the existing `POST /api/admin/system_configs/run_job` endpoint.

The resulting Slack summaries contain reservation titles, member names, resources,
times, and statuses in their configured destination channels, and grant those
destinations read access to the linked shop agenda canvas. They add no anonymous
Rails route or new public reservation representation. See
[daily announcements](reservations.MD#daily-channel-announcements).

## Authenticated paid membership representation

`GET /api/members/:id/continuous_paid_membership` returns only
`continuousPaidMembershipMonths`, `revision` and `estimated` as JSON. It requires
a normal authenticated, TOTP-complete session and permits self, Admin or Board;
it is not public, and Resource Manager alone grants no other-member access.
`PUT /api/admin/members/:id/continuous_paid_membership` requires Admin and CSRF,
accepts desired whole months, expected revision and required reason, and returns
the same representation (422 invalid/ineligible, 409 stale). Neither route exposes
payment history or adds balance fields to generic member representations. See
[contract, counting and rollout](continuous-paid-membership.md).

Authenticated member/admin invoice lists also recognize confirmed cash/check
receipts held until first-fob issuance as paid: `settled=true` includes them,
`settled=false` and `pastDue=true` exclude them. `pastDue=false` includes them;
the serialized receipt has `settled: true`, `pastDue: false` while paid months
remain zero until the duration is released. Existing invoice role scopes apply.

This document is the source-of-truth inventory for public, deep-linkable Rails
resources owned by this repository. Add a row whenever a server-rendered page or
API endpoint is intentionally usable without a member session, and link a feature
document that follows the structure below.

| Route pattern | HTTP method | Intended audience/device | Authentication or token behavior | Supported formats | Required parameters | Optional parameters | Owning controller | Feature document |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `/api/tour` | `GET` | Visitors and signed-in members | Optional member session, pending TOTP returns 401 | JSON | None | None | `TourController#index` | [Virtual makerspace tour](public-catalog.md#virtual-makerspace-tour) |
| `/api/tour/tools/:id` | `GET` | Visitors and signed-in members | Optional member session, pending TOTP returns 401. No board token accepted | JSON | `id` (path, tool MongoDB ID) | None | `TourController#tool` | [Tool details and bounty links](public-catalog.md#virtual-makerspace-tour) |
| `/api/public/shop_colors` | `GET` | WelcomePi and public catalog consumers | No member session or token | JSON | None | None | `PublicCatalogController#shop_colors` | [Shop colors](public-catalog.md#shop-colors) |
| `/api/config` | `GET` | Portal browser/PWA/native clients before login | No member session | JSON | None | None | `ClientConfigController#index` | [Runtime configuration](#public-runtime-configuration), [environment variables](environment-vars.MD) |
| `/api/members/sign_in` | `POST` | Portal browser/PWA/native clients | Password authentication or existing session/remember cookie; CSRF protected; TOTP may be required | JSON | `member.email`, `member.password` for credential login; empty body for restoration | `member.rememberMe` (default false, phones only) | `SessionsController#create` | [Authentication](authentication.md) |
| `/api/auth/firebase_login` | `POST` | Portal provider-login clients | Verified Firebase credential; CSRF protected; TOTP may be required | JSON | `id_token` | `rememberMe` (default false, phones only) | `FirebaseAuthController#login` | [Authentication](authentication.md) |
| `/manifest.webmanifest`, `/service-worker.js`, `/offline.html`, `/pwa-icon-192.png`, `/pwa-icon-512.png` | `GET` | Installable member portal | Public static files. The manifest references 192×192 and 512×512 PNG icons. The offline page contains no member data. Legacy clients can still fetch `/pwa-icon.png`. | Manifest JSON, JS, HTML, PNG | None | None | Static public file server | [NFC/mobile deployment](../../makerspace-react-2026/docs/nfc-mobile.md) |
| `/api/shortcodes/:code` | `GET` | MMS Portal QR scanner and public API consumers | No session; destination retains its authorization | JSON | `code` (path) | None | `ShortcodeResolutionsController#show` | [Shortcode resolution](shortcode-resolution.MD) |
| `/reservations/agenda` | `GET` | Shop displays, kiosks, and direct browser/API consumers | No member session; optionally requires `token` when a reservation token is configured | HTML, JSON | `shop` (query) | `tool`, `token` (query); `.json` extension or JSON `Accept` header | `ReservationAgendasController#index` | [Shop and tool reservations](reservations.MD#public-reservation-agenda) |
| `/api/rental_spots/:id/public` | `GET` | QR/deep-link visitors and Member Portal pre-login landing pages | No member session or token | JSON | `id` (path; MongoDB ID or spot number) | None | `RentalSpotsController#public_show` | [Public rental spots](rental-spots.MD) |
| `/volunteer/bounties` | `GET` | Public displays, integrations, and prospective volunteers | Anonymous when unlocked. When locked, shared query token for all formats or a WelcomePi bearer for JSON | HTML, JSON, XML | None | `shop`, `token`, optional JSON `view=welcomepi` | `Volunteer::BountiesController#index` | [Public volunteer resources](volunteer-public-resources.MD#bounties) |
| `/volunteer/leaderboard` | `GET` | Public displays, browsers, and integrations | Same volunteer access checks as bounties | HTML, JSON | None | `token`, optional JSON `view=welcomepi` | `Volunteer::LeaderboardController#index` | [Public volunteer resources](volunteer-public-resources.MD#leaderboard) |
| `/api/welcomepi/eventbrite/agenda` | `GET` | WelcomePi personal agenda | Current WelcomePi station bearer, including stations with zero grants | JSON | None | None | `WelcomepiEventbriteController#agenda` | [Agenda and cache behavior](volunteer-public-resources.MD#welcomepi-display-feeds) |
| `/eventbrite/events` | `GET` | Visitors, displays and integrations | No member session or token | HTML, JSON, XML by suffix or `Accept` | None | `max_days` (default 31), `min_tickets_remaining`, `name`, `notname` | `PublicEventbriteEventsController#index` | [Public Eventbrite feed](volunteer-public-resources.MD#eventbrite-events) |

## Public runtime configuration

`GET /api/config` can include an integer `background_hue` from 0 through 359,
including zero for red. The React shell supplies the same number in the
`background-hue` meta tag before the application loads. Both omit the field
when [`BGCOLOR`](environment-vars.MD) is unset, achromatic or unsupported.
No raw environment color or user preference appears in either response.
Clients can use their normal light or dark background when the field is absent.

The [PWA manifest](../public/manifest.webmanifest) uses a fixed neutral launch
color and opaque icons. The portal resolves the device's saved
`makerspace.appearance` preference (System, Light or Dark) before first paint.
System follows `prefers-color-scheme`. The [offline page](../public/offline.html)
also reads `makerspace.backgroundHue` from the last successful shell or configuration
load, falling back to untinted system colors when storage is unavailable.
The service worker caches only the offline document and the two manifest icons. API responses,
authenticated pages and mutations remain network-only.

`GET /api/config` includes numeric `volunteer_task_max_credit`, the effective
ordinary task-creation maximum from the portal setting or existing environment
fallback (default `2.0`). This is safe public form guidance; the server remains
authoritative. Existing task edits and volunteer events remain uncapped, and
linked repair-bounty creation retains its separate maximum. Existing public
Firebase, wiki, app-domain, and optional Turnstile settings are unchanged; no
credential or private provider payload is added. See the executable
[configuration contract](../spec/api/client_config_spec.rb).

## Volunteer task weekdays and Home opportunities

Authenticated task JSON adds nullable integer `dayOfWeek` (`0` Sunday through
`6` Saturday, or `7` for Sunday or Monday on recurring tasks). Admin task create/update accepts `day_of_week` (or normal camel
JSON input); omission preserves the existing value on update, while null/blank
clears it. The restriction applies only to new claims on multi-use parent tasks
and uses `America/New_York`; role authorization, CSRF, prerequisites, and
existing-claim actions are unchanged. The public `/volunteer/bounties` JSON/XML
feeds add snake-case `day_of_week` and omit tasks unavailable on the current
Eastern weekday. Recurring cooldowns expire at midnight Eastern on the saved
next available date. See [public volunteer feeds](volunteer-public-resources.MD).

`GET /api/home` still requires the current member's completed session/TOTP and
returns `private, no-store`. `availableVolunteerOpportunities` is one flat array
of up to five eligible tasks matching today's weekday, followed by up to five
other eligible tasks/events; each group sorts by credits descending, title, and
ID. All weekday-priority candidates are removed from the second pool, including
those beyond its first five. Existing active-member and claim/attendance
eligibility applies. The recommendation item shape is unchanged; no extra
weekday field or separator is added to this Home array.

Admin task/event validation errors preserve HTTP 422 and
`{status, error: "unprocessable_content", message}`, with concise human
`message` and additive `errors` field arrays. Task creation still enforces its
existing maximum; existing task edits and event credits remain uncapped. See
[task](../spec/api/volunteer_task_responses_spec.rb),
[event](../spec/api/volunteer_event_responses_spec.rb), and
[Home](../spec/api/home_spec.rb) executable contracts.

## Repository boundary

### WelcomePi LAN resources

The public HDMI/LAN board includes a station's configured reservation stripe, with booking title, member's first name and last initial, resources, status and local times. Personal scan confirmations appear only on HDMI. Station-authenticated JSON endpoints are `GET /api/welcomepi/station?hours=8` for grants and scoped stripe rows, `POST /api/welcomepi/reservations/display` for public display rows or a verified fob owner’s list, and the reservation `preview` and `confirm` POST endpoints for attendance. Preview requires a fob UID. Confirmation also requires the short-lived preview token. Managing stations and replacing tokens requires an authenticated admin portal session. [Station access](../tools/WelcomePi/README.md#reservation-attendance-and-station-permissions)

The entrance Pi serves these read-only resources directly over HTTP on port 8080.
Anyone with network access to that port can use them without credentials or parameters.

| Method and path | Response |
| --- | --- |
| `GET /index.html` | HTML signage viewer with a 180-second refresh interval. |
| `GET /index.image` | Full-brightness public board PNG from RAM. It is upright at 1080 × 1920 for `WELCOMEPI_ROTATION=left`, `right` or an automatically detected quarter-turn and 1920 × 1080 otherwise. Automatic rotation retains the last detected orientation across disconnection. A snapshot shown on the physical public board can replace its QR until the HDMI overlay expires. Personal frames stay on HDMI. The board and workshop occupancy lamps fit inside the configured pixel insets. Returns 503 with `Retry-After: 5` until the first image is ready. |
| `GET /stats.html` | HTML daemon statistics, main script modification time, scan times, and MQTT receipts. **MQTT subscriptions** shows the current status and exact failed or unconfirmed filters, including missing acknowledgment entries. A fully successful acknowledgment clears the list. Workshop rows show combined color and opacity, latest receipt in Eastern time, topic and 24-byte payload preview, newest first. Recent Unparsed messages lists the six most recent distinct failures across snapshots, floorplan and Mongo change topics, with their receipt times and exact topics. Snapshot rows show the full original payload and specific error. Other rows show a 24-byte preview. |

The **IOTPlotter** row on `/stats.html` shows `unconfigured` or links to the station's IoTPlotter feed. The link shows **Awaiting first upload** or the latest attempt's Eastern timestamp. An in-progress upload or failure adds status text, including the HTTP code and a bounded, escaped error preview for rejected requests.

All three endpoints send `Cache-Control: no-store`. The image includes the names
and arrival times normally visible on the public board. See the
[WelcomePi operator guide](../tools/WelcomePi/README.md#view-the-board-and-daemon-statistics-on-the-lan).

### Rails and the Member Portal

The portal serves the public **Virtual makerspace tour** at `/tour` through
the React app shell. Both tour APIs return `private, no-store` on success.
Guest tool details contain available bounty titles even when the volunteer
board requires a token. Only unlocked boards receive guest links. Signed-in
viewers get direct links to tasks they can claim. The tour does not grant
access to ticket details, board tokens or management endpoints. See the
[executable tour contracts](../spec/api/tour_spec.rb).

Checkout Required sheet generation uses authenticated POST endpoints at
`/api/shops/:id/checkout_required_sheet` and
`/api/tools/:id/checkout_required_sheet`, with optional `copies` (1 or 2, default
2), SVG success and JSON errors. After authentication, hidden and missing
resources return the same generic 404 before resource-scoped authorization.
These are not public download URLs. Their printed shortcode QRs resolve to the
existing public shop/tool HTML pages;
public visibility and destination authentication remain unchanged. See
[printable sheets](checkout.MD#printable-checkout-required-sheets) for permissions,
formats, errors and printing behavior.

Rails API and server-rendered routes are inventoried here. Member Portal routes
resolved by the catch-all `get '*path'` belong to `makerspace-react-2026` and
must be inventoried in that repository instead. Once the frontend inventory has
a stable location, link this inventory to it and add a reciprocal link there.

## Standard feature-document structure

Every linked feature document must use these sections, in this order:

1. **Purpose** — what the resource provides and why it is public.
2. **Canonical URL** — route pattern and preferred link form.
3. **Audience** — people, displays, scanners, or integrations it supports.
4. **Authentication and token handling** — session requirements, token source,
   precedence, comparison, and failure behavior.
5. **Identifiers and query parameters** — required and optional inputs,
   matching rules, defaults, and encoding.
6. **Formats** — representations and content negotiation.
7. **Response and error behavior** — payload/display contract and status codes.
8. **Examples** — safe, copyable requests and representative responses.
9. **Privacy considerations** — data exposed and safe deployment/link handling.
10. **Operational configuration** — settings, environment variables, caches,
    jobs, or dependencies needed to operate the resource.

Keep feature-document filenames and links consistent with the established names in this inventory.

## Repair-ticket availability and authenticated links

Public tool JSON/HTML and public shop tool lists include tool out_of_service. Public shop JSON and the nested shop in tool JSON also include the shop out_of_service flag. Shop pages, tool pages, and the fallback workshop directory show shop outage warnings. Outage notes and Slack receipts remain excluded from public projections, as do ticket data and reporter identity. Hidden restrictions are unchanged. Tool/shop HTML and JSON use public, max-age=0, s-maxage=0, must-revalidate; QR SVGs retain stable-image caching. Both shop and tool availability participate in ETags/render-cache digests.

Reservation agenda JSON reports `shopOutOfService` and `toolOutOfService`
separately, with `outOfService` true if either is true. Without a tool filter,
`toolOutOfService` is false. HTML displays the applicable shop/tool warnings while
retaining existing reservations.

`/fix-tickets`, `/fix-tickets/:id`, and `/volunteer/tasks/:id` are authenticated portal routes. Public (read-only) tickets require an active unexpired member, not an anonymous browser. Existing shortcode mappings may target the authenticated bounty detail route; resolving a shortcode does not bypass target authorization. Unauthenticated bounty feeds do not include source-ticket content.

`/tools/:id/request-checkout` and `/tools/:id/check-out-member` are authenticated app-shell routes linked from the public tool page. A signed-out visitor is redirected to `/login?return_to=` the same path, and nothing is created by visiting either. `check-out-member` is for approvers: after sign-in the app opens that tool's Workshops entry with the Check Out Member dialog. The public tool page shows its link only for tools that require a checkout.

The proposed volunteer review notification rollout uses authenticated React
links `/volunteer?task=:id` and `/volunteer?event=:id`. They select the exact task
claim (including a child claim) or event for review. Login and per-resource authorization apply.
Checkout approvers use the scoped task review screen. `GET /api/volunteer/task_reviews` optionally filters by `task_id`. `POST /api/volunteer/task_reviews/:id/decision` accepts the displayed `claim_token`, a decision of `verify`, `release` or `reject`, and a reason for release or rejection. They are handled by the portal
catch-all, add no public Rails endpoint, and do not allocate shortcode records.
Background reviewer DMs build their absolute origin from `APP_DOMAIN` and require
deploying the matching Rails notification service and React selection handling.
See [the volunteer handbook](../../makerspace-react-2026/docs/VolunteerCredit.MD#notification-matrix)
and [the job inventory](jobs-tasks-services.MD#volunteer-approval-reminders).

The authenticated `DELETE /api/admin/volunteer_tasks/:id` requires an admin or
board member. It returns 204 after finalizing outstanding claimant and approval
reminders, 422 for linked ticket bounties, and 503 (`error: service_unavailable`)
when claimant delivery is in progress or finalization fails. A 503 preserves
the task and its saved receipts. Retry deletion after delivery recovers. See the executable
[task response contracts](../spec/api/volunteer_task_responses_spec.rb) and
[generated API specification](../swagger/v1/swagger.json). No anonymous route is
added by this workflow.

## Authenticated checkout expiration contracts

Existing tool/group writes accept checkout_training_plan_url (blank clears);
tool writes additionally accept checkout_expiration_years (null or 1–5).
Existing serializers expose camelCase fields. Checkout responses include
expiresOn (ISO date/null), expirationRevision, expirationStatus
(active/expired/revoked/history), checkoutTrainingPlanUrl, renewedFromId,
supersededById, canManageExpiration, and canRenew. Request responses include
the requested resource's checkoutTrainingPlanUrl.

PATCH /api/admin/tool_checkouts/:id/expiration accepts expires_on (ISO date or
null) and expiration_revision, returning the updated checkout.
POST /api/admin/tools/:id/checkout_expirations accepts expires_on (future ISO
date), returning { affectedCount }. Both require a signed-in admin/board or
shop-scoped RM. Invalid input is 422, missing resources 404, unauthorized scope
403, and stale/historical individual targets 409; unauthenticated access is 401.
List status=expired/history exposes explicit views. active=true means valid
current checkouts; active=false retains its revoked-only meaning.

GET /api/admin/system_configs adds checkout.checkout_expiration_notice_days
and checkout.can_manage. PUT /api/admin/system_configs/update_setting accepts
key=checkout_expiration_notice_days and a whole-number string >=4 (admin-only).
POST /api/admin/system_configs/run_job accepts key=checkout_expiration_notice
(admin-only), returning the existing queued acknowledgment. No anonymous route
or public configuration secret is added. Portal renewal links use the existing
/tool-checkouts?mode=self-service route.

GET /api/admin/system_configs also returns the flags fob_reminder_enabled and
signup_reminder_enabled and a reminders group (fob_reminder_days,
signup_reminder_days, strings). PUT update_flag accepts the two flags, PUT
update_setting accepts the two days keys (a whole number from 1 to 14, else 422),
and POST run_job accepts key=member_reminders. Admin and board only, like the other
settings; no anonymous route is added.

PUT update_setting also accepts key=slack_conflict_scan_size (a whole number from 10 to
500, else 422; default 200), the number of Slack accounts one request of the Slack
identity conflicts check looks at. GET /api/admin/slack_identity_conflicts now returns
scan_size, live_check may be scanning, and a progress object accompanies it while a
check is under way; see jobs-tasks-services.MD. Still admin and board only.

GET /api/admin/system_configs also returns the flags weekly_membership_report_enabled and weekly_usage_report_enabled
(both off by default) and lists the weekly_membership_report and weekly_usage_report jobs; PUT update_flag accepts
those flags and POST run_job accepts key=weekly_membership_report and key=weekly_usage_report. Its slack group adds slack_channel_membership (default membership), the open
channel for the weekly renewal list, which PUT update_setting accepts. Admin and board only; no anonymous route
is added.

Households: the primary of a household plan invites a second adult by email. Signed-in routes (snake_case JSON):
GET /api/household (state, seats, open invitations, whether and why not they can invite), POST /api/household/invitations
(`email`), POST /api/household/invitations/:id/resend, DELETE /api/household/invitations/:id (cancel, frees the seat),
POST /api/household/invitations/preview and POST /api/household/invitations/accept (both `token` in the body) for the invited
person, who must be signed in with the invited email. The token is never in a path or query string, so it stays out of request
logs. One public route, POST /api/household_invitations/lookup (`token`, no session), returns only the inviter's first name and
last initial, the invited email, the status and the expiry; 404 for an unknown link. Once an invitation is cancelled, expired or
used, the public lookup and the preview return only its status (no names, email or address). Invite and Resend answer 429 when
sent again within a minute or past the daily limits. The page the emailed link opens is `/household/join#token=` (public; the
token is in the URL fragment, which the browser does not send to the server: it asks the person to sign in or create a free
account, then shows the address they must match and a Join button). GET /api/invoice_options and the admin option form carry `householdSize`.
Admin POST /api/admin/groups and POST /api/admin/groups/:id/add_member return `size`, `seatsUsed`, `paymentAccepted` and invitations,
and add_member accepts `addressOverrideReason` (admin only, recorded in the audit log with both addresses).

Rentals: a rental's `status` may now be `awaiting_verification` (the member says they have vacated; the spot stays
held). DELETE /api/rentals/:id/cancel with vacated=true and POST /api/rentals/:id/mark_vacated by the rental's own
member now set it, instead of cancelling. New POST /api/rentals/:id/verify_vacated lets a resource manager,
board member or admin (not the rental's own member) confirm the space is empty: it cancels the rental. 422 unless
the rental is awaiting verification; 403 for anyone else. POST run_job also accepts key=rental_vacating_check.
Staff calling mark_vacated on another member's vacating rental still cancels it at once.

## Volunteer analytics timezone

`GET /api/admin/analytics/volunteer_summary` requires an admin or board session.
Its optional `year` filters approved credits and completed tasks using UTC calendar
year boundaries, matching the UTC month grouping regardless of the server timezone.
The pending-credit count remains global. Omitting `year` returns all-time activity.

## Eventbrite resources

The public `GET /eventbrite/events` feed combines ongoing and future Eventbrite and Google occurrences.
Google entries require confirmed status and public or default visibility on the configured calendar.
A linked occurrence appears once through Eventbrite. Both sources honor the title and date filters.
Google-only rows bypass the ticket minimum. A whole venue of **silent reminder** on either
copy hides the occurrence from all three representations, ignoring case and surrounding whitespace.
The HTML header pairs the makerspace logo with **Upcoming events**. Each listing shows the event title, an available thumbnail, and the local start time or all-day dates. A linked title opens the provider's event page in a new tab.
Events with zero tickets remaining show **SOLD OUT** in red.
Successful HTML responses have a four-hour public cache lifetime. JSON and XML have a two-hour lifetime. The feed varies on `Accept`.
See the [public feed catalog](volunteer-public-resources.MD#eventbrite-events) for eligibility, fields and examples.

`POST <EVENTBRITE_WEBHOOK_PATH>` receives private-URL Eventbrite JSON pointers,
outside session/CSRF authentication; only this receiver bypasses CSRF. It returns
202 after persistence, 200 for test, 204 for unsupported actions, 400 for malformed
payloads, 415 for non-JSON, 413 for oversized bodies and 503 for storage failure.
The receiver route is absent when the setting is blank or invalid; invalid paths
produce a nonfatal boot warning without the configured value. See the
[path requirements](eventbrite.md#configuration-and-receiver).
The real path is never published in API artifacts. `GET /api/signup_events` is
public JSON containing only eligible event IDs/names/start/timezone. Its Eastern
date window is -2/+1 calendar months, excludes private/invalid/series-parent events
and event names containing Open House. The optional organization allowlist applies
to signup choices and staff history; blank/unset includes all imported organizations.
`PUT /api/signup_source` requires a completed
member session/TOTP and normal CSRF; it completes the current provider account's
optional prompt, accepting signupSource/signupSourceDetail/signupEventbriteEventId.

Staff-only JSON index/show routes: `/api/admin/eventbrite/events`, `/orders`, and
`/attendees`, with `/:id` for details. Member history uses
`/api/admin/members/:member_id/eventbrite/orders` and `/attendees`. All require
Resource Manager, Board, or Admin, including self-history. They support zero-based
pageNum, organization_id/event_id/status/linked/search and total-items pagination.
Order filters always intersect the selected member's attendee-derived history.
Consequently, member-scoped `linked=unlinked` returns an empty list with a zero
total, including when that member has no imported attendees. The global unlinked
order browser still lists orders without any linked attendees.
Order `refundedAt` is the provider refund timestamp or its changed timestamp,
never the import time. It remains null when that date is unknown, while refund
invalidation and provider status remain visible. Existing known refund dates are
preserved on replay. The EventbriteRecord schema retains its nullable string shape.
The React Orders, Attendees and member history tabs use these provider-specific routes.
The staff **Events** menu retains the `/admin/eventbrite` deep link. Its Events tab uses
`GET /api/admin/staff_events` with `google` and `eventbrite` source selectors, search,
organization, status, Eastern date bounds, Open House exclusion and zero-based pageNum.
Silent occurrences are omitted from counts, pages and direct detail requests for either source.
The response has up to 50 chronological rows and a pre-pagination `total-items` header.
`GET /api/admin/staff_events/:source/:id` returns Google or Eventbrite details, with
`combined=true` for the paired display. All require a Resource Manager, Board or Admin session.

Under `/api/admin/staff_events`, `GET drafts` returns the caller's drafts and shop choices.
`POST drafts` takes a request ID, Eastern time, disambiguating offset when needed, and
duration. `PATCH :id/hold` revises a hold and returns advisory overlaps. The creator uses
`PATCH :id/publish` or `DELETE :id/cancel`. Published portal events support
`PATCH :id/edit` and `DELETE :id/delete` for the creator or an Admin, with the displayed ETag.
See the [staff event contracts](../spec/api/staff_events_spec.rb) for JSON fields and errors.

Global list requests also accept `from_date`, `to_date` and `exclude_open_house=true`.
Global orders sort by Eastern event day, earliest first, then buyer email. Undated orders come last.
Global attendees sort by email. Both email sorts are case-insensitive and apply before pagination.
The browser sends its initial Eastern date range and title exclusion on all three tabs.
See [Eventbrite](eventbrite.md).

### Eventbrite announcements configuration

The existing authenticated GET /api/admin/system_configs response adds
slack.slack_channel_upcoming_events. PUT /api/admin/system_configs/update_setting
accepts that key under the existing admin/board authorization and CSRF rules.
Blank uses upcoming-events. No public route or public /api/config field is added.
The private Eventbrite receiver's response contract is unchanged; publish/unpublish
and order notifications now also drive durable Slack announcement work.

## WelcomePi station directory

`GET /api/welcomepi/directory/head` requires the station bearer token and returns `generation`, `revision` and `snapshotTime` as MongoDB seconds and increment. `GET /api/welcomepi/directory/changes?generation=…&after=0&target=1` uses the same authentication. Pin the target from the initial head and use the returned exclusive `after` cursor until it equals the target. Each page contains up to 100 member/card IDs and deletion flags. ObjectIds use Extended JSON. Both routes disable response caching and return 401 for rejected credentials or 503 when freshness cannot be verified. Changes returns 400 for an invalid range and 410 for a previous generation or expired history. [Executable contract](../spec/api/welcomepi_directory_spec.rb)
