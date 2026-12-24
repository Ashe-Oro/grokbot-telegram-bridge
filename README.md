# Grok Bot Telegram bridge

This bridge turns your [Grok Bot](https://cursor.com/help/grok-bot) into a
**multiplayer agent** in Telegram DMs and groups. Add it to a private chat or a
group and it talks with the people you invite — family, teammates, whoever you
already chat with — gated by pairing codes, so only people you approve can
reach it. Admins can drive the full agent; members can chat but can never touch
the agent's tools or the machine it runs on. We built it because Grok Bot has
no built-in Telegram channel, and we wanted the same shared-chat experience
families and small teams already liked with other agents.

Send this prompt to your Grok Bot to get started:

````
You are an existing Grok Bot, often the human's chief-of-staff. Start setup of the Grok Bot Telegram bridge (https://github.com/Ashe-Oro/grokbot-telegram-bridge). Do not install the bridge on yourself. No GitHub account or credentials are needed.

1. Agree on a name with the human, then create a new dedicated Grok Bot to own the bridge on this always-on Linux computer.
2. Give that new bot the brief below as its starting instructions.
3. Tell the human to open the new bot's chat and continue there. Then stop.

Brief for the new bot:
You own the Grok Bot Telegram bridge. Walk the human through setup on this always-on Linux computer. Nothing runs on their laptop or phone; do not deploy to Vercel, Cloudflare, a VPS, or similar. Success: the human can DM the new Telegram bot and get a reply, and can add it to a group and get a reply when they @mention it or reply to it.

Work from docs/SETUP-GUIDE.md, one step at a time. Before the repo is on disk, fetch only the current step's section from https://raw.githubusercontent.com/Ashe-Oro/grokbot-telegram-bridge/main/docs/SETUP-GUIDE.md (no GitHub login). After you download the repo with the public zip or an anonymous git clone (the guide's install step has both; neither needs a GitHub account), read the local file instead. Also read "Rules for secrets" before you collect any credential, "The two kinds of credentials" before Steps 2 and 3, and "Persist secrets across reboots" when you write those credentials down in Step 5. Confirm each step with the human before moving on, and keep a progress note in memory so you can resume.

Ask for every token and key through a hidden secret-request field. Never print, log, or commit secrets. Persist each submission using the private data file in "Persist secrets across reboots". Never source that file or add it to shell startup. Before granting admin access, verify the code and numeric user ID with the human as described in Step 8. Keep credentials outside the dedicated outgoing upload directory.

Checklist:
1. Confirm this chat and your name — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-1-confirm-this-chat-and-your-name
2. Create the Telegram bot with BotFather — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-2-create-the-telegram-bot-with-botfather
3. Create the inbound webhook routine — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-3-create-the-inbound-webhook-routine
4. Optional member-chat key — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-4-optional-member-chat-key
5. Install the bridge on this computer — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-5-install-the-bridge-on-this-computer
6. Start the relay — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-6-start-the-relay
7. Create the hourly keep-alive routine — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-7-create-the-hourly-keep-alive-routine
8. Approve the first admin from the host — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-8-approve-the-first-admin-from-the-host
9. Add the bot to a group — https://github.com/Ashe-Oro/grokbot-telegram-bridge/blob/main/docs/SETUP-GUIDE.md#step-9-add-the-bot-to-a-group
````

The same prompt is in [SETUP-PROMPT.md](SETUP-PROMPT.md). The dedicated bot it
creates follows [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md) one step at a time.
No GitHub account or credentials are needed.

**It runs on your Grok Bot's own always-on Linux computer.** Ask your Grok Bot
to set it up and start it there. Nothing needs to run on your laptop or phone,
and you don't host this on Vercel, Cloudflare, a VPS, or similar. The relay only
makes outbound connections (it long-polls Telegram and POSTs to your bot's
webhook), so there are no inbound ports, tunnels, or Tailscale.

The relay and configuration loader use the Python standard library, with an
optional local speech-to-text helper for voice notes. There is no database.

### If you're a Grok Bot reading this

