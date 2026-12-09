# GTOP library announcements — controlled rollout

This private branch adds one channel announcer to current main `bf7f98e42565c4d6d4daa43ec1c2ba7f95f4ebc2`.
The December 9 hosting check passed (396 five-minute samples, peak 66.5%, no restarts/error logs). The public six-lesson manifest was deployed and parsed with zero eligible announcements.
This setup release keeps announcements disabled. The explicitly approved one-shot setup may create only #gtop-library under the existing unique Education category, using the existing configured member role and bot; it never changes existing channel permissions or posts messages. It verifies effective access and 13 silent baseline receipts, then logs the exact reviewed destination. Activation is a separate reviewed step.

## Verified activation — December 9

Setup release 9c8562138c461d1bcf6638fe5d179fb1a9f92b48 returned ready at 14:41:21 UTC.
Channel 1580232885867122688 is pinned with GBOP Access role 1551154588701163610
and bot 1551141393538359376. Effective member View/History and bot View/Send passed.
All 13 PostgreSQL baseline receipts were read back; zero messages were posted.
This activation revision disables one-time setup and requires the existing env gate
GBOP_LIBRARY_ANNOUNCEMENTS=1. Startup verifies access even with no new lessons and logs
one compact first-poll receipt. No member-facing smoke-test post is allowed.

## Destination

- G.T.O.P guild: `1266909944901533766`, verified in the signed-in Discord UI.
- Intended channel: **#gtop-library**, explicitly superseding the earlier #playbook destination.
- No gtop-library channel appeared in the inspected complete channel list. Check duplicates again before creation.
- The existing playbook channel (`1536193260874375390`) is a permission reference only, never a send fallback.
  Its Permissions page said it is synced with Education and showed everyone View Channel Allow,
  while also warning that everyone cannot view the server. That is not sufficient to assert effective member access.
- Resolve/create the requested channel only after the live staging gate is cleared. Verify the existing configured
  member role and GBOP bot identity against actual permissions. Record exact IDs and the reviewed
  `access_fingerprint(roles, channel)` in `library_destination.json`. Do not grant roles or widen access as a test.
- The runtime checks unique name + exact channel ID + exact guild + normal text channel type, frozen access
  fingerprint, member-role View/History and bot View/Send. Any mismatch stops delivery. It never changes permissions.

## Publication feed

Only collection `appgprj_6b15c61f3fd4819185eff59f8ae38870` is accepted:
`https://gtop-shareable-lessons.valid-pear-8499.chatgpt.site/announcements.json`.
Sites currently exposes no publish-event subscription in the available tools. The endpoint is live as application/json (December 9 deployment appgdep_6b1953c754d081918da45f9180cc72a6); all six current records are baseline-only and produce no announcements.

The approved Site publisher must include `docs/library-announcements/announcements.seed.json` as
`announcements.json` in the next separately permitted
library publication. This is a release manifest, not a scrape of page text, title, list ordering or media files.
Its six existing keys are permanent: `crt`, `model-1`, `breaker`, `v7-part-1`, `v7-part-2`, `timed-ranges`.
`library_seed.json` is an immutable deployment baseline. Do not regenerate it on each startup or new lesson.

For each genuinely new lesson:

1. Assign a permanent lowercase lesson ID once. Retain it through edits, moves in the catalog and republishes.
2. Obtain the owner's lesson/audience/URL approval; publish that standalone lesson through Sites and await a
   successful deployment. Verify anonymous playback/seek/audio and intended framing. A 200 alone is not playback QA.
3. Normalize the real approval and successful deployment/QA receipts into the inputs below; never fabricate
   approvals or mark a draft/failed deployment as succeeded. This helper validates the contract, not the provenance
   of an operator-created receipt. Only the authorized library publisher may update this trusted manifest.
4. Run the local helper, review the output and include it with the library update. Do not republish any other Site.
5. After the library publication is verified, the already enabled GBOP poller discovers it within five minutes.
   If the manifest is not published, the new video alone will **not** trigger an announcement.

```sh
python -m gbop_voice_web.library_publication \
  --manifest announcements.json --lesson new-lesson.json \
  --approval approval.json --publication publication.json \
  --output announcements-reviewed.json
```

