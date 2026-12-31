# Repair tickets and independent availability

Ticket detail/list projections apply catalog visibility independently of ticket
access: hidden tool/shop IDs, names and availability are redacted for viewers
without catalog access, including historical reference changes. Authorized
admins and scoped RMs retain catalog metadata; raw records remain available to
the authorization policy. Reporter assignees retain ordinary names/IDs, while
assignment events never associate their identities with the Reporter label.
Revoked and suspended recipients are skipped before repair-ticket Slack DM
lookup, so they do not block the event delivery queue.

Outage authorization uses a tool/shop scope without constructing a ticket or
allocating a ticket number, including rejected requests.

New repair tickets use the integer returned by `Ticket.pull` (the `tickets`
counter sequence) as `_id`. Portal/API links retain string representations;
ticket details, Slack posts and DMs display `#<id>`. Existing ObjectId tickets
and their event/bounty/reward references remain readable without renumbering.
Deploy the mixed-ID backend before the frontend; do not reset the counter in
an existing deployment. Sequence numbers need not be gap-free.

Slack replies privately when the workspace is missing, unconfigured or wrong,
the caller ID is missing, the member link is unavailable or membership is
inactive, suspended or revoked. Opening a new report also checks for fully
active membership and a future expiration date, with distinct instructions
for a missing date, an expired membership and the open-ticket cap. A shop
channel never grants or removes permission to file.

Both `/fix` and `/fix-tickets` use `/slack/commands/fix`. Apply the updated Slack
manifest to register the alias. A matching shop channel name or ID scopes the
list filter. The new-report **Shop (optional)** dropdown is populated when the
modal opens with all non-hidden shops in alphabetical order. **No Shop Selected**
is the first option. A matching non-hidden shop channel name or configured ID
selects that shop automatically; otherwise the default is **No Shop Selected**.
The reporter can explicitly choose no shop. Selecting a catalog tool still selects that tool's shop. Input blocks
have persistent labels and hints. The wiki update is held in
[wiki-fix-ticket-shop-dropdown.patch](wiki-fix-ticket-shop-dropdown.patch) until
deployment.
Display choices use `AvailableShopCache`: non-hidden shop IDs, names and configured
Slack channels, sorted with English case-insensitive collation and cached for
three hours. Shop changes refresh this cache synchronously. Redis failures fall
back to MongoDB; a failed invalidation can leave an older list until its original
expiration. Submission permissions and routing still use authoritative records.
Channel resolution remains in `SlackChannelCache`; this list never calls Slack.
`/fix-tickets show` returns an ephemeral list of all authorized nonterminal
tickets, including public tickets, the member's reports, assignments, and
approver scope. In a shop channel it restricts the results and prefixes them
with `Tickets in <SHOP NAME>:`. Pages contain ten tickets; Next/Previous send
another private page and recheck permissions. Detail and form buttons open
authorized modals. No ticket list is posted publicly by this command.

Creation validates catalog visibility inside the reporter transaction. Hidden shops/tools are available only to admins/board or the RM managing their shop in portal catalogs and Slack search suggestions. The new-report Slack Shop dropdown excludes hidden shops for every role. Ordinary reports may still reference visible out-of-service tools or uncatalogued tools. Existing scoped staff ticket edits remain available.

Assignment events use a neutral Member actor and omit assignee-name deltas in history and Slack delivery, including older stored events. New events omit those deltas at write time. Current assignee lists remain visible; no event labels a named assignee as the reporter. Already delivered Slack messages are not rewritten. Ordinary task claim capabilities retain privileged prerequisite exemptions; linked repair bounties always require prerequisites.

Written discussion notes require at least two non-whitespace characters and a maximum of 10,000 characters. Photo-only follow-ups are allowed. Resolution, reopening and other transitions that require a written explanation still require it.

