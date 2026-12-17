# Reading the analytics reports

Reports are confidential. They include account labels, financial totals and aggregate portal metrics. Use neutral account names and limit access to the report directory. Reports omit transaction descriptions, payer details, member identities and credentials.

## Generate a report

Use **Generate Report** in the [Slack app](SLACK.md) to receive HTML, PDF or both in a private message. The following commands run inside the configured backend container.

```sh
python -m analytics report --start 2026-11-01 --end 2026-11-30 --format both
python -m analytics report --start 2026-12-01 --end 2026-12-07 --format html --output /data/reports/custom
```

Both dates count toward the 31-day limit. All days start at midnight in America/New_York, including daylight saving transitions. Sunday's report covers the previous Sunday through Saturday. The first of the month covers the previous calendar month. A complete calendar month compares with the previous calendar month. Other periods compare with the immediately preceding equal number of days.

The default destinations are `/data/reports/weekly`, `/data/reports/monthly` and `/data/reports/custom`. A new run for the same dates and format replaces the corresponding file in that directory. Both formats share one self-contained HTML template. Report generation reads the local financial history and the portal database without contacting payment providers.

## Membership and participation

The six portal cards use the latest recorded snapshot through the end of the period. A five-minute allowance accommodates the midnight capture. Check the timestamp when comparing the report with the live portal. If no snapshot existed, the report leaves that history unavailable. The analytics database keeps these snapshots separately from Rails.

The dashboard mirrors the [Rails summary queries](../../lib/service/analytics.rb). The first four counts exclude merged members, first name `Landlord` and last name `Fob`. Good-standing statuses are `activeMember` and `pending`. Membership expiration uses Unix milliseconds with the cutoff floored to a whole second.

| Portal metric | What counts |
| --- | --- |
| Active Members | Members in good standing whose expiration is at or after the snapshot. |
| New This Month | Good-standing records with a start date at or after the same time one calendar month earlier, using the portal server’s UTC clock. |
| Lost This Month | Expirations during that rolling month, strictly before the snapshot, regardless of current status. |
| Subscribed | Active members whose own subscription flag is true or subscription ID is non-null. |
| Past Due | Overdue invoices without settlement, transaction ID or paid-membership confirmation. The member must meet the active status, expiration and name checks. The Rails invoice lookup omits the merged-account filter. |
| Refunds Pending | All invoices with a refund request and an explicit false refunded flag. The associated total shows invoice face value. |

The renewal count omits automatic renewals, including household plans, and eligible earned memberships. Invoice amounts are rounded individually to cents before summing as decimal dollars. Missing invoice values leave their affected totals unavailable without hiding the invoice count.

Period starts and expirations come from dates on current member records. Later edits and renewals can change a rerun. Active change uses recorded opening and closing membership counts. Unique visitors use current card-to-member links, counting each member once across all taps. Volunteer totals count completed tasks by completion date and approved credit records by creation date.

## Financial activity

- **Balances** use the latest observed current balance, then available balance, then a verified running balance. A processor’s cumulative sales do not establish cash on hand. Scheduled files use the recorded period close. The weekly Slack message uses balances available when posted.
- **Operating cash flow** counts posted checking and PayPal activity. Transfers identified during reconciliation and excluded transactions such as processor payouts are omitted. Outgo is positive. Net equals income less outgo. Reported fees already included in cash amounts appear separately for reference.
- **Sales** count settled Braintree sales by settlement date and gross Eventbrite orders by purchase date. Later refunds leave original gross sales intact. Settled Braintree refunds appear separately. Eventbrite order status alone cannot establish a refund amount or date. Keep sales and cash activity separate to avoid counting the same funds twice.
- **Braintree disbursements** appear only when the processor supplied a date, amount and currency on an imported settled payment. These signed amounts are grouped by account, payout date and currency. A payment settled before the selected period may be disbursed during it. Held funds and incomplete entries are omitted. Compare these figures with the bank statement to confirm actual deposits.
- **Reconciliation** counts entries per account and currency. A matched transfer appears once on each account. Other exclusions include identified processor payouts. A dash marks an unavailable or inapplicable result. Amounts in different currencies are never combined.

Check **Transaction coverage**, **Last sync** and any warnings before using the totals. Partial coverage can include gaps between historical imports. The report shows only known activity in those intervals. Prior figures require complete coverage. Missing history differs from a covered period with no activity. Refresh the affected source, check coverage and regenerate the report when delayed activity arrives.