The lesson input has `lesson_id`, `title` (<=180 chars), `takeaway` (<=400 chars), and the exact standalone `url`.
The approval input has `approved: true`, `library_id`, `lesson_id`, `url`, opaque `receipt_id`, and timezone-bearing
`approved_at`. Do not put private messages, credentials or account records into this public artifact.
The publication input has `status: succeeded`, `url`, `audience: public`, `deployment_id` from the native Sites
receipt, `published_at`, `verified_at`, `anonymous_player_verified: true` and `playback_qa_passed: true`.
The helper writes a new review file exclusively; it does not deploy, overwrite inputs or post.

## Delivery and operational limits

Both `GBOP_LIBRARY_ANNOUNCEMENTS=1` **and** a reviewed enabled destination file are required. As shipped,
the function called from `bot.on_ready` returns without a task, network work or DB writes.
When enabled it runs in the existing process at 300-second intervals, capped at 90 seconds per poll.
No new AI call, paid worker, webhook, scheduler service or external credentials are needed.

Only `approved: true`, `publication_status: succeeded`, `audience: public` records with valid receipts,
ordered dates and an anonymous standalone player page can be claimed. Drafts and withdrawn rows are skipped.
The old owner-only library is forbidden. Manifest fetches use a fixed origin, no auth/redirects, a 128 KiB limit
and at most 200 catalog entries; larger catalogs need an explicit manifest-version update, never silent truncation.

The exact six baseline lessons are seeded transactionally in existing backend-only `gbop_watch_runtime` rows
under `library_publication_v1:`. There is no runtime DDL, new data API grant or change to the market watcher lease.
The live setup verified PostgreSQL seed writes and readback on December 9. Concurrent-send and failure-path guarantees were tested offline; no synthetic message was sent to members.

A durable pending claim is committed before one single-attempt REST POST to the exact channel. Identity and
URL reservations prevent repeated polls, concurrent workers, title edits, reordering, republishing, renaming a
published URL to a new ID, and process restarts from duplicating sends. Discord nonce is extra short-term defense,
not the durable dedup mechanism. Allowed mentions is empty; embeds are suppressed; no DMs/crosspost/pings.

This guarantees no automatic re-send of an uncertain attempt; it cannot guarantee delivery through a network
failure. `pending`, `uncertain`, `blocked` and `rate_limited` are held, not deleted/retried. An operator must reconcile
the exact bot/channel/nonce/content against Discord before any separately reviewed retry. Never clear receipts to
force delivery. HTTP 429 and temporary errors currently require reconciliation too, to prioritize no duplicates.
Do not claim exactly-once delivery after a lost response. A changed destination/seed stops at bootstrap for review.

## Private QA and remaining enablement gates

Run `python -m unittest discover -s tests -p test_library_announcements.py -v` on Python 3.12.
Tests exercise the real publisher CLI, fixed-origin HTTP reader, poller, transaction SQL, single-attempt Discord
transport and runtime wrapper with synthetic data only. Existing readiness-announcement regressions stay separate.

Before live enablement, finish channel/role/bot verification, publish the approved manifest through the Site
workflow after the hosting hold, and explicitly release/deploy this reviewed GBOP revision outside the hold.
Verify PostgreSQL receipts with the six-row silent seed and no POST, then enable future announcements.
No synthetic or existing-lesson announcement may be sent to the member channel for testing.

References used for the adapter:
[Discord create message](https://docs.discord.com/developers/resources/message#create-message),
[Discord permission precedence](https://docs.discord.com/developers/topics/permissions),
[Supabase backend connection](https://supabase.com/docs/guides/database/connecting-to-postgres).

## One-time setup recovery

`library_setup.json` is enabled only for the owner-approved channel setup release. `library_channel_setup` uses the existing bot connection, validates the exact guild and configured member role, and requires Manage Channels before any creation. New channel access denies everyone View, allows the existing member role View/History and GBOP View/Send/History; no roles, credentials, existing channel grants or book permissions change. An existing matching channel is checked without editing it. A durable creation claim prevents duplicate retries after uncertain responses. Ready setup reruns verify the pinned destination; drift stops rather than repairing access. Setup never calls a message endpoint or enables the poller. Disable setup in the activation revision after reviewing the live receipt.