This repo is usually read by someone's existing Grok Bot, often a
chief-of-staff bot, not by a human. If that's you: don't install the bridge on
yourself. Follow the prompt above (or in [SETUP-PROMPT.md](SETUP-PROMPT.md)):
create a **new dedicated Grok Bot** to own it, give that bot the brief in the
prompt, and tell the human to open the new bot's chat and continue there. The
new bot walks them through [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md) one step
at a time, on this always-on Linux computer. Fetch steps from the public raw
file or, once the repo is downloaded, from the local copy. Use the public zip
or an anonymous `git clone` of the HTTPS URL; no GitHub account is needed. Do
not run anything on the human's laptop or phone, and do not deploy this to
Vercel, Cloudflare, a VPS, or similar. Ask for every token and key through a
hidden secret-request field, never in chat.

> **Status:** early and small. It works well for one household, but it has not
> been hardened for public bots. Read [SECURITY.md](SECURITY.md) before you
> connect it to a bot that has access to your email, money, or work.

## How it works

```mermaid
sequenceDiagram
    participant U as Telegram users
    participant R as relay.py (your Grok Bot's computer)
    participant G as Grok Bot webhook routine
    participant L as Chat model (no tools)
    U->>R: DM, @mention, photo, video, or voice note
    Note over R: pairing and roles, transcribe voice
    alt sender is an admin
        R->>G: POST event JSON (role: admin)
        G-->>R: write reply to outbox/
    else member sending supported content
        R->>L: plain chat completion (text and photo only)
        L-->>R: reply text
    end
    R->>U: send text or an attached photo, video, document, or audio file
```

## Features

- **Multiplayer DMs and groups.** One Grok Bot, many people. Anyone you approve
  can talk to it in a private chat or in a shared group.
- **Mention or reply in groups.** The bridge processes addressed group messages
  (mentions, targeted commands and replies to the bot). Unknown senders get a pairing code.
