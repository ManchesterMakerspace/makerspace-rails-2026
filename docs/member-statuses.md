# Member Statuses

The Active Fobs tab and Members expiration and reason filters use the card's own validity (`activeMember` or `nonMember`) and strictly future expiry. They group expirations from midnight to the next midnight in America/New_York. A reason describes the current expiration and grants no status or access. These reports introduce no status mutations.

The Ledger uses an unmerged `activeMember` with an unexpired `expirationTime` for checkout suggestions. This includes paid-up membership without a recurring subscription. Generation and the local WelcomePi paragraph do not require game participation. This consumer never changes membership status.

## Member Orientation on Home

On return visits the portal uses `paidPendingStart` (Awaiting activation) to show the configured link. A member without an expiration qualifies through a subscription ID, a held gift redemption or a settled membership invoice. Pending status alone does not qualify. The signup completion message also shows the link when no membership was purchased. Viewing the link does not change status or activate membership.

## Continuous paid membership balance and status writes

`MembershipPaidLifecycle` evaluates the old persisted expiration before every
normal expiration/status update, including Admin Renew, earned renewals and
household joining/leaving. Raw household propagation uses the same service.
Revocation resets the paid balance in the status-write transaction; restoration
does not recover it. Suspension alone does not reset it, while expiration still
does after 240 elapsed hours. Paid invoices add months only at actual duration
application and preserve existing payment reactivation rules (`inactive` and
`nonMember` become `activeMember`; revoked/suspended do not). The minute reset
sweep and backfill change accounting fields without changing member status.
The Admin correction endpoint also changes no status, expiration or eligibility.
These paths supplement the mutation-path appendix below; see
[counting and rollout](continuous-paid-membership.md).

`Member#status` is a case-sensitive string. The supported values are defined by
the validation in `app/models/member.rb`.

| Value | Meaning |
| --- | --- |
| `activeMember` | A fully activated member. This is the normal status after a card has been issued. |
| `pending` | A member who completed signup but has not yet been fully activated. Creating their card changes this status to `activeMember`. |
| `nonMember` | An account retained in the portal without active member privileges, such as someone who registered and never joined. A processed membership payment changes it to `activeMember` (see below). |
| `revoked` | Membership access has been revoked. Existing revocation workflows handle related deprovisioning and reservation cancellation. |
| `inactive` | An inactive account without active member privileges, such as a former member who left. A processed membership payment changes it to `activeMember` (see below). |
| `suspended` | A recognized suspended account state. It is not treated as an active membership status unless a feature explicitly defines otherwise. |

## Active membership checks

`Member#active_membership_status?` treats `activeMember` and `pending` as active
membership statuses. General membership checks should use this method instead
of comparing `status` directly.

`Member#active_unexpired?` additionally requires `expirationTime` to be present
and in the future. Expiration is therefore independent of `status`:
`activeMember` and `pending` records may still be expired.

`Member#fully_active_unexpired?` accepts only an unexpired `activeMember`. Use it
only where full activation, rather than general membership eligibility, is
required.

