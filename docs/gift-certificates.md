# Gift certificates

## Maintenance controls

Admins can open **Portal Settings** → **Security** → **Maintenance**.
Both switches default to off and can be changed independently.

- **Gift Certificate Purchase Enabled** lets eligible members buy a new gift.
- **Gift Certificate Redemption Enabled** lets individuals use a gift at
  signup or redeem it on their own account.

Only admins and Board members can use a paused action for themselves. They
can also help an eligible member redeem a certificate. Resource Managers
follow the ordinary member settings. The deployment switch, global sales
pause and normal eligibility checks still apply. Neither Maintenance switch
interrupts settlement, existing downloads, refund handling or the release of
held credits. Legacy staff renewals remain separate.

### Checking configuration

Admins and Board members can open `/gift-certificates` even when deployment
is disabled. **Member access** shows the saved settings separately from any
blockers. A green check means both terms and all required configuration
passed. The plan IDs show the effective defaults or overrides. A sales pause
can still block purchase. This check does not submit a payment or verify
credentials with Braintree.

| Action | What to check |
| --- | --- |
| Both | Enable the deployment, configure the lookup key, verify the unique code digest index, use a transaction-capable MongoDB deployment and check Redis connectivity. |
| Purchase | Check the invoice, purchaser/request and transaction indexes, a separate encryption key, the portal origin, Braintree configuration and regular individual prices. A single valid term remains available. Check the global sales pause separately. |
| Redemption | Check the unique numeric certificate ID index on gift redemptions. Prices and the encryption key are unnecessary for claiming an existing code. |

