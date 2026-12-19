# Makerspace Analytics

Run the finance backend and the private Slack listener independently of the portal. This checkout supplies the code. The services use outbound connections and one local Unix socket. There is no web port, Rails route, shared session, or Rails database write.

- [Connect accounts, test credentials and backfill history](PROVIDERS.md)
- [Install the Slack app, search transactions and recover messages](SLACK.md)
- [Understand the six Analytics counts, comparison periods and reports](REPORTS.md)

## First deployment

Use Linux containers with Docker Compose v2. Run the commands in this directory. Start with an isolated sandbox Atlas project and synthetic membership data. Use a different Atlas deployment, Compose project name, secret directory, master key and Slack destinations for production. The backend refuses to change an initialized database's environment.

1. Create the databases and users described under [Database access](#database-access). Set the Atlas IP access list for the Docker host's outbound address. Keep the TLS defaults on SRV connection strings.
2. Copy [.env.example](.env.example) to an operator-only location **outside the checkout**. Set `ANALYTICS_SECRETS_DIR` to an absolute host directory. Export these settings in the operator shell, or use Compose's `--env-file` for every command. Keep secrets away from both this image and the parent Rails build context. The example below assumes shell-safe, operator-controlled assignments.
3. Build the image and generate the binary encryption key once. The generator will refuse to overwrite an existing file.

```sh
set -a
. /srv/makerspace/analytics-sandbox.env
set +a
umask 077
mkdir -p "$ANALYTICS_SECRETS_DIR"
docker compose build
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$ANALYTICS_SECRETS_DIR:/keys" makerspace-analytics:local \
  analytics keys generate /keys/master_key
```

4. Create the following files in that directory. Enter each text value on one line using an editor or secret manager. Never pass a credential on the command line. File-backed Compose secrets on Linux must be readable by container UID 10001. For example, give group 10001 read access with group ownership and mode 0640 on these files. Restrict access to the parent directory. Save an independent protected backup of the binary key.

| File | Consumer | Contents |
| --- | --- | --- |
| `analytics_uri` | Backend | Dedicated financial Atlas writer URI |
| `membership_uri` | Backend | Read-only source URI including the Rails database name |
| `directory_uri` | Listener | Directory view reader URI |
| `master_key` | Backend | Exactly 96 random bytes |
| `slack_app` | Listener | Slack Socket Mode app token |
| `slack_bot` | Backend | Slack bot token |

When Slack is disabled, provide empty `slack_app`, `slack_bot` and `directory_uri` files. Compose still mounts them. Complete the [dedicated Slack setup](SLACK.md) before enabling the integration.

5. Initialize the financial store, verify encryption and start the services.

```sh
docker compose config --quiet
docker compose run --rm --no-deps backend analytics init
docker compose run --rm --no-deps backend analytics keys verify
docker compose up -d
docker compose exec backend analytics status
docker compose logs --tail 50 backend slack-listener
```

6. [Add an account](PROVIDERS.md) and run a test and sync. Check the oldest activity dates against the provider before using historical totals. For a same-day membership reading run `docker compose exec backend analytics snapshot`. Run `docker compose exec backend analytics slack preview` in a private terminal to check the current week's draft without sending messages. Verify a sandbox export, both report formats, and both permitted and denied Slack users before connecting production sources.

## Database access

Use three distinct users. Credentials for the existing portal must have no access to the analytics deployment.

| MongoDB user | Grants |
| --- | --- |
| Backend | `readWrite` on the dedicated `transactions`, `analytics` and `sensitive` databases. Include `dbStats` for the capacity monitor and ensure initialization can create collections, views and indexes. |
| Slack listener | Custom Atlas role granting only `find` on `analytics.account_directory`. The view projects the ID, type, name and status. No access to the base collection, credentials, key vault, membership source, reports or transactions. |
| Membership reader | Grant only `find` on `members`, `invoices`, `groups`, `earned_memberships`, `cards`, `checkins`, `volunteer_tasks`, `volunteer_credits` and `slack_users` in the selected source database. |

Verify the listener user can read the directory but cannot read `analytics.accounts`, read `sensitive.credentials`, or insert a document. In a test deployment verify the membership user cannot write. Do not reuse a portal administrator URI. Users with Docker access can run the backend CLI and access private financial data. Restrict host access accordingly.

## Storage and indexes

| Namespace | Ownership and lifecycle |
| --- | --- |
| `transactions.acct_<uuid>` | One collection per account, permanent across renames. Native string IDs where unique. PayPal uses a composite event ID. Indexed by activity date and ID, amount, provider ID and sparse reconciliation ID. Braintree also indexes legacy ID and disbursement date. Corrections upsert and removals are soft. |
| `analytics.accounts` | Unique normalized name and unique provider type/account identifier for configured accounts. Holds notes, credential reference, synchronization cursor, coverage intervals and balances by currency. |
| `analytics.balance_snapshots`, `analytics.membership_snapshots` | Dated balance and aggregate membership history indexed by capture time, with account ID for balances. No contact names in membership snapshots. |
| `analytics.reconciliations` | Pairs keyed by deterministic leg IDs, match history and operator decisions. |
| `analytics.jobs`, `analytics.settings` | Dated execution records, backfill progress, export audit records, scheduler checkpoint and deployment mode. |
| `analytics.slack_messages`, `analytics.cooldowns` | Weekly posting receipts and retry deadlines. |
| `sensitive.credentials`, `sensitive.__keyVault` | CSFLE credential profiles and encrypted data keys. A unique partial index protects key alternate names. |

Money uses signed Decimal128 in the account currency. Balances with a provider anchor use the latest observed amount. Derived row balances walk posted activity backward within continuous coverage, ordering same-day activity by transaction ID. These estimates can differ from an intraday bank statement. Without an anchor, the running amount is cumulative activity only. The report leaves unavailable provider balances blank.

There is no history TTL. [Atlas M0 limits](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/) include 0.5 GB for uncompressed data and indexes, 500 collections and 100 operations per second across the cluster. The daily check estimates data and index bytes and collection usage across these three databases. Monitor transfer and actual storage on Atlas, especially during backfills. Warnings start at 70%, 85% and 95%. Upgrade before exhaustion. After a capacity failure, use `analytics jobs` to find the interrupted import, provision space and resume it. Never prune transaction history to recover automatically.

## Operating schedule

The backend uses Eastern calendar dates. One scheduler checks due work at startup and every five minutes. Run one backend per volume. Account writes and manual rebuilds use an exclusive file lock. Financial sync runs every four hours and at 6 AM and 10 PM. Each midnight captures aggregate metrics and balances. The next startup captures the current reading if a day was missed.

Sunday at 6 AM produces HTML and PDF for the preceding seven complete days and posts the financial summary. At 6 AM on the first, the previous calendar month is saved separately. At 10 PM the bot edits the weekly message. Missed report windows can be generated after downtime. The bot skips obsolete weekly posts. Partial provider errors mark affected coverage and trigger another attempt after 15 minutes, subject to provider cooldowns. Use the [Slack recovery procedure](SLACK.md) for ambiguous deliveries.

```sh
docker compose exec backend analytics report --start 2026-12-01 --end 2026-12-07 --format both
docker compose exec backend analytics export csv --account ACCOUNT_ID --all
docker compose exec backend analytics export csv --account ACCOUNT_ID --start 2025-01-01 --end 2025-12-31
docker compose cp backend:/data/reports /srv/makerspace/private-reports
docker compose cp backend:/data/exports /srv/makerspace/private-exports
```

Run the copy commands with destination paths outside the checkout on a protected filesystem. Reports stay on the private Docker volume. CLI CSVs remain there until the operator removes them. Slack-requested files use temporary storage and are removed after delivery. CSVs can include payer names and emails. Follow [Tableau and DM guidance](SLACK.md).

## Transfer review

```sh
docker compose exec backend analytics reconcile run
docker compose exec backend analytics reconcile review
docker compose exec backend analytics reconcile confirm PAIR_ID
docker compose exec backend analytics reconcile reject PAIR_ID
docker compose exec backend analytics reconcile undo PAIR_ID
```

The engine compares posted bank and PayPal legs across accounts within three calendar days, in the same currency, with equal and opposite signed amounts. A reference or transfer classification ranks above an inferred amount match. Both sides must select each other uniquely. Ties stay in review and remain in operating activity until resolved. Use `reject` for false positives, `confirm` for a particular pair and `undo` to return to automatic matching. Manual decisions survive resyncs. Search either transaction ID in Slack to inspect it.

Incoming processor deposits identified by description are excluded separately. Eligible Braintree disbursements can also match a transfer deposit by exact currency and batch total within five days. Fee differences, split transfers and missing provider data can prevent automatic matches. Check both statements. A historical change can require regenerating saved reports.

## Environment inventory

[Compose](docker-compose.yml) sets secret paths through the `_FILE` variants of `ANALYTICS_MONGODB_URI`, `ANALYTICS_READONLY_URI`, `MEMBERSHIP_MONGODB_URI`, `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN`. A file takes precedence over a direct variable. `ANALYTICS_MASTER_KEY_FILE` always points to raw bytes. Financial provider keys are entered interactively and stored as encrypted profiles.

| Setting | Default and behavior |
| --- | --- |
| `ANALYTICS_SECRETS_DIR` | Required absolute Compose host directory |
| `ANALYTICS_ENV` | `sandbox` or explicitly `production` |
| `COMPOSE_PROJECT_NAME` | Use a separate project per environment for volume isolation |
| `ANALYTICS_DATA` | Backend container path `/data` |
| `ANALYTICS_SOCKET` | Shared private socket `/run/analytics/requests.sock` |
| `PLAID_REALTIME_BALANCE` | `false` uses cached balances. `true` requests a potentially billable live balance. |
| `SYSLOG_ADDRESS` | Compose uses UDP `host.docker.internal:514`. Configure a trusted collector and verify ingestion. The standalone Python default is `/dev/log`. Diagnostics also go to stderr. |
| `SLACK_ENABLED`, `SLACK_TEAM_ID`, `SLACK_CHANNEL_ID`, `SLACK_ERROR_CHANNEL_ID` | Disabled and empty by default. See [Slack settings](SLACK.md). |

## Key rotation and recovery

PyMongo uses libmongocrypt for explicit randomized encryption of credentials and payer contacts. Keys never enter the listener. The Docker secret is a locally managed master key. MongoDB's [production guidance](https://www.mongodb.com/docs/manual/core/csfle/features/) calls for a remote KMS. Host compromise can expose this local key alongside the database connection. Restrict backups and shell access.

Back up all three databases including the key vault and the reports volume. Store the 96-byte key in a separate secure location. Test restore into an isolated deployment with the matching key and run `analytics keys verify`. Lost keys cannot be regenerated from the encrypted data.

For rotation, stop the services and take a consistent backup. Generate a fresh file using the original key generation command with `/keys/master_key_next`. Make it readable to the container UID. Rewrap both data keys while the current secret is still mounted.

```sh
docker compose stop
docker compose run --rm --no-deps \
  -v "$ANALYTICS_SECRETS_DIR/master_key_next:/run/secrets/next:ro" \
  backend analytics keys rotate /run/secrets/next
```

After success, preserve the original key with its matching backup, replace the host's `master_key` with the new one, verify with a fresh container, and recreate both services. If rewrapping fails, keep services stopped and restore the matched backup and key together. For provider credential rotation use `accounts configure` with a new profile for the same external account. Reconfigure every account referencing an old profile before revoking it.

## Development checks

Run these from the application directory using Python 3.13 with Pango and the libraries in the Dockerfile. Install test dependencies in an isolated virtual environment.

```sh
python -m pip install -r requirements-test.txt
ANALYTICS_TEST_MONGOD=/absolute/path/to/mongod python -m pytest -q -rs
```

The integration fixture starts its own temporary loopback MongoDB. It never reads a deployment URI. Without the binary, real MongoDB cases skip. The Unix socket check runs on platforms with AF_UNIX. Provider and Slack tests use simulated network responses. For provider integration checks, follow [the sandbox instructions](PROVIDERS.md).
