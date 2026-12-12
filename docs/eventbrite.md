# Eventbrite integration

The Rails receiver imports organization-owned Events, Orders, Attendees and Ticket
Classes into MongoDB. React uses these records for optional signup attribution and
staff history. Deploy this feature before publishing its wiki instructions.

## Staff Events calendar

Deploy Rails, then install indexes with `bundle exec rake data:ensure_unique_indexes`.
Set `GOOGLE_EVENTS_CALENDAR_ID` to the literal calendar ID and grant the existing Workspace
OAuth account writer access. An empty ID disables the integration. After restarting the
application, run `bundle exec rake google_events:sync` or use **Portal Settings → Jobs →
Sync Google Calendar → Run Now**. Check the last complete snapshot before deploying the
React bundle and releasing the wiki draft. The UI uses local API wrappers.

The sync reads the previous 90 days through the next 12 months, including recurring
exceptions and private entries. A failed page or transaction leaves the previous window
available to staff and Slack. Jobs shows the last snapshot and any refresh error.
Match identity uses both instants and whole title words. A saved match takes precedence
after ordinary edits. An Eventbrite cancellation, unpublication or deletion suppresses a
Google reminder and attempts to make the linked occurrence private. Inspect `privacy_error`
on pending records, restore writer access and rerun sync.

