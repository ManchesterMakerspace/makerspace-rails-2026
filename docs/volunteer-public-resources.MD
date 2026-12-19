# Public Volunteer and Eventbrite Resources

The volunteer bounty and leaderboard routes are accessible without a member
session. They share optional token protection but expose different formats and
data. The public Eventbrite feed below also works without a session and can be
read regardless of the volunteer token settings.

## Eventbrite events

`GET /eventbrite/events` serves an HTML listing. Use `.html`, `.json`, `.xml`,
or a matching `Accept` header. The JSON array and XML `<events>` collection
contain one entry per occurrence, earliest start first. An empty list returns 200.

Successful HTML responses are publicly cacheable for four hours. JSON and XML
responses are publicly cacheable for two hours. The route varies on `Accept`
and returns `no-store` for invalid filters (400) and unsupported formats (406).
A browser or display can therefore
show an earlier schedule or ticket count until its cached response expires.

The feed includes ongoing events with a known end after the request time and
events starting before the cutoff. It includes Open House. Eventbrite events must be listed,
valid (no invalidation timestamp), unrestricted, and within the configured
organization allowlist. Series parents and provider statuses `draft` and
`deleted` are excluded.

The feed also includes confirmed Google occurrences stored for `GOOGLE_EVENTS_CALENDAR_ID`
with Public or Calendar default visibility. Choosing a calendar opts its default-visibility
events into this anonymous feed. Drafts, private or confidential events, removals and
pending privacy updates are excluded. A linked occurrence uses its Eventbrite listing,
including that listing's eligibility, title and ticket filters.

Set the entire venue/location of an occurrence to **silent reminder** to hide it from this
feed, staff Events and event Slack messages. Surrounding whitespace and capitalization are
ignored. A marker on either linked copy hides the occurrence. Other dates in a series and
longer venue names such as “Silent Reminder Room” remain eligible.

| Query parameter | Effect |
| --- | --- |
| `max_days` | Positive integer, default 31. The cutoff is this many 24-hour periods after the request. |
| `min_tickets_remaining` | Nonnegative integer. Eventbrite-backed rows need a known count at or above the minimum. Google-only events qualify at every minimum. |
| `name` | Include titles containing this text, ignoring case. |
| `notname` | Exclude titles containing this text, ignoring case. |

Filters combine. Both title filters use literal substrings. Invalid numeric
filters return 400. To list wood classes in the next two weeks with at least
two tickets and exclude Open House, request
`/eventbrite/events.json?max_days=14&min_tickets_remaining=2&name=wood&notname=Open%20House`.

The HTML page shows the makerspace logo beside the **Upcoming events** heading.
Each event has a compact row with the thumbnail on the left when available.
The title opens the provider's event page in a new tab when a safe link is available.
The row shows the event-local start time (for example, `Thursday Dec 3rd, 6PM` or
`Thursday Dec 3rd, 6:30PM`), summary and ticket availability.
A known count of zero displays **SOLD OUT** in red. Missing inventory displays “Ticket availability unknown”.
Google-only events omit ticket text. All-day Google events show the first through last included date.

