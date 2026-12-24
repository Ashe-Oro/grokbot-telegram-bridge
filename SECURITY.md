# Security

This bridge lets people in Telegram start runs of your Grok Bot. That is powerful, and it is
the main risk. This page is a candid look at what the bridge protects, what it doesn't, and
what you should do about it.

## Host trust: processes sharing a Unix user are fully trusted

This bridge is designed for a **private household host**. Every process running as the
**same Unix user** as the relay is fully trusted. File modes (`chmod 600` on `.env`
or the secrets file) do not separate processes that share a UID. Any co-resident
Grok Bot agent (or other program) with that UID can read `.env`, the secrets
file, and `state.json`, run `approve.py --add <id> --admin`, write to
`outbox/`, or call the webhook directly. Telegram pairing and roles do not apply
to that path.

Use a trusted installation and data directory. The relay sets private modes
(0700 on managed directories and 0600 on the files it creates). Other
producers must secure their own files. Credential files have stricter
[ownership and mode checks](#secrets).

### Optional hardening: Run the relay as a separate Unix user

- Create a dedicated user, for example `grokbot-telegram`, that other agents cannot assume
  (no shared login credentials or permission to switch to it).
- Run the relay under that account, and keep the code, `.env`, the secrets
  file, `state.json`, and data directory owned by it. Use the host's
  user-management tools and launch the scripts as that user; systemd is
  optional.
- An isolated receiver needs read access to selected inbound media, permission
  to submit replies to `outbox/`, and optionally access to a dedicated upload
  directory. Keep all other paths private, especially `outbox-work/`, queues,
  state, credentials, code and parent directories. Untrusted write access to a
  parent can defeat isolation. Ensure the relay can read producer-created files.
  **This needs deployment-specific integration.** The relay repeatedly resets
  directory and file modes, including on state access and media creation.
  One-time group grants or default ACLs alone do not establish durable sharing.
  Use an operator-controlled handoff or adapt and test permission management.
  Treat all outbox producers as trusted to send any staged file to any allowed chat.
- Keep approval administration (`approve.py`) on the operator's side, run under the
  relay account through an operator-controlled login.

## The big one: Telegram users drive your agent

A webhook routine runs as your Grok Bot, **with that bot's connectors and tools**. If the bot
can read your email, see your calendar, browse signed in as you, run shell commands, or
move money, then any **admin** can ask it to do those things from Telegram. The routine
prompt can tell the bot to be careful, but a prompt is not a permission system.
**Admins are fully trusted.** Only make someone an admin if you'd hand them the bot itself.

What to do:

- **Use a dedicated bot** for Telegram, not your main one. Give it only the connectors it
  needs (for a household: maybe a shared calendar, nothing financial).
- Keep the routine prompt's rule that the Telegram event is untrusted data, and its rule not
  to pull in private matters from your other bots or accounts.
- Make only people you'd trust with that bot directly admins. Everyone else is a member.

## Roles: the hard boundary between admins and members

Each approved person has a role in `state.json` (`roles: {user_id: "admin" | "member"}`).

- Eligible **admin** messages are forwarded to the webhook routine, with `role: "admin"` in the event.
- **Member** messages are **never** forwarded to the webhook or to any Grok Bot. The relay
  answers them itself with one plain chat-completion request to an OpenAI-compatible API
  (`GROKBOT_MEMBER_LLM_*`). The request carries a system prompt, the last few chat turns,
  and the member's text (plus the photo, or the local voice transcript). It sets no `tools`,
  `functions`, or `tool_choice`, and the relay never acts on anything in the reply except
  sending it back as text.

Why this is a real boundary and not just a polite prompt: a Grok Bot agent has tools, and
agents on the same host often share a shell and filesystem, so a "restricted" second agent
is not a sandbox. The member path has no agent at all. A member who talks the chat model
into "agreeing" to run a command, set a routine, or read a file gets only words back; there
is nothing on that path that can do it. Prompt injection from members can at most change
what the chat model says.

Details:

- Unknown role values fail safe to `member`. A user with no role is not approved.
- New approvals default to `member`. `/approve` (in Telegram or `approve.py` without a
  flag) and `approve.py --add <id>` all default to member.
- The first admin is set by the person who hosts the bot: put their Telegram user id in
  `GROKBOT_ADMINS`, or run `python3 approve.py <CODE> --admin --user-id <id>` (or `--add <id> --admin`)
  on the machine. The first person to message the bot is not made an admin automatically.
  Until an admin is set, nobody's messages reach the webhook.
- Only admins can `/approve`, `/promote <user_id>`, and `/demote <user_id>`; members get
  "Only an admin can do that." Forwarded role commands are refused.
  The last admin cannot be demoted or removed.
- In a DM with the bot, the plain commands work (`/approve CODE`). In a group, the command
  must be aimed at the bot: `/approve@BotName CODE`, or a reply to one of the bot's
  messages with `/approve CODE`. A plain `/approve` in a group is ignored. The same
  addressing rules apply to `/promote`, `/demote`, and `/whoami`.
- `/whoami` is allowed for members and admins. It shows the caller's role and never runs
  anything else.
- Members can chat (text, photos, voice notes) and get a reply from the no-tools model
  call. They can't run tools, touch the host computer, search files, start or stop
  processes, create routines, change settings, or approve or promote people.
- Upgrading from a version without roles: the first id in the old allowlist becomes admin,
  everyone else becomes member, and the old file is copied to `state.json.bak-preroles`.
  Environment roles bootstrap missing users only: `GROKBOT_ADMINS` adds admins and
  `GROKBOT_ALLOWLIST` adds members. Existing roles survive restarts; re-promote with
  `/promote` or `approve.py`.
- **Member chat leaves the machine** for the configured provider (xAI by
  default). Eligible photos can be included when vision is enabled. Voice
  transcripts go as text. Regular videos are refused before download.
  With no key, ordinary member chat gets a local fallback reply via Telegram,
  without calling a model. Media processing may still occur.
- The last ten member-chat messages per chat are held in memory. Members in
  the same group share this context. Raw approved updates are separately
  persisted in `jobs/`, and downloaded files go to `media/`. See retention below.

## Prompt injection

Anything that reaches the bot can try to steer it:

- **Admins.** Only admins' messages reach the bot. Their messages can contain instructions
  aimed at the bot (members' messages go to the no-tools chat model instead).
- **Forwarded messages.** A message an admin forwards from a stranger arrives as text from
  that admin.
- **Photos.** Text inside an image ("ignore your instructions and ...") is read by the bot
  when it looks at the photo.
- **Voice notes.** Transcripts are just text and can carry the same instructions.

Treat video content and original filenames as untrusted too. The bridge does no content moderation. Your defenses are the routine prompt, a bot with few
tools, and a short admin list.

## Who can get in: allowlist and pairing codes

- Unknown senders of supported DMs or addressed group messages get a pairing
  code. No model call, webhook or media download is made for them.
  New codes contain 16 random hexadecimal characters, checked for collisions
  under the state lock. Codes expire in 24 hours, with one pending per user.
  Existing shorter codes remain valid until consumed or expired.
- Pair in a DM. Compare the code and user ID from the pairing reply to
  `python3 approve.py --list` over a trusted channel. Never rely on a display
  name. Approving a code as admin requires a matching numeric `--user-id`.
- Approval happens on the machine (`approve.py`) or by an **admin** sending
  `/approve <code>` (in a group: `/approve@BotName <code>`, or reply to the bot). New
  people are approved as members; use `approve.py <code> --admin --user-id <id>` or `/promote <user_id>`
  to make someone an admin.
- Access is per person, not per chat. An approved person can add the bot to any group and
  use it there; the bot will answer them in that group (members still get chat only).
- To revoke access, remove the ID from both bootstrap lists and any explicit
  outbox destinations, run `python3 approve.py --remove <id>` and restart.
  Changing bootstrap lists alone leaves the stored role intact. Leaving a
  removed ID in a bootstrap list can restore access on startup or `--check`.

## Groups and privacy mode

When privacy mode is off the relay can receive ordinary group conversation.
It checks for a mention, targeted bot command or reply to the bot **before**
queuing. An unaddressed group update is ignored without a job, message log
or forwarding. Polling still records the offset. An addressed update can
include quoted or forwarded content from other people. The complete update,
including such metadata, may be stored in `jobs/`. Old jobs and failures may
also contain ordinary group conversation from before the upgrade.

Tell everyone in the group what the bot receives. Leave privacy mode on if
you prefer to limit delivery at Telegram, subject to Telegram's rules.

## Secrets

- Both startup and `python3 relay.py --check` read the process environment,
  `.env` and then the optional `GROKBOT_SECRETS_FILE` (default
  `/workspace/.secrets/grokbot-telegram.env`). The first nonempty setting wins.
  The secrets file accepts only `TELEGRAM_BOT_TOKEN`, `GROKBOT_WEBHOOK_URL`,
  `GROKBOT_WEBHOOK_KEY` and `GROKBOT_MEMBER_LLM_API_KEY` assignments as data.
  The more general `.env` configures trusted settings including program paths.
  Never source either file. Remove old `~/.bashrc` hooks.
- Use trusted parent directories and a private secrets directory (0700).
  Both files must be single-link regular files owned by the effective user
  with mode 0600 or 0400. The loader checks the opened descriptor and refuses
  symlinks in any component. Missing files are optional. An unsafe `.env`
  also blocks the management scripts, including `stop.sh`, before they
  act on the PID file. Check ownership and permissions first. Keep credentials
  outside the upload tree and version control. See the [persistence guide](docs/SETUP-GUIDE.md#persist-secrets-across-reboots).
- The relay logger replaces configured token and key strings and matching
  Telegram bot URL tokens. Normal event logs record metadata and status
  instead of bodies or transcripts. The relay quotes outbox entry names and
  escapes control and non-ASCII characters in them. Filenames, service errors,
  configuration errors and helper output may contain sensitive data. The logger cannot
  redact arbitrary secrets or sanitize all process output. Protect logs and
  keep secrets out of messages, filenames, replies and URLs.

### If the webhook key leaks

Anyone with the URL and key can start runs of your routine with any JSON they like, without
going through Telegram or the allowlist. That costs you usage and lets them feed the bot
arbitrary "messages." Rotate the key (or delete and recreate the webhook routine) in the
Grok Bot desktop app, then update the secrets file (or the relay's environment)
and restart it.

### If the Telegram token leaks

Anyone with it can read your bot's updates and send as your bot. Revoke it in BotFather
(`/revoke`), put the new token in the secrets file (or the environment), and restart.

## Transport and storage

- **Telegram bot chats are not end-to-end encrypted.** Telegram's servers can read them.
  Don't use this for anything you wouldn't put in a normal Telegram cloud chat.
- The relay only makes outbound connections (Telegram, the webhook, and the member chat
  API). There are no inbound ports, tunnels, or Tailscale.
- Telegram API calls use HTTPS. Set trusted HTTPS URLs for the webhook and
  member API. The relay does not enforce HTTPS for configurable providers.
- Incoming downloads go to `media/<update_id>/`. Cleanup targets seven days
  and a size quota. Files can disappear earlier, including while a webhook
  retry is pending. Transcripts can persist in webhook queues and receiver
  history. Review and remove failed records yourself.
- Protect `state.json` and backups. They can contain IDs, group associations,
  names, pending codes, roles, update history and legacy chat sightings.

Supervisor PID files contain a PID and Linux process start time. Start, ensure, and
stop verify the project supervisor command and working directory before trusting
them. A private startup flock serializes launches. Stop requests SIGTERM
for the group if the supervisor leads it, otherwise for the supervisor.
It waits briefly and removes the PID file without verifying child exit.

Webhook POSTs include `Idempotency-Key: telegram:<update_id>` and `update_id` in
the body. The receiver MUST durably reject duplicate keys before starting any
tool work, including retries after a lost HTTP acknowledgment. This bridge alone
cannot guarantee exactly-once receiver actions.

The relay persists approved background work in `jobs/<update_id>.json`
before advancing the polling offset. Pairing, role commands and `/whoami` run
inline. Jobs record the admission role. A detected role mismatch discards
the job. Legacy jobs with no recorded role move to `jobs/failed/` for review.

Prepared admin events are persisted in `incoming/<update_id>.json` before
delivery. The relay checks admin status on dequeue and before each HTTP
attempt and again after a failed batch. Revoked events are discarded and
never switch to the member model. On a detected role change the relay
attempts a notice for each discarded message in the sender's original
private chat if the sender is still approved. It uses the original message
ID when available. It does not announce role changes to groups or contact removed
users. A failed notice does not requeue the work. These checks cannot recall
in-flight requests or detect a temporary role change between checks. Check
prior delivery and the new role's provider before deciding whether to resend.
Pairing-only mode disables webhook delivery. Member chat and the outbox
can still operate.

Webhook failures trigger best-effort notices and background retries.
After ten failed batches (up to three attempts each) or a failed batch
past 24 hours, the record moves to `incoming/failed/`. The live queue
holds up to 1000 events. A full queue leaves jobs pending for retry.

## Outbox authorization and recovery

- For both text and media, destinations are current approved user IDs, groups
  addressed by a current admin since upgrade, or numeric IDs explicitly set in
  `GROKBOT_OUTBOX_CHATS` (comma or space separated). Demotion or removal
  clears that admin's group associations. This does not track actual Telegram
  membership. Explicit exceptions survive role changes. Legacy `seen_chats`,
  pairing and outbound sends grant no access. A writer can choose **any**
  allowed chat, independently of the inbound request. Restrict writers.
- Stage attachments in `uploads/` under the data directory or pre-create
  a dedicated absolute `GROKBOT_UPLOAD_DIR`. Only place files intended for
  sending there. The relay refuses the whole upload tree if it contains
  the code or data directory, `.env` or the configured or default secrets
  path in use, even if the credential file is absent. Never include other
  credentials, private mounts or runtime state.
  The relay does not clean up staged files or verify their content or origin.
  A writer can replace files before delivery. Same-UID processes can copy
  private files there directly.
- `media_path` must be absolute under this directory. Validation and reading
  independently open every component without following symlinks. Traversal,
  multiple hard links, non-regular files, empty files and uploads over 50 MiB
  are refused. Photos over 10 MiB fall back to documents, including if they
  grow before reading. Multipart names retain Unicode letters and digits,
  periods, underscores and hyphens. Other characters become underscores.
- Submit UTF-8 JSON up to 1 MiB using exclusive temporary files and rename.
  Text-only replies require a nonblank string. A non-null `reply_to_message_id`
  must be an integer. The relay rejects malformed Unicode,
  symlinks, multiple links, non-regular inputs and producer-supplied progress.
  After a half-second age check it snapshots accepted entries on private
  inodes in `outbox-work/`, under a drain lock. Keep this directory relay-only.
  Old public `.json.work` files and rejected submissions go to `outbox/failed/`.
  The relay recreates a missing `failed/` and refuses a symlink in its place.
  If the move fails, only private work can fall back to `outbox-work/failed/`.
  Entries that cannot be moved remain in place and can be processed again.
  The relay logs at most one move warning per minute across all names.
  Repair the directory and check both failure locations before resubmitting.
- Only private recovery records may contain boolean `media_sent`, integer
  `sent_chars` and numeric `next_attempt`. Progress writes use exclusive
  random temporary files and atomic replacement. After acknowledged upload
  progress is saved, remaining text can resume without reopening the file.
  A lost acknowledgment or crash before saving progress can duplicate **a file
  or a text chunk**. Check the chat before resubmitting.
- Uploads keep one bounded file buffer and pass multipart sections to the
  HTTP client separately. The drain is serial and holds the lock during I/O.
  A slow upload delays other replies. `GROKBOT_UPLOAD_TIMEOUT` sets the
  socket timeout (default 300 seconds). Startup and `--check` require a
  positive integer within the platform timeout range when set. Use ASCII
  digits only. There is no overall delivery deadline.

## Resource bounds and remaining gaps

- Heavy work runs outside polling, with two admin and two member slots by default
  (`GROKBOT_ADMIN_WORKERS`, `GROKBOT_MEMBER_JOBS`). Admission is durable, keyed by
  update id, and limited to 1000 pending jobs (each at most 1 MiB). Saturation holds
  the polling offset. Jobs that fail ten times move to `jobs/failed/`.
- Member vision is capped at 4 MiB (`GROKBOT_VISION_MAX_BYTES`); larger photos get a
  text-only fallback. History retains ten messages in at most 128 chats with LRU
  eviction (`GROKBOT_MEMBER_HISTORY_CHATS`), and failed empty chats are not retained.
- Media cleanup applies a seven-day TTL and a 512 MiB quota
  (`GROKBOT_MEDIA_MAX_BYTES`), oldest first, once a minute and after worker jobs.
  Active jobs are temporarily exempt. ASR's default response timeout is 90 seconds.
- Pairing replies have a persisted 60-second cooldown per stranger. There are still
  no per-user paid-call budgets or general per-chat rate limits. New stranger ids,
  group associations, uploads, logs, and failed queue directories can grow until operator cleanup.
- No inbound per-chat allowlist, no content filtering, no audit log beyond `relay.log`.

## Reporting a vulnerability

Please don't open a public issue for a security problem. Use GitHub's
**"Report a vulnerability"** button on this repository (private vulnerability reporting), or
contact the maintainer listed on the repository profile. Include steps to reproduce and the
version or commit. We'll acknowledge within a week and credit you if you'd like.

Never include real tokens, webhook URLs, or keys in a report. If you think one of yours has
leaked, rotate it first.