Staff open **Events** at `/admin/eventbrite`. Select both sources for combined rows or
one source to see its own details. Orders, Attendees and signup attribution use Eventbrite.
Set a Google location or Eventbrite venue label to **silent reminder** to hide that date from
staff Events, the [public events feed](volunteer-public-resources.MD#eventbrite-events), and
both upcoming and new-event Slack posts. Match the whole label, ignoring case and surrounding
spaces. Either linked copy controls the occurrence. Check the individual date for recurring
events. Scheduling conflicts and staff order/attendee history still use the underlying records.
To restore an occurrence, clear the marker on the provider and refresh the stored data.
**Create New** places a private, tentative busy hold. A repeated Eastern wall time requires
an explicit offset. Review conflicts and fill in title, description and location; publishing
confirms the same occurrence and explicitly makes it public. Staff may publish despite
overlaps. An unpublished hold expires 24 hours after creation on the next cleanup run.
The creator or an admin can edit or delete published portal events. Retry failed operations
from the same form. Reopen details to resolve a stale event version.

## Configuration and receiver

Set `EVENTBRITE_API_KEY` to an Eventbrite **private OAuth token**, not the public
application client ID. `EVENTBRITE_ORGANIZATION_IDS` is an optional comma-separated
allowlist: blank or unset accepts any organization accessible through the token;
a nonempty list restricts imports, signup choices and staff history to those IDs.
Set `EVENTBRITE_WEBHOOK_PATH` to a private
path ending in at least 32 cryptographically random URL-safe characters (letters,
digits, `_` or `-`). Supply only the path, with a leading `/` and no trailing `/`,
hostname or query string: `/eventbrite/<random-secret>` is the shape, with the
placeholder replaced by a freshly generated secret. Prefixes `/api`, `/assets`,
`/billing`, `/slack`, `/members` and `/rails` are reserved.
An empty path silently disables the receiver. An invalid path also disables it,
logging an `Eventbrite webhook disabled` warning without the configured value;
Rails and scheduled tasks continue booting. Valid paths still require the API
token. Correct the path and restart Rails to enable the listener, then update
the full URL in Eventbrite and send a dashboard test. Restart Rails after any path
change. API/backfill credentials are validated separately even with webhooks disabled.

Register the full HTTPS origin plus this path in Eventbrite. Subscribe to Event
Publish/Unpublish/Create/Update, Order Place/Update/Refund, Attendee Update, and
Ticket Class Create/Update/Delete for every intended organization/event. Confirm
the dashboard's test and controlled real deliveries before releasing publicly.
The integration does not create subscriptions on Eventbrite automatically.

Eventbrite does not document an HMAC signature contract. The private URL and
authenticated fetch of organization-owned resources are the boundary. Only exact
HTTPS `www.eventbriteapi.com` resource URLs are accepted, redirects are not
followed, and provider IDs are opaque strings. The API token is needed for live
webhooks as well as backfills. Never expose it in `/api/config` or React builds.
The optional organization allowlist adds a local restriction; it does not grant
access to organizations the token cannot read. With no allowlist, imported records
from all organizations are eligible for staff history and signup filtering.

The privacy middleware rewrites the private path before Rails request logging;
its internal route additionally requires the middleware marker. Configure the
reverse proxy/load balancer to omit or redact access logs for the receiver path.
Never paste the production receiver URL in Swagger, tickets, screenshots, or
public documentation. `config.endpoint_url` is filtered from parameter logs.

Accepted notifications are persisted before `202`; database failure returns
`503`. Test notifications return `200`, unsupported actions return `204`, invalid
payloads return `400`. Never return `410`, which unsubscribes Eventbrite delivery.
Pointer-only notifications are supported. Each arrival is retained independently:
the webhook configuration ID and URL are not delivery identifiers.

## Records and consistency

Events keep provider status, public/listed visibility, occurrence dates/timezone
and invalidation state. Draft/canceled events are invalid; live, started, ended
and completed events remain valid. Republishing restores validity. Orders retain
buyer details, costs and refund evidence; **any** refund permanently invalidates
an order. Free orders are not classified as refunded from their cost.

Refund timestamps use an explicit provider `refunded_at`, otherwise the refund
snapshot's `changed` time (stored as `provider_changed_at`), or the previously
stored provider changed time if the snapshot omits it. If all are missing,
`refunded_at` stays unknown; import time is never substituted. Refund evidence
still invalidates the order, including refunds discovered through attendees.
Repeated imports preserve an existing refund timestamp and the original local
invalidation time; a later dated snapshot can fill an unknown refund time.
Previously populated refund timestamps are not rewritten automatically.
Attendee updates and order expansions maintain attendee records. Ticket deletion is
confirmed by a complete parent-event ticket listing after the five-minute provider
consistency window; incomplete listings cannot invalidate unseen records.

Resource upserts use leases and reject older provider `changed` timestamps.
Webhook work records persist leases, deadlines, attempts and failure states.
`EventbriteRecoveryJob.perform_now` runs every minute and directly replays due work,
including abandoned workers. Rate limits defer work without consuming error
attempts. Network/server failures have eight attempts; persistent authorization
or resource errors remain failed. Completed deliveries expire after 30 days;
unresolved failures and domain history do not expire.

Every API call shares a token-scoped Redis lease, 0.5-second inter-call delay,
rolling 2,000/hour and 48,000/day budgets, and a shared 429 cooldown. Retry-After
is honored when supplied; otherwise exponential backoff includes jitter.
Pagination preserves filters and opaque continuation tokens. Redis must be
available; there is no unthrottled fallback.

## Manual tasks

API failures include a sanitized `error_description` in the exception message and
the run's `last_error` (or the webhook delivery's `last_error`). Only that string
field is captured, never the complete provider response. Details are limited to
512 characters on one line. The client redacts configured credentials and the
private receiver path, echoed request values except fixed API vocabulary, URLs,
email addresses, long opaque values, and unknown quoted values. Descriptions naming
sensitive identity/authentication fields are omitted conservatively; malformed or
missing descriptions leave the original status/code-only error intact.

Locally rejected API paths raise `Client::InvalidPathError` (an `ArgumentError`)
before taking the API lease or sending a request. Its message is retained in the
run or webhook delivery's `last_error`. The diagnostic shows fixed API path words,
redacted ID/invalid-segment byte lengths, total bytes, and structural flags such as
`leading_slash`, `version_prefix`, `missing_trailing_slash`, `repeated_slash`,
`whitespace`, `query`, or `absolute_url`. For example, `shape=events//orders/` with
`repeated_slash` identifies a missing path segment without exposing an ID.
It never includes raw dynamic segments, URL authorities, query/fragment contents,
headers or parameter values. A path containing a configured credential or receiver
path has its whole shape suppressed. Shapes show at most eight segments and
diagnostics at most 512 characters plus the error prefix; inputs over 4096 bytes
report their size only. Non-string inputs and invalid encodings also produce safe
diagnostics. Validation is unchanged: paths remain relative, ASCII, supported
Eventbrite paths with trailing slashes; diagnostics do not normalize or allow them.

