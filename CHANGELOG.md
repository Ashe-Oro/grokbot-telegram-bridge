# Changelog

## 2026-12-24

Outgoing media and incoming video saving.

- Outbox replies can attach one local photo, video, document, or audio file with
  `media_path` and optional `media_type`. The relay uploads it with Telegram
  `sendPhoto`, `sendVideo`, `sendDocument`, or `sendAudio`. Text-only replies are
  unchanged.
- `text` is optional when a file is attached and is otherwise used as the caption.
  Captions over 1024 characters send the file without a caption, then the full
  text as a separate message.
- Missing files, directories, symlinks, empty files, and files over 50 MB are
  rejected. Photos over 10 MB are sent as documents.
- Incoming regular Telegram videos (`message.video`) are saved and forwarded to
  admins with `kind: "document"`. Members are asked to describe the video or
  contact an admin.