For missing indexes, verify the target database and existing data, then run
`bundle exec rake db:gift_certificate_indexes`. For missing, malformed or
identical keys, follow the [key setup and recovery instructions](environment-vars.MD#gift-certificate-keys).
Restore existing keys from secure storage to preserve lookups and reprints.
Use **Retry** for an inconclusive check or **Recheck configuration** after
repairs. Reload processes after changing their environment.

Under **Maintenance**, hover or focus the greyed-out switch to read the
warning. The same reasons appear beside the switch. A saved **On · Blocked**
action stays unavailable until repaired. An admin can turn it off. Otherwise
it resumes on the next successful check without another settings change.
Rails checks again before enabling an action and on each new sale or claim.

Home shows **🎁 Gift Certificates** above **Open unpaid invoices** with
links to **Buy a gift** or **Redeem a gift** only for available actions.
The profile still links to purchase history when the deployment is enabled.

The **Treasurer Channel** receives a Slack message at settlement with the
certificate number, purchaser, term and price. A redemption message adds the
recipient and new expiration date in Eastern time. If the credit is held for
a first fob, the message explains the delay and a follow-up gives the date
when the credit is applied. Neither message includes the redemption code.

## Portal purchases

Choose **Buy a gift certificate** on Home or **Gift Certificates** on your
own profile. Current and inactive accounts
with billing permission can purchase a one-time gift at the standard one- or
three-month subscription price. Rails selects the enabled individual plan with
the exact quantity and no promotion. It ignores discounts and rechecks the
quote and saved method owner. A missing or ambiguous rate is unavailable.
Retrying the same checkout with the original details returns an existing
order even if its price has since disappeared. A new order must pass
the current checks. Purchasing never changes membership or subscription billing.

A checkout request ID belongs to one purchaser and one set of payment details.
Rails creates a dedicated invoice and then the certificate inside one MongoDB
transaction. It submits one sale after commit with the invoice ID as order ID.
Wait for a verified settled sale before sharing. If unsure, check **My purchases**
or retry the same request. Never charge again solely because a response was lost.

**My purchases** shows the total and the number in each status across all
pages. The newest purchase appears first. Until there is a purchase date,
the portal uses the creation date. Red text flags payments that are pending,
failed or under review. Use **Refresh purchases** to check for changes.

After settlement the purchaser gets a receipt and an email linking to the portal.
**Download PDF** renders the same private code on demand. The landscape letter
certificate has a public number, term, date, writable recipient line, 14-digit
code, QR link, “No cash value” and a faint standard logo wholly left of the QR
panel. **Portal Settings** → **Templates** → **Gift certificate — Authorized By**
is admin-only. Clearing the field restores Manchester Makerspace. The one-line
value (up to 80 printable Western European characters) is fixed at checkout.

## Redeem or refund

Scan the code to begin signup or enter all 14 digits under **Gift Certificate**
after the agreements. Existing members can redeem on their profile. Board
members and admins can use **Redeem portal gift** in **Renew Membership**.
Confirm the recipient. Changing accounts requires a fresh confirmation. Only
individual accounts are eligible, including the buyer. Scheduled charges continue.

The first successful claim records the recipient, staff or self-service actor
and time and spends the certificate immediately. A separate $0 credit uses
`GIFT-GC-<number>`. A missing fob delays application, never the claim. See
[Applied and held gifts](#applied-and-held-gifts). A pending or unclaimed
purchase and a held credit each protect their account from soft deletion.

Board and admins use **Billing** → **Gift Certificates**. **Paid, unredeemed**
includes frozen gifts. Filter by status, index, purchaser, recipient or dates.
A purchaser's **Request refund** immediately freezes download and redemption.
**Deny refund** requires a reason and restores the same gift. **Refund in full**
freezes it before contacting the processor. Settlement confirms cancellation.
A redeemed certificate cannot be refunded. Investigate reversals with the
treasurer. Never issue a replacement credit or reopen a disputed code by hand.

## Abuse controls and support

Limit purchases to six attempts per account per hour and downloads and claims
to twelve each per five minutes. Apply five times those limits at the source
address. These fixed windows use Redis. Luhn catches typing errors. Rails checks
the keyed digest, payment state, recipient and one-time claim separately.
Audit failures using safe categories. Never ask for a code in support chat.
The public number is enough to locate the invoice.

For rollout, alert the treasurer to repeated denials, unusual purchase volume,
chargebacks, rapid self-redemption and manual credits. Consider requiring fresh
TOTP for unusually large purchases or reprints, a second staff review for
ambiguous legacy evidence, and daily reconciliation against processor totals.

## Deployment and recovery

1. Deploy Rails with sales disabled. Install the locked bundle, verify replica-set
   transactions and Redis, and run `bundle exec rake db:gift_certificate_indexes`.
   A new sale requires the unique purchase indexes. Check the [indexes](mongodb-collections.MD#gift-certificates) and retain the counter.
2. Set the two independent [keys and prices](environment-vars.MD#portal-gift-certificates)
   on web and worker processes. Back up the keys separately from the database.
   Validate the HTTPS portal origin and private Slack channel. Run the new
   schedule and confirm the queue processes mail and Slack.
3. Deploy the matching React build. Swagger generation does not publish the
   TypeScript package. The portal uses a scoped typed adapter until that release.
   Enable gifts with both Maintenance switches off. Test both terms and a scan
   in staging with sandbox payments. Verify the Treasurer Channel. Clear the
   global sales pause when ready to sell and enable each member action separately.
   Publish the matching wiki only after deployment.
4. To pause, set `GIFT_CERTIFICATE_SALES_PAUSED=true`. Keep downloads, claims,
   refunds and reconciliation running. Preserve invoices, claims, keys and counters
   through rollback. A missing key requires recovery of the original secret. Test a
   restored backup privately before re-enabling. Changing lookup keys in place
   invalidates uniqueness checks. A future rotation requires a versioned migration.
5. Check review rows, pending orders older than one day, stalled refunds and
   delivery failures. Compare customer, amount, currency, order ID and processor
   transaction before recovery. Reconcile the original sale using the
   [job](jobs-tasks-services.MD#portal-gift-certificates). Investigate unresolved
   outcomes manually, including disputed redeemed credits. No repeated sale or
   automatic reversal of paid time is appropriate.

## Legacy staff renewals

An Admin or Board member selects an individual from **Members** or opens
their profile, then chooses **Renew** → **Gift Certificate** and a term of
1, 3, 6 or 12 months. Check the certificate and duration with the purchaser's
record before submitting. For older certificates verify the original sale and term before
granting time. Staff must investigate ambiguous evidence. Portal numbers,
14-digit codes, matching five-digit suffixes and portal processor references
are reserved. Never use a rejected portal gift for a manual credit. Edit Member and rentals use separate
flows. Existing household roles and members awaiting household setup are
ineligible. Subscriptions and scheduled charges are unchanged.

## Reference matching

In **Gift Certificate Number or last 5 of transaction ID**, enter 1–64 ASCII
letters or digits without spaces, punctuation or the prefix. The member
update request sends `renew`, `renewalReason: "gift_certificate"` and the
unprefixed `renewalReasonDescription`. Send no other member edits.
Rails preserves leading zeros, uppercases the input and prepends `GIFT-`.
It checks all held and applied gifts across all members. The comparison includes held legacy gifts.

| Existing gift | Input | Result |
| --- | --- | --- |
| `GIFT-PAY7AB123` | `pay7ab123` or `ab123` | Duplicate |
| `GIFT-AB123` | `PAY7AB123` | Duplicate |
| `GIFT-PAY7AB123` | `CERT9AB123` | Allowed |
| `GIFT-AB123` | `B123` | Allowed as a distinct short number |

For “This gift certificate has already been redeemed.” check the member's
**Payment History** and staff **Transactions** and **Audit Log**. A duplicate
returns 422 and commits no renewal, credit or new transaction. For a timeout
or concurrent update, refresh these views before retrying the same reference.
Never change the number to bypass a duplicate.

## Applied and held gifts

Each redemption is one local $0.00 transaction, including in the CSV export.
No charge, processor invoice, payment email or refund is generated. **View
Transaction** shows the transaction ID. Filter by **Gift Certificate — Held**
or **Gift Certificate — Redeemed**. A member with billing access can see
their own gift even without a processor customer ID.

Paid invoice status rules apply. With a fob, the term runs from the later
of now and the current expiration. Without a fob, **Held until first fob**
reserves the reference immediately. Assignment applies the term and paid
credit together. A release failure or subsequent household membership
leaves the gift **Held for review**. Review the reason in the database,
resolve the underlying problem, and retry against the existing record in
an authorized Rails console. This retries all held gifts for that member
in creation order. It skips already applied gifts.

```ruby
gift = GiftRedemption.find('GIFT-EXAMPLE12345') # substitute the recorded ID
gift.hold_reason
GiftMembership.release_held!(gift.member_id)
gift.reload.applied_at
```

**Delete Account** returns 422 while any gift is held for this member,
including a gift held for review. This check runs before access removal
even when staff confirm manual removal. Once the gift is applied, the
usual membership and invoice checks still apply.

## Rollout and rollback

Use a transaction-capable MongoDB replica set. Before enabling writes, run
`GiftRedemption.create_indexes` in a Rails console and verify the indexes
in [the collection inventory](mongodb-collections.MD) with
`GiftRedemption.collection.indexes.to_a`. The first guard upsert uses the
built-in unique `_id` index. No backfill or new environment settings are needed.
Deploy the Rails API and card callback before the portal. Publish the updated
TypeScript client separately and refresh the portal dependency for release.
Check one immediate and one held redemption in staging, including a duplicate
attempt. To roll back, withdraw the portal option and block new gift submissions
while retaining the gift collections, ledger, read paths and release callback.