To diagnose a failed run after deploying this change, resume it in the same
environment with `RESUME_RUN_ID=<run ID> bundle exec rake eventbrite:backfill_orders`
and inspect its refreshed `last_error`. Existing stored errors are not rewritten,
and capturing a description does not itself fix a rejected argument. Do not share
credentials, receiver URLs, or full response payloads when reporting failures.

Run tasks with the intended Rails environment and database selected. They write
local collections but never place orders, refund payments, or modify Eventbrite.
They can run while webhooks are enabled and share the same API quota.

```sh
bundle exec rake eventbrite:backfill_events
NAME_EXCLUDE='open house' bundle exec rake eventbrite:backfill_orders
NAME_INCLUDE='welding' NAME_EXCLUDE='advanced' bundle exec rake eventbrite:backfill_events
bundle exec rake eventbrite:backfill_attendees
CHANGED_SINCE='2026-11-01T00:00:00Z' bundle exec rake eventbrite:backfill_attendees
CHANGED_SINCE=last bundle exec rake eventbrite:backfill_attendees
RESUME_RUN_ID='<local run ID>' bundle exec rake eventbrite:backfill_orders
bundle exec rake eventbrite:retry_failed
```

In PowerShell, set `$env:NAME_EXCLUDE = 'open house'` before invoking the same
Rake command and remove it afterwards with `Remove-Item Env:NAME_EXCLUDE`.
Name filters are literal case-insensitive substrings, combined as include AND
not-exclude. They apply only to Events/Orders backfill runs, not later webhooks
or existing records. Each task discovers upstream records independently. Events
include ticket classes; Orders omit the status filter and retain attendee/refund
expansions. The live endpoint rejects the documented `status=both` value; do not
replace it with an active-only filter, which could hide refunded history. The
backfill imports every order returned by the unfiltered listing. Verify known
refunded orders against the live response before relying on historical completeness;
provider-side default exclusions cannot be established by mocked tests.
Orders returned by an event-scoped listing reuse that listing's known event when
their `event_id` is omitted, null or blank; expanded attendees inherit the same
event. An explicit different ID still resolves the destination event, preserving
order transfers and organization restrictions. Without either a known parent or
an event ID, synchronization fails before constructing an empty API path.
If an order backfill stopped with `shape=events//; flags=repeated_slash`, deploy
this parent-event fallback and resume its existing run with `RESUME_RUN_ID`.
Completed page checkpoints are retained; replay within the failed page is
idempotent, though processed counters can include replayed orders.
When the organization allowlist is blank, each new run discovers organizations
through the paginated `users/me/organizations/` API using the same throttled client.
With an allowlist, new runs use those configured IDs instead.

Runs persist their kind, organization list, filters, progress, counters and errors
in `eventbrite_sync_runs`. Resume retains those original criteria and organization
snapshot without rediscovery. A nonempty current allowlist must still permit every
organization in the resumed run; a blank allowlist permits the saved snapshot.
Order-list progress carries a query version. On the first resume after the removal
of `status=both`, any legacy order cursor is cleared and that event's order listing
restarts. Event-page checkpoints, completed-event markers and saved name filters
remain intact. Replayed orders use the existing idempotent synchronization path;
processed counts may include replays.
Expired tokens
restart the relevant listing once per invocation. Replayed pages are idempotent; counters measure
processed work and can include replayed records. Errors exit nonzero. For attendee
increments, `last` uses the previous fully successful run's start minus one second
per organization; incomplete runs never advance that watermark. No previous run
means a full import. `retry_failed` clears terminal delivery failures after the
operator corrects configuration; minute recovery performs the retries. Recovery
runs delivery jobs synchronously so a short-lived cron runner does not abandon
an in-memory queue on exit. Leases permit overlapping runners safely.

## Signup and links

