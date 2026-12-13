# Private Slack analytics

## Install the dedicated app

1. Create a Slack app for the intended workspace from [slack-manifest.json](slack-manifest.json). Keep the existing Member Portal app installed separately. This app registers `/analytics` with interactivity over [Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/).
2. In **Basic Information → App-Level Tokens**, generate a token with `connections:write`. Give this `xapp` token only to the listener. Install the app to the workspace and give its `xoxb` token only to the backend. The manifest requests `commands`, `chat:write`, `files:write` and `im:write`.
3. Create a private finance channel and optionally a private diagnostics channel. Invite the analytics bot to each. Review membership before enabling delivery. Everyone in a destination can see its messages. Use separate test destinations and a separate installation for sandbox trials.
4. Configure the containers below. In the supplied Compose setup, put the app token in `slack_app` and the bot token in `slack_bot` under `ANALYTICS_SECRETS_DIR`. Keep these files outside source control and build contexts. Each token reader accepts the direct environment variable or its `_FILE` path. A configured file takes precedence.
5. Complete [backend setup](README.md), recreate the services, then test with an authorized member and an ordinary member. Outbound HTTPS and secure WebSockets must reach Slack. There is no public callback URL.

| Setting | Service | Purpose |
| --- | --- | --- |
| `SLACK_ENABLED` | Both | Defaults to off. Set to `true` to enable the listener, financial messages and optional diagnostic alerts. |
| `SLACK_TEAM_ID` | Both | Exact workspace ID, such as `TEXAMPLE`. |
| `SLACK_APP_TOKEN` | Listener | App-level Socket Mode credential. |
| `SLACK_BOT_TOKEN` | Backend | Bot credential for views, private file delivery and scheduled posts. |
| `SLACK_CHANNEL_ID` | Backend | Finance conversation ID. Use an ID instead of a name. |
| `SLACK_ERROR_CHANNEL_ID` | Backend | Optional diagnostics conversation ID. Leave empty to disable Slack alerts. |
| `ANALYTICS_READONLY_URI` | Listener | Read access to the `analytics.account_directory` projection only. |
| `ANALYTICS_SOCKET` | Both | Internal Unix socket, default `/run/analytics/requests.sock`. Keep its volume private to these two containers. |

The listener forwards bounded requests over the socket. The backend checks the workspace and the current Slack-to-member link. Only an unmerged Admin or Board member with a single valid link can use this app. Revoked and suspended accounts are denied. The backend checks again on actions and before file delivery. A missing link, conflicting links, expired menu or unavailable membership source cannot grant access. Correct the portal link or role, then reopen `/analytics`. Modal state expires after 15 minutes of inactivity and is lost on backend restart.

## Use the menu

- **Account Status** shows account type, status, latest successful sync, saved coverage and the local account ID. Check coverage before interpreting an empty search or distinguishing an unavailable balance from zero.
- **Add Account** accepts a provider, display name and optional non-sensitive notes. Select Plaid, PayPal, Braintree or Eventbrite. The account stays pending until an operator runs `docker compose exec backend analytics accounts configure <id>` from this directory and completes setup. Enter secrets only at the CLI. Never paste account numbers, API keys or tokens into Slack.
- **Search Transactions** selects one active account. Search by exact transaction ID, payee or free text. Combining filters narrows matches. The default spans today and the preceding 30 Eastern calendar days. An exact ID defaults to all saved history. Choose **All available history** for unrestricted browsing or fill in both inclusive dates to override the period. Enter either or both USD bounds to include amounts at those endpoints. For example, minimum `-100` and maximum `-25` find outgo of $25 through $100. Close a running search to cancel it. Use **Next**, **Previous**, **Details**, **Back to results**, **Edit search** or **Export all matches**. The export uses every match across pages.
- **Generate Report** sends HTML, PDF or both to your private DM. Pick 1–31 inclusive calendar days.
- **Export Transactions** sends one account’s saved history or any inclusive date range to your DM as UTF-8 CSV. Search and CSV exports can exceed 31 days. The files can contain payer names and email addresses. Keep them private and observe workspace retention rules.

For Tableau Desktop, download only the parts from one request into a fresh folder. Connect with [Text File](https://help.tableau.com/current/pro/desktop/en-us/examples_text.htm), treat IDs as strings, dates as dates and signed amounts as decimal numbers. Keep currencies separate. For multiple parts, use a [wildcard union](https://help.tableau.com/current/pro/desktop/en-us/union.htm) for that export’s common filename prefix. Parts split at row boundaries around 25 MiB and repeat the same header. An empty export has only the header.

Files use Slack’s [external upload flow](https://docs.slack.dev/messaging/working-with-files/) and the requesting member’s individual DM. The backend removes its temporary copies after each attempt. If uploads are disabled, a file type is blocked or delivery is interrupted, check your DM before retrying. Some parts may have arrived. Files never fall back to a shared channel.

## Weekly messages and recovery

Preview the message without posting with `docker compose exec backend analytics slack preview`. Use the same Compose environment and project as at startup.

Sunday’s 6 a.m. Eastern post covers the previous Sunday through Saturday and shows the latest available balances, settled Braintree gross and refunds, and Eventbrite gross sales. At 10 p.m. Eastern only the final **This week so far** line changes. It shows running income and outgo for each bank and PayPal account. The backend stores the new Slack channel ID, timestamp and fixed message text in `analytics.slack_messages` before removing the prior post’s running line. Repeating a successful weekly run retries any unfinished cleanup. A fresh midweek installation waits for Sunday.

A Slack 429 defers the affected method for at least the supplied `Retry-After` duration. The backend saves deadlines in `analytics.cooldowns` across restarts. Its calls defer rather than wait through pauses longer than a minute. Scheduled work retries automatically. For a failed interactive request, check your DM and reopen the menu after the cooldown. The read-only listener backs off in memory when connecting to Socket Mode.

The optional diagnostics channel receives filtered error codes and status fields with repeated identical notifications suppressed for an hour per process. Check stderr and syslog if Slack itself is unavailable. Check bot membership for `not_in_channel` and workspace scopes for `missing_scope`.

After an ambiguous initial send, inspect the finance channel for the exact period and bot. A receipt in `sending` or `ambiguous` blocks automatic reposting. Wait for any in-flight request to finish. Use the prior week’s **start Sunday** and the verified Slack message timestamp, including the decimal point, to attach the post.

```sh
docker compose exec backend analytics slack recover --start 2026-12-06 --ts 1797169200.000123
```

Only if the original message is confirmed missing, substitute `--ts absent` to permit a retry on the next weekly run. An inaccessible or deleted message with a saved receipt requires operator investigation. The bot does not silently replace it.