Each JSON and XML event exposes `source` (Eventbrite or Google), `eventbrite_id`, `google_event_id`, `name`, `starts_at`, `ends_at`, `timezone`,
`summary`, `venue_label`, `status`, `public_url`, `image_url`, and
`tickets_remaining`. Only the represented provider's ID is populated. Google-only rows
have null image and ticket fields. Times are ISO 8601. Missing inventory is null. Availability
reflects the last local Eventbrite inventory update. At the origin, Redis serves
ongoing and future Eventbrite occurrences and MongoDB supplies Google rows. An Eventbrite event drops off at its end even though its
Redis key expires 24 hours later. See [Eventbrite list caching](eventbrite.md#event-list-caching).

## Shared token protection

Both routes use these settings:

| Purpose | Portal setting | Environment fallback |
| --- | --- | --- |
| Enable protection | `volunteer_bounty_token_enabled` | `VOLUNTEER_BOUNTY_TOKEN_ENABLED` (defaults to `false`) |
| Shared secret | `volunteer_bounty_token` | `VOLUNTEER_BOUNTY_TOKEN` (defaults to empty) |

A portal setting takes precedence over its environment fallback when the portal
setting is present. Protection is enabled only when the resulting enabled value
is exactly `true`. When enabled, supply the nonempty matching shared secret as
the `token` query parameter. JSON requests can also send a current WelcomePi
station token in the `Authorization: Bearer` header. Any registered station
qualifies, including one with zero reservation grants. Rails checks credentials
before serving cached data. Missing or rejected credentials return `403 Forbidden`.

The [virtual tour](public-catalog.md) uses the same protection setting when
deciding whether to link guests to the bounty board. **The tour always shows
the titles of available bounties associated with a public tool, even when the
board requires a token.** Keep private information out of these titles.
The tour never sends a board token or a protected board link to visitors.

## WelcomePi display feeds

Rails stores the public and kiosk volunteer JSON projections together in Redis for
7,200 seconds. Committed bounty and credit changes overwrite the corresponding
projection. Bounties use the current Manchester date. Shop filters are applied
after catalog visibility checks and share the same Redis entry.

- `GET /volunteer/bounties.json?view=welcomepi` returns `tasks` for the Tasks card and `opportunities` for the public board. The latter has up to ten task or open-event rows with `title` and `credit_value`. Up to three eligible weekday tasks are shown first. Ticket-linked tasks require an active repair ticket. Unlocked feeds expose these display fields anonymously.
- `GET /volunteer/leaderboard.json?view=welcomepi` returns rank, first name and last initial, and unrounded net lifetime credits. Ties use member ID. The kiosk view has up to ten rows. Anonymous and shared-token readers also have the configured public limit.
- `GET /api/welcomepi/eventbrite/agenda` requires a current station bearer and sets `Cache-Control: no-store`. It returns only `name` and ISO 8601 `starts_at` for listed, unrestricted, valid Eventbrite occurrences starting on the Manchester date, including finished events. It excludes series parents, limits status to live, started, ended or completed, and uses the Rails organization allowlist. Equal start times sort by record ID. Credentials rejected or missing return 401. An unavailable database returns 503. [Event list caching](eventbrite.md#event-list-caching)

Use one `?` followed by `&` between parameters, and URL encode every query value:

```text
?shop=Metal%20Shop&token=REDACTED
```

Never embed real secrets in documentation, QR artwork, screenshots, or public
URLs. URLs can leak through browser history, logs, analytics, referrer headers,
and screen-sharing. Prefer device-side protected configuration and rotate the
shared token if exposure is suspected.

## Bounties

### Affected tools and the virtual tour

In **Volunteer → Bounty Tasks**, the create and edit forms let an authorized
manager select one or more tools under **Tool affected**. Choose a shop first.
Only non-hidden tools in that shop can be selected, including tools that are
out of service. **Prerequisite tool checkouts** remains a separate selection.
For example, a task to clean the area around a lathe can list the lathe as
affected without requiring a lathe checkout. Select it in both fields if
volunteers must also have that checkout. Changing the shop clears both lists.

The admin task create and update endpoints accept `affected_tool_ids` as an
array of tool IDs. Omitting the field on edit preserves the selection. Send
`[]` to remove it. Rails rejects hidden, missing and cross-shop tools when
assigning them. Task, claim, detail and workshop responses return matching
`affectedToolIds` and `affectedToolNames` arrays. New multi-use claims copy
the parent's current visible associations. Assignments do not grant reviewer
authority or change credits. The public board feed fields below are unchanged.

`GET /api/tour/tools/:id` returns a `bounties` list of titles and URLs in task
number order. It includes only currently available parent tasks assigned to
that tool and shop. Weekday and cooldown rules apply, and linked repairs need
an active ticket. Guests see a link to `/volunteer/bounties` per title when
the board is unprotected. With protection enabled each URL is null. Guest
entries omit task IDs, descriptions and member information.

Signed-in visitors see only tasks they can claim and open at
`/volunteer/tasks/:id`. Both the tour and the detail page's `canClaim` require
an active, unexpired membership. A claimed, pending or completed child prevents
a second reusable claim by that member. Ordinary task prerequisites retain
their privileged-role exemptions. [Linked repairs](fix-tickets.MD) always
require valid prerequisite checkouts and exclude the ticket reporter.
The claim endpoint rechecks eligibility. After a multi-use claim, the portal
opens the returned child task for completion.

### Route and formats

The canonical route is `GET /volunteer/bounties`. It supports:

- HTML at `/volunteer/bounties`;
- JSON at `/volunteer/bounties.json`; and
- XML at `/volunteer/bounties.xml`.

Clients can also negotiate the matching representation with an `Accept` header.
HTML is intended for browsers and display screens; JSON and XML are public feed
representations.

### Filtering and contents

`shop` is optional. After URL decoding and trimming, it performs a
case-insensitive **substring** match against the shop name. Thus `wood` can
match `Wood Shop`; this is not an exact-name filter. Encode spaces and reserved
characters, such as `shop=Metal%20Shop`.

Only currently claimable, parent-level tasks are returned. Child tasks spawned
from multi-use claims and recurring tasks that are cooling down are excluded.
Each new recurring claim sets its next available date to the Eastern claim date
plus the configured number of calendar days. The task reopens at midnight
in New York on that date if its weekday also matches.
The feed checks the selected weekdays in `America/New_York`. A recurring task
set to **Sunday or Monday** appears on either day once its cooldown has elapsed.
A null or missing weekday permits any day. This applies to HTML, JSON, and XML.
Results are ordered by task number. JSON and XML expose these public task
fields:

- `id`
- `task_number`
- `title`
- `description`
- `credit_value`
- `status`
- `shop_name`
- `prerequisite_tools`
- `claimed_at`
- `next_available`
- `day_of_week` — nullable integer `0` (Sunday) through `6` (Saturday), or `7` for Sunday or Monday on recurring tasks

An empty set is a successful response, not a not-found error. Task descriptions
and shop/tool associations are public through these feeds, so private volunteer
instructions must not be stored in the exposed fields.

### Examples

An unprotected display screen:

```text
https://portal.example.org/volunteer/bounties?shop=Wood%20Shop
```

A protected JSON consumer with both filtering and token protection:

```sh
curl 'https://portal.example.org/volunteer/bounties.json?shop=Wood%20Shop&token=REDACTED'
```

An XML feed:

```sh
curl -H 'Accept: application/xml' \
  'https://portal.example.org/volunteer/bounties?shop=wood'
```

## Leaderboard

### Route and formats

The canonical route is `GET /volunteer/leaderboard`. HTML is available at that
path for browsers and display screens. JSON is available with the `.json`
suffix or `Accept: application/json`. XML is not supported.

### Ranking and contents

The leaderboard aggregates **lifetime** credit values for credit records whose
status is `approved` or `reversal`, sorts totals from highest to lowest, omits
members whose member record has been deleted, and then assigns the remaining
entries sequential ranks. Each public entry contains:

- `rank`
- `name` (the member's full name)
- `lifetime_credits` (rounded to one decimal place)

The `volunteer_leaderboard_top` portal setting controls the maximum number of
entries and defaults to `10` when unset. The caller cannot override this count.
An empty leaderboard is a successful response.

### Examples

A display screen:

```text
https://portal.example.org/volunteer/leaderboard
```

A protected JSON consumer:

```sh
curl 'https://portal.example.org/volunteer/leaderboard.json?token=REDACTED'
```

### Privacy

Publishing the leaderboard discloses member full names and lifetime credit
totals to anyone who can reach the route (or anyone who has the shared token
when protection is enabled). Operators should obtain appropriate consent,
consider whether names and rankings are suitable for the display's location and
audience, restrict access when appropriate, and establish a process for removal
requests. Token protection reduces casual access but does not make a publicly
visible screen private.

### Bounty catalog visibility

Public bounty feeds omit hidden shop names and hidden prerequisite tools,
including tools in hidden shops. The shop filter matches only visible shop names.
Authenticated task projections also redact hidden IDs/names unless the viewer
has catalog-management permission. These display rules do not remove stored
prerequisites or change checkout requirements. Linked legacy bounties never
expose creator identity when that creator is the anonymous ticket reporter.

### Held wiki update

The unpublished [weekday/Home wiki patch](wiki-volunteer-weekdays.patch)
updates the management, volunteer-credit, Home/navigation, and troubleshooting
pages. Hold it until the matching Rails and React changes are deployed; refresh
it against current WikiPages `master` and publish through the normal review
workflow. This local patch has not changed the live wiki.