The question stays optional. Existing class/walk-in/web/social/referral answers
remain supported; Other has free text, and decline is explicit. Event choices are
public, valid concrete occurrences from imported organizations permitted by the
optional allowlist (all imported organizations when blank), starting within
two calendar months before today through one month ahead (Eastern calendar dates,
inclusive). Only the **event name** is checked for `Open House`, case-insensitively.
Ticket names do not exclude the event. Signup stores a server-derived name/date
snapshot so historical answers survive renames and aging out of the list.

New provider accounts receive the same optional prompt once during onboarding;
existing accounts are not prompted retroactively. Staff can correct attribution
from the existing member edit form. Choosing another source clears the event
reference, and the existing referral linkage rules still apply.

Attendee email matching uses trim/downcase and non-ghost Members. Signup, staff
creation, provider creation, email changes and restoration mark local reconciliation
work; no API request occurs during signup. Existing refunded history can link.
Orders link through attendees, never just their buyer email. A record already
linked to another member is retained and marked with an email mismatch; automatic
matching never transfers it. The browser is read-only, including mismatch records.

## Staff, release and operations

Member-scoped order history is always restricted to orders containing an attendee
linked to that member. Link filters narrow that history; `linked=unlinked` therefore
returns no orders. The global unlinked filter lists orders with no linked attendees.

Resource Managers, Board and Admins can view imported organizations permitted by
the optional allowlist (all imported organizations when blank) in the
Events menu and member-profile Eventbrite tab. Ordinary members cannot read
their own imported history. The public signup listing and Member serializers
never include attendee/order data. Staff APIs use zero-based `pageNum`, 50 rows,
and `total-items`, with organization/event/status/link/name/email filters.

The global Events, Orders and Attendees tabs initially show event starts from today
through six calendar months ahead in America/New_York and omit titles containing
Open House (case-insensitive). **From** and **To** are inclusive and can be used
independently. **Show all dates** clears both dates. **Show Open House** includes
those titles and **Hide Open House** restores the exclusion. Existing filters
compose with these controls. Member profiles continue to show full linked history.
Staff event labels show each local calendar date once, including dates already
written in the title. Events spanning multiple days show both dates. Global
orders sort by Eastern event day, earliest first, then buyer email. Undated
orders follow dated ones. Global attendees sort alphabetically by email.
The staff API accepts optional `from_date`, `to_date` (YYYY-MM-DD) and
`exclude_open_house=true` on global lists; malformed or reversed dates return 400.