The portal's Default View uses `mode=all`, combining all tickets the current viewer may read (with the existing nonterminal status filter initially selected). Priority, Created, and Last update table headers toggle server-side sorting, reset the page, and preserve the other filters in the URL.

Admins and board members can assign or remove existing Resource Managers while creating/editing a shop in Workshops or Tool Checkouts. `resource_manager_ids` on shop writes replaces this shop's assignments, without changing their roles or other shop assignments; omitted values preserve assignments. The admin-only/board-only options endpoint lists members with the Resource Manager role. Shop responses include `resourceManagers`, and assignment changes are audited.

Successful portal submissions return to the default ticket list, clearing URL filters and pagination and refreshing results. Every terminal transition (resolved, rejected, or withdrawn) stores the closer's member ObjectId in `FixTicket.closed_by_id` and creates a `ticket_closed` audit record in the same transaction. Audit failure rolls back the closure. Reopening clears the current closure attribution; prior audit records remain. Responses expose nullable `closedBy` only when someone other than the reporter closed the ticket. Reporter closures remain labeled Reporter in ordinary audit views, without their identity or request metadata. Legacy tickets without attribution show no closer.

The portal entry is `/fix-tickets`. `/fix new`, `mine`, `assigned`, `queue`, `public`, and a ticket ObjectId open private Slack modals. Both clients use the same service authorization and transitions. Ticket list queries are server-paginated and scoped before filtering.

## Data and privacy

Ticket-specific Slack DMs link the **Ticket #2** label to the portal detail page
instead of appending a bare ticket URL. **Open ticket in Slack** opens the private
ticket modal, like `/fix 2`, with permissions rechecked at click time. Event text,
recipient rules, and delivery receipts are unchanged. Already delivered messages
are not rewritten. The wiki addition is held in
[wiki-ticket-notifications.patch](wiki-ticket-notifications.patch) until deployment.

The Bounty Tasks section of `/admin/system-settings` includes `ticket_bounty_max_credit` (default 2), separate from the ordinary task-creation maximum. It limits ticket-to-bounty conversions and is returned as `bountyMaxCredit` in the ticket catalog. Setting edits use the portal audit log. Admin/board edits of existing bounty tasks may set any positive finite credit value without an upper cap; credit changes record actor, task ID/title, and before/after credits in the portal audit log. Existing awarded volunteer credits are not rewritten.

**Make this a bounty** preselects the ticket's catalog tool under **Tool
affected** when it is a non-hidden tool in the ticket shop. The editor can
remove it or select other tools in that shop. The ticket catalog includes a
`disabled` flag so staff who can see hidden tools can still distinguish them.
Out-of-service tools remain eligible. `POST /api/fix_tickets/:id/bounty`
stores the supplied `affected_tool_ids` array in the same transaction as the
linked task. Omitting the array or sending `[]` creates no associations.
Invalid selections reject the conversion without publishing the ticket.

