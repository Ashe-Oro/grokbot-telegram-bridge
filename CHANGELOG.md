# Changelog

## Unreleased

Security changes for [existing installations](README.md#upgrading)

- Stage media in `uploads/` or a dedicated `GROKBOT_UPLOAD_DIR`. Both text and
  media require approved users, groups addressed by current admins, or explicit
  `GROKBOT_OUTBOX_CHATS`. The relay checks the entire attachment path and
  actual upload size. Multipart uploads reuse the file buffer, preserve Unicode
  alphanumerics and support `GROKBOT_UPLOAD_TIMEOUT`.
- Retry records now live in private `outbox-work/`. Exclusive temporary files
  protect writes. Producer progress, invalid Unicode and null text-only replies
  are rejected. Saved upload progress allows text retries after attachment
  deletion. Lost acknowledgments can still duplicate a file or text.
- Filter unaddressed groups before queuing. Bind jobs to their admission role.
  Drop revoked webhook events. Review legacy jobs without roles and old
  `.json.work` files in the corresponding `failed/` directories.
- Generate collision-checked 16-digit hexadecimal codes. Verify admin pairing
  with `--user-id`. Limit saved video extensions to supported types.
- Startup and `--check` parse private credentials as data. Fix ownership and
  modes on both config files and remove old secrets-file shell hooks.

## 2026-12-24

Outgoing media and incoming video saving.

- Outbox replies can attach one local photo, video, document, or audio file with
  `media_path` and optional `media_type`. The relay uploads it with Telegram
  `sendPhoto`, `sendVideo`, `sendDocument`, or `sendAudio`. Text-only replies are
  unchanged.
- `text` is optional when a file is attached and is otherwise used as the caption.
  Captions over 1024 characters send the file without a caption, then the full
  text as a separate message.
- The initial version checked final-component symlinks and rejected missing,
  empty, non-regular and oversized files (50 MiB). It used initial metadata to
  send photos over 10 MiB as documents.
- Incoming regular Telegram videos (`message.video`) from admins are saved
  and described in webhook events with `kind: "document"`. Members are asked to describe the video or
  contact an admin.
