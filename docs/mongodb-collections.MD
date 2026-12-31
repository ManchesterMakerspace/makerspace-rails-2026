# MongoDB Collections

## Gift certificates

Preserve all [gift records](gift-certificates.md) across deployments and account
changes. No TTL applies. Run `bundle exec rake db:gift_certificate_indexes`
before enabling gifts. The [configuration check](gift-certificates.md#checking-configuration)
reads existing indexes without creating them. Both actions require the unique
`code_digest` index. Sales also require unique `invoice_id`,
`(purchaser_id, purchase_request_id)` and `transaction_id` indexes. Claims
require unique `gift_certificate_id` on `gift_redemptions`. The transaction and
claim indexes can use their existing string and numeric partial filters,
respectively. No new collection, index or backfill is required.

- `giftcertificate` is a top-level collection. Integer `_id` starts at 1001 using
  the existing `counter` document named `giftcertificate` plus 1000. Never reset
  this sequence. The invoice is created first, in the same transaction, with
  resource class `gift_certificate` and the decimal serial as resource ID.
  Store purchaser and invoice IDs, plan, months, USD cents, signer, purchase and
  settlement times, processor references, encrypted code and keyed digests,
  lifecycle status, refund/review fields, recipient `member_id`, actor, channel
  and redemption time. The optional `applied_expiration_at` captures the new
  membership expiration when the credit is applied so delayed Treasurer
  messages report the correct date. Delivery events and in-flight claims
  are embedded fields with separate entries for each Slack destination.
  Unique indexes cover invoice ID, code digest, purchaser plus request ID and
  string transaction IDs (partial). Lookup indexes cover sale reference,
  sale suffix, keyed code suffix, status plus descending creation time, purchaser
  plus descending creation time, member plus descending redemption time, last
  check and queued delivery events. Keep pending/failed rows for reconciliation.
- The existing `system_configs` collection stores `gift_certificate_purchase_enabled`
  and `gift_certificate_redemption_enabled` as string booleans. Missing keys
  mean off. These settings and the expiration field need no index or backfill.
- `gift_redemptions.gift_certificate_id` has a unique partial index for numeric
  values. A portal claim uses `GIFT-GC-<number>` and has no legacy suffix.
  Older documents omit this link and need no backfill.

- `gift_redemptions` stores one local $0.00 transaction per uppercase
  `GIFT-<reference>` string `_id`, with `member_id`, `actor_id`, `months`,
  `amount` (always zero), `suffix`, `created_at`, optional `applied_at` and `hold_reason`. A missing
  application timestamp reserves the reference while held. Build the nonunique
  indexes `{suffix: 1}`, `{member_id: 1, applied_at: 1, created_at: -1}` and
  `{created_at: -1}` with `GiftRedemption.create_indexes` before rollout.
- `gift_reference_guards` uses only the built-in unique string `_id` index.
  A transactional revision increment per final five characters (or shorter
  complete reference) serializes concurrent claims. Different full references
  may share a suffix. Aborted claims roll back the increment.

While deleting an account, `members.gift_deletion_started_at` blocks purchase
and redemption. The operation releases this marker even on refusal. After a
process crash, verify no cleanup is running and review membership and access
before an operator clears an abandoned marker. No TTL or new member index applies.

Applied gifts set `members.expiration_reason` to `gift_certificate`, use
`gift:GIFT-<reference>` in the existing paid-credit ledger and record the
transaction ID in audit snapshots. Only the original purchase has a processor invoice.

### Fob expiration attribution

The existing members collection stores optional `expiration_reason` and `reason_expiry` (milliseconds since epoch). Trust the reason only for that exact expiration. New paid expirations store `subscription`, `braintree_prepaid`, `cash_check` or `gift_certificate`. The report resolves older `paid` values from invoice history without rewriting members. Older documents can omit both fields. A manual edit writes a `membership_expiration_changed` event to the existing audit log, with the reason and optional private Other description in the after snapshot. Attribution itself requires no additional indexes.

## Tool galleries

`tools.photos` is an ordered embedded array. Each element has a random
`id`, `added_at`, `source` (portal or ledger), encrypted Slack file ID
`file` bound to the tool, and SHA-256 `digest` for Slack deletion events.
`photo_receipts` maps hashed request identities to IDs. An atomic append
writes both the receipt and `last_photo_added_at`. Receipts and the timestamp
survive unlinking to prevent replay and stop outstanding quests at cutoff.
`photo_alerts` stores outstanding invalidation warnings by opaque ID.
New fields default to empty or absent on older tools. There is no collection,
index build or migration to run. Tool audit snapshots exclude photo data.
Ledger reads only presence and latest addition time alongside inventory fields.
It retains original submissions and awards in its own database.

## WelcomePi directory journal

ChangeStream2MQTT owns five top-level collections in the Rails database. Provision them with `python directory_sync.py indexes` before starting the tracker. Existing member and card documents need no backfill.

| Collection | Contents and indexes |
| --- | --- |
| `welcomepi_directory_head` | Singleton `directory` stores the generation, inclusive revision and verified MongoDB timestamp as seconds and increment. |
| `welcomepi_directory_changes` | One changed member or card ID per revision, with collection, deletion flag and expiry. Unique compound index on `generation, revision`. TTL on `expiresAt` with zero delay. Readers enforce the seven-day cutoff even between TTL sweeps. |
| `welcomepi_directory_marker` | Singleton heartbeat written on a quiet source and after mutations. Observing its change in stream order establishes the snapshot boundary. |
| `welcomepi_directory_checkpoint` | Private singleton with the resume token and committed position. Replaced in the same majority transaction as the head, ID rows and announcement. |
| `welcomepi_directory_outbox` | Projected revision batches, delivery flag, index on `sent, _id` and seven-day TTL on `expiresAt`. A crash between MQTT acknowledgement and marking the row sent can repeat the batch. |

Tokenless kiosk credentials need `find` on the head and changes collections in addition to their existing read grants. Provisioned kiosks read those two through Rails. The legacy publisher excludes the entire `welcomepi_directory_` prefix.

Rails stores the station name, creation and modification timestamps, authorization revision, SHA-256 digest and shop/physical-tool grants in top-level `welcomepi_stations`. Unique indexes cover the digest and case-insensitive name. An internal attendance guard serializes scan commits with admin mutations. Provision indexes before registering stations (`bundle exec rails runner 'WelcomepiStation.create_indexes'`). The patched bridge publishes an ID-only MQTT notice and suppresses guard updates. WelcomePi also accepts the original bridge’s full-document mutation notices and reads the authoritative configuration from Rails.

The top-level `reservation_cache_revisions` collection contains the current list revision and in-flight writer IDs. Each reservation has an optional `cache_revision`. The first read initializes the revision for existing databases. Legacy documents are loaded on demand. Readers bypass incomplete snapshots. Administrative station events use the existing `audit_logs` collection.

WelcomePi attendance stores optional `checked_in_at`, `checked_out_at`, and `original_end_at` on `reservations`. A released booking uses its effective `end_at` for capacity and retains its original fee snapshot. Existing documents need no backfill.

The top-level `reservation_attendance_receipts` collection belongs to Rails. Its unique scan ID is the document key. The committed result and pending Calendar/Slack targets support idempotent confirmation. Provision its TTL index `{expires_at: 1}` with `expireAfterSeconds: 0` during rollout (`bundle exec rails runner 'ReservationAttendanceReceipt.create_indexes'`). Receipts expire after one day, counted from successful handoff when external work is pending. The kiosk does not access this collection directly.

[WelcomePi Tool Discovery](../tools/WelcomePi/README.md#tool-discovery) adds read-only `find` access on `locations` for mapped floors, parent IDs, pins and polygons. It uses existing reads of visible tools and shops, tagged managers and eligible checkout approvers. The tool projection omits `notes` and gallery metadata. Only a local request for a DM triggers member-specific verification and a checkout existence check for that tool. Visit state and card images stay in RAM. No collection, index or backfill is added.

WelcomePi reads one external Ledger collection, `ledger_checkout_suggestions`, for personalized next steps. The string Rails member ID is its `_id`. Only `paragraph` and a future BSON UTC `expiration` are projected on a local card session. The Ledger owns the collection, its regular expiration index and any Slack DM receipt in the separate Ledger database. Rails does not write it or create its indexes.

## Staff calendar occurrences

`GoogleEvent` owns the top-level `google_events` collection. Each record represents one
Google occurrence, uniquely indexed by calendar ID and Google event ID. Additional indexes
cover calendar/start/end, the saved Eventbrite MongoDB ID, and portal lifecycle/creation
time. Date-only values retain the exclusive end and calendar timezone. Full refreshes mark
absent occurrences removed, retaining their identity and links. Creator ID, selected shop,
portal state, provider ETag and privacy retry state survive refreshes. Draft expiration has
a lookup index because cleanup must confirm the remote deletion before deleting locally.
Install the indexes with `bundle exec rake data:ensure_unique_indexes` before enabling writes.

`system_configs` stores the last complete snapshot time and refresh error per calendar.
`eventbrite_slack_deliveries` also stores Google-only daily reminder receipts, grouped by
calendar and series or occurrence. Portal mutations write actor and occurrence ID to `audit_logs`.
Eventbrite receipts record `silenced_event_ids` after a successful Slack write. Existing receipts
default to an empty array. Reconciliation compares this set with the current venue markers.

## Daily reservation Slack announcements

`reservation_slack_announcements` is a new top-level durable delivery collection
owned by `ReservationSlackAnnouncement`. Its unique `(day, mode, channel_id)`
index represents one Eastern calendar day's summary in the actual resolved Slack
conversation and destination mode. `ts` is a string Slack message receipt;
`fingerprint` records the last successful content. `shop_ids` and `canvas_ids`
retain context for edits after the last reservation is removed, while its shop
still has a current resource/channel association with the destination. Send intent,
client message ID, attempt count, retry time, and last error support retry and
ambiguous-send handling. Historical receipts have no TTL and are not embedded
reservation records. Apply the index through `data:ensure_unique_indexes` before
running the new external `reservations:announce_today` schedule.

The nonunique `reservations` index `(status, end_at, start_at)` supports global
overlap and started-unpaid scans, which have no leading shop/member/tool filter.
It does not satisfy start-time ordering after the end-time range; readers retain
their deterministic result sort. `data:ensure_unique_indexes` installs this
additive index without creating or replacing other reservation indexes. No data
migration or new collection is needed.

`empty_agenda` records whether the last successful message had no announced
reservation rows, including promotional and neutral empty summaries. Before
today's first new post, yesterday's same-channel/mode receipt may be used to
delete that empty Slack message. `deleted_at` records a confirmed deletion or
already missing message; its historical `ts` and receipt are retained. Nonempty
summaries are not deleted by this cleanup, and no TTL removes the records.
`deleted_at` also marks removal of a current-day announcement whose represented
shops have all been deleted or no longer serve that channel after tool deletion,
shop moves, or channel reassignment. That removal retains its historical `ts`, clears
obsolete shop/canvas/fingerprint context, and renews its client message ID so a
later shop in that channel can post again. A successful new post replaces `ts`
and clears `deleted_at`. No field or index addition is needed for this lifecycle.

The existing top-level `shops` collection adds Boolean
`slack_announce_empty_reservations` (default `false`, including legacy records)
and String `announcement_test_canvas_today`, an isolated rolling canvas ID used
only by nonproduction announcement destinations. Production continues to use
`canvas_today`; these IDs are live slots, not historical date snapshots. No
reservation collection fields or indexes change.

## Continuous paid membership accounting

Existing top-level `members` adds whole-month `continuous_paid_membership_months`,
Decimal128 internal balance, streak ID, revision, estimated flag, reset identity,
and backfill timestamp/run provenance. `(expirationTime,
continuous_paid_membership_balance)` supports the minute expiration sweep;
existing status/expiration indexes support revocations.

Legacy documents missing the estimated flag default to estimated, including on
unrelated saves. New accounts initialize it to false at creation; backfill sets
the reviewed result explicitly.

New top-level `membership_paid_credit_entries` retains applications, refunds,
settlement reversals, resets and admin adjustments across streak changes. Fields
include source/invoice/member/streak identity, decimal months/delta, original paid
amount/currency, cumulative refund/deduction, timestamps, coverage boundaries,
estimates, a source-operation revision for historical refunds, and correction
details. Unique `(source_key, member_id, action,
action_key)` prevents duplicates. `(member_id, streak_id, occurred_at)` supports
reconciliation; `(invoice_id, action)` finds refund recipients.

New top-level `membership_paid_backfill_runs` stores cutoff, mode, checkpoint,
counts and completion time. `membership_paid_backfill_reports` stores per-member
balance, evidence, estimates, issues, mode and outcome. `(run_id, member_id)` is
unique; `(run_id, status)` supports retries/review. These private operator records
have no TTL.

Existing `invoices` adds application/reversal timestamps, source identity,
an offline payment-confirmation timestamp (including first-fob-held cash/check),
`membership_paid_next_invoice_id` on the parent for recurring offline receipt
recovery, recipient ObjectIds, original decimal paid amount/currency, operation revision,
and embedded confirmed refund records (identity, decimal amount as text, currency,
timestamp). Embedded refunds are **not** a collection. Recurring clones clear
prior-cycle state. `groups` adds an operation revision to serialize roster edits
against application. Deploy additive definitions and run
`membership:ensure_paid_indexes` before accounting/backfill rollout; baseline
application remains a separate operation. See [rules and rollout](continuous-paid-membership.md).

## Member remember-cookie lifecycle

The existing top-level `members` collection's `remember_created_at` supports
Devise's two-week renewable phone remember cookies. No new field or index is
introduced. Logout clears this timestamp under the existing global invalidation
policy. Remember credentials also use `authenticatable_salt`, which incorporates
the encrypted password and existing `session_token`; changing either invalidates
old credentials. Persistence is requested per login/device, not stored as a
member-wide preference. Temporary TOTP/persistence state lives in the encrypted
session cookie. See [authentication](authentication.md).

## Tool groups

`tool_groups` stores shop-scoped physical-tool sets, disjoint prerequisites,
description, requestable/reservable/announce flags, announcement channel,
archive state, and revision. Its `(shop_id, name)` index is unique with English
case-insensitive collation; member/prerequisite indexes support reference guards.
`CatalogMutationLock` coordinates groups and physical tools because a unique
index cannot span both collections. Shop deletion destroys all of its active and
archived groups before cascading tool deletion; direct tool deletion still rejects
references from either kind of group.
Before a group is destroyed, its open checkout requests become `deleted` and its
open volunteer requests become `revoked`, using the same cleanup as archival.
Terminal request history remains stored.
Group destruction captures announcement names/channels before target removal and
retires open-request Slack posts after destruction, including during shop cascades.
Included-tool membership edits reconcile satisfied checkout requests for that group
inside the catalog transaction: status becomes `closed` with `checked_out_id`
pointing to an existing active checkout. Unsatisfied and unrelated requests remain
open; archival instead marks requests `deleted`. These changes add no fields or
indexes and require no backfill.

`tool_checkouts` remains physical-tool-only. Optional `group_id`, `group_name`,
`group_revision`, and `approval_batch_id` record provenance. Newly created
checkouts in one group batch share an approver credit ID. Checkout and approver
requests target exactly one of `tool_id` and `tool_group_id`.

`reservations` stores expanded `tool_ids`, `selected_tool_ids`, `tool_group_ids`,
and `group_snapshots`. Snapshots contain the group name, revision, tool IDs and
prerequisite IDs at selection time. `checkout_approvers.group_granted_tool_ids`
retains individual grants when a group assignment is removed.

Before updated clients are released, run `bundle exec rake data:ensure_unique_indexes`.
This also replaces the old open volunteer-request key with
`(member_id, tool_id, tool_group_id, status)`. No checkout backfill is needed.
Also run `RAILS_ENV=production bundle exec rake data:ensure_checkout_indexes` to
install the nonunique `(tool_group_id, status)` checkout-request lookup index used
by group lists, duplicate checks, reconciliation and archival. Model declarations
alone do not install indexes in an existing database.
MongoDB transactions require a replica set.

This is the source-of-truth inventory of MongoDB collections owned by the
Rails application. Collection names are Mongoid's default pluralized model
name unless the model declares `store_in` explicitly.

## Recent collection changes (August 29–September 12, 2026)

This inventory was reconciled against the preceding two weeks of model and
index-task changes:

- `shortcodes` was added for permanent short URL mappings. Both the code and
  target URL are protected by full unique indexes.
- `slack_identity_conflicts` was added to persist unresolved or administratively
  resolved Slack/member identity conflicts.
- `invoices` gained a sparse reservation lookup index, and its transaction ID
  uniqueness contract was made explicit.
- `reservations` gained a sparse invoice lookup index.
- tool-name uniqueness changed from global uniqueness to case-insensitive
  uniqueness within a shop; the catalog query index was also added.
- `locations` was added: a self-referential tree for placing a shop's
  cabinets/shelves/drawers on its floor-plan map, or nesting them under each
  other. Foundational data model only so far -- no controller/route/UI yet.

The table includes collections accessed without a Mongoid model: `checkins` is
queried directly by the administrative space-usage interface, and `notes` is
created/indexed by `data:ensure_unique_indexes` for legacy member notes.

Every collection has MongoDB's implicit unique `_id` index. The **Expected
indexes** column lists additional indexes declared by the application; “None”
means that only `_id` is expected. Direction `1` means ascending. Partial
conditions are included where they are part of the index contract.

| Collection | Model | Purpose | Expected indexes (in addition to `_id`) |
| --- | --- | --- | --- |
| `audit_logs` | `AuditLog` | Immutable audit events for member, billing, rental, reservation, and administrative actions, plus one entry per Slack message the portal sends (`log_type: "slack"`, `event_type` `slack_message_sent` or `slack_message_failed`, `resource_type: "SlackChannel"` with the destination channel or Slack user ID as `resource_id`, the member as subject for a DM, the text in `slack_message` and the sending code, receipt and error in `after_snapshot`). Slack entries grow the collection noticeably faster than other events; there is no expiry yet. A category used by the admin filter is derived from `event_type` (`AuditLog::CATEGORIES`), not stored. | `{ log_type: 1 }`; `{ event_type: 1 }`; `{ actor_id: 1 }`; `{ subject_id: 1 }`; `{ resource_type: 1, resource_id: 1 }`; `{ created_at: 1 }` |
| `braintree__notifications` | `BraintreeService::Notification` | Stored Braintree webhook kind, timestamp, and payload data. | None |
| `cards` | `Card` | Member access-card identifiers, holder details, expiration, and validity. | Unique `{ uid: 1 }`, partial when `uid` is a string; `{ member_id: 1 }` (deployment task) |
| `checkins` | None (direct collection access) | Facility check-in events used by administrative check-in and space-usage reporting, and read (never written) by the weekly usage report. | None beyond `_id` is declared by this repository |
| `counter` | `Counter` | Atomic `seq` values for named client sequences, with one document per sequence (for example, `_id: "tickets"`). | None |
| `checkout_approvers` | `CheckoutApprover` | Members authorized to approve Safety Checkouts, optionally scoped to shops or tools. | None |
| `checkout_approver_requests` | `CheckoutApproverRequest` | Open, approved, declined, or revoked requests from checked-out members volunteering to approve checkouts for a tool or group. | Unique `{ member_id: 1, tool_id: 1, tool_group_id: 1, status: 1 }`, partial when `status` is `open` |
| `checkout_reminder_deliveries` | `CheckoutReminderDelivery` | Top-level pending Resource Managers reminder posts. The UUID identifies a Slack send across retries. Stores request IDs, destination, warning date, and Slack receipt until all participating requests have recorded delivery. | Default `_id` only |
| `default_permissions` | `DefaultPermission` | Default enabled/disabled values applied to member permissions. | None |
| `earned_memberships` | `EarnedMembership` | A member's earned-membership program and its requirement/report relationships. | `{ member_id: 1 }` (deployment task) |
| `earned_membership__report` | `EarnedMembership::Report` | Periodic earned-membership reports; report-requirement snapshots are embedded in these documents. | None |
| `earned_membership__requirement` | `EarnedMembership::Requirement` | Earned-membership targets, rollover limits, and term configuration. | None |
| `earned_membership_terms` | `EarnedMembership::Term` | Progress and satisfaction state for individual earned-membership terms. | None |
| `groups` | `Group` | Household/group memberships, their primary member, subscription, and shared expiration. | Unique `{ groupName: 1 }`, partial when `groupName` is a string Members of a household carry its `groupName` as an ObjectId, the form Mongoid stores and queries; older raw updates wrote it as a String (see `console-scratch/scripts/repair_household_group_names.rb`), and `Group#household_member_ids` matches both. |
| `household_invitations` | `HouseholdInvitation` | A household primary's invitation to a second adult: the household (`group_id`), the invited email, a SHA-256 digest of the link token (the token is never stored), status (`pending`, `accepted`, `revoked`; expired is computed from `expires_at`, 14 days after the last send), send count, who invited and who accepted. An open invitation holds one of the plan's seats. | Unique `{ token_digest: 1 }`; `{ group_id: 1, status: 1 }`; `{ invited_email: 1, status: 1 }` |
| `invoice_options` | `InvoiceOption` | Purchasable billing choices, prices, plans, promotions, and renewal operations. A household plan's `household_size` (integer, 2 or more, blank counts as 2) is how many adults it covers. | None |
| `invoices` | `Invoice` | Amounts due and billing-operation state for members and other invoiceable resources. A failed recurring charge also records `last_failed_transaction_id`, `last_failure_type` (Braintree's `soft_declined` or `hard_declined`, the transaction status for other failures, `unknown`, or `cleared` after the member changed the payment method) and `last_failure_message` (plain wording safe to show the member, or blank), which drive Pay now (`PaymentFailure`); the next billing cycle's invoice starts without them. No new index. | Sparse `{ reservation_id: 1 }`; unique `{ transaction_id: 1 }`, partial when `transaction_id` is a string; `{ member_id: 1 }` (deployment task) |
| `locations` | `Location` | Self-referential tree for shop map placement (cabinets/shelves/drawers) and named references into a shop's floor-plan SVG. | `{ shop_id: 1 }`; `{ parent_id: 1 }` |
| `mailtrap` | `MailtrapEvent` | Delivery events received from Mailtrap webhooks and linked back to members/messages. | `{ member_id: 1 }`; unique sparse `{ event_id: 1 }`; `{ message_id: 1 }`; `{ occurred_at: 1 }`; sparse `{ mailtrap_message_id: 1 }` |
| `mailtrap_messages` | `MailtrapMessage` | Outbound email metadata used to correlate messages with later delivery events. | Unique sparse `{ message_id: 1 }`; `{ member_id: 1 }`; `{ email: 1 }`; `{ created_at: 1 }` (the deployment task also enforces the existing member index as non-unique) |
| `members` | `Member` | Member identity, authentication, membership status, expiration, billing links, provisioning state, and the sent-state of the member reminder emails (`fob_reminder_count`, `fob_reminder_last_sent_at`, `signup_reminder_count`, `signup_reminder_last_sent_at`; no new index). | Unique `{ email: 1 }`, partial when `email` is a string; unique `{ customer_id: 1 }`, partial when `customer_id` is a string; `{ status: 1, startDate: 1, expirationTime: 1 }` |
| `membership_snapshots` | none (legacy) | Legacy. Formerly date-stamped snapshots of active members that fed the volunteer spreadsheet. No model, task, or seed reads or writes it since the spreadsheet tasks were retired; the existing documents are left in place and can be dropped manually after a backup. | None |
| `payments` | `Payment` | Legacy PayPal/IPN payment and subscription-event records. | `{ member_id: 1 }` (deployment task) |
| `permissions` | `Permission` | Per-member enabled/disabled permission values. | `{ member_id: 1 }` (deployment task) |
| `notes` | None (legacy/direct collection) | Legacy member notes retained and indexed by the deployment task. | `{ member_id: 1 }` (deployment task) |
| `registration_tokens` | `RegistrationToken` | One-time signup invitations carrying email, duration, and role. | None |
| `rejections` | `RejectionCard` | Rejected/unassigned access-card scans available for later assignment. | None |
| `rental_spots` | `RentalSpot` | Physical rentable locations or storage units and their rental-type configuration. | None |
| `rental_types` | `RentalType` | Rental product categories and links to invoice options. | Unique `{ display_name: 1 }`, partial when `display_name` is a string |
| `rentals` | `Rental` | A member's rental assignment, agreement, subscription, expiration, and lifecycle status (including `awaiting_verification`, with `vacated_reported_at` set when the member reported vacating). | `{ member_id: 1 }` (deployment task) |
| `reservation_blackouts` | `ReservationBlackout` | One-time or recurring periods when a shop cannot be reserved. | `{ shop_id: 1, recurrence: 1, start_date: 1, end_date: 1 }` |
| `reservations` | `Reservation` | Shop/tool reservation intervals, approval state, invoicing, and external-calendar synchronization. | Sparse `{ invoice: 1 }`; `{ shop_id: 1, status: 1, start_at: 1, end_at: 1 }`; `{ member_id: 1, status: 1, start_at: 1, end_at: 1 }`; `{ tool_ids: 1, status: 1, start_at: 1, end_at: 1 }`; `{ status: 1, end_at: 1, start_at: 1 }` |
| `shortcodes` | `Shortcode` | Permanent mappings from generated short codes to deep-link target URLs. | Full unique `{ code: 1 }`; full unique `{ target_url: 1 }` |
| `shops` | `Shop` | Shop catalog, reservation rules, communication channels, and resource integrations. | Unique case-insensitive `{ name: 1 }` with `en` strength-2 collation, partial when `name` is a string |
| `slack_identity_conflicts` | `SlackIdentityConflict` | Unresolved and resolved conflicts between Slack identities and member records. | `{ slack_id: 1 }`; `{ member_id: 1 }`; `{ resolved_at: 1 }` |
| `slack_users` | `SlackUser` | Current and historical mappings between members and Slack identities. | Unique `{ member_id: 1 }`, partial for object IDs with `invalidated_at: nil`; unique `{ slack_email: 1 }`, partial for strings with `invalidated_at: nil`; unique `{ slack_id: 1 }`, partial when `slack_id` is a string |
| `system_configs` | `SystemConfig` | Runtime settings, job results and Open Tickets canvas registrations. Each `fix_ticket_canvas/<workspace>/<channel>` key stores the Slack canvas ID in `value`, full rebuild state in `last_run_status` (pending or success) and last full success in `last_run_at`. Registrations survive channel changes and contain no ticket text or identities. | Unique `{ key: 1 }` |
| `tool_checkout_requests` | `ToolCheckoutRequest` | Member requests for a tool or group Safety Checkout, including declines and system timeouts. Each entry in the embedded `reminders` hash counts one delivery for this request. Shared entries identify the post by delivery UUID, Slack channel and timestamp, and retain its display names, day and deadline for edits. `reminder_open` marks outstanding edits. A decline without `decided_by_id` denotes a timeout. | `{ member_id: 1, status: 1, request_date: 1, _id: 1 }`; `{ tool_id: 1, status: 1, request_date: 1, _id: 1 }`; `{ tool_group_id: 1, status: 1 }` (all installed by `data:ensure_checkout_indexes`) |
| `tool_checkouts` | `ToolCheckout` | Granted or revoked member Safety Checkouts for tools. A reinstatement is a new document whose `reinstated_from_id` points at the revoked one; the revoked document is retained unchanged. Fields: `revocation_reason`, `revoked_by_id` (set on revocation); `reinstatement_reason`, `reinstated_by_id`, `reinstated_at` (set only on the reinstating document); `request_note` (copied from the fulfilled `tool_checkout_requests.note`). These notes are internal and serialized only to approvers of the tool, RMs, board and admins. "Reinstated" status is derived at read time, not stored. No index was added. Several documents per member/tool are therefore possible (no unique index). | `{ member_id: 1 }` (deployment task) |
| `tools` | `Tool` | Tool catalog, shop ownership, Safety Checkout prerequisites, and reservation rules. | Unique case-insensitive `{ shop_id: 1, name: 1 }` with `en` strength-2 collation, partial when `name` is a string; `{ shop_id: 1, name: 1, _id: 1, disabled: 1 }` with the same collation |
| `volunteer_credits` | `VolunteerCredit` | Volunteer credit awards, approvals, discounts, and reversals. | `{ member_id: 1 }` (also enforced as non-unique by the deployment task); `{ status: 1 }`; `{ created_at: 1 }`; unique `{ tool_checkout_id: 1 }`, partial when `tool_checkout_id` is an object ID |
| `volunteer_events` | `VolunteerEvent` | Volunteer events, attendees, eligibility prerequisites, and open/closed state. | `{ status: 1 }`; `{ status: 1, event_date: 1 }` (deployment task); unique `{ event_number: 1 }`; `{ shop_id: 1 }` |
| `volunteer_tasks` | `VolunteerTask` | Volunteer bounties/tasks, affected tools, claims, verification, recurrence, credit values, and optional parent-task weekday restrictions (`day_of_week`). | `{ status: 1 }`; `{ status: 1, completed_at: 1 }` and `{ status: 1, claimed_at: 1 }` (deployment task); `{ claimed_by_id: 1 }`; `{ parent_task_id: 1 }`; `{ shop_id: 1 }`; unique `{ task_number: 1 }` |

`EarnedMembership::ReportRequirement` is not listed as a collection because it
is embedded inside `earned_membership__report` documents.

`volunteer_tasks.affected_tool_ids` stores distinct tool IDs as strings.
The default and the interpretation of a missing field are both `[]`.
Each tool must be non-hidden and belong to the selected shop on assignment.
These references are independent of `prerequisite_tool_ids`. Reads and new
child claims omit hidden, removed and relocated tools. Existing children
retain their own selections when the parent is edited. No backfill,
additional collection or index rollout is required.

`volunteer_tasks.day_of_week` is an optional integer, `0` (Sunday) through `6`
(Saturday), or `7` for Sunday or Monday on recurring tasks, defaulting to null. Missing legacy values also mean any day. It
restricts new claims only on top-level `reusable`, `repeatable`, and `recurring`
tasks, using the date in `America/New_York`. Child claims do not inherit the
restriction. Retained metadata on single-use or cancelled tasks is ignored, so
existing claims and lifecycle updates remain available. A new recurring claim
sets the parent's date-only `next_available` to the Eastern claim date plus
`days`. Existing saved dates are preserved and become eligible at Eastern midnight.

## Volunteer approval reminder receipts

Existing `volunteer_tasks` and `volunteer_events` documents store private
`approval_notification` hashes and `approval_notification_history` arrays;
there is no separate claim or notification collection. The current state stores
wait start (`started_at`), subject, and unique intent `generation_id` before
posting, and adds Slack's message `ts`, returned channel, and `destination_mode` (`production` or `test`)
after a successful acknowledgment. It also stores final `outcome` and `closed_at`.
`finalized: false` marks a closed outcome awaiting final-delivery processing.
Closure fields and this flag are persisted in the same MongoDB write as the
lifecycle transition, using dotted updates that preserve concurrent Slack
receipt fields. Sync finalizes closed snapshots without a posted message;
late receipt registration reopens final delivery. Review clocks use native UTC
timestamps. These fields are not included
in task/event API serialization.

The reminder job posts after more than five days, then updates the saved message
in place. Final outcomes are persisted before their Slack update so future runs
can retry delivery. A closed snapshot without a `ts` does not create a new final
post. For a task that returns to available and is claimed again, the preceding
intent or receipt moves to `approval_notification_history`; a late post receipt
or final update does not overwrite the later claim's state. Conditional writes
retain a competing post's first registered receipt and duplicate messages are
removed best effort. Saved conversation IDs remain tied to their original
production/test destination mode; mismatched-mode updates are refused and
retained for the intended environment.

Changing an open event's date archives its live channel reminder with a
`Rescheduled from ... to ...` outcome, `rescheduled: true`, closure time, and
`finalized: false`; the same guarded MongoDB write saves the new date and clears
`approval_notification`. It appends history rather than replacing it, and
retries if a concurrent post adds its Slack receipt before that write. A
concurrent schedule/status change aborts the reschedule instead of reporting
success. Normal model validation and callbacks still run. The old Slack message
is updated immediately to retire the previous schedule's reminder; failed
delivery remains in the existing history retry scan even when the new date is
in the future or absent. If the new schedule becomes overdue, it creates a fresh
intent, timestamp, and wait clock. Generation IDs distinguish separate intents
even when the date is later changed back to its original value; legacy receipts
without an ID remain supported. A late post attaches to its archived intent and
reopens final delivery, leaving the current schedule's reminder untouched. Date
changes without a channel intent do not create reminder history.

A task approval initially stores `Credit award not confirmed` with the completed
status, then replaces it with an approved outcome after credit creation succeeds
or a `Credit award failed` outcome if creation raises. If that later metadata
write fails, the initial warning remains available for final-message retry and
manual verification. For a posted reminder, a
finalized warning means its Slack update was delivered, not that the credit
problem was resolved. Failed
warning delivery uses the same retry fields; the reminder job does not retry
creating credits. A successful lifecycle write always includes its initial
closure metadata; confirmation of the credit outcome can still fail separately.

Event closure uses the same provisional unconfirmed warning before processing
attendee awards. The final outcome reports any member lookup, credit creation,
award notification, or discount-processing failures with the affected member IDs
and processing stages, counting each affected attendee once. Award notification
failures do not skip discount processing for the saved credit. Deleted or inactive members are skipped. Other attendees
still receive their awards. Event closure requests error propagation from the
credit notification and discount helpers; other callers retain their existing
rescued-error behavior. In propagation mode, event closure owns the single
error report and discount error notice rather than repeating them at each helper
layer. The job retries warning delivery rather than creating
credits again. Failed outcome persistence leaves the unconfirmed warning in place.

Unlinked task destruction runs a model callback before removing its receipts.
It withdraws pending review with cancelled status and a deletion-requested
outcome in one write, closes open historical reminders, and requires successful
final delivery for every known posted message before destruction proceeds.
Slack failures retain the cancelled task and retryable receipt for the daily job;
the authenticated task DELETE endpoint returns structured HTTP 503
(`error: service_unavailable`) rather than an unhandled exception. Successful
deletion still returns 204; deleting a linked bounty remains forbidden with 422.
retry deletion after delivery recovers. Already closed review outcomes remain
unchanged. A reminder worker whose post or update outlives task deletion removes
that message best effort only after confirming the task/event document is absent
on the MongoDB primary. Missing claimant records use `Unknown member` during
subject generation, allowing reminder updates and task deletion even without a
saved subject. Failed existence checks retain the message and report the error.
Cleanup failures are reported. Low-level `delete` and
`delete_all` bypass callbacks; event deletion remains outside this cleanup.

The compound `{ status: 1, completed_at: 1 }` task index supports the
pending-completion scan; `{ status: 1, event_date: 1 }` supports the dated open
event scan. These indexed age scans run separately from final-delivery retries,
whose private receipt predicates have no declared indexes.
The [Procfile release command](../Procfile) runs
`data:ensure_unique_indexes` to install both nonunique reminder indexes on existing
databases. Deployments that bypass that release command must run
`RAILS_ENV=production bundle exec rake data:ensure_unique_indexes` before enabling
the updated reminder job. This step creates only these volunteer lookup indexes;
it does not attempt to install the task/event number unique indexes or require a
number backfill. Repeating it retains compatible indexes. Model declarations
alone do not install indexes on existing collections.
See [the job inventory](jobs-tasks-services.MD#volunteer-approval-reminders) for
age thresholds, channel routing, and recovery behavior.

The proposed shop RM notification rollout adds a separate private
`approver_notifications` hash on those same documents. Task delivery paths are
keyed by completion-submission timestamp and manager ID; event paths are keyed
by scheduled date (`event_YYYYMMDD`) and manager ID. Existing date buckets remain
as notification history. Legacy `event` buckets are atomically renamed to the
existing date on the first scan or before a normal model update reschedules the
event; a missing old date uses `event_undated`. Renames guard the stored date and
refuse collisions with an existing date bucket, preserving both sets of receipts
and blocking that date update on conflict. Deployment must drain or stop workers
using the legacy path before renaming buckets; their in-flight acknowledgments
otherwise target a removed path and can lead to a duplicate on lease recovery.
Each recipient stores `state` (`sending`, `sent`,
`failed`, or `obsolete`), a sending-lease token and `attempted_at`; successful
posts additionally store `ts`, returned channel, `sent_at`, and
`destination_mode`. Failed or stale sending attempts can be retried without
repeating a recipient with a durable successful receipt. If the manager's Slack
identity is unavailable or no longer belongs to them at the post-lease check,
delivery remains `failed` without posting and can retry after relinking. An open
event rescheduled to today or later, or made undated after leasing, also keeps a
`failed` receipt until its scheduled/restored date has passed. Reversible
manager eligibility changes (role/shop removal, suspension/revocation or becoming
the task claimant) and a moved/cleared activity shop also leave `failed` receipts;
they can retry once eligibility is restored for the same pending submission.
Deleted managers, terminal tasks/events, and superseded task submissions become
`obsolete`; successful `sent` receipts remain unchanged by eligibility changes.
A different event date uses a new bucket and can notify the same manager again
after that date passes; returning to a previous date reuses its saved receipts.
An accepted post with
failed receipt persistence keeps its sending lease and reports uncertainty;
lease expiry after that failure or a worker crash can permit a duplicate DM.
These fields remain excluded from
task/event API serialization, require no new collection or index, and do not
replace the five-day escalation receipt/history.

The private `volunteer_tasks.claimant_reminders` array stores each claim's task/member/time identity, Slack destination mode, intended recipient, post ID, returned conversation and timestamp, and closure flag. Daily scans use the status/claim-time index for the five-hour threshold. Prior claims retain their own receipts when a one-time task is reclaimed. Deleting an unlinked task holds the claimant delivery lease through removal and closes open claimant receipts first. A failed final edit retains the cancelled claim and receipt for retry. The existing per-submission `approver_notifications` map also records eligible tool approvers by member ID, so overlapping roles share one receipt.

## Keeping indexes in sync

The table describes the indexes expected from model declarations, not a live
database inspection. After changing an index declaration, update this file and
use the repository's Mongoid index deployment process for each environment.

## Repair tickets

The sparse `fix_tickets` index on `slack_ticket_team_id, slack_ticket_channel_id, slack_ticket_ts` matches incoming Slack photo replies to a single current root.

Embedded event photos can carry a safe `upload_error` during reconciliation
and a final `reason` and position on failure. Only the uploader sees the
reason in ticket details. `audit_logs` records `ticket_photo_upload_failed`
with the step, safe cause and optional position. Pre-ticket failures use a
synthetic upload reference. Known tickets use their ticket ID. The audit
omits the actor and request IP. No new indexes are required.

- `fix_tickets`: new `_id` values are integers allocated by `Ticket.pull` from the `counter` collection's `tickets` sequence; legacy ObjectIds remain supported. Reporter identity (restricted), report fields, current/submitted priority, status/confirmation, member ObjectId assignments/provenance, visibility, bounty/reward references, revision and business timestamps. Slack root ts/channel/team and delivery_job_id/delivery_job_until (the queued/retrying chain reservation) are operational fields and do not advance updated_at.
- `fix_ticket_events`: append-only redacted-output event history and transactional notification outbox. actor_id and recipients are restricted; field_changes contains publishable changes. Delivery receipts/errors are internal. Embedded photos include an opaque ID, status, protected Slack references and a sparse `photos.digest` deletion lookup index. Events can hold opt-in Slack file links and a private submission digest. A `slack_photo` event preserves the caption independently of the source message.
- `fix_ticket_photo_uploads` stores short-lived normalized JPEG bytes for portal selections and direct Slack imports. The deterministic string primary key deduplicates staging. A compound `actor_id, photo_id` index supports transactional claims. The `expires_at` TTL index expires abandoned selections after one hour or claimed uploads after 24 hours. Delivery removes processed records. Run `bundle exec rake data:ensure_unique_indexes` before deployment. See [photo storage](fix-tickets-collection.MD#photo-storage-and-delivery).
- `fix_ticket_reveals`: admin-only privacy access audit; intentionally separate from board-readable audit_logs.

Ticket references in events, reveals, volunteer tasks and credits accept integer
IDs and legacy ObjectIds. `audit_logs.resource_id` likewise preserves integer
IDs for FixTicket records, while other resources retain ObjectIds. API resource
IDs remain strings. Never reset the `tickets` counter against existing tickets.

Existing tools gain out_of_service (false for legacy documents), independent of disabled/Hidden. volunteer_tasks gain optional ticket_id. volunteer_credits gain restricted ticket_id for reporter rewards. members gain an internal fix_ticket_write_revision used to serialize concurrent cap/priority writes. Run `bundle exec rake data:ensure_unique_indexes` before enabling tickets. MongoDB replica-set transactions are required; unsupported deployments fail closed.

FixTicketEvent `note_role` is private submission-time attribution (`reporter`, `assignee`, or absent for legacy/staff notes). It is not exposed as reporter metadata.

## Checkout expiration fields and index

Existing top-level tools and tool_groups documents gain optional
checkout_training_plan_url strings. Tools also gain checkout_expiration_years
(nullable integer, 1–5). Existing tool_checkouts documents gain expires_on
(nullable Date), expiration_revision (integer default 0), expiration_notice_state
(embedded hash of highest delivered stage per email/slack channel, plus `canvas_completed: 3`
after an expired checkout's shop roster is successfully published), renewed_from_id,
and superseded_by_id (nullable ObjectIds referencing tool_checkouts). These are
fields, not new collections. Missing dates stay non-expiring; no backfill occurs.
Date changes increment the revision and clear delivery state in the same
transaction. Renewal links and predecessor supersession are transactional.
Legacy `canvas: 3` values recorded enqueue acceptance only and are ignored by the
expiration scan. No backfill is needed: rows without `canvas_completed` are retried.

The compound tool_checkouts index is
{ revoked_at: 1, superseded_by_id: 1, expires_on: 1, member_id: 1 } for current
expiry scans. Deploy it with the repeatable
`bundle exec rake data:ensure_checkout_expiration_indexes`; this creates the
index without changing documents. Existing member/tool lookup indexes remain.
Expiration audits use existing audit logs; notice settings and run status use
the existing SystemConfig storage.

## Eventbrite collections

The six ingestion collections are top-level Mongoid collections; the additional
Slack delivery collection is described below. `eventbrite_events`, `eventbrite_orders`,
`eventbrite_attendees`, and `eventbrite_ticket_classes` have unique
`(organization_id, eventbrite_id)` indexes; IDs remain strings. Event date/public
eligibility and order/ticket/attendee parent lookups are indexed. Attendees index
email/member and member/organization/order lookups. Only attendees store member
links; orders derive their potentially multiple members through attendees.
Invalidated events, refunded orders, and deleted ticket classes retain history.
Order `refunded_at` records the provider refund timestamp or provider changed time,
never import time. It may be nil even for an invalidated/refunded order when no
provider date is known; `refund_evidence` and invalidation still retain the refund.
Existing refund timestamps survive replay, and missing ones can be filled later.
`eventbrite_webhook_deliveries` indexes completion/failure/due/lease state; its
`expires_at` TTL is set only after completion, for 30 days. `eventbrite_sync_runs`
indexes kind/completion and persists criteria, page progress and success watermarks.
Its organization snapshot comes from the configured optional allowlist or, when
blank, the token's paginated organization discovery; resumed runs retain that snapshot.
Within `progress`, `order_listing_version` identifies the unfiltered order query.
Legacy order cursors are cleared once on resume when that marker is missing;
event-page progress and saved filters are preserved. No new collection/index is needed.
Member indexes pending reconciliation time and adds source event ID/snapshot,
provider prompt state, and pending local email-link reconciliation. No new
embedded documents become separate collections.
The additive nonunique attendee index `(organization_id, order_id, member_id)`
supports order detail/member aggregation and correlated history existence joins
without requiring an event ID. It is installed by `data:ensure_unique_indexes`;
no collection or data migration is needed.
Apply model indexes through `data:ensure_unique_indexes` before ingestion; see
[Eventbrite lifecycle and rollout](eventbrite.md).

## Eventbrite announcement state

eventbrite_events now stores series identity, safe public presentation metadata,
capacity, sold/remaining inventory snapshots, `ticket_sales_start_at` (earliest
scheduled future admission opening when no class is on sale),
`has_member_ticket_class` (case-insensitive name/description match), inventory_refresh_at, and a
slack_receipts hash keyed by delivery ID (embedded values, not a collection).
Sale metadata is replaced alongside inventory after a complete successful fetch.
Existing events default to no member match and an unknown sale date until refreshed.
No new indexes or collection rollout are needed for these fields.
Series and due-inventory lookup indexes support recovery.
eventbrite_slack_deliveries is a top-level durable outbox. Its unique key is
organization_id/scope_id/kind/day/mode. It retains represented event IDs, revisions,
actual channel/ts, stable client message ID, attempts, due/failure state and ambiguous
send markers. Lookup indexes cover due work and represented occurrences.
No TTL removes message history. Apply indexes with data:ensure_unique_indexes.
`last_error` includes bounded, filtered error details and Slack response validation
messages for new failures. Existing class-only or ambiguous errors are retained;
rerunning a reminder does not erase terminal state. HTTP 429 retains due work
without a failed_at or sending_at marker. Error handling uses existing delivery fields and indexes.
Duplicate notifications preserve pending retry deadlines and serialized publication
selection keeps receipts anchored to the occurrence actually sent. An order update
marks its previous occurrence for inventory reconciliation before replacing the
order's event ID, preserving both sides of a transfer across interrupted deliveries.
These lifecycle fixes add no fields or indexes.
