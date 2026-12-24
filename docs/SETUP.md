# Setup guide

This is the full setup and operations guide for the [Grok Bot Telegram bridge](../README.md). Start with the README if you just want the short version. The fastest path is to paste the short prompt in [SETUP-PROMPT.md](../SETUP-PROMPT.md) (also at the top of the README) into your existing Grok Bot; that bot creates a dedicated setup bot, and the new bot walks the human through [SETUP-GUIDE.md](SETUP-GUIDE.md) one step at a time. No GitHub account is needed.

A small relay that puts a [Grok Bot](https://cursor.com/help/grok-bot) in Telegram. People
you approve can message the bot in a DM or @mention it in a group, send photos, videos,
and voice notes, and get answers back in the same chat.

**Where it runs.** The bridge is meant to run on your Grok Bot's own always-on Linux
computer. Ask your Grok Bot to set it up and start it there. Nothing needs to run on your
laptop or phone, and you don't host this on Vercel, Cloudflare, a VPS, or similar. The
relay only makes outbound connections (it long-polls Telegram and POSTs to your bot's
webhook), so there are no inbound ports, tunnels, or Tailscale.

The relay and configuration loader use the standard library, with an optional local speech-to-text
helper for voice notes. There is no database.

> **Status:** early and small. It works well for one household, but it has not been hardened
> for public bots. Read [SECURITY.md](../SECURITY.md) before you connect it to a bot that has
> access to your email, money, or work.

## Why this exists

Grok Bot has no built-in Telegram channel. Families and small teams that used agents like
Hermes Agent or OpenClaw in a shared Telegram group liked how it worked: everyone talks to
the same assistant in the place they already chat. We wanted the same thing for Grok Bot.

Grok Bot routines can be started by a webhook. So a tiny bridge can:

1. read new messages from Telegram,
2. POST eligible admin messages to a webhook routine on your Grok Bot, and
3. send whatever the bot writes back into Telegram.

That is all this project is. We wrote it from scratch, small enough to read in one sitting,
instead of forking a larger agent framework.

## How it works

```mermaid
sequenceDiagram
    autonumber
    participant U as Telegram user / group
    participant T as Telegram Bot API
    participant R as relay.py (your Grok Bot's computer)
    participant G as Grok Bot webhook routine
    participant O as outbox/ (shared filesystem)

    R->>T: getUpdates (long poll, 25s)
    U->>T: admin text, photo, regular video or voice note
    T-->>R: update
    Note over R: allowlist and role check, group mention check,<br/>download media, transcribe voice<br/>(members are answered by the relay's no-tools chat call instead)
    R->>G: POST event JSON<br/>Authorization: Bearer <webhook key>
    G-->>R: 200 (accepted)
    Note over G: the bot reads the event, opens media_path,<br/>and decides what to say
    G->>O: create a unique temp file, rename to <update_id>.json
    R->>O: claim into private outbox-work/
    R->>T: sendMessage or sendPhoto, sendVideo, sendDocument, sendAudio
    T-->>U: reply
    Note over R: remove private work record on success
```

- **Inbound:** `relay.py` long-polls Telegram's `getUpdates`. Nothing connects in to your
  machine.
- **Forwarding:** eligible **admin** messages go to the webhook, with retries on failure. Members' messages are never forwarded; see
  [Roles](#roles-admins-and-members). A 200 confirms an HTTP response, not the outcome of tool work. The reply comes later.
- **Outbound:** the bot writes a small JSON file into `outbox/`. The relay sends it with
  `sendMessage`, or with `sendPhoto`, `sendVideo`, `sendDocument`, or `sendAudio` when the
  reply attaches a staged file. Only the reply record is deleted. That is why the bridge and the bot must
  share a filesystem (see [Limitations](#limitations)).
- **Typing:** as soon as a message is accepted, the relay starts Telegram's "typing..."
  indicator and refreshes it every 4 seconds until the outbox reply is sent or
  rejected, forwarding fails, or `GROKBOT_TYPING_MAX` seconds have passed
  (default 180).

## Quickstart

The usual path is to ask your Grok Bot to run the steps below on its own always-on
Linux computer. You need Python 3.10+ on that machine, and `ffmpeg` if you want voice
notes. The bot and the relay share the same filesystem, which is why they live together.
Nothing needs to run on your laptop or phone.

### 1. Create the Telegram bot

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot`, and follow the
   prompts. Copy the token. Treat it like a password.
2. For groups, send `/setprivacy` to BotFather, **pick the right bot**, and choose
   **Disable**. Otherwise Telegram may not deliver group messages to the bot.
3. **Remove the bot from the group and add it again.** Telegram applies the privacy change
   only when the bot rejoins. (Making the bot a group admin also works.)

The relay still answers only messages that @mention it or reply to it; privacy mode just
controls what Telegram delivers.

### 2. Create the webhook routine on your Grok Bot

1. On the Grok Bot that should answer, create a routine with a **webhook** trigger. Use the
   prompt in [examples/routine-prompt.md](../examples/routine-prompt.md) as a starting point.
   You can ask the bot to create it for you.
2. Get the webhook URL and key from the **Grok Bot desktop app**: open the bot, then
   **Details → Routines →** your routine, then the **Webhook** section ("POST to", "key", and
   the header). The mobile app shows the routine's instructions but not the URL or key, so
   do this step on a computer.

### 3. Configure

No GitHub account or credentials are needed. Prefer the public zip; an
anonymous `git clone` of the HTTPS URL is also fine. Do not use SSH or a
GitHub token.

```bash
curl -fsSL -o /tmp/grokbot-telegram-bridge.zip \
  https://github.com/Ashe-Oro/grokbot-telegram-bridge/archive/refs/heads/main.zip
unzip -q /tmp/grokbot-telegram-bridge.zip
mv grokbot-telegram-bridge-main grokbot-telegram-bridge
cd grokbot-telegram-bridge
# Or: git clone https://github.com/Ashe-Oro/grokbot-telegram-bridge.git
#      cd grokbot-telegram-bridge
cp .env.example .env
chmod 600 .env
# edit .env: TELEGRAM_BOT_TOKEN, GROKBOT_WEBHOOK_URL, GROKBOT_WEBHOOK_KEY
```

All settings are environment variables. `.env` is a convenience; nonempty environment values
win over it. See [.env.example](../.env.example) for the full list:

| Variable | Required | Purpose |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | BotFather token |
| `GROKBOT_WEBHOOK_URL` | to forward | The routine's webhook URL |
| `GROKBOT_WEBHOOK_KEY` | to forward | Sent as `Authorization: Bearer <key>` |
| `GROKBOT_ADMINS` | first admin | Bootstrap new admin user ids (comma separated); existing roles are never changed. The host puts their own id here to become the first admin |
| `GROKBOT_ALLOWLIST` | no | Telegram user ids added as members from the start (comma separated) |
| `GROKBOT_MEMBER_LLM_API_KEY` | for members | API key for the members' chat model. Unset: members get "I'm only set up to chat with admins right now." |
| `GROKBOT_MEMBER_LLM_BASE_URL` | no | OpenAI-compatible base URL (default `https://api.x.ai/v1`) |
| `GROKBOT_MEMBER_LLM_MODEL` | no | Chat model (default `grok-4.3`, text and image input) |
| `GROKBOT_MEMBER_LLM_TIMEOUT` | no | Seconds per member reply (default 60) |
| `GROKBOT_MEMBER_LLM_VISION` | no | `1` (default) sends member photos (JPEG/PNG) to the model; `0` sends only the caption |
| `GROKBOT_BOT_NAME` | no | Name in the "isn't connected yet" reply and the members' chat persona |
| `GROKBOT_DATA_DIR` | no | Where state, outbox, media, and logs live (default: this folder) |
| `GROKBOT_ASR_PYTHON` | no | Python in the faster-whisper venv (default `./.venv-asr/bin/python`) |
| `GROKBOT_ASR_MODEL` | no | `base.en` (default) or e.g. `small` for multilingual |
| `GROKBOT_ASR_TIMEOUT` | no | Seconds per transcription (default 90) |
| `GROKBOT_TYPING_MAX` | no | Seconds to keep refreshing Telegram's "typing..." while a reply is pending (default 180) |
| `GROKBOT_SECRETS_FILE` | no | Absolute path of an optional credentials file (default `/workspace/.secrets/grokbot-telegram.env`) |
| `GROKBOT_OUTBOX_CHATS` | no | Additional numeric destinations, separated by commas or spaces |
| `GROKBOT_UPLOAD_DIR` | no | Dedicated absolute upload directory, defaults to `uploads/` under the data directory |
| `GROKBOT_UPLOAD_TIMEOUT` | no | Positive integer socket timeout in seconds per upload, default 300 |

Both `--check` and the relay read saved credentials after the environment and
`.env`. Nonempty earlier values win. The loader rejects insecure files.
Use regular files owned by the relay user, mode 0600 or 0400, without symlinks
or hard links. An unsafe `.env` also blocks `stop.sh`. Never source these
files. For syntax, safe rotation and reboot
persistence see [the walkthrough](SETUP-GUIDE.md#persist-secrets-across-reboots).
See [upgrade steps](../README.md#upgrading) before updating an existing installation.

Both startup and `--check` validate the upload timeout before contacting
Telegram. Use only ASCII digits, for example `300`. The `.env` reader trims
spaces around unquoted values even when the line starts with `export`.
Spaces inside quotes in `.env` or in a value supplied through the process
environment are invalid. Signs, underscores and suffixes are also invalid.

### 4. (Optional) Voice notes

```bash
sudo apt install ffmpeg          # or your distro's equivalent
python3 -m venv .venv-asr
.venv-asr/bin/pip install -r requirements-asr.txt
```

The relay itself never needs pip. See [Photos and voice notes](#photos-and-voice-notes).

### 5. Start

```bash
python3 relay.py --check     # calls getMe; prints the bot's id, username, and privacy setting
./start.sh                   # starts the watchdog in the background; refuses to start without the webhook URL and key
./start.sh --pairing-only    # disables webhook delivery even when URL/key are configured
./ensure.sh                  # start only if not already running (for cron or a keep-alive routine)
./stop.sh
tail -f relay.log            # or $GROKBOT_DATA_DIR/relay.log if you set a data dir
```

Pairing-only mode exports `GROKBOT_PAIRING_ONLY=1` and persists a private data-dir
marker for `ensure.sh` restarts. Run `stop.sh`, then `start.sh` without the flag
(and unset `GROKBOT_PAIRING_ONLY`) to clear it and enable forwarding.

### 6. Pair people

Message the bot from Telegram. If you are not on the allowlist, it replies:

> This bot is private. To request access, ask the owner to approve pairing code: 0123456789ABCDEF (user_id=123456789)

Approve on the machine. For admin pairing, first run `python3 approve.py --list`
and verify the code and numeric user ID against the pairing DM. Choose one role.

```bash
python3 approve.py 0123456789ABCDEF                 # approve as member (the default)
python3 approve.py 0123456789ABCDEF --admin --user-id 123456789  # admin, verified ID required
python3 approve.py --list                 # users with roles, and pending codes
python3 approve.py --add <id> [--admin]   # add a numeric Telegram user id directly
python3 approve.py --role <id> admin      # change a role (admin|member)
python3 approve.py --remove <id>
```

Or, as an admin, approve from Telegram. Commands go to the bridge itself, not to the
Grok Bot:

- **In a DM** with the bot: `/approve 0123456789ABCDEF`
- **In a group:** `/approve@YourBot 0123456789ABCDEF`, or reply to one of the bot's messages with
  `/approve 0123456789ABCDEF`. A plain `/approve 0123456789ABCDEF` in a group (not addressed to the bot) is
  ignored, because the bridge only answers group messages aimed at the bot.

`/approve` always adds the person as a member. Then `/promote <user_id>` or
`/demote <user_id>` if needed. The same addressing rules apply to those commands and to
`/whoami`. Members who try `/approve`, `/promote`, or `/demote` get "Only an admin can
do that." Codes expire after 24 hours. `/whoami` replies with your user id, the chat id,
and your role, which is handy for `GROKBOT_ADMINS` and for proactive messages. Approving
in a DM keeps the pairing code out of the group if you'd rather.

The person who hosts the bot sets the first admin. Put your own Telegram user id in
`GROKBOT_ADMINS` before starting, or start the bridge, message it, and approve your own
code with `python3 approve.py <CODE> --admin --user-id <id>`. The first person to message the bot is
**not** made an admin automatically. Until an admin is set, nobody's messages reach the
webhook.

### Roles: admins and members

| | Admin | Member (the default) |
|---|---|---|
| Chat (text, photos, voice notes) and get a reply | yes, via the Grok Bot webhook routine (full agent) | yes, via a plain no-tools chat-completion call made by the relay |
| Tools, connectors, the host computer, files, processes, routines, settings | whatever the bot has | **none** — members can't run tools, search files, start or stop processes, create routines, or change settings |
| Photos | local path in the event | eligible JPEG/PNG sent when vision is enabled |
| Regular videos | saved as documents for the webhook | refused before download |
| Voice notes | transcribed locally; transcript in the event | transcribed locally; transcript sent as text |
| `/approve`, `/promote`, `/demote` | yes | "Only an admin can do that." |
| `/whoami` | yes | yes |

New approvals default to member. The first admin is set by the person who hosts the bot
(see above), not by the first person who messages it.

The relay routes member chat to the no-tools model, never directly to the webhook. The
member chat model gets a system prompt saying it can only chat, a rolling context of the
last 10 messages in that chat (in-memory history shared across members), and the new message prefixed with the
sender's first name. It is told to say kindly that it can't take actions and to suggest
asking an admin. Member messages are sent to the chat model's provider. The relay keeps
showing "typing..." while the member reply is generated, and a timeout or API error gets a
polite "try again" reply. Group rules are the same for both roles.

## The receiving bot's routine

The bot's routine prompt does the real work. The full example, with the event fields and the
outbox contract, is in [examples/routine-prompt.md](../examples/routine-prompt.md). The short
version:

**Event fields** (POST body): `source`, `update_id`, `chat_id`, `chat_type`, `chat_title`,
`message_id`, `user_id`, `username`, `first_name`, `date`, `kind` (`text` / `photo` /
`document` / `voice`), `text`, `reply_file`, `media_path`, `transcript`, `role` (always `admin`; members
never reach the webhook), and for media `media_mime`,
`media_size`, plus `file_name` for videos, and `media_duration`, `voice_source`, `transcript_error` for voice.

**Reply contract:**

1. Write `{"chat_id": <from event>, "text": "<reply>", "reply_to_message_id": <message_id>}`
   to a new exclusive temporary file inside the outbox. To attach a file, set
   `media_path` to its absolute path under the dedicated upload directory.
   Optionally set `media_type` to `photo`, `video`, `audio` or `document`.
   Use an integer for the optional reply reference and a nonblank string
   for text-only replies. With media, absent or null text
   means no caption. Never supply `sent_chars`, `media_sent` or `next_attempt`.
2. Close and rename the file to `<reply_file>` (`outbox/<update_id>.json`).

The relay creates the default `uploads/` privately. Pre-create a custom
`GROKBOT_UPLOAD_DIR` and secure its parents. The relay rejects upload trees
containing the code directory, data directory, `.env` or the active secrets
path. Keep only intended attachments there. Stage a copy if sending an
incoming file. Keep it until delivery and remove it yourself.
The relay rejects traversal, symlinks in any component,
multiple hard links, empty or non-regular files and uploads over 50 MiB.
Photos over 10 MiB go as documents. Text over 1024 characters follows media
as separate messages, split at 4096 characters as for text-only replies.

The relay waits for files at least half a second old, validates UTF-8 JSON
(up to 1 MiB), snapshots accepted replies into private `outbox-work/` and
removes the submission. Malformed replies, unsafe files and permanent Telegram
errors go to `outbox/failed/`. If the directory disappears the relay recreates
it. If a move fails, check `outbox-work/failed/` for rejected private work and
repair the public directory. Unmoved entries remain in place.
On 429, 5xx or network failure the relay retries after
`retry_after` or five seconds. After saved upload progress, it can finish text
without the attachment. A lost acknowledgment or a crash before saved progress
can duplicate media or text. Review old `.json.work` files in `outbox/failed/`
and resubmit only undelivered content. See [SECURITY.md](../SECURITY.md).

## Group behavior

- In a group or supergroup, the relay processes a message only if it **mentions the bot**
  (including targeted commands or mentions in captions) or **replies to one of the bot's messages**. Admin messages go to the webhook; member messages go to the no-tools
  chat model. Unaddressed group updates are dropped before queuing.
- An unknown person who mentions the bot gets a pairing code in the group.
- Supported DMs from approved users follow the same role rules (admins via the webhook, members via the chat model).
- Admin commands in a group must be aimed at the bot: `/approve@YourBot CODE`, or a
  reply to one of the bot's messages with `/approve CODE`. A plain `/approve CODE` in a
  group is ignored. The same rules apply to `/promote`, `/demote`, and `/whoami`. In a
  DM with the bot, the plain forms work.

## Photos and voice notes

- **Photos** (and images sent as files) are downloaded to `media/<update_id>/media.<ext>`.
  The event has `kind: "photo"`, the caption as `text`, and the absolute `media_path`, so
  the bot can open the image itself.
- **Voice notes**, audio files, and round video notes are downloaded the same way and
  transcribed locally with [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
  (`base.en`, CPU, int8) in a separate venv. The model loads on the first voice note and
  then stays warm in a helper process (`transcriber.py`). On a small CPU box, a short note
  takes about a second once warm. If transcription fails or times out, the message is still
  forwarded for admins with `transcript: null` and the audio path.
- **The ffmpeg workaround:** with some PyAV / faster-whisper versions, passing a file path to
  `transcribe()` fails inside `av.open` with
  `TypeError: ... unexpected keyword argument 'metadata_errors'`. The helper avoids PyAV
  entirely: it decodes with `ffmpeg` to 16 kHz mono float32 and passes a numpy array.
- **Size cap.** The relay rejects reported sizes over 20 MiB before download
  and aborts streams that exceed the same byte count.
- **Retention:** cleanup runs once a minute and after worker jobs. Media older than
  7 days is removed, then oldest media is removed until below the 512 MiB quota.
- The bot shows "typing…" while it downloads and transcribes.
- **Regular videos** (`message.video`) from admins are saved locally. The relay sends the
  webhook an event with `kind: "document"`, the caption as `text`, `media_path`, and `file_name`.
  Members cannot send videos for the chat model to read; they are asked to describe the
  video or ask an admin. The 20 MiB download limit applies.
- Stickers, non-image documents, edits, and other update types are ignored.

## Proactive messages from routines

A trusted routine can post to authorized destinations by writing a file to `outbox/` with the
same write-then-rename step, for example a Sunday meal-planning reminder to the family
group. The name only needs to end in `.json`. See
[examples/routine-prompt.md](../examples/routine-prompt.md#proactive-messages-from-other-routines).

An eligible admin message can start a run,
so "remind us every Sunday to plan meals" is something the bot can set up as its own
scheduled routine. Routines that need a login or an approval will still need you.

## How it runs

- One supervisor process (`supervise.sh`) on your Grok Bot's always-on Linux computer.
  It runs `relay.py` and restarts it after 5 seconds if it exits. A second process for
  transcription starts on the first voice note. Inside the relay, a small loop refreshes
  Telegram's "typing..." every 4 seconds until the reply is sent or
  `GROKBOT_TYPING_MAX` seconds have passed (default 180).
- Telegram requests use HTTPS. Configure trusted HTTPS URLs for the webhook and
  member chat API. The relay does not enforce the scheme on those settings.
- The relay shares `state.json` with `approve.py` through a lock. Protect the
  user IDs, roles, group associations and pending pairing codes in this file.
- `relay.log` includes IDs, routing, filenames, errors and timing information.
  Treat it as private. See [SECURITY.md](../SECURITY.md) for redaction limits.
- `start.sh` launches the supervisor with `setsid` and records its PID and Linux
  start time. After verifying supervisor identity, `stop.sh` requests SIGTERM
  for its process group if it is the leader, otherwise for the supervisor alone.
  It waits up to about a second, then removes the PID file. It does not check
  for surviving children or escalate. Verify shutdown before maintenance.
- `ensure.sh` is an idempotent health check: if the supervisor is alive it exits 0 and
  prints `ok: running`; otherwise it runs `./start.sh`. It also warns if `ffmpeg` or the
  speech-to-text venv (`GROKBOT_ASR_PYTHON`, default `./.venv-asr/bin/python`) is missing,
  without treating that as a hard failure. On the Grok Bot computer, run it from a
  scheduled Grok Bot routine: that machine's PID 1 is not systemd and often has no cron,
  so the keep-alive routine is the usual way to bring the bridge back after a reboot.
  See [examples/keepalive-routine.md](../examples/keepalive-routine.md).

### Optional: self-host elsewhere with systemd

The intended setup is the bot's own computer, using `start.sh` and the keep-alive routine
above. If you instead run the relay on some other Linux machine that has systemd, you can
use the example unit instead of `start.sh` / `supervise.sh` / `ensure.sh`, not alongside
them. The unit restarts the relay on failure and at boot, so you don't need the watchdog
scripts or the keep-alive routine. This is optional and not required for the usual setup.

```bash
# optional, only if you self-host elsewhere (see examples/grokbot-telegram-bridge.service)
sudo cp examples/grokbot-telegram-bridge.service /etc/systemd/system/
sudoedit /etc/systemd/system/grokbot-telegram-bridge.service   # set User and paths
sudo systemctl daemon-reload
sudo systemctl enable --now grokbot-telegram-bridge
```

## Tests

```bash
python3 test_media.py
python3 test_outbox_media.py
python3 test_transcriber.py
python3 test_permissions.py
python3 test_start_secrets.py
```

Offline tests with a fake token: Telegram, file downloads, and the webhook are mocked. They
need `ffmpeg` to generate fixtures. The voice tests also need the faster-whisper venv and
are skipped without it. The role tests mock the chat-model HTTP call and check that member
messages never reach the webhook. Credential tests use temporary files,
mocked Telegram checks and dummy credentials to verify safe loading, refusal
and redaction. Run everything with `python3 -B -m unittest discover -v`.

## Limitations

- **Latency.** An eligible admin message starts an agent run. Expect a few seconds to a minute per
  reply.
- **Usage.** Admin messages can start routine runs. Member chat calls are billed to `GROKBOT_MEMBER_LLM_API_KEY`. A chatty group can use a lot of your plan;
  keep an eye on usage.
- **No edits or reactions.** The bot can send text and attach one local photo, video,
  document, or audio file. It can't edit messages or react. Edited messages and reactions
  from users are ignored.
- **Shared filesystem.** The bot must be able to write to `outbox/` and read `media/` at the
  same absolute paths the relay uses. That's why the intended setup is the bot's own
  always-on computer. Running the relay somewhere else (a VPS, a home server) would need
  another way back, for example a small authenticated HTTPS endpoint on the relay that the
  bot POSTs replies to, or a synced folder. Neither is built, and you don't need it for
  the usual setup.
- Bounded workers and pairing cooldown; paid-call budgets and general per-chat rate limits remain unimplemented. See [SECURITY.md](../SECURITY.md).
- **Single instance.** Run one relay per Telegram bot token. Two pollers on the same token
  will fight over updates.

## Delivery and resource limits

Both text and media can go to currently approved user IDs and groups where
a current admin has addressed the bot since upgrade. Demotion or removal clears
that admin's group associations. Explicit `GROKBOT_OUTBOX_CHATS` entries
override these checks, even after user removal. Prior sightings have no effect.
Uploads hold the serial drain lock during network I/O.

Webhook POSTs include `Idempotency-Key: telegram:<update_id>` and `update_id` in
the body. The receiver MUST durably reject duplicate keys before starting any
tool work, including retries after a lost HTTP acknowledgment. This bridge alone
cannot guarantee exactly-once receiver actions.

Approved background jobs are fsynced to `jobs/<update_id>.json` before the polling
offset advances. Prepared admin events are fsynced to private
`incoming/<update_id>.json` files before delivery. On failure, the relay tries to send a
Telegram notice and retries in the background. After ten failed batches (up to
three attempts each) or a failed batch past 24 hours, the event moves to
`incoming/failed/` and the relay attempts a final notice. The live queue is limited
to 1000 events; a full incoming queue leaves work in jobs/ for retry. Pairing-only pauses webhook
delivery. Jobs with a changed role and webhook events from former admins are
discarded when detected. The relay tries to reply to each discarded DM
if the sender is still approved. Check for prior delivery and use `/whoami` to check
the current role before deciding whether to resend. Legacy jobs without an admission
role go to `jobs/failed/`.

`GROKBOT_ADMIN_WORKERS` and `GROKBOT_MEMBER_JOBS` default to 2 each; up to 1000
pending jobs wait on disk. `GROKBOT_VISION_MAX_BYTES` defaults to 4 MiB, with a
text-only fallback above that size. `GROKBOT_MEMBER_HISTORY_CHATS` defaults to 128
(LRU). `GROKBOT_MEDIA_MAX_BYTES` defaults to 512 MiB; cleanup removes oldest media
in addition to the seven-day TTL. Stranger pairing replies have a 60-second cooldown.
Failed jobs and webhook events need operator review and cleanup in their `failed/`
subdirectories. Default `GROKBOT_ASR_TIMEOUT` is 90 seconds (overridable).

## Roadmap ideas

Not built yet. Contributions welcome.

- An opt-in "all messages" group mode (respond without a mention)
- Per-user and per-chat rate limits and a daily run budget
- Editing messages, reactions
- A hosted or remote relay that doesn't need a shared filesystem
- Per-chat allowlists (allow a whole group instead of individual users)

## More

- [README](../README.md): short overview, plus the copy-paste setup prompt
- [SETUP-PROMPT.md](../SETUP-PROMPT.md): the same short copy-paste prompt
- [SETUP-GUIDE.md](SETUP-GUIDE.md): numbered walkthrough the dedicated bot follows one step at a time
- [SECURITY.md](../SECURITY.md): threat model and how to report a vulnerability
- [HOW-WE-BUILT-IT.md](HOW-WE-BUILT-IT.md): the build story and the bugs we hit
- [examples/](../examples/): routine prompt, keep-alive routine, and an optional systemd unit for self-hosting elsewhere

## License

MIT. See [LICENSE](../LICENSE).

This is a community project, not an official Grok Bot or Telegram product.
