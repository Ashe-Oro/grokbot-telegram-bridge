# Changelog

## Unreleased

## 2026-12-24

Outgoing media, incoming video saving, and security hardening for existing
installations. See [Upgrading](README.md#upgrading).

### Outgoing media and incoming videos

- Outbox replies can attach one local photo, video, document, or audio file with
  `media_path` and optional `media_type`. The relay uploads it with Telegram
  `sendPhoto`, `sendVideo`, `sendDocument`, or `sendAudio`. Text-only replies
  still use `sendMessage`.
- `text` is optional when a file is attached and is otherwise used as the caption.
  Captions over 1024 characters send the file without a caption, then the full
  text as a separate message.
- Incoming regular Telegram videos (`message.video`) from admins are saved
  and described in webhook events with `kind: "document"`. Members are asked to
  describe the video or contact an admin.
- Uploads are capped at 50 MiB. Photos over 10 MiB are sent as documents.
  Telegram downloads remain capped at 20 MiB.

### Security hardening

- Stage media in `uploads/` or a dedicated `GROKBOT_UPLOAD_DIR`. Both text and
  media require approved users, groups addressed by current admins, or explicit
  `GROKBOT_OUTBOX_CHATS`. The relay checks the entire attachment path and
  actual upload size. It rejects upload trees containing either credential
  path. Multipart uploads reuse the file buffer and preserve Unicode
  alphanumerics. Startup and `--check` reject invalid `GROKBOT_UPLOAD_TIMEOUT`
  values. Use a positive number of seconds in ASCII digits only (default 300).
- Retry records now live in private `outbox-work/`. Exclusive temporary files
  protect writes. Producer progress, invalid Unicode and null text-only replies
  are rejected. Saved upload progress allows text retries after attachment
  deletion. Lost acknowledgments can still duplicate a file or text.
  The relay recreates missing `outbox/failed/`, limits repeated move warnings
  and can isolate rejected private work in `outbox-work/failed/`.
  Outbox logs now quote and escape filenames on success and deferral as well
  as rejection.
- Filter unaddressed groups before queuing. Bind jobs to their admission role.
  Drop revoked webhook events. On role changes, attempt a notice for
  still-approved DM senders. Review legacy jobs without roles and old
  `.json.work` files in the corresponding `failed/` directories.
- Generate collision-checked 16-digit hexadecimal codes. Verify admin pairing
  with `--user-id`. Limit saved video extensions to supported types.
- Startup and `--check` parse private credentials as data. Fix ownership and
  modes on both config files and remove old secrets-file shell hooks.
- **Upgrade warning.** A mode 0644 `.env` blocks `start.sh`, `supervise.sh`,
  `ensure.sh`, **`stop.sh`** and `approve.py`. Verify ownership and set mode
  0600 or 0400 before using them. Symlinks in credential paths can block
  startup. Symlinks in upload paths, including parents of the default
  `uploads/` directory, prevent attachments from being sent.