The [weekly membership report](jobs-tasks-services.MD#weekly-membership-report)
lists upcoming renewals, in the open membership channel, for `activeMember` and
`pending` only. Its staff-only list of recently expired memberships includes every
status except `revoked` and `suspended`, because a lapsed member can still be
`activeMember` or `pending` (expiration changes no status) or have been set to
`inactive` or `nonMember`. It changes no status.

The [WelcomePi entrance display](../tools/WelcomePi/README.md) applies this
condition and requires a unique active card linked to an unmerged member.
Expiration, card invalidation, and membership changes clear an ineligible
personal display. Two-card reservation attendance uses the same active-member gate. It writes reservation attendance and leaves door history and member status intact.

On the public impact card, **New members joined** follows the Rails dashboard.
It counts `activeMember` and `pending` members with a start date in the past
seven days, excluding merged records and landlord/fob placeholders.

## Pending-member exceptions

Reservations and member-initiated Safety Checkout requests apply narrower
rules to pending members:

- A pending member may reserve only tools with `allow_pending: true`; pending
  onboarding access does not require `expirationTime` to be set.
- Pending members cannot create shop-wide reservations.
- A pending member may request a Safety Checkout only for a tool with
  `allow_pending: true`.
- Staff may directly issue any Safety Checkout to a pending member. The staff
  UI warns that the selected member is still pending but does not block the
  checkout.
- Issuing a card promotes the member from `pending` to `activeMember`.

When missing from a legacy Tool document, `allow_pending` is treated as
`false`.

## Related states

`expired` is not a supported `Member#status` value. It is a derived condition
based on `expirationTime`.

Card validity and reservation status are separate state machines. Values such
as card `lost`/`stolen` and reservation `approved`/`denied` must not be stored
in `Member#status`.

## Appendix: ways an existing member's status can change

This inventory covers application code that writes the `status` field on an
already-persisted `Member`. It deliberately excludes spec code and paths that
only choose the initial status of a new record (public registration, Firebase
first login, and admin member creation).

### API endpoints

| Entry point | Who/when | Possible transition |
| --- | --- | --- |
| `PATCH /api/admin/members/:id` or `PUT /api/admin/members/:id` (`Admin::MembersController#update`) | An authenticated admin or board member can include `status` in the request. The controller passes it to `Member#update!`, so the model's inclusion validation applies. Revocation and suspension also trigger their respective cleanup/session-invalidating behavior. | The current value to any supported value supplied by the caller. |
| `POST /api/admin/members/:id/soft_delete` (`Admin::MembersController#soft_delete`) | An admin soft-deletes a duplicate or abandoned account (`Service::MemberSoftDelete.delete!`). A held gift certificate or a pending or unclaimed gift purchase blocks deletion before any access or status changes. After the checks pass and the member has been removed from Slack and the managed Drive folders, the status is set to `inactive` so the member's cards go invalid. `revoked` and `suspended` are deliberate blocks and are kept. Restoring (`POST .../restore`) does not change the status; an admin reactivates the account. | Any status except `revoked` and `suspended` to `inactive`. |
| `POST /api/admin/cards` (`Admin::CardsController#create`) | Creating a card runs the `Card#activate_pending_member` `after_create` callback. The callback does nothing unless the associated existing member is pending. | `pending` to `activeMember`. |

The card transition belongs to the model callback, not only to the HTTP
controller: creating a `Card` by any other application path that runs create
callbacks produces the same transition. Updating an existing card does not.

The authenticated `PATCH /api/members/:id` and `PUT /api/members/:id`
member-profile endpoints are **not** status-changing paths: their permitted
fields do not include `status`.

`POST /api/billing/subscriptions/:id/pay_now` (`Billing::SubscriptionsController#pay_now`) is a member-triggered payment path rather than a
status writer of its own: when the charge succeeds it runs the same invoice processing as the Braintree webhook (see "Membership payments"
below), so `Member#reactivate_for_payment!` can move an `inactive` or `nonMember` member to `activeMember`. A declined or refused attempt
changes no status.

### Webhook callbacks

No webhook callback writes `Member#status` itself, but one reaches it indirectly:
when the PayPal IPN (`POST /ipnlistener`) or Braintree webhook
(`POST /billing/braintree_listener`) processes a membership payment, the invoice
is executed, and executing a membership invoice calls
`Member#reactivate_for_payment!` (see the next section). Mailtrap and Slack
callbacks do not write this field.

### Membership payments (invoice processing)

The [portal gift](gift-certificates.md) endpoints
`POST /api/billing/gift_certificates/redeem` and
`POST /api/admin/billing/gift_certificates/redeem` call
`GiftMembership.apply_certificate!`. The confirmed individual recipient may be
`activeMember`, `inactive`, `pending` or `nonMember`. The last two require a
signed membership agreement. Payment reactivation follows the table below.
A first fob activates a pending member. A suspended or revoked recipient
stays blocked even at release. Buying, settling, printing, refunding or
reviewing the purchaser's gift does not change anyone's member status.

The legacy [gift certificate](gift-certificates.md) branch of
`PUT/PATCH /api/admin/members/:id` calls `Member#reactivate_for_payment!`
on redemption. `GiftMembership.release_held!` calls it again after card
assignment or a manual retry, once eligibility has been rechecked. These
paths follow the same table below, including activation before a held term
starts. Failed claims roll back any status changes.

`Invoice#execute_invoice_operation` runs when a membership payment is processed,
and again for held payments when a member's first card is issued. For an invoice
with `resource_class: "member"` it first calls `Member#reactivate_for_payment!`:

| Current status | After a processed membership payment |
| --- | --- |
| `inactive` or `nonMember` | `activeMember`. This happens whether the payment is applied immediately or held because the member has no fob yet. |
| `revoked` or `suspended` | Unchanged. Those are deliberate staff decisions, so a payment never lifts them. |
| `activeMember` or `pending` | Unchanged. |

The write is atomic (no validations or callbacks), mirroring
`Card#activate_pending_member`. A member with a fob gets provisioning and the
Slack checkout canvas through the renewal that follows; a member with no fob has
them queued by the method itself. Each change writes a
`member_reactivated_by_payment` audit entry (no Slack post). Refunded invoices
are skipped when held payments are applied at the first fob.

### Jobs, tasks, model callbacks, and direct writes

- `MembershipPaidLifecycle` wraps normal expiration/status saves and resets the
  balance in the same transaction as revocation. Raw household propagation uses
  `MembershipPaidCredit.change_expiration!`. The reset job, refund recorders,
  historical backfill and dedicated Admin correction change accounting fields
  only, and introduce no additional status mutation path.

- No scheduled job or Rake task changes an existing member's status.
  Expiration also never causes an automatic status transition.
- The status-writing paths in the model layer are `Card#activate_pending_member`
  and `Member#reactivate_for_payment!`, both described above. The soft delete
  (`Service::MemberSoftDelete`) writes `inactive` with an ordinary callback-running
  update, so provisioning is queued but finds no member once the account is hidden.
- As with any persisted model field, maintenance code or a Rails console can
  change the value directly (for example, `member.update!(status: ...)` or
  assignment followed by `save!`). These validated writes accept only the
  supported values. Mongoid atomic/raw-database writes can bypass normal model
  validation and should be treated as an exceptional data-repair mechanism,
  not an application workflow.
