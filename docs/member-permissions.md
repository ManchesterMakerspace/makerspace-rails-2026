# MongoDB member permissions

Admins and board members can view Active Fobs via `GET /api/admin/analytics/active_fobs` and filter `GET /api/members` by `fobExpiresOn=YYYY-MM-DD` or `fobReason` using the reason code from the snapshot. Both filters intersect the normal member scope and return each holder once. When combined, both must match the same fob. Resource Manager directory access alone does not grant either capability. Existing admin update permissions apply to renewal reasons. Only staff with audit access can read Other explanations.

## Repair ticket photos

Reporters, assignees and authorized staff can attach pictures with a note or as
a standalone follow-up, including after resolution. Existing status permissions
and required written explanations apply. A dual-role reporter chooses reporter
or assignee attribution for photos too. Each download requires current ticket
read access. Public visibility alone does not authorize adding portal notes.

A direct photo reply in the matching Slack thread is a separate contribution
path for any fully active, unexpired member with a current Slack link. The
displayed name carries no ticket role. It grants no ticket access, assignment
or notification entitlement. Invitations from forwards go only to the verified
eligible original author and respect direct notification suppression.
See [ticket photos and privacy](fix-tickets.MD#attachments-and-repair-evidence).

## Member Orientation setting

Only admins can save or clear `member_orientation_url` in Portal Settings → Templates. Rails checks this on the setting update even for board members. The destination is member-visible. This setting grants no access and adds no permission record.

## Virtual makerspace tour

The [tour](public-catalog.md#virtual-makerspace-tour) has the same public
catalog for everyone. No role, checkout or approver assignment reveals a
hidden tool, a hidden shop or private Notes. A completed member session
adds only that member's checkout information and eligible task links.
The tool's Drive folder ID also requires `google_drive.status` of `complete`,
with resources and transfer access confirmed for the current email and no
provisioning or membership block.

Guests see available affected-task names. A protected volunteer board
suppresses guest links. Member links require an active, unexpired membership,
current claim availability and the task's usual prerequisites and exemptions.
Linked repair bounties require an active ticket and exclude the reporter.
Past reusable claims in claimed, pending or completed status block a second
claim. The claim endpoint checks the current task again.

**Tool affected** uses existing bounty edit authority. Admins and board
members can edit across shops. Resource Managers need authority over the
current and destination shops. Creating a repair bounty retains the ticket's
own authorization and reporter exclusion. Affected tools must belong to
the selected shop and be visible. They impose no checkout requirement or
review permission. No new member permission or status is created.

## Tool photos

Signed-in viewers see galleries for visible tools. As in Workshops, a
valid checkout also exposes a hidden tool in a visible shop to its holder.
Admins, board members and managers of the tool's shop can view, add and
unlink photos in their scope. A checkout-eligible approver assigned to the
specific visible tool may also add a photo, including on open tools. Approver
authority alone cannot unlink. [ToolPhotoPolicy](../app/services/tool_photo_policy.rb)
checks the resource on each portal request. Only the [daily public image](public-catalog.md#daily-tool-photo)
is anonymous. Ledger imports have separate machine authentication.

## Empty reservation announcements and Slack entry

The shop setting `slack_announce_empty_reservations` uses existing shop-edit
authority: admins and board members may edit every shop, while Resource Managers
may edit only assigned shops. Ordinary members, checkout approvers without shop
management authority, and out-of-scope RMs cannot change it. Shop creation remains
admin/board only. It is not a new named member permission and defaults to off.

A Slack **Reserve [shop]** announcement button identifies shop context only. The
signed interaction resolves the clicking Slack identity to a linked active,
unexpired member and reuses existing modal eligibility and reservation-service
authorization. Channel membership or a supplied shop ID grants no additional
reservation rights. Failure feedback is private; the public summary is not a
modal-outcome response target. See [daily announcements](reservations.MD#daily-channel-announcements).

## Continuous paid membership months

Only admins can change `gift_certificate_purchase_enabled` and
`gift_certificate_redemption_enabled` under **Security** → **Maintenance**.
Both default to off. Only admins and Board members bypass these switches.
Resource Managers need the corresponding switch enabled like other members.
All roles remain subject to deployment, global sales and eligibility checks.
Only admins and Board members can read the saved switches, effective plan
IDs and blockers at `GET /api/admin/system_configs/gift_certificate_readiness`,
including when gifts are disabled. No role bypasses a configuration blocker.
Admins can switch a blocked action off. Turning it on while blocked returns
422. An existing enabled setting resumes automatically after recovery.

With purchases enabled, signed-in current and inactive members with `billing` access can buy a
[gift certificate](gift-certificates.md) with their own saved method. Only
its purchaser can list their purchases and download an available PDF. Ordinary
members can claim only for their own confirmed account when redemption is enabled,
including at signup. A saved method or
processor account is unnecessary for redemption. Registration requires the
normal agreements. Household, suspended and revoked recipients are excluded.

Board and admins can inspect the Billing list, redeem for an eligible individual,
issue a full refund before redemption or deny a refund request. No staff-only
access grants a PDF download. The signer setting is admin-only. Resource
Manager privileges alone grant none of these staff actions.

Admin and Board can redeem a verified legacy certificate
through Renew Membership. The term earns paid credit when applied. This does
not grant permission to edit the balance directly. Members with billing access
can see their own redemptions without a processor account. Staff transaction
and audit views retain their existing permissions. Redemptions cannot be refunded.

GET `/api/members/:id/continuous_paid_membership` permits self, Admin and Board.
Resource Manager/checkout-approver roles alone grant no other-profile access.
React uses separate capabilities for viewing other balances and increasing them.
PUT `/api/admin/members/:id/continuous_paid_membership` explicitly requires Admin;
the broader AdminController's Board allowance does not apply. It requires a whole
number increase, expected revision, eligible expiration/status and correction
reason. Session, completed TOTP and CSRF remain mandatory. Generic member updates
exclude accounting fields. The correction and audit commit atomically; stale
revisions return 409. This counter grants no access entitlement or role. See
[accounting rules](continuous-paid-membership.md).

This page is the canonical reference for named member permissions and Safety
Checkout approver assignments. The named-permission system has two similarly
shaped Mongoid collections with different roles:

| Model | MongoDB collection | Schema and role |
| --- | --- | --- |
| `DefaultPermission` | `default_permissions` | A global template. It has `name: String` and `enabled: Boolean` (default `false`). |
| `Permission` | `permissions` | A member-specific authorization record. It has `name: String`, `enabled: Boolean` (default `false`), and a required `member` association. |

`Member#has_many :permissions` uses `dependent: :destroy`, so destroying a
member destroys that member's permission records. Neither permission model
enforces unique names or checks names against a fixed allowlist. Both validate
only that `name` is present. Consequently, duplicate or arbitrary names can be
stored, even though arbitrary names have no effect unless application code
consumes them.

## Creation, defaults, and updates

`Member#apply_default_permissions` runs in the member's `after_create`
callback. It takes the current `DefaultPermission.list_as_hash` snapshot and
passes it to `Member#update_permissions`. For every name/value pair,
`update_permissions` updates an already associated record with the same name,
or upserts a new member-specific `Permission`.

Defaults are copied, not dynamically inherited. Changing a
`DefaultPermission` affects members created afterward but does **not** update
existing member records automatically. Likewise, a default that is `true`
does not override a member's later per-member value.

`Admin::PermissionsController#update` calls `Member#update_permissions` and
writes a `permissions_updated` audit event containing before and after
snapshots. This update path never deletes records. Other than dependent
deletion when a member is destroyed, removals require direct model/database
maintenance. Normal revocation should retain the record and set `enabled` to
`false`.

## Reading permissions and API routes

`Member#get_permissions` returns every stored permission for that member as a
name-to-Boolean hash. `Member#is_allowed?` grants access only if a matching
member record exists and its `enabled` value is truthy. A missing record and a
disabled record both deny access.

The authenticated member endpoint exposes that hash:

* `GET /members/:member_id/permissions` — handled by
  `Members::PermissionsController#index`. It permits the member themself, an
  admin, a board member, or a resource manager; other callers are forbidden.

The admin endpoints are:

* `GET /admin/permissions` — handled by
  `Admin::PermissionsController#index`. It returns the distinct names actually
  found in the per-member `permissions` collection. Names present only in
  `default_permissions` do not appear.
* `PATCH /admin/permissions/:id` (also `PUT`) — updates the member identified by
  `:id` from the `member[permissions]` hash and records the audit event.

## Recognized names and current consumers

`DefaultPermission::WHITELISTS` is the application's current registry of
recognized names:

| Name | Current code consumer |
| --- | --- |
| `billing` | `BillingGate` passes the constant to `Member#is_allowed?`; this is member-level enforcement. |
| `earned_membership` | No direct member-level enforcement path currently consumes this constant. |
| `paypal_transfer` | The member-review rake task directly queries the matching globally enabled `DefaultPermission` before sending its PayPal report. It does not call `Member#is_allowed?`. |
| `ping_no_purchase` | The member-review rake task directly queries the matching globally enabled `DefaultPermission` before sending its no-purchase report. It does not call `Member#is_allowed?`. |

Issuing a member's first key fob is not a named permission. It is granted by an active
checkout on the single tool flagged `grants_fob_issuance` (see
[Card assignment](card-assignment.md#fob-issuers-volunteers)).

`custom_billing` appears in test seed data, but is not an application-defined
permission and has no production consumer currently.

## What `enabled` means

The model containing the field determines its meaning:

* On `DefaultPermission`, `enabled` is the value copied into a newly created
  member's permission. Global feature/report logic may also query the default
  record directly, as the member-review task does.
* On `Permission`, `enabled` determines whether that particular member passes
  `Member#is_allowed?` for the name.

Setting either field to `false` retains both the record and its name; it does
not remove anything. Because defaults are only copied at member creation, a
default value of `true` never supersedes a member's later per-member value.

## Adding a new permission name

1. Choose one canonical `snake_case` name and add it to
   `DefaultPermission::WHITELISTS`.
2. Add a `DefaultPermission` record through the project's deployment, seed, or
   migration mechanism. Choose its initial `enabled` value intentionally.
3. Reference the canonical constant from the controller, service, or task that
   enforces the feature. Use `Member#is_allowed?` for member-specific
   authorization.
4. Decide whether existing members need a `Permission` backfill. Updating or
   inserting a default alone does not propagate to them.
5. If the name must appear in `Admin::PermissionsController#index`, ensure at
   least one per-member record exists, or separately revise that endpoint to
   read from a canonical registry.
6. Update factories and specs to cover default copying, enabled, disabled,
   missing-record, update, and authorization behavior.

Merely inserting an arbitrary `name` passes current model validation, but does
not make the permission functional. Some controller, service, or task must
consume that name.

## Checkout approver assignments

The same effective physical-tool grants authorize Checkout Required sheet
generation for ordinary approvers who pass `valid_for_checkout_request?`.
Approver status never grants a shop sheet. Admin/Board have global sheet
authority; RMs use `resource_manager_shop_ids` for their shops and tools.
`CheckoutRequiredSheetPolicy` also excludes hidden resources and open tools,
and supplies the `canGenerateCheckoutRequiredSheet` catalog capability. The
POST rechecks current grants; generating a sheet does not mutate assignments,
checkouts or member status. See [sheet behavior](checkout.MD#printable-checkout-required-sheets).

Safety Checkout signoff also uses member-associated `CheckoutApprover` records
in `checkout_approvers`. These scopes operate alongside the named `Permission`
records above. All assignment arrays default to empty. Group signoff still
enforces membership, group/tool availability, and the reviewed group revision.

| Field | Scope and effect |
| --- | --- |
| `shop_ids` | Whole-shop signoff authority for physical tools and groups in the assigned shops. |
| `tool_ids` | Individual physical-tool authority, additive with shop assignments. Having every child-tool assignment does not confer signoff authority for the group itself. |
| `tool_group_ids` | Explicit authority for the selected, nonarchived groups. `CheckoutApprover#can_approve_group?` accepts either the group's shop assignment or its explicit group assignment. |
| `group_granted_tool_ids` | Internal ledger of physical-tool grants materialized from group assignments. Validation unions these IDs into `tool_ids`; administrative assignment parameters do not accept this ledger. |

`CheckoutApprover#expand_group_authority` expands an assigned group's current
included tools into both the ledger and `tool_ids`. `ToolGroupCatalog.save!`
propagates newly included tools to existing group approvers under the catalog and
approver locks. This changes signoff authority without creating Safety Checkouts
or volunteer credit for the assignee. Removed child tools retain their materialized
grants. Removing a group assignment or archiving its group retains these individual
grants as well, including when an update supplies an empty `tool_ids` array.
Archival removes the explicit group assignment.

Revoking an individual checkout calls `CheckoutApproverVolunteering.revoke_for!`:
it removes that child from `tool_ids` and `group_granted_tool_ids` and removes
assignments to groups that contain the revoked tool. Direct assignment or
reassignment to such a group fails validation while the revoked checkout exists.
Catalog edits that add a revoked child remove the affected explicit group assignment
instead of extending its grants.
Deleting the approver record removes all of its persisted signoff scopes. Group
signoff assignments do not grant catalog management; catalog writes require
Admin/Board or the shop's assigned resource manager.

| Mutation path | Authorization and behavior |
| --- | --- |
| `Admin::CheckoutApproversController#create/update/destroy` | Admin/Board manage scopes through `POST /api/admin/checkout_approvers` and `PUT`/`PATCH`/`DELETE /api/admin/checkout_approvers/:id`. Create merges shop/tool/group assignments; update replaces supplied scopes while validation retains materialized child grants; delete removes the record. Changes are audited. |
| `ToolGroupVolunteering#create!/decide!` | The member must be current and hold active checkouts for every included tool to volunteer. Approval rechecks eligibility and adds the group ID to the approver record. The decision actor must pass `CheckoutApproverVolunteering.reviewer?`: Admin, Board, or RM role with the group shop in `resource_manager_shop_ids`. |
| `ToolGroupCatalog.save!` | Group membership edits extend persistent child grants; archival removes explicit group IDs. The actor must be Admin/Board or the group's shop RM. |
| `ToolCheckout` revocation callbacks | Call `CheckoutApproverVolunteering.revoke_for!` to remove the revoked child and affected group assignments, coordinating through the member's approver lock. |
| `Admin::ToolCheckoutsController#reinstate` | `POST /api/admin/tool_checkouts/:id/reinstate`: Admin/Board only (not RMs or approvers). Keeps the revoked record, creates a new linked checkout and writes a `tool_checkout_reinstated` audit entry. Does not restore the member's individual approver assignment. See [reinstating a revoked checkout](checkout.MD#reinstating-a-revoked-checkout). |
| `ToolCheckoutSerializer` internal notes | `revocationReason`, `requestNote`, revoked/reinstated by and reinstatement reason are returned only to admins, board members, RMs of the tool's shop and approvers who can approve the tool, and never to the checkout's own member or other members. See [roster notes](checkout.MD#roster-notes-and-the-derived-reinstated-status). |

Current consumers include:

- Only portal admins can manage WelcomePi stations, change grants, replace tokens and delete stations. Each mutation records the acting admin in the settings audit log.
- A current station bearer token also permits reading directory revision metadata and changed IDs. Both endpoints require a valid token regardless of the station's reservation grants. Tokenless kiosks use a separate read-only MongoDB grant. Each HTTP 4xx on a directory request pauses directory reads and card lookups for ten minutes. The running kiosk retries automatically and a further 4xx renews the hold. [Directory API](public-resources.MD#welcomepi-station-directory)
- WelcomePi reservation attendance requires an active fob with a unique, unmerged, fully active and unexpired owner. The owner can confirm only their eligible bookings in the station's authorized scope. Local two-card confirmation releases only that member's ongoing checked-in reservations. Door scans and portal sign-in do not authorize station writes.
- Anyone at the kiosk can use an unassigned `tool` tag or draw Tool Discovery with `wild`. The public card includes tagged Resource Managers (including tagged admins and board members) and shop-wide or tool-specific approvers with active or pending, unexpired membership and a signed contract. Each person appears once, with managers first. Private notes, contact details and checkout records stay off the display.
- A valid local fob during a displayed collectible requests a copy only for its verified, uniquely linked Slack user. The worker respects `SLACKIDS_INELIGIBLE`. No Ledger enrollment is required. Door check-ins cannot request a DM. The optional tool-specific link opens the existing authenticated checkout flow and grants no approval.
- WelcomePi uses a verified local fob to show actionable individual-tool checkout requests.
  The kiosk combines shop manager tags on Resource Manager, admin and board roles with
  eligible shop and tool approver assignments. Even for admins and board members, the
  kiosk queue is limited to their assigned shops and tools. Door check-ins open the usual agenda.

- `ToolGroupCheckout.authorized?`, used by the group API, `ToolGroupSerializer`'s
  `can_approve`, Slack approval modals and workflows, and
  `CheckoutInteractionQuery#visible_group_requests`, enforces group
  signoff through administrative/shop-management authority or an eligible member's
  `CheckoutApprover#can_approve_group?` scope.
- `ToolGroupVolunteering.create!`, `CheckoutInteractionQuery#volunteerable_groups`,
  and the Slack workflow use `can_approve_group?` to exclude already assigned
  volunteers.
- `CheckoutApprover#can_approve_tool?`, `CheckoutCreation.authorized?`, and
  `CheckoutInteractionQuery#approvable_tools` consume the materialized `tool_ids`
  through the existing physical-tool signoff paths.
- `CheckoutApproverSerializer` exposes explicit group IDs and group summaries;
  `CheckoutReadContext.for_approvers` batches their catalog details for approver
  management responses.

This assignment path needs no `DefaultPermission` name or copied-default backfill.

## Rails console examples

Inspect the global templates and a member's stored permissions:

```ruby
DefaultPermission.order_by(name: :asc).pluck(:name, :enabled)

member = Member.find("MEMBER_ID")
member.get_permissions
member.permissions.order_by(name: :asc).pluck(:name, :enabled)
```

Enable or revoke access through the normal update path (revocation disables
the record rather than deleting it):

```ruby
member.update_permissions(billing: true)
member.reload.is_allowed?(DefaultPermission::WHITELISTS[:billing]) # => truthy

member.update_permissions(billing: false)
member.reload.is_allowed?(DefaultPermission::WHITELISTS[:billing]) # => falsey
```

Inspect the distinct names stored on members (the source used by the admin
index):

```ruby
Permission.distinct(:name)
# Equivalent application helper:
Permission.list_permissions
```

## Checkout expiration permissions

Admins and board members can set training URLs, tool expiration policies, and
individual/bulk checkout dates. Resource Managers can do so only for tools/groups
in their assigned shops. Ordinary checkout approvers cannot edit these settings
or dates. Individual edits require a current non-revoked checkout and matching
expiration revision; bulk edits require a future Eastern date. Capability flags
control portal affordances and each server mutation independently authorizes
the actor and resource under its locks. Only admins may change the advance
notice setting or run the Checkout Expiration Notices portal job.

Expired checkouts lose checkout-derived prerequisite, volunteer, private-note,
and active-canvas eligibility. Expiration does not remove independent approver
assignments or manager permissions, revoke records, or change member status.
An eligible owner may request renewal; unresolved revoked checkouts still need
admin/board reinstatement. Superseded history grants no checkout-derived rights.

## Volunteer task weekdays

Admins, board members, and resource managers acting within their shop scope
may reject their own pending volunteer task submission with a reason. A different
authorized reviewer must verify the completion to award credit.

An optional weekday limits new claims on top-level reusable, repeatable, and
recurring tasks to that weekday in `America/New_York`. The server checks the
current date again when claiming, including for Admin, Board, and Resource
Manager roles; a privileged prerequisite exemption does not bypass the weekday.
Existing membership, shop, prerequisite, repair-ticket, and cooldown rules still
apply. A blank weekday permits any day. Recurring tasks can also allow Sunday or Monday, with one cooldown shared across both weekdays.

Task lists, public bounty feeds, Home recommendations, and Slack listings use
the same claimable scope. Existing claims may still be completed, released, and
reviewed on another day through their existing authorized flows. Single-use
tasks and existing child claims are not restricted by stored weekday metadata. No member
status or permission record is added or changed by this option.

## Staff Events

Resource Managers, Board members and Admins can browse Google and Eventbrite occurrences at
`/admin/eventbrite`, including confidential and private calendar entries. All three roles can
create an event. Only the draft creator can resume, move, publish or cancel their hold.
Other staff see an anonymous hold when checking conflicts. Published portal events show the
creator to staff. The creator or an Admin can edit visibility, change details or delete the event.
Rails checks the current member and stored creator for each mutation. Successful writes and provider-rejected mutation attempts are audited.

## Eventbrite history

Resource Managers, Board and Admins can read imported Eventbrite events, orders,
attendees and ticket classes across imported organizations permitted by the optional
organization allowlist in the staff browser and member profiles. A blank/unset
allowlist includes all imported organizations. Ordinary members, including the linked member, cannot read
order/attendee records. API authorization is enforced by AdminOrRmController;
React uses `canViewEventbriteHistory`. Member-scoped order queries always intersect
the selected member's linked history; link filters cannot expose unrelated orders,
and `linked=unlinked` returns none. Survey correction retains existing admin/board
permissions; public signup never exposes a member directory. Email matching
does not grant membership, checkout, billing or access permissions. See
[Eventbrite](eventbrite.md).

### Eventbrite announcement channel

The existing admin/board system-settings API permits changing
slack_channel_upcoming_events. The portal retains its existing settings visibility.
This adds no member permissions or status mutation paths. Slack publication includes
only public listed events and aggregate inventory, never attendee/buyer identity.

## Volunteer claim review

Admins and Board members may review submitted tasks across shops. Resource Managers may review submissions for their assigned shops. A current member with a signed agreement and checkout approval authority for **every** prerequisite tool may review that task. Whole-shop and individual tool grants count, including tool grants from a group. Disabled or missing tools do not confer tool-based authority. A pending member needs tools that allow pending members. A task without prerequisites grants no tool-based review authority. A member cannot verify their own work.

Slack review DMs go to the union of eligible shop RMs and all-tool approvers, once per recipient per submission. An admin or Board role alone grants review access through the channel. Members may use `/volunteer release <task#> <reason>` for their own unfinished claims. Tool-only approvers use the scoped Volunteer portal or Slack review modal for pending claims.