Authorized editors can change the associations later under **Volunteer →
Bounty Tasks**. The ticket shop and lifecycle remain locked during those
edits. Affected tools do not change checkout prerequisites or assignment to
the ticket. The [virtual tour](volunteer-public-resources.MD#affected-tools-and-the-virtual-tour)
can display the bounty title publicly while the ticket is active and the task
is available, including when the bounty board requires a token. Keep the title
free of private details. The tour does not publish the ticket or its notes.

Acknowledged admin reporter reveals also create a general audit record containing the ticket ObjectID, title, and acting admin. No reporter identity, subject, or ticket snapshot containing reporter data is included. The separate restricted reveal record is retained; the reveal response is withheld if the general audit record cannot be saved.

`FixTicketService` requires MongoDB transactions on a replica set. Its reporter write lock participates in the transaction, serializing cap checks, current-role checks, priority insertion, ticket changes, and bounty linkage. Do not run this feature on standalone MongoDB. Use `data:ensure_unique_indexes` before accepting submissions. The admin security settings page exposes `ticket_open_limit` (default 10).

Reporter identity is excluded by explicit presenters unless the submitter chose to show it at creation. Reveal is a separate admin-only acknowledged, no-store action recorded in `fix_ticket_reveals`. Restrict operational collection access and backups accordingly. User-authored text may identify its author. Reporter reward credits are excluded from general credit administration and reviewed through ticket capabilities by a different authorized reviewer.

`Tool.disabled` retains existing Hidden behavior. `Tool.out_of_service` defaults false and is changed separately under the same shop lock used by reservations. Closing tickets does not restore service. Existing reservations and billing remain intact; the outage response identifies affected reservations for staff review.

## Slack delivery

Reporters cannot claim their own linked repair bounties, including privileged reporters. Staff assignment edits preserve bounty-derived assignments; release/rejection removes them while retaining manual grants. Linked release/rejection notifications and canvas refreshes occur only after the ticket/bounty transaction commits. Generic volunteer-task API responses include nullable `ticketId`; source ticket access is independently authorized.

Slack filter dialogs retain selected tool and assignee IDs when changing other filters. Shop-linked bounty creation and automatic cancellation refresh the volunteer canvas after commit. Direct cancellation of a claimed or pending linked bounty is blocked under the ticket transaction lock: release the claim or reject pending work first so claim-derived ticket access is removed by the existing cleanup flow.

Configure the optional `SLACK_TICKETS_CHANNEL` only after testing the destination. Full ticket notes and shared pictures are visible to channel participants, including people who cannot open a private ticket. Shop/tool announcements are independently opt-in and contain designated summaries only.

### Open Tickets in Slack

For tickets without a shop, staff normally get a separate **RM Channel**
notification. When **Fix Tickets Channel** resolves to that same destination,
the central post or thread reply serves both purposes. A channel ID and its
name count as one destination. Disabling central posts preserves RM alerts.

With production Slack routing and two distinct, verified destinations, the bot
attaches **Open Tickets** to **Fix Tickets Channel**. Everyone in the channel
can read the titles and descriptions of all open, in-progress and
waiting-for-parts tickets, including private ones. The canvas omits submitter
details, photos and discussion. Free text can still identify someone. Review
existing reports and channel membership before enabling this feature.

Each title opens the specific portal ticket under the usual access checks.
The same line lists shop, tool, status and creation and update times in Eastern
time. Category and description follow on a separate line. New and reopened
tickets go to the top. Changes update the existing entry. Resolving, rejecting
or withdrawing a ticket removes it.

Saving either channel setting requests a refresh. Disabling the feed or using
one shared destination stops canvas maintenance. The bot leaves previous
tabs intact, so review their access and remove obsolete copies in Slack.

After deploying Rails and the workers, run **Reservation Canvas Rebuild** from
**Jobs** to populate existing configurations. Check that the bot has channel
access and the manifest's `canvases:read` and `canvases:write` scopes. Verify
the title link, two-line layout, edit and removal in Slack. A full rebuild
also runs at the end of the scheduled task.

### Attachments and repair evidence

Use **Report a problem**, **Add note** or **Change status** in the portal or the corresponding private `/fix` and `/fix-tickets` forms. Attach up to three still JPEG/PNG images per submission, each at most 10 MiB and 25 megapixels. A new ticket still needs a title and description. Attach proof while resolving or use **Add note** afterward without reopening the ticket. A reporter who is also assigned must choose how to respond, even with pictures alone. Use the reporter role to keep an anonymous report anonymous. The bot uses a generic filename and a re-encoded JPEG stripped of metadata. Faces, labels and written content can still identify people.

The portal stages each photo through authenticated `POST /api/fix_tickets/photos` using `uploadId` and raw `imageBase64`. Supply the returned `photoId` values as `photo_ids` with the ticket mutation, plus a stable `submission_key` for retries. The server claims these expiring, member-specific selections once in the ticket transaction. Invalid or reused references reject the submission. Individual processing failures leave the other pictures, valid text and status changes intact. A wholly failed photo-only submission leaves no blank public note. Check the ticket history for processing and failure indicators. Resubmit failed pictures through **Add note**. Linked senders can also receive a private failure notice.

The delivery job creates or repairs the central root before sharing each processed picture as a file reply in that thread. With central publication disabled, the bot stores the photo privately. Ticket readers can enlarge photos in the portal. Slack detail links to the protected ticket. Bot-file deletion or retention leaves an unavailable marker. A transient read error can be retried.

Each failed photo gets a numbered warning with the available safe cause.
Staging failures return `failureReason`. For later failures the uploader
alone can see this field in ticket details and the private Slack view.
Direct thread contributors can receive a private notice without gaining
ticket access. Check **Audit Log** under **Fix tickets** for
`ticket_photo_upload_failed`, including failures before a ticket exists.
The entry records the step, cause, and ticket number and position when
available. It omits identity, IP, filenames, file references and raw errors.
Known Slack codes such as `missing_scope` indicate a configuration problem.
Check the app's file scopes and access to the destination channel.

### Direct replies and forwarded messages

A human photo reply to a matched ticket root imports the first three valid photos and one shared plain-text caption from any active, unexpired member linked to Slack. The uploader appears by name only, including when also the reporter. This grants no ticket rights. Use a private form for anonymous contributions. The original post already supplies the thread reply. The bot keeps a separate private copy, so removing the original or its message leaves the imported copy and caption. Plain text, edits to replies and bot posts are ignored.

When **Fix Tickets Channel** and **RM Channel** resolve to distinct channel IDs, an eligible original author can receive a DM for a top-level forward into Fix Tickets. The bot needs one unambiguous Slack message reference and author, even if only a partial preview is available. It ignores the forwarder's commentary. **Review ticket** opens an editable report with available text (up to 3,000 characters), removable photo choices and optional Slack file links. Missing details can be supplied manually. The total is three selected photos including replacements. Other file links keep Slack permissions and start unchecked. Anonymous submitters must acknowledge that these links may reveal the uploader. **Dismiss** or waiting 24 hours closes the invitation. Only an explicit submission creates a ticket.

### Deployment checks

Run `bundle exec rake data:ensure_unique_indexes` on the replica set before enabling uploads. Install Pillow for the existing tool photo processor on both web and job hosts. Deploy Rails before the portal bundle. The portal uses the existing authenticated request wrapper and needs no generated client release. Keep the same application key across workers. Apply [the Slack manifest](../slack-bot-manifest.json), reinstall if scopes change and invite the bot to the selected channels. Check bot file read/write, channel/group history and lookup, DM access, signed events, workspace identity and interactive callbacks. Verify `message.channels`, `message.groups` and `file_deleted` delivery in a test workspace.

Exercise shared and distinct channel IDs, private channels, delayed previews, missing history access, a named reply by an anonymous reporter, a deleted original, a deleted bot copy and a retried delivery. Check that a forward sends only an invitation to its author. Confirm that the bot can read the selected files and post under the correct root. Keep [WikiPages PR #21](https://github.com/ManchesterMakerspace/WikiPages/pull/21) in draft until both applications are deployed and the Slack configuration is verified. Merging the wiki PR publishes the instructions.

### Delivery recovery

Events and recipients are saved in the mutation transaction. Per-ticket delivery jobs preserve revision order; delivery receipts and pre-send intents are persisted without changing ticket timestamps. Uncertain sends reconcile Slack history by stable client message ID before resending. A history permission or network failure keeps the event pending rather than assuming deletion. Invite the bot to destination channels and grant the history scopes in the manifest. Thread reconciliation must be exercised against the workspace token in staging; missing history access must be resolved before enabling publication.

Run `fix_tickets:recover_deliveries` every ten minutes if using an external scheduler. `config/schedule.rb` includes the equivalent scheduled job. Disabling the central variable stops pending central sends; events created while disabled are not backfilled. Existing roots retain string timestamps, resolved channel IDs, and workspace IDs; a destination change establishes a new root on the next eligible event.

## Deployment order and staging

### Local MongoDB transaction support

Specs needing real transactions are tagged `requires_transactions: true`. Local standalone runs report these examples as skipped/pending; transaction-capable deployments run them normally. CI uses a replica set and `REQUIRE_MONGO_TRANSACTIONS=true`, failing suite startup if transactions are unsupported. Nontransactional tests, including transaction-unavailable regressions, still run everywhere. Connection/authentication errors are not converted into skips. See [MongoDB test setup](testing-mongodb.md) for shared card/repair-ticket policy and parallel database isolation.

A standalone `mongod` cannot execute multi-document transactions. Repair writes return HTTP 503 with a JSON `error` containing the full `TransactionsNotSupported` message and replica-set setup guidance; the portal displays this message and retains the form for retry. Other MongoDB exceptions are not exposed verbatim. There is no nontransactional fallback, because it could leave priorities, bounty publication, and the notification outbox partially saved.

For a local test server, a single-node replica set is sufficient. Stop the existing test `mongod` cleanly, keep its existing data directory, and restart it with its existing options plus `--replSet rs0` (or add `replication.replSetName: rs0` to its MongoDB configuration). Do not start a second process on that directory. Initialize once from `mongosh`:

```javascript
rs.initiate({ _id: "rs0", members: [{ _id: 0, host: "localhost:27017" }] })
```

Wait until `db.hello().isWritablePrimary` returns `true`. For Rails running on the same host, set `MLAB_URI=mongodb://localhost:27017/makerspace_test?replicaSet=rs0`, restart Rails, and run `bundle exec rake data:ensure_unique_indexes`. Preserve your actual database name, credentials, and other URI options. If Rails or MongoDB runs in Docker, use a replica-set member hostname and port reachable from both MongoDB and Rails instead of `localhost`; the URI must use that reachable address too. Single-node configuration provides transactions, not failover redundancy.

### Rollout

1. Deploy additive Rails models, services, indexes, and jobs before exposing the portal and Slack entry points. Run `bundle exec rake data:ensure_unique_indexes` with the deployment database configuration.
2. Purge managed/CDN caches for public shop and tool HTML/JSON. Their new responses require revalidation. Previously fresh browser responses can remain until their original three-day freshness expires. QR SVG caching stays separate.
3. Deploy the portal assets, update Slack command/interactivity URLs from the manifest for the staging host, and verify signatures and workspace identity. Keep publication disabled initially.
4. Exercise role scopes, cap/concurrency, anonymous reward review, bounty claim/release, all four Hidden/out-of-service combinations, public QR-linked pages, and reservation edits in staging.
5. Test central root creation/deletion recovery, uncertain sends, destination changes, full notes, broadcasts, and DMs with staging members. Enable the production publication variable only after these checks pass.

Local verification uses an isolated MongoDB replica set and mocked Slack. `spec/services/fix_ticket*_spec.rb`, `spec/services/tool_availability_spec.rb`, `spec/requests/fix_tickets_spec.rb`, and `spec/api/fix_tickets_spec.rb` cover the domain/API. Regenerate Swagger with `bundle exec rake rswag:specs:swaggerize`. In React, run `npm run typecheck`, `npm run build`, and `node scripts/check_fix_tickets.cjs` for the isolated browser fixture at 320, 600, 900, and 1440 px. Live workspace delivery and staging deployment are operational checks, not performed by these local tests.

Ticket titles and ad-hoc tool names accept ASCII letters, digits, spaces, and `. , _ ( ) / -`. The API rejects other characters on creation or when these fields change. Existing names are not rewritten, and free-form descriptions and notes remain supported.

Linked-bounty claims require the prerequisite tool checkouts even for admins, board members, and RMs. Staff assignment edits retain existing manual grants without converting claim-only grants to manual ones; releasing the claim therefore removes only its derived access. Authenticated ticket, outage, bounty-detail, and system-config operations declare the `_member-interface_session` cookie through the OpenAPI `sessionAuth` scheme. The executable system-config contract documents `security.ticket_open_limit` and its admin-only positive-integer update.

The catalog includes a creation-unavailable reason for deep-linked reporting dialogs. Authenticated bounty detail returns viewer-specific claim/completion capabilities and is not cacheable. Central Slack replies include only state, confirmation, assignments, discussion notes, photo attachments, announcement notes, and bounty activity; edits to unrelated ticket fields are not published. Reusable OpenAPI schemas describe ticket pages/details, capabilities/history, catalog data, reveal results, and affected reservations.

Ticket list reads apply authorization and filters before a page/count `$facet`, then batch-load related records through `FixTicketContext`. This read-only context belongs to one response; write transactions and delivery-time authorization use fresh records. The presenter and policy retain authorization and reporter redaction checks.

Local refactor verification (September 12, 2026) compared identical responses against the previous implementation. For pages of 1/25/100 tickets with three assignees, a hidden tool, bounty, and reward, Mongo reads fell from 17/377/1502 to 7/7/7 for admins and from 30/678/2703 to 7/7/7 for approvers. A separate 10,000-ticket benchmark covering three sorts, three page sizes, and optional shop filtering measured median page/count latency of roughly 31 ms separately versus 15-18 ms with `$facet`. These are local measurements, not production latency guarantees. `fix_ticket_query_spec` guards bounded reads and empty pages; the existing lifecycle, privacy, and delivery specs remain in place.

### Response attribution and repair updates

A viewer who is both reporter and assignee must choose `respond_as` (`reporter`
or `assignee`) when submitting a discussion or transition note. Portal and Slack
forms offer an unselected Respond as choice. Reporter responses remain anonymous;
assignee responses use the ordinary member name without identifying the reporter.
The private event `note_role` preserves that choice; it is not a response field.
Current assignees receive notes and status/confirmation updates, excluding the actor,
with existing deduplication and delivery-time permission/suppression checks.

Linked bounty feeds use the same eligibility predicate as claims: current membership,
a different reporter, and all prerequisites. Ordinary privileged task exemptions remain.
Outage transitions emit `tool_availability_changed` audits with actor, tool ID, and
old/new boolean values after the update succeeds; no-op requests emit no audit.

Workshop bounty eligibility and Slack volunteer task listings use the same claim predicate as the member task feed. The Slack reservation picker excludes out-of-service tools, while server validation still protects against outages occurring after the modal opens.

The Slack settings tab displays and overrides `SLACK_TICKETS_CHANNEL`. Saved `slack_channel_tickets` takes precedence, including a blank value that disables central announcements. Without an override the environment value is used, with no default channel. Both event creation and delivery use this effective value.

Missing optional shop/tool announcement destinations are skipped so recipient DMs
and later outbox events can proceed. Central reply receipts are scoped to workspace,
channel, and root; replacing a deleted root republishes pending event replies and
bounty broadcasts. Legacy receipts are reused only for their original thread.

Pending reporter rewards can be reviewed only while the ticket remains resolved;
reopening leaves the pending credit unissued and hides review controls until resolution.
An active ticket may explicitly replace a cancelled bounty with a new reviewed bounty.
The old task remains cancelled with its source ticket backlink; reopening alone never
reactivates it. Bounty events record their task ID so delayed notifications retain the
correct historical bounty link. Active, claimed, pending, and completed bounty links
cannot be replaced by this action.

Donation Offers (`donation_offer`) default to showing the submitter identity. Portal and Slack creation forms allow an explicit opt-out. The `show_identity` creation choice is persisted; existing tickets stay private and staff category edits do not change that choice. Authorized ticket responses include `reporter` only for visible identities, and Slack details, summaries, and reporter-authored events use that identity.
