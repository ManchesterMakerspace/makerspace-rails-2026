# Gift certificate renewals

An Admin or Board member selects an individual from **Members** or opens
their profile, then chooses **Renew** → **Gift Certificate** and a term of
1, 3, 6 or 12 months. Check the certificate and duration with the purchaser's
record before submitting. The portal checks reuse only. It has no issuance
catalog or remaining-value calculation. Edit Member and rentals use separate
flows. Existing household roles and members awaiting household setup are
ineligible. Subscriptions and scheduled charges are unchanged.

## Reference matching

In **Gift Certificate Number or last 5 of transaction ID**, enter 1–64 ASCII
letters or digits without spaces, punctuation or the prefix. The member
update request sends `renew`, `renewalReason: "gift_certificate"` and the
unprefixed `renewalReasonDescription`. Send no other member edits.
Rails preserves leading zeros, uppercases the input and prepends `GIFT-`.
It checks all held and applied gifts across all members. Processor IDs
belong to a separate source.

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
