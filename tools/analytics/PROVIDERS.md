# Connect financial accounts

Complete [backend setup](README.md) first. Use a private interactive terminal in this directory. The default `ANALYTICS_ENV=sandbox` uses test credentials. Use separate databases, keys, secrets and Slack destinations for production. Each deployment uses one environment.

## Add and verify an account

1. Choose **Add Account** in the [Slack menu](SLACK.md) or run the following command. Choose a non-sensitive label because account names appear in reports and Slack.

   ```sh
   docker compose exec backend analytics accounts add plaid "Operating checking"
   ```

2. Use `analytics accounts list` inside the backend to find the local ID. Replace `ACCOUNT_ID` in the commands below. The supported types are `plaid`, `paypal`, `braintree` and `eventbrite`.

   ```sh
   docker compose exec backend analytics accounts configure ACCOUNT_ID
   docker compose exec backend analytics accounts test ACCOUNT_ID
   docker compose exec backend analytics sync --account ACCOUNT_ID
   docker compose exec backend analytics accounts list
   ```

3. At the profile prompt, press Enter for new credentials, or select an existing profile ID for a second account using the same credentials. Enter secrets only at the hidden prompts. The backend validates the selected account before saving the encrypted profile. A new account stays pending if setup fails. Reconfiguring an existing account must select the same provider account.
4. Check the date coverage. For a historical import use one of the following commands, substituting the desired dates. Interrupted jobs print a job ID that can also be found with `analytics jobs`.

   ```sh
   docker compose exec backend analytics backfill --account ACCOUNT_ID --all
   docker compose exec backend analytics backfill --account ACCOUNT_ID --start 2026-11-01 --end 2026-11-30
   docker compose exec backend analytics backfill --resume JOB_ID
   ```

Dates are inclusive in America/New_York. Backfills can exceed 31 days. The backend breaks long requests into supported intervals and replays unfinished windows using stable IDs. A backfill leaves the regular incremental cursor intact. An empty result in a new sandbox account can be normal.

## Plaid

Use one [Plaid app](https://plaid.com/docs/api/items/) client ID and environment secret with Transactions enabled. Each linked bank login is a Plaid Item. One profile supports multiple Items and multiple depository accounts per Item. Each local account has a separate sync cursor.

- Choose **Create a simulated Sandbox bank** for synthetic data, or **Connect a bank using Hosted Link** to run [Hosted Link](https://plaid.com/docs/link/hosted-link/). Open the private URL in a browser, sign in directly with Plaid and the bank, and press Enter in the terminal once complete. Keep the terminal and URL private. The backend retrieves the result and exchanges the public token for an Item access token.
- Choose the intended account by name, subtype and last digits. To import another account under that login, reuse its profile and select the existing Item. Reconnecting the same login as a new Item can change account IDs and duplicate activity.
- If Plaid returns `ITEM_LOGIN_REQUIRED`, run `analytics accounts configure ACCOUNT_ID` with the existing profile. Select **Renew authorization** for the affected bank, complete [Link update mode](https://plaid.com/docs/link/update-mode/), then select the same account and sync again.
- The initial [Transactions](https://plaid.com/docs/transactions/) request asks for 730 days. Availability varies by bank. A connected Item can accumulate more history. A new bank may need time to return its historical update. Retry the sync after `HISTORY_NOT_READY`. Pending entries can disappear and be replaced by posted entries with different IDs. The importer stages all pages before saving a new cursor and restarts pagination if the result changes mid-fetch.
- [Cached balances](https://plaid.com/docs/api/accounts/) come from the most recent Item update. The observation time is the bank timestamp when available, otherwise the retrieval time. To request [live balances](https://plaid.com/docs/api/products/balance/), set `PLAID_REALTIME_BALANCE=true` on the backend. This setting defaults to false. Confirm access and pricing first because tests and syncs will use that endpoint. The backend enforces [per-Item request limits](https://plaid.com/docs/errors/rate-limit-exceeded/).

## PayPal

Use the business account's REST app client ID and secret. Enable **Transaction search** before obtaining a token and ensure access to the `reporting/search/read` and `reporting/balances/read` scopes. A stale sandbox token may retain old permissions until expiry. See [sandbox setup](https://developer.paypal.com/community/blog/PayPal_AG_Grid_Part_1/).

The official [Python Server SDK](https://pypi.org/project/paypal-server-sdk/) reads [balances](https://developer.paypal.com/api/transaction-search/v1/balances-get) by currency and [balance-affecting transactions](https://developer.paypal.com/api/transaction-search/v1/search-get) with payer details. Both can lag by up to three hours. PayPal provides up to three years of history in requests of at most 31 days and 500 rows per page. Each row keeps its native ID. Because PayPal can repeat IDs, the storage key also includes event code, currency, initiation timestamp and reference. Cash activity uses signed gross plus signed fees.

## Braintree

Use an API user's public and private keys with access to the merchant account and transaction searches. Select the merchant account and currency from the list. The official [GraphQL API](https://developer.paypal.com/braintree/graphql/guides/making_api_calls/) uses separate sandbox and production hosts. The test reads the merchant account list and a page of today's payments. It never creates charges or refunds.

The [payments query](https://developer.paypal.com/braintree/graphql/reference/queries/payments) retrieves sales and credits. Each record retains its GraphQL ID and legacy ID. The importer queries both creation and settlement windows and uses the actual settled event date. Refunds reduce net activity while preserving gross sales. For eligible accounts, [disbursement details](https://developer.paypal.com/braintree/graphql/reference/types/disbursement-details) supply funding date, amount, currency and any hold flag. A disbursement and a sale can occur on different days. There is no wallet balance in this query.

## Eventbrite

This adapter uses production only. Use an OAuth token for an organizer with access to the selected organization and its orders. Select the organization from the list. The [Eventbrite API](https://www.eventbrite.com/platform/new/api) returns organization orders and gross amounts. Incremental updates retrieve changes to older orders, while reports count purchases on their original creation date. Refunded orders retain original gross where available. A refund status alone cannot identify a dated refund amount. This adapter does not provide an account balance.

## Troubleshooting

Check stderr and syslog for the provider, HTTP status and filtered machine codes. An optional Slack alert goes to the configured diagnostics channel. Free text and unknown payload fields are discarded to protect credentials, contacts and financial details. Review permissions for 401/403 failures.

For 429s the backend shares cooldowns across processes and persists the server's `Retry-After` deadline. Waits over a minute return `RATE_LIMIT_DEFERRED` so other accounts can continue. Future calls honor the remaining cooldown. Other transient failures use bounded exponential backoff. Resume an interrupted backfill with the same job ID after the cooldown or after correcting a permanent problem. Never include credentials, customer details or a Hosted Link URL in a support message.