For public displays and integrations use the [combined public events feed](volunteer-public-resources.MD#eventbrite-events).
The [staff wiki update](wiki-eventbrite-list.patch) applies to the Eventbrite
guide and troubleshooting page on the existing wiki draft. Publish after Rails
and React deploy.

### Read performance and display caching

#### Event list caching

The station-authenticated `/api/welcomepi/eventbrite/agenda` reads the public Eventbrite index for the full Manchester calendar day. It includes finished events from that date. Early rows can have expired during the last hour of a 25-hour day, when Rails reads MongoDB for completeness. [WelcomePi display feeds](volunteer-public-resources.MD#welcomepi-display-feeds)

All three public feed formats read Eventbrite occurrences from the Redis public
index, which includes ongoing events. Each request reads Google occurrences and
linked silent markers from MongoDB, applies the filters, and sorts the combined
results. The portal Events browser reads both sources from MongoDB, suppresses
silent occurrences, and deduplicates linked records before counting and paging.

Each occurrence expires 24 hours after its end, or 24 hours after its start
when it has no end. Rescheduling updates the deadline.
Empty lists are cache hits. An absent index, missing row or interrupted writer
triggers a coordinated refill from MongoDB. Concurrent readers can fall back
to MongoDB. Requests never contact Eventbrite. The public HTML response can
be reused for four hours, and the JSON and XML responses for two hours.

Event metadata saves, deletes and inventory updates mark the list pending
before writing to MongoDB. If Redis cannot record that marker, the write
fails for retry. If publication fails after persistence, reads use MongoDB
until repair. A staged refill checks the write revision before publication.
Use `DisplayCache.with_event_changes` around callback-bypassing bulk updates,
outside any surrounding transaction.

Both `eventbrite:backfill_events` and `eventbrite:announce_upcoming[days]`
refresh expanded event details, ticket classes and applicable inventory tiers
for current and future occurrences across the allowed organizations. Name
filters govern which events the original backfill counts and whose ticket-class
records it imports. The days argument controls which Slack reminders are sent.
Organization listings include earlier-today starts. Only eligible occurrences
need detailed calls for reconciliation. A resumed backfill also reads the
pages preceding its checkpoint. Each run reuses inventory already fetched.
Provider errors or interrupted pagination retain the previous inventory for
the affected event and fail the run before promotion. Resume an incomplete
backfill with its run ID or rerun the announcement command. Reconciliation
alone does not post or queue Slack messages.

After deploying all Rails readers and writers, run `bundle exec rake eventbrite:backfill_events`
once to verify upstream inventory and warm Redis. The existing commands use the
shared provider rate limiter. No new environment variables or scheduler entries
are required. Count `[EventbriteEventLists]` log entries by audience and outcome
(`hit`, `refill`, `mongo_fallback`). Reconciliation logs include the outcome,
occurrence count, actual provider request count and elapsed seconds, including
partial progress when a run fails.

#### Staff metadata and signup choices

Staff history presentation batches parent events/ticket names and aggregates
distinct order member IDs once for the selected page. Member/link order filters
use an indexed organization-and-order existence join before counting/pagination,
preserving member intersections and the existing literal substring search.
Recovery scans project IDs for jobs that reload their records, expanded order
imports reuse their known parent/order and batch ticket checks, and event changes
dirty matching Slack deliveries in bulk without shortening a future retry.

Shared event names, start and end times, timezones, ticket names, and public signup choices use
`EventbriteIntegration::DisplayCache` with a five-minute maximum lifetime. Missing
metadata and empty choices are cached. Keys separate environments, databases and
organization configurations; signup choices also separate Eastern dates and
expire at local midnight. Semantic event/ticket saves and deletes invalidate
their metadata generation; inventory, sync and Slack receipt bookkeeping do not.
One atomic Lua read checks generation and batched payloads in a single roundtrip;
each payload must belong to that generation. Generation-checked Lua publication
prevents a pre-invalidation fill from replacing new state. Redis errors or invalid
cached values fall back to projected MongoDB reads. A Redis outage/crash between
MongoDB persistence and invalidation can leave
display data stale until expiry; the two systems do not share an atomic commit.

Callback-bypassing content writes must run inside
`DisplayCache.with_event_changes` or `with_ticket_class_changes`, outside an outer
transaction; these also invalidate partially completed batches. Normal API-token
imports use model saves and participate automatically. Do not use cached values
for signup eligibility, member links, inventory/send decisions, retry state or
receipts. Signup submission checks MongoDB even when its displayed choices are
cached. Whole filtered history responses and private attendee data are not cached.

Apply the additive attendee `(organization_id, order_id, member_id)` index with
`bundle exec rake data:ensure_unique_indexes` before deploying optimized readers.
This performance change adds no environment variables or API fields and requires
no React/API-client release or wiki flow change. The original feature rollout
requirements below still apply when deploying the integration for the first time.
See the [read benchmark](reservation-performance.MD#eventbrite-and-announcement-read-benchmark)
for reproducible command counts, payload sizes and timing limits.

Deploy Rails and create indexes with `bundle exec rake data:ensure_unique_indexes`
before enabling subscriptions or importing records. Install the updated minute
recovery schedule, verify controlled dashboard deliveries, then backfill and deploy
the full React build. Review pending delivery age, failed deliveries, run errors,
API cooldowns and link conflicts. Check proxy redaction separately from Rails logs.
The generated API client is a separate release; regenerate Swagger, publish the
client, and upgrade React's dependency before releasing the coordinated change.
The prepared 2.10.0 client is tested as a local package under React's `vendor/`
until npm authentication is available. After publication, replace that file
dependency with registry version 2.10.0 and regenerate the Yarn lockfile.
The [client draft PR](https://github.com/ManchesterMakerspace/makerspace-ts-api-client/pull/3)
contains the additive generator and contracts. The
[wiki draft PR](https://github.com/ManchesterMakerspace/WikiPages/pull/6) updates
signup, staff registration, navigation and troubleshooting and adds a staff guide;
hold it until deployment because merging wiki master publishes immediately.

API behavior references: [webhooks](https://www.eventbrite.com/platform/docs/webhooks),
[orders and all-status filters](https://www.eventbrite.com/platform/docs/orders),
[pagination, attendee and refund fields](https://www.eventbrite.co.uk/platform/new/api),
and [rate limits](https://www.eventbrite.com/platform/docs/rate-limits).

## Slack announcements and upcoming reminders

Public listed events (including Open House) are announced after successful
authenticated hydration. Private, invite-only and password-protected events are
excluded. Publish notifications create one initial announcement per event or
series; series publication represents the earliest upcoming occurrence. Duplicate
notifications and republication edit the saved message. Unpublishing marks
existing announcements and reminder rows unavailable and removes registration links.
This update does not wait for ticket inventory or a series listing to succeed.
Fresh publication webhooks retry for up to five minutes if occurrences have not
appeared yet. Historical occurrences without saved messages do not block publication.
Initial publication is queued after successful detail hydration even if ticket
inventory subsequently fails; unknown counts are labeled unavailable. A canceled
or rescheduled first occurrence is rechecked before selecting the series announcement.

Portal Settings → Slack → **Upcoming Events Channel** overrides `upcoming-events`.
Blank restores that default. Existing messages keep their actual Slack channel ID
and timestamp, including development redirection through SLACK_ENV.

Run `bundle exec rake eventbrite:announce_upcoming` for the next 24 hours, or
`bundle exec rake "eventbrite:announce_upcoming[7]"` for seven rolling 24-hour periods.
Only positive whole numbers are accepted. No automatic reminder schedule is installed.
The task discovers upcoming events using the configured organizations, groups series
dates, and refreshes inventory. There is one reminder per event/series per Eastern
calendar day. Repeating with a wider window expands today's post; narrower windows
do not remove prior dates. Up to 20 dates are displayed with an overflow notice.
Initial announcements and reminders are separate. Unsent reminders expire at midnight
Eastern and past-only messages are suppressed. Counts print to stdout; incomplete
delivery raises an error while durable work remains recoverable.
The date window is checked again after fetching event details, so an event moved
outside the requested window is not added from a stale listing.

Sold/remaining counts use provider inventory, include free admission tickets, exclude
add-ons, respect shared pools/custom event capacity, and never count local orders.
Pending purchases reduce both pool and event capacity; shared pools also respect
smaller ticket-class limits. These rules follow the provider's
[inventory and capacity model](https://www.eventbrite.com/platform/new/api).
Partial refunds therefore do not invalidate all tickets in an order for these totals.
Unknown numeric inventory is labeled unavailable; a known sold count is still shown
when remaining capacity is unknown. Order changes refresh all messages
containing the occurrence and request another inventory refresh after five minutes.
Moving an order between occurrences refreshes both dates. The previous date's
delayed reconciliation is saved before importing the transfer, so retries retain it.
Ticket-class and attendee changes also refresh inventory. Backfills never announce.

On Slack, each date's button reads **View Event** when its remaining ticket count is
zero or its scheduled start has arrived. Other dates show **View event / Register**,
including future dates with unknown inventory. On the next update after all dates
in a reminder have started, its title changes from **Upcoming:** to **Archived:**.
Publication announcements keep their **New event:** title.

When no admission ticket class is currently on sale and a scheduled future sale
exists, each occurrence's Slack section includes `Tickets go on sale <DATE>`,
using the earliest eligible ticket-class `sales_start` in that event's timezone
(Eastern fallback), including the year and time. Sold-out/empty classes, expired
sales and add-ons do not determine this date; exhausted shared/event capacity
suppresses it. A class triggered by another class selling out has no predictable
sale date until that predecessor is sold out. A missing or unknown start for an
otherwise eligible class prevents a misleading future-sale claim. Once its
saved opening time has arrived, subsequent message renders omit the notice.
These metadata are saved with inventory only after the complete fetch succeeds;
a failed refresh retains the previous snapshot.

Set optional `EVENTBRITE_MEMBER_DISCOUNT_CODE` to add `discount=<encoded code>`
to Slack registration links when any ticket-class name or description contains
`member` (case-insensitive). This includes classes whose sales have not started.
Nonmatching events and blank/unset codes retain their ordinary links. Existing
query parameters/fragments are preserved and any previous `discount` is replaced.
Per-occurrence series links use that occurrence's ticket classes; the all-dates
overflow link qualifies if any represented public date has a matching class.
The stored provider URL remains unchanged. The code must already be configured
in Eventbrite; it is intentionally shared in Slack links and is not exposed in
public portal configuration. Publication, reminders and later in-place updates
use the same formatter. Existing events acquire the new metadata on their next
successful announcement inventory refresh; no data migration is required.

Slack work is stored in eventbrite_slack_deliveries. Minute recovery handles due work.
Successful receipts are mirrored into each represented event's slack_receipts.
Rate limits defer; other transient failures retry up to eight attempts.
Duplicate notifications preserve existing retry deadlines. Publication selection
and sending share a lease so a concurrent webhook cannot retarget an in-flight post.
Terminal errors retain last_error and failed_at. An interrupted/ambiguous initial
send is not blindly reposted. Operators must inspect Slack before resetting it: attach the
verified ts/channel to the delivery if it exists, or clear sending_at only after
confirming no message was posted. Then clear failed_at, reset attempts to zero and
set due_at to Time.current through the Rails console. Deleted/inaccessible messages
are not automatically replaced. Never edit a receipt across production/test modes.

If `announce_upcoming` reports failed deliveries, it prints each delivery ID,
represented event IDs, mode, attempts, due/failure times, send marker, receipt and
stored error to stderr. `previously_failed=true` means this invocation found an
existing terminal failure; the job intentionally makes no new Slack request.
Repeating the announcement command alone does not clear it. New failures retain
bounded, filtered exception details including Slack error codes and validation
messages. Slack HTTP 429 defers until Retry-After without consuming an attempt or
marking the send ambiguous. Explicit invalid-block-format rejections are known
failures; network timeouts and interrupted posts remain ambiguous.

On an older deployment without these diagnostics, inspect only the delivery state:

```sh
bundle exec rails runner 'puts EventbriteSlackDelivery.where(:failed_at.ne => nil).map { |d| d.attributes.slice("_id", "last_error", "failed_at", "attempts", "sending_at", "ts", "mode") }.to_json'
```

For `not_in_channel` or `channel_not_found`, check the configured destination and
the posting bot's access. The task prints current routing before processing:
`configured_channel` is the Portal Settings value (or default), while
`effective_channel` includes the test-mode redirect. Unless `SLACK_ENV` is exactly
`production`, every new post goes to `test_channel`, even when configured as
`general` or a channel ID. `RAILS_ENV=production` alone does not change this.
For a test deployment, ensure `test_channel` exists and the posting bot can access
it. For intended real-channel delivery, configure `SLACK_ENV=production` consistently
for the web process, workers and tasks; this affects all Slack integrations.
Production and test receipts remain separate; do not relabel old deliveries.

Every shared-client `ChannelNotFound` response also writes `[SlackChannelNotFound]`
to stderr and Rails logs with the operation, mode and actual channel argument:
null, a name, or an ID. APIs using `channel_id`, `channels` or `channel_ids` include
those fields too. The configured Slack Logs Channel receives the attempted
destination and operation for a rejected delivery. If that channel is also
unreachable, use the local diagnostic. Stopped deliveries make no Slack request.
For `missing_scope` or `invalid_auth`, correct the Slack app/token configuration.
For invalid blocks, inspect the validation details before retrying. After correcting
a **known rejection** (no outstanding send marker), run
`bundle exec rake eventbrite:retry_failed`, then `bundle exec rake eventbrite:announce_upcoming`.
The retry task resets failed webhook work as well as known Slack failures; do not
use it as a replacement for diagnosing the cause. For an ambiguous failure, follow
the receipt reconciliation procedure above instead. A missing Honeybadger API key
only prevents reporting the Rake exception; it is not the Slack delivery error.

Deploy Rails and run data:ensure_unique_indexes before enabling publication.
Refresh existing metadata with the silent events backfill, then deploy the complete
React build. Keep wiki instructions on the existing draft until deployment.