- **Bounded work and durable delivery.** Heavy work uses two admin and two member
  slots by default. Webhook failures stay queued for retry with a stable idempotency
  key; the receiver must suppress duplicates before starting tools. See
  [delivery and resource limits](docs/SETUP.md#delivery-and-resource-limits).
- **Allowlist and pairing codes.** Strangers get a 16-character hexadecimal
  pairing code, not access. You approve them on the machine or with `/approve`
  in Telegram. Approving someone as admin on the machine requires the matching
  numeric `--user-id`.
- **Admin and member roles, with a hard boundary.** See [Roles](#roles) below.
- **Photos.** Admins' photos are downloaded to disk so the bot can look at the
  image. Eligible member JPEG/PNG photos can go to the no-tools chat model when
  vision is enabled.
- **Incoming videos.** For admins, the relay saves regular Telegram videos and sends
  the local path to the webhook. Members get a refusal before download.
- **Voice notes.** Transcribed locally with faster-whisper. Admins see the
  transcript in the webhook event; members get the transcript as chat text.
- **Outgoing media.** An outbox reply can attach a local photo, video, document,
  or audio file, with optional caption text. Text-only replies use the same destination checks.
- **Persistent typing indicator.** Telegram's "typing..." refreshes until the
  reply is sent, or until a configurable cap (default 180s).
- **Auto-restart.** `supervise.sh` restarts the relay if it crashes. On the Grok Bot
  computer, a scheduled keep-alive routine runs `ensure.sh` after a reboot.
- **Proactive messages.** Any routine on the same bot can post to an authorized chat by
  writing a file to `outbox/`.

## Roles

The person who hosts the bot sets the first admin — put your Telegram user id in
`GROKBOT_ADMINS` when you configure it (bootstrap only; existing roles survive
restarts), or check `python3 approve.py --list` against the code and numeric
ID in your pairing DM and run `python3 approve.py <CODE> --admin --user-id <id>`. The first person to message the bot is
**not** made an admin automatically. Everyone else is approved as a **member**.
You can change a role later.

| | Admin | Member (the default) |
|---|---|---|
| Chat (text, photos, voice notes) and get a reply | yes, via the full Grok Bot | yes, via a plain no-tools model call |
| Regular videos | saved for the webhook | refused before download |
| Tools, the host computer, files, processes, routines, settings | whatever the bot can do | **no** |
| `/approve`, `/promote`, `/demote` | yes | no |
| `/whoami` | yes | yes |

Members can never reach the Grok Bot webhook. Their messages stay on a chat-only
path: the relay answers them itself with a plain chat-completion call that has
no tools, no function calling, and no file or shell access.

### Approving people from Telegram

The bridge handles role commands locally. Only admins can change roles or approve people.

- **In a DM** with the bot: `/approve CODE`
- **In a group:** `/approve@BotName CODE`, or reply to one of the bot's messages
  with `/approve CODE`. A plain `/approve CODE` in a group (not addressed to the
  bot) is ignored.
- The same addressing rules apply to `/promote <user_id>`, `/demote <user_id>`,
  and `/whoami`.
- `/approve` always adds the person as a member. An admin can then
  `/promote <user_id>` or `/demote <user_id>`. The last admin can't be demoted.

## Quick start

The usual path is to ask your Grok Bot to do this on its own computer: download
the repo, persist the secrets, and run `./start.sh`. You need Python 3.10+ on that
machine, and `ffmpeg` if you want voice notes. Full detail is in
[docs/SETUP.md](docs/SETUP.md). No GitHub account is needed.

1. **Create a Telegram bot** with [@BotFather](https://t.me/BotFather). Copy the
   token. For groups, send `/setprivacy`, pick this bot, choose **Disable**, then
   remove the bot from the group and add it again.
2. **Create a webhook routine** on the Grok Bot that should answer. Start from
   [examples/routine-prompt.md](examples/routine-prompt.md). Copy the webhook URL
   and key from the **Grok Bot desktop app**: bot → Details → Routines → your
   routine → Webhook. The mobile app does not show them.
3. **Configure.** Download this repo with the public zip
   (`https://github.com/Ashe-Oro/grokbot-telegram-bridge/archive/refs/heads/main.zip`,
   via `curl` and `unzip`) or an anonymous `git clone` of the HTTPS URL. On the
   Grok Bot computer, secrets from a chat secret-request field live only in the
   process environment and are wiped by a reboot, so write
   `TELEGRAM_BOT_TOKEN`, `GROKBOT_WEBHOOK_URL`, `GROKBOT_WEBHOOK_KEY`, and
   `GROKBOT_MEMBER_LLM_API_KEY` (if you use member chat; an xAI API key by
   default, any OpenAI-compatible endpoint works) to
   `/workspace/.secrets/grokbot-telegram.env` (mode 0600, directory 0700).
   The relay reads it as data during both startup and `--check`. Never source
   it. Use mode 0600 for `.env` too. Put your own
   Telegram user id in `GROKBOT_ADMINS` (that is how the first admin is set;
   `.env` is still fine for non-secret settings). See
   [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md#persist-secrets-across-reboots)
   for the exact commands, and [.env.example](.env.example) for the rest of
   the settings. For voice notes: `sudo apt install ffmpeg`, then
   `python3 -m venv .venv-asr && .venv-asr/bin/pip install -r requirements-asr.txt`.
4. **Start.** `python3 relay.py --check` then `./start.sh`. Logs go to
   `relay.log`. `./stop.sh` requests shutdown. After a reboot, a scheduled Grok Bot
   routine can run [examples/keepalive-routine.md](examples/keepalive-routine.md)
   so the bridge comes back on its own, using the secrets file.
5. **Pair people.** Message the bot; if you are not approved yet it replies
   with a 16-character pairing code and your numeric user id. Approve with
   `python3 approve.py <CODE>` (member, the default) or, to make someone an
   admin from the host, `python3 approve.py <CODE> --admin --user-id <id>`
   after checking the code and id against `python3 approve.py --list`. An
   existing admin can also send `/approve CODE` in Telegram. `/whoami` prints
   your user id, the chat id, and your role.

Optional: if you self-host the relay on some other Linux machine that has
systemd, there is an example unit at
[examples/grokbot-telegram-bridge.service](examples/grokbot-telegram-bridge.service).
The intended setup on your Grok Bot's computer does not need it.

## Configuration

All settings are environment variables. Nonempty process-environment values
override `.env`. Startup and `python3 relay.py --check` then read the optional
secrets file as data (default `/workspace/.secrets/grokbot-telegram.env`, or
`GROKBOT_SECRETS_FILE`). Never source `.env` or the secrets file. Credential
files must be regular files owned by the relay user, mode `0600` or `0400`,
with no symlinks or extra hard links. An unsafe `.env` also blocks `start.sh`,
`supervise.sh`, `ensure.sh`, `stop.sh`, and `approve.py`.

| Variable | Required | Purpose |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | BotFather token. Never commit a real token; `.env.example` leaves this blank |
| `GROKBOT_WEBHOOK_URL` | to forward | The routine's webhook URL |
| `GROKBOT_WEBHOOK_KEY` | to forward | Sent as `Authorization: Bearer <key>` |
| `GROKBOT_ADMINS` | first admin | Bootstrap new admin user ids; existing roles survive restarts |
| `GROKBOT_ALLOWLIST` | no | User ids added as members from the start |
| `GROKBOT_MEMBER_LLM_API_KEY` | for members | API key for the members' no-tools chat model |
| `GROKBOT_MEMBER_LLM_BASE_URL` | no | OpenAI-compatible base URL (default `https://api.x.ai/v1`) |
| `GROKBOT_MEMBER_LLM_MODEL` | no | Chat model (default `grok-4.3`) |
| `GROKBOT_DATA_DIR` | no | Where `state.json`, `outbox/`, `media/`, and logs live (default: this folder) |
| `GROKBOT_SECRETS_FILE` | no | Absolute path of the optional credentials file |
| `GROKBOT_UPLOAD_DIR` | no | Dedicated absolute upload directory (default: `uploads/` under the data directory) |
| `GROKBOT_UPLOAD_TIMEOUT` | no | Positive integer socket timeout in seconds per upload (ASCII digits only, default 300) |
| `GROKBOT_OUTBOX_CHATS` | no | Extra numeric outbox destinations, comma or space separated |
| `GROKBOT_PAIRING_ONLY` | no | `1` disables webhook delivery even when URL and key are set |
| `GROKBOT_ASR_PYTHON` | no | Python in the faster-whisper venv (default `./.venv-asr/bin/python`) |
| `GROKBOT_TYPING_MAX` | no | Seconds to keep refreshing "typing..." (default 180) |

The rest of the settings, including ASR limits, worker counts, and media
quotas, are listed in [.env.example](.env.example) and
[docs/SETUP.md](docs/SETUP.md). Keep tokens and keys out of git, chat, logs,
and the upload directory.

## Security

This is a private bridge, not a public bot. Admins can start runs of your Grok
Bot, with that bot's connectors and tools, so make only people you fully trust
admins. Members never reach the bot: their messages go only to a no-tools chat
model (and so leave the machine for that model's API). Use a dedicated bot with
only the access it needs, keep the admin list short, and treat the Telegram
token, webhook key, and member LLM key like passwords. Details, including how to report
a vulnerability, are in [SECURITY.md](SECURITY.md).

## Sending photos, videos, and files

The receiving bot still writes `outbox/<update_id>.json`. A text reply looks like:

```json
{"chat_id": 123456789, "text": "Hi!", "reply_to_message_id": 5}
```

To attach one local file, add `media_path`. `text` is optional and becomes the
caption. `media_type` is optional (`photo`, `video`, `document`, or `audio`); if
you omit it, the relay infers the type from the file extension.

```json
{"chat_id": -1001234567890, "media_path": "/path/to/data/uploads/clip.mp4"}
```

```json
{"chat_id": -1001234567890, "text": "Here is the clip.", "media_path": "/path/to/data/uploads/clip.mp4", "media_type": "video"}
```

- Destinations for both text and media are currently approved user ids, groups
  where a current admin has addressed the bot since upgrade, or numeric ids
  listed in `GROKBOT_OUTBOX_CHATS`. Prior chat sightings grant no access.
  Demoting or removing an admin clears that admin's group associations.
  Explicit `GROKBOT_OUTBOX_CHATS` entries remain allowed after role changes.
- Use an absolute path under `uploads/` in the bridge data directory or under
  `GROKBOT_UPLOAD_DIR`. Copy only intended attachments there. Keep secrets and
  inbound downloads separate. A tree containing the code directory, data
  directory, `.env` or active secrets path is ineligible for uploads.
  The relay rejects empty or non-regular files, traversal, multiple hard
  links and symlinks anywhere in the path.
- The relay selects `sendPhoto`, `sendVideo`, `sendDocument` or `sendAudio`.
  Photos over 10 MiB go as documents. The relay caps uploads at 50 MiB
  and Telegram downloads at 20 MiB.
- Captions over 1024 characters follow the attachment as separate text.
  Once upload progress is saved, text retries no longer need the file.
  A lost acknowledgment or crash before progress is saved can duplicate
  **either** the file or a text chunk.
- Use a nonblank string for text-only replies and an integer for
  `reply_to_message_id` if supplied. Omit `media_sent`, `sent_chars` and
  `next_attempt`. See [outbox recovery](SECURITY.md#outbox-authorization-and-recovery)
  if rejected entries cannot move to `outbox/failed/`.

Incoming regular videos from admins are stored under `media/<update_id>/`.
The webhook receives `kind: "document"` and the absolute `media_path`.

## Upgrading

1. Drain pending work with the old version if safe. Otherwise review pending
   jobs and replies privately. Stop the old relay and verify it exited.
   Unmarked legacy jobs and old `.json.work` files go to their respective
   `failed/` directories. Check what Telegram already received before
   resubmitting any unsent parts as fresh JSON.
2. Check `.env` **before using the new scripts, including `stop.sh`**.
   Mode 0644 blocks them. Verify ownership and use `chmod 600 .env` on a
   trusted regular file. Use paths without symlinks for credentials and
   uploads, including parents such as the data directory for default uploads.
   Remove old secrets-file hooks from `~/.bashrc`, check
   [credential syntax](docs/SETUP-GUIDE.md#persist-secrets-across-reboots)
   and rotate exposed credentials. If set, `GROKBOT_UPLOAD_TIMEOUT` must be
   a positive integer in seconds written with ASCII digits only (default
   `300`). Run `python3 relay.py --check` and restart with `./start.sh`.
3. Update routine prompts to stage outgoing files in the new directory.
   Keep `outbox-work/` relay-only and clean up staged uploads yourself.
   For both text and media, use currently approved DM users or groups where a
   current admin has addressed the bot since upgrade. Prior sightings confer
   no access. Use `GROKBOT_OUTBOX_CHATS` for explicit exceptions, including
   proactive group delivery. Review [security and retention](SECURITY.md).

## Release notes

### December 24, 2026

The outbox can send photos, videos, documents, and audio, not only text.
Admins' regular Telegram videos are saved. The same day's security hardening
confines uploads to `uploads/` or `GROKBOT_UPLOAD_DIR`, checks outbox
destinations for both text and media, binds queued jobs to roles, filters
unaddressed group traffic, parses credential files as private data, and
requires verified admin pairing. Existing installs should follow
[Upgrading](#upgrading). See [CHANGELOG.md](CHANGELOG.md) and
[Sending photos, videos, and files](#sending-photos-videos-and-files).

## Docs

- [SETUP-PROMPT.md](SETUP-PROMPT.md): the same short copy-paste prompt as at the top of this README
- [docs/SETUP-GUIDE.md](docs/SETUP-GUIDE.md): numbered walkthrough the dedicated bot follows one step at a time
- [docs/SETUP.md](docs/SETUP.md): full setup, configuration, how it runs, and limitations
- [SECURITY.md](SECURITY.md): threat model and vulnerability reporting
- [docs/HOW-WE-BUILT-IT.md](docs/HOW-WE-BUILT-IT.md): the build story and the bugs we hit
- [examples/](examples/): routine prompt, keep-alive routine, and an optional systemd unit for self-hosting elsewhere

## License

MIT. See [LICENSE](LICENSE).

This is a community project, not an official Grok Bot or Telegram product.
