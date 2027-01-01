#!/usr/bin/env python3
"""Grok Bot Telegram bridge: long-polls Telegram, forwards allowed text, photo,
video and voice messages to a Grok Bot webhook routine, and sends replies from outbox/.
Photos, videos and audio are saved under media/<update_id>/; voice is transcribed locally by
transcriber.py (faster-whisper in a separate venv) in a long-lived subprocess.
Outbox replies may attach a local photo, video, document or audio file.

Configuration comes from environment variables (see .env.example).
Credential files are read as private data by bridge_config.
"""
import base64, collections, errno, fcntl, http.client, json, math, os, re, secrets, select, shutil, stat, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from contextlib import contextmanager
import bridge_config
from bridge_config import load_dotenv, load_secrets, open_nofollow

os.umask(0o077)                    # also covers library use and approve.py

CODE_DIR = os.path.dirname(os.path.abspath(__file__))
# Runtime data (state, outbox, media, logs) lives here. The receiving Grok Bot must be able
# to read media/ and write outbox/ at these same absolute paths.
HOME = os.path.abspath(os.environ.get("GROKBOT_DATA_DIR") or CODE_DIR)
STATE = os.path.join(HOME, "state.json")
LOCK = os.path.join(HOME, "state.lock")
OUTBOX = os.path.join(HOME, "outbox")
FAILED = os.path.join(OUTBOX, "failed")
CODE_TTL = 24 * 3600
MAX_TEXT = 4096
MEDIA = os.path.join(HOME, "media")
MAX_FILE = 20 * 1024 * 1024          # Telegram Bot API getFile limit
MAX_UPLOAD = 50 * 1024 * 1024        # Telegram Bot API upload limit for bots
MAX_CAPTION = 1024                   # Telegram caption limit
MAX_PHOTO_UPLOAD = 10 * 1024 * 1024  # Telegram sendPhoto limit; larger images go as documents
MAX_VOICE_SECONDS = float(os.environ.get("GROKBOT_ASR_MAX_SECONDS") or "600")
MEDIA_TTL = 7 * 24 * 3600
BOT_NAME = os.environ.get("GROKBOT_BOT_NAME") or "The bot"
ASR_PY = os.environ.get("GROKBOT_ASR_PYTHON") or os.path.join(CODE_DIR, ".venv-asr", "bin", "python")
ASR_SCRIPT = os.path.join(CODE_DIR, "transcriber.py")
ASR_LOAD_TIMEOUT = 180
ASR_TIMEOUT = int(os.environ.get("GROKBOT_ASR_TIMEOUT") or "90")
TYPING_MAX = float(os.environ.get("GROKBOT_TYPING_MAX") or "180")
_BOT_URL_RE = re.compile(r"/bot[0-9]+:[A-Za-z0-9_-]+")

def private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)

def private_open(path, mode):
    """Set permissions before writing, including when the file already exists."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if "a" in mode else os.O_TRUNC)
    fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        return os.fdopen(fd, mode)
    except Exception:
        os.close(fd)
        raise

def atomic_json(path, value, indent=None):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".bridge-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        _rm(tmp)
        raise
    fd = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def secure_runtime():
    for path in (HOME, OUTBOX, FAILED, MEDIA, os.path.join(HOME, "incoming"),
                 os.path.join(HOME, "incoming", "failed"), os.path.join(HOME, "jobs"),
                 os.path.join(HOME, "jobs", "failed")):
        private_dir(path)
    private_dir(outbox_work_dir())
    if not os.environ.get("GROKBOT_UPLOAD_DIR"):
        private_dir(upload_dir())
    # Only media is traversed; do not chmod the code or a shared data tree recursively.
    for root, _, names in os.walk(MEDIA):
        private_dir(root)
        for name in names:
            os.chmod(os.path.join(root, name), 0o600)
    for path in (STATE, STATE + ".bak-preroles", LOCK,
                 os.path.join(HOME, "transcriber.err"), os.path.join(HOME, "relay.log")):
        if os.path.exists(path):
            os.chmod(path, 0o600)

def configure_paths():
    """(Re)compute data paths from GROKBOT_DATA_DIR. Called after .env is loaded."""
    global HOME, STATE, LOCK, OUTBOX, FAILED, MEDIA, BOT_NAME, ASR_PY, ASR_TIMEOUT, TYPING_MAX, MAX_VOICE_SECONDS
    os.umask(0o077)
    HOME = os.path.abspath(os.environ.get("GROKBOT_DATA_DIR") or CODE_DIR)
    STATE, LOCK = os.path.join(HOME, "state.json"), os.path.join(HOME, "state.lock")
    OUTBOX = os.path.join(HOME, "outbox")
    FAILED = os.path.join(OUTBOX, "failed")
    MEDIA = os.path.join(HOME, "media")
    BOT_NAME = os.environ.get("GROKBOT_BOT_NAME") or "The bot"
    ASR_PY = os.environ.get("GROKBOT_ASR_PYTHON") or os.path.join(CODE_DIR, ".venv-asr", "bin", "python")
    ASR_TIMEOUT = int(os.environ.get("GROKBOT_ASR_TIMEOUT") or "90")
    MAX_VOICE_SECONDS = float(os.environ.get("GROKBOT_ASR_MAX_SECONDS") or "600")
    if not math.isfinite(MAX_VOICE_SECONDS) or MAX_VOICE_SECONDS <= 0:
        raise ValueError("ASR duration limit must be positive and finite")
    TYPING_MAX = float(os.environ.get("GROKBOT_TYPING_MAX") or "180")

def log(msg):
    tok = os.environ.get("TELEGRAM_BOT_TOKEN")
    key = os.environ.get("GROKBOT_WEBHOOK_KEY")
    for s in (tok, key, member_llm_key()):
        if s:
            msg = msg.replace(s, "***")
    msg = _BOT_URL_RE.sub("/bot***", msg)
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)

# ---------- state (shared with approve.py via a file lock) ----------
ROLES = ("admin", "member")

def _blank():
    return {"offset": 0, "allowlist": [], "roles": {}, "pending": {}, "admin_groups": {}}

def _migrate_roles(s):
    """Pre-roles state had only an allowlist (everyone fully trusted). Make the first
    allowlisted id (the owner, who paired first) admin and everyone else member.
    A one-time copy of the old file is kept as state.json.bak-preroles."""
    if "roles" in s:
        return False
    if os.path.exists(STATE) and not os.path.exists(STATE + ".bak-preroles"):
        with open(STATE, "rb") as src, private_open(STATE + ".bak-preroles", "wb") as dst:
            shutil.copyfileobj(src, dst)
    al = s.get("allowlist") or []
    s["roles"] = {str(u): ("admin" if i == 0 else "member") for i, u in enumerate(al)}
    return True

def _sync(s):
    """Keep allowlist == ids that have a role (roles is the source of truth)."""
    for u in s["allowlist"]:
        s["roles"].setdefault(str(u), "member")
    s["allowlist"] = sorted(int(u) for u in s["roles"])

def role_of(s, uid):
    """'admin', 'member', or None (not approved). Unknown values fail safe to member."""
    r = s["roles"].get(str(uid))
    if r is None:
        return None
    return r if r in ROLES else "member"

@contextmanager
def state(write=True):
    private_dir(os.path.dirname(STATE))
    with private_open(LOCK, "a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            with open(STATE) as f:
                os.fchmod(f.fileno(), 0o600)
                s = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            s = _blank()
        migrated = _migrate_roles(s)
        for k, v in _blank().items():
            s.setdefault(k, v)
        _sync(s)
        if migrated:
            write = True
            log("state migrated to roles: " + " ".join(f"{u}={r}" for u, r in s["roles"].items()))
        now = time.time()
        s["pending"] = {c: p for c, p in s["pending"].items() if now - p.get("created", 0) < CODE_TTL}
        yield s
        _sync(s)
        if write:
            atomic_json(STATE, s, indent=2)

def parse_allowlist(raw, var="GROKBOT_ALLOWLIST"):
    """Parse a comma/space separated list of numeric Telegram user ids."""
    ids = []
    for part in re.split(r"[,\s]+", raw or ""):
        if part:
            try:
                ids.append(int(part))
            except ValueError:
                raise SystemExit(f"{var}: not a numeric user id: {part!r}")
    return ids

def seed_allowlist(raw=None, admins_raw=None):
    """Seed users from the environment (never removes anyone, never demotes anyone).
    Only missing ids are added: GROKBOT_ADMINS as admin, GROKBOT_ALLOWLIST as member."""
    admins = parse_allowlist(os.environ.get("GROKBOT_ADMINS") if admins_raw is None else admins_raw,
                             "GROKBOT_ADMINS")
    ids = parse_allowlist(os.environ.get("GROKBOT_ALLOWLIST") if raw is None else raw)
    if not ids and not admins:
        return 0
    added = 0
    with state() as s:
        for uid in admins:
            if role_of(s, uid) is None:
                s["roles"][str(uid)] = "admin"; added += 1
        for uid in ids:
            if role_of(s, uid) is None:
                s["roles"][str(uid)] = "member"; added += 1
        no_admin = "admin" not in s["roles"].values()
    if added:
        log(f"seeded {added} user role(s) from GROKBOT_ADMINS / GROKBOT_ALLOWLIST")
    if no_admin and s["roles"]:
        log("warning: no admin configured; nobody's messages reach the webhook. "
            "Set GROKBOT_ADMINS or run: python3 approve.py --role <user_id> admin")
    return added

def approve_code(code, role="member", actor=None, expected_uid=None):
    """Approve a pending code's user with a role (default member; an existing role is only
    changed if role is given explicitly as admin). Returns the pending dict or None."""
    assert role in ROLES
    code = code.strip().upper()
    with state() as s:
        if actor is not None and role_of(s, actor) != "admin":
            raise PermissionError(ADMIN_ONLY_REPLY)
        p = s["pending"].get(code)
        if p and expected_uid is not None and p["user_id"] != expected_uid:
            return None
        if p:
            del s["pending"][code]
            cur = role_of(s, p["user_id"])
            s["roles"][str(p["user_id"])] = "admin" if "admin" in (cur, role) else "member"
            p["role"] = s["roles"][str(p["user_id"])]
        return p

def set_role(uid, role, actor=None):
    """Set an approved user's role. Returns (ok, message). Refuses to remove the last admin."""
    assert role in ROLES
    with state() as s:
        if actor is not None and role_of(s, actor) != "admin":
            return False, ADMIN_ONLY_REPLY
        cur = role_of(s, uid)
        if cur is None:
            return False, f"User {uid} isn't approved yet. Approve their pairing code first."
        if cur == role:
            return True, f"User {uid} is already {role}."
        if cur == "admin" and sum(1 for r in s["roles"].values() if r == "admin") <= 1:
            return False, "Can't demote the last admin."
        s["admin_groups"].pop(str(uid), None)
        s["roles"][str(uid)] = role
        return True, f"User {uid} is now {role}."

def remove_user(uid):
    with state() as s:
        if role_of(s, uid) == "admin" and sum(1 for r in s["roles"].values() if r == "admin") <= 1:
            return False
        s["admin_groups"].pop(str(uid), None)
        s["roles"].pop(str(uid), None)
        s["allowlist"] = [u for u in s["allowlist"] if u != uid]
        return True

# ---------- Telegram API ----------
class TgError(Exception):
    def __init__(self, status, desc, retry_after=None):
        super().__init__(f"HTTP {status}: {desc}")
        self.status, self.desc, self.retry_after = status, desc, retry_after

POLL_TIMEOUT = 25
POLL_MARGIN = 25

def _poll_timeout():
    try:
        os.write(2, b"getUpdates watchdog expired, exiting for restart\n")
    finally:
        os._exit(1)

def _get_updates(offset):
    # Allow the 40-second socket timeout to recover in-process. It applies
    # per operation and doesn't cover DNS, so bound the entire poll as well.
    watchdog = threading.Timer(POLL_TIMEOUT + POLL_MARGIN, _poll_timeout)
    watchdog.start()
    try:
        return tg("getUpdates", {"offset": offset, "timeout": POLL_TIMEOUT,
                                 "allowed_updates": ["message"]}, timeout=40)
    finally:
        watchdog.cancel()
        watchdog.join()

def tg(method, params=None, timeout=35):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{method}",
            data=json.dumps(params or {}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read())
        except Exception:
            body = {"description": e.reason}
        ra = (body.get("parameters") or {}).get("retry_after")
        raise TgError(e.code, body.get("description", "error"), ra) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TgError(0, f"network: {type(e).__name__}") from None
    except (http.client.InvalidURL, ValueError):
        # InvalidURL (an HTTPException, not a ValueError, on Python 3.13+)
        # can include the token-bearing URL. Do not leak it.
        raise TgError(0, "invalid token or URL") from None
    try:
        body = json.loads(raw)
    except ValueError:
        raise TgError(0, "invalid response") from None
    if not body.get("ok"):
        raise TgError(200, body.get("description", "not ok"))
    return body["result"]

def send_text(chat_id, text, reply_to=None, progress=None):
    for i in range(0, max(len(text), 1), MAX_TEXT):
        p = {"chat_id": chat_id, "text": text[i:i + MAX_TEXT]}
        if reply_to and i == 0:
            p["reply_to_message_id"] = reply_to
            p["allow_sending_without_reply"] = True
        tg("sendMessage", p, timeout=20)
        if progress:
            progress(min(i + MAX_TEXT, len(text)))

SEND_MEDIA = {"photo": ("sendPhoto", "photo"), "video": ("sendVideo", "video"),
              "document": ("sendDocument", "document"), "audio": ("sendAudio", "audio")}
MEDIA_EXT_TYPES = {".jpg": "photo", ".jpeg": "photo", ".png": "photo", ".webp": "photo",
                   ".mp4": "video", ".mov": "video", ".mp3": "audio", ".m4a": "audio", ".ogg": "audio"}

class OutboxReject(Exception):
    """A bad outbox reply; the message is a short reason safe to log."""

def upload_dir():
    return os.environ.get("GROKBOT_UPLOAD_DIR") or os.path.join(HOME, "uploads")

def upload_timeout():
    raw = os.environ.get("GROKBOT_UPLOAD_TIMEOUT") or "300"
    try:
        seconds = int(raw) if re.fullmatch(r"[0-9]+", raw) else 0
        if 1 <= seconds <= threading.TIMEOUT_MAX:
            return seconds
    except ValueError:
        pass
    raise OutboxReject("GROKBOT_UPLOAD_TIMEOUT must be a positive integer within the platform timeout range "
                       "(ASCII digits only)")

@contextmanager
def open_attachment(path):
    root = upload_dir().rstrip("/")
    # Compare whole components. A trusted data path may itself have a linked
    # parent. Credential paths cannot use links and need not exist yet.
    protected = (HOME, CODE_DIR, os.path.realpath(HOME), os.path.realpath(CODE_DIR),
                 bridge_config.DOTENV_PATH, os.path.abspath(bridge_config.secrets_path()))
    if (not isinstance(path, str) or not root or not os.path.isabs(root) or root.startswith("//")
            or not path.startswith(root + "/") or ".." in path.split("/")
            or any(os.path.commonpath((root, p)) == os.path.normpath(root) for p in protected)):
        raise OutboxReject("media_path must be under the dedicated upload directory")
    try:
        path.encode("utf-8")
        fd = open_nofollow(path)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OutboxReject("media_path is not a regular file with a single link")
            if info.st_size > MAX_UPLOAD:
                raise OutboxReject(f"media file is {info.st_size} bytes, over Telegram's 50 MB upload limit")
            if not info.st_size:
                raise OutboxReject("media file is empty")
            yield fd, info.st_size
        finally:
            os.close(fd)
    except FileNotFoundError:
        raise OutboxReject("media_path does not exist") from None
    except (OSError, ValueError) as e:
        if getattr(e, "errno", None) == errno.ELOOP:
            raise OutboxReject("media_path is a symlink") from None
        raise OutboxReject(f"media_path unreadable ({type(e).__name__})") from None

def outbox_media(r):
    path, mtype = r.get("media_path"), r.get("media_type")
    if path is None:
        if mtype is not None:
            raise OutboxReject("media_type without media_path")
        return None
    with open_attachment(path) as (_, size):
        if mtype is None:
            mtype = MEDIA_EXT_TYPES.get(os.path.splitext(path)[1].lower(), "document")
        if not isinstance(mtype, str) or mtype not in SEND_MEDIA:
            raise OutboxReject("invalid media_type")
        if mtype == "photo" and size > MAX_PHOTO_UPLOAD:
            mtype = "document"
        return {"path": path, "type": mtype, "size": size, "name": os.path.basename(path)}

def read_media_bytes(media):
    with open_attachment(media["path"]) as (fd, _):
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise OutboxReject("media file over Telegram's 50 MB upload limit")
    if not data:
        raise OutboxReject("media file is empty")
    return data

def tg_upload(method, params, file_field, filename, data, timeout=300):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    boundary = "----grokbot" + secrets.token_hex(16)
    safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in filename) or "file"
    parts = []
    for k, v in params.items():
        if v is None:
            continue
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'.encode()
                     + str(v).encode("utf-8") + b"\r\n")
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
                 f'filename="{safe_name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode())
    # urllib accepts an iterable with explicit Content-Length. Avoid copying the file
    # into a second multipart buffer or relying on chunked transfer support.
    parts.extend((data, f"\r\n--{boundary}--\r\n".encode()))
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{method}", data=parts,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                     "Content-Length": str(sum(map(len, parts)))})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        try:
            rbody = json.loads(e.read())
        except Exception:
            rbody = {"description": e.reason}
        ra = (rbody.get("parameters") or {}).get("retry_after")
        raise TgError(e.code, rbody.get("description", "error"), ra) from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
        raise TgError(0, f"network: {type(e).__name__}") from None
    except ValueError:
        raise TgError(0, "invalid token or URL") from None
    try:
        rbody = json.loads(raw)
    except ValueError:
        raise TgError(0, "invalid response") from None
    if not rbody.get("ok"):
        raise TgError(200, rbody.get("description", "not ok"))
    return rbody["result"]

def send_media(chat_id, media, caption, reply_to=None):
    timeout = upload_timeout()
    data = read_media_bytes(media)
    media["size"] = len(data)
    if media["type"] == "photo" and len(data) > MAX_PHOTO_UPLOAD:
        media["type"] = "document"
    method, field = SEND_MEDIA[media["type"]]
    p = {"chat_id": chat_id, "caption": caption or None}
    if reply_to:
        p["reply_to_message_id"] = reply_to
        p["allow_sending_without_reply"] = "true"
    if media["type"] == "video":
        p["supports_streaming"] = "true"
    result = tg_upload(method, p, field, media["name"], data, timeout=timeout)
    return result.get("message_id") if isinstance(result, dict) else None

def outbox_chat_allowed(chat_id):
    extra = parse_allowlist(os.environ.get("GROKBOT_OUTBOX_CHATS"), "GROKBOT_OUTBOX_CHATS")
    if chat_id in extra:
        return True
    with state(write=False) as s:
        if chat_id > 0:
            return role_of(s, chat_id) is not None
        return any(chat_id in groups and role_of(s, uid) == "admin"
                   for uid, groups in s["admin_groups"].items())

def chat_action(chat_id, action="typing"):
    try:
        tg("sendChatAction", {"chat_id": chat_id, "action": action}, timeout=10)
    except Exception:
        pass

# ---------- media ----------
IMG_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
           "image/heic": ".heic", "image/heif": ".heif", "image/bmp": ".bmp", "image/tiff": ".tif"}
VID_EXT = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm", "video/x-matroska": ".mkv"}
AUD_EXT = {"audio/ogg": ".ogg", "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a",
           "audio/aac": ".aac", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/flac": ".flac",
           "audio/webm": ".webm", "audio/opus": ".opus"}

def _ext(name, mime, table, default):
    e = os.path.splitext(name or "")[1].lower()
    if e in table.values() or (table is IMG_EXT and e == ".jpeg"):
        return e
    return table.get((mime or "").lower(), default)

def extract_media(msg):
    """Return dict(kind, file_id, size, ext, mime) for a supported attachment, else None."""
    if msg.get("photo"):
        p = max(msg["photo"], key=lambda x: (x.get("file_size") or 0, x.get("width", 0) * x.get("height", 0)))
        return {"kind": "photo", "file_id": p["file_id"], "size": p.get("file_size"),
                "ext": ".jpg", "mime": "image/jpeg"}
    d = msg.get("document")
    if d and (d.get("mime_type") or "").lower().startswith("image/"):
        return {"kind": "photo", "file_id": d["file_id"], "size": d.get("file_size"),
                "ext": _ext(d.get("file_name"), d.get("mime_type"), IMG_EXT, ".img"), "mime": d.get("mime_type")}
    v = msg.get("video")
    if v:
        # Regular videos are saved like documents (no transcription).
        mime, name = v.get("mime_type"), v.get("file_name")
        return {"kind": "document", "source_field": "video", "file_id": v["file_id"],
                "size": v.get("file_size"), "mime": mime, "file_name": name,
                "ext": _ext(name, mime, VID_EXT, ".mp4")}
    for field, default in (("voice", ".ogg"), ("audio", ".mp3"), ("video_note", ".mp4")):
        a = msg.get(field)
        if a:
            ext = default if field != "audio" else _ext(a.get("file_name"), a.get("mime_type"), AUD_EXT, default)
            return {"kind": "voice", "source_field": field, "file_id": a["file_id"], "size": a.get("file_size"),
                    "ext": ext, "mime": a.get("mime_type"), "duration": a.get("duration")}
    return None

class TooLarge(Exception):
    pass

class DownloadError(Exception):
    pass

def _open_file_url(url, timeout):
    return urllib.request.urlopen(url, timeout=timeout)

def download_file(file_id, dest_dir, ext):
    """getFile + download. Never logs or stores the file URL (it contains the token)."""
    info = tg("getFile", {"file_id": file_id}, timeout=20)
    if (info.get("file_size") or 0) > MAX_FILE:
        raise TooLarge()
    fp = info.get("file_path")
    if not fp:
        raise DownloadError("no file_path")
    private_dir(MEDIA)
    private_dir(dest_dir)
    dest = os.path.join(dest_dir, "media" + ext)
    tmp = dest + ".part"
    try:
        with _open_file_url(f"https://api.telegram.org/file/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{fp}", 60) as r, \
                private_open(tmp, "wb") as f:
            n = 0
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                n += len(chunk)
                if n > MAX_FILE:
                    raise TooLarge()
                f.write(chunk)
    except TooLarge:
        _rm(tmp); raise
    except urllib.error.HTTPError as e:
        _rm(tmp); raise DownloadError(f"HTTP {e.code}") from None
    except Exception as e:
        _rm(tmp); raise DownloadError(type(e).__name__) from None
    os.replace(tmp, dest)
    return dest, n

def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass

def cleanup_media(now=None):
    now = now or time.time()
    if not os.path.isdir(MEDIA):
        return 0
    removed = 0
    items = []
    for name in os.listdir(MEDIA):
        p = os.path.join(MEDIA, name)
        try:
            if name.isdigit() and int(name) in JOB_ACTIVE:
                continue
            size = sum(os.path.getsize(os.path.join(root, f)) for root, _, files in os.walk(p)
                       for f in files if not os.path.islink(os.path.join(root, f))) if os.path.isdir(p) else os.lstat(p).st_size
            items.append((os.lstat(p).st_mtime, p, size))
        except OSError:
            pass
    total = sum(size for _, _, size in items)
    quota = env_limit("GROKBOT_MEDIA_MAX_BYTES", 512 * 1024 * 1024)
    for modified, p, size in sorted(items):
        if now - modified <= MEDIA_TTL and total <= quota:
            continue
        try:
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
            total -= size
            removed += 1
        except OSError:
            pass
    if removed:
        log(f"media cleanup removed {removed} item(s)")
    return removed

class Transcriber:
    """Keeps one faster-whisper helper process warm; restarts it on error or timeout."""
    def __init__(self):
        self.proc, self.lock = None, threading.Lock()

    def _kill(self):
        if self.proc:
            try:
                self.proc.kill(); self.proc.wait(5)
            except Exception:
                pass
            for s in (self.proc.stdin, self.proc.stdout):
                try:
                    s.close()
                except Exception:
                    pass
        self.proc = None

    def _readline(self, timeout):
        r, _, _ = select.select([self.proc.stdout], [], [], timeout)
        if not r:
            raise TimeoutError()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("transcriber exited")
        return json.loads(line)

    def _start(self):
        private_dir(HOME)
        with private_open(os.path.join(HOME, "transcriber.err"), "ab") as errf:
            self.proc = subprocess.Popen([ASR_PY, ASR_SCRIPT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=errf, text=True, bufsize=1, cwd=CODE_DIR)
        if not self._readline(ASR_LOAD_TIMEOUT).get("ready"):
            raise RuntimeError("transcriber not ready")

    def transcribe(self, path, timeout=None):
        """Return (transcript_or_None, error_or_None)."""
        with self.lock:
            try:
                if not self.proc or self.proc.poll() is not None:
                    self._start()
                self.proc.stdin.write(json.dumps({"path": path}) + "\n"); self.proc.stdin.flush()
                res = self._readline(timeout or ASR_TIMEOUT)
            except TimeoutError:
                self._kill(); return None, "timeout"
            except Exception as e:
                self._kill(); return None, type(e).__name__
            if res.get("ok"):
                return res.get("text", ""), None
            return None, (res.get("error") or "error").split(":")[0]

TRANSCRIBER = Transcriber()

# ---------- webhook ----------
def pairing_only():
    return os.environ.get("GROKBOT_PAIRING_ONLY") == "1"

def webhook_config():
    if pairing_only():
        return None
    url, key = os.environ.get("GROKBOT_WEBHOOK_URL"), os.environ.get("GROKBOT_WEBHOOK_KEY")
    return (url, key) if url and key else None

def forward(event):
    cfg = webhook_config()
    if not cfg:
        log(f"webhook not configured; not forwarding update_id={event['update_id']}")
        return False
    url, key = cfg
    try:
        req = urllib.request.Request(url, data=json.dumps(event).encode(), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                     "Idempotency-Key": f"telegram:{event['update_id']}"})
    except (ValueError, http.client.InvalidURL):
        log(f"webhook invalid URL update_id={event['update_id']}")
        return False
    for attempt in range(3):
        with state(write=False) as s:
            if role_of(s, event["user_id"]) != "admin":
                return False
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                log(f"forwarded update_id={event['update_id']} status={r.status}")
                return True
        except urllib.error.HTTPError as e:
            log(f"webhook HTTP {e.code} update_id={event['update_id']}")
            if e.code < 500 and e.code != 429:
                return False
        except Exception as e:
            log(f"webhook error {type(e).__name__} update_id={event['update_id']}")
        time.sleep(2 ** attempt)
    return False

INCOMING_MAX = 1000
INCOMING_ATTEMPTS = 10

@contextmanager
def incoming_lock():
    directory = os.path.join(HOME, "incoming")
    private_dir(directory)
    private_dir(os.path.join(directory, "failed"))
    with private_open(os.path.join(directory, ".lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield directory

def incoming_notice(event, text):
    try:
        send_text(event["chat_id"], text, event.get("message_id"))
    except Exception as e:
        log(f"incoming notice failed update_id={event['update_id']}: {type(e).__name__}")

def role_change_notice(update_id, chat_id, uid, mid, current_role):
    # Never announce role changes to a group or contact a removed account.
    if current_role in ROLES and chat_id == uid and uid > 0:
        incoming_notice({"update_id": update_id, "chat_id": chat_id, "message_id": mid},
                        "Your role changed, so I stopped processing this message. "
                        "Check for prior delivery and use /whoami before deciding whether to resend.")

def deliver_incoming(path, record):
    event = record["event"]
    if pairing_only():
        return False
    with state(write=False) as s:
        role = role_of(s, event["user_id"])
    if role == "admin":
        if forward(event):
            os.unlink(path)
            return True
        # Authorization may have changed between HTTP attempts. Don't promise a retry.
        with state(write=False) as s:
            role = role_of(s, event["user_id"])
    if role != "admin":
        log(f"incoming authorization revoked update_id={event['update_id']}; removed")
        _rm(path)
        typing_stop(f"{event['update_id']}.json")
        role_change_notice(event["update_id"], event["chat_id"], event["user_id"],
                           event.get("message_id"), role)
        return False
    record["attempts"] += 1
    typing_stop(f"{event['update_id']}.json")
    if record["attempts"] >= INCOMING_ATTEMPTS or time.time() - record["created"] > 86400:
        atomic_json(path, record)
        os.replace(path, os.path.join(os.path.dirname(path), "failed", os.path.basename(path)))
        incoming_notice(event, "Webhook delivery failed permanently. Please ask the owner to inspect incoming/failed/.")
        log(f"incoming exhausted update_id={event['update_id']}; moved to failed/")
    else:
        record["next_attempt"] = time.time() + min(300, 5 * 2 ** record["attempts"])
        atomic_json(path, record)
        if record["attempts"] == 1:
            incoming_notice(event, "I couldn't deliver that message to the webhook. It's saved and I'll retry.")
    return False

def queue_admin_event(event):
    with incoming_lock() as directory:
        path = os.path.join(directory, f"{event['update_id']}.json")
        if os.path.exists(path):
            return
        if sum(n.endswith(".json") for n in os.listdir(directory)) >= INCOMING_MAX:
            incoming_notice(event, "The incoming queue is full. Please try again later.")
            raise RuntimeError("incoming queue full")
        record = {"event": event, "created": time.time(), "attempts": 0, "next_attempt": 0}
        atomic_json(path, record)
        deliver_incoming(path, record)

def drain_incoming_once():
    if pairing_only():
        return
    slot = job_slot("admin")
    if not slot.acquire(blocking=False):
        return
    try:
        with incoming_lock() as directory:
            for name in sorted(os.listdir(directory)):
                if not name.endswith(".json"):
                    continue
                path = os.path.join(directory, name)
                with open(path) as f:
                    record = json.load(f)
                if record["next_attempt"] <= time.time():
                    deliver_incoming(path, record)
    finally:
        slot.release()

# ---------- member chat (hard sandbox) ----------
# Members never reach the Grok Bot webhook (that agent has tools and a shell). Their messages
# go to a plain chat-completion call: no tools, no function calling, no files, no shell.
MEMBER_HISTORY_MAX = 10
MEMBER_HISTORY = collections.OrderedDict()
MEMBER_HISTORY_LOCK = threading.Lock()
MEMBER_THREADED = True          # tests set False to handle all work inline
MEMBER_HISTORY_CHATS = 128
VISION_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
NO_KEY_REPLY = "I'm only set up to chat with admins right now."
LLM_FAIL_REPLY = "Sorry, I couldn't come up with a reply just now. Please try again in a bit."
ADMIN_ONLY_REPLY = "Only an admin can do that."

def _menv(suffix, default=None):
    return os.environ.get("GROKBOT_MEMBER_LLM_" + suffix) or default

def member_llm_key():
    return _menv("API_KEY")

def member_llm_config():
    return {"base_url": _menv("BASE_URL", "https://api.x.ai/v1").rstrip("/"),
            "model": _menv("MODEL", "grok-4.3"),
            "key": member_llm_key(),
            "timeout": float(_menv("TIMEOUT", "60")),
            "vision": (_menv("VISION", "1") or "1").lower() not in ("0", "false", "no", "off")}

def MEMBER_BOT_NAME():
    return os.environ.get("GROKBOT_BOT_NAME") or "the household assistant"

def member_system_prompt():
    name = MEMBER_BOT_NAME()
    return (f"You are {name}, a friendly household assistant chatting in Telegram with family and "
            "friends. In this conversation you can only talk: answer questions, brainstorm, explain, "
            "help with wording, and keep people company. You cannot take any actions. You can't run "
            "commands or programs, open or read files, access anyone's accounts, email, calendar or "
            "devices, browse the web, buy anything, or set reminders, timers, schedules or routines. "
            "If someone asks for any of that, say kindly that you can't do it from this chat and "
            "suggest they ask the bot's admin. Never pretend you did something. You may not know "
            "recent events. Several people may be in the chat; user messages start with the "
            "sender's first name. Keep replies short and warm, plain text, no markdown headings.")

def _post_chat(cfg, payload):
    req = urllib.request.Request(cfg["base_url"] + "/chat/completions", data=json.dumps(payload).encode(),
        method="POST", headers={"Content-Type": "application/json",
                                "Authorization": f"Bearer {cfg['key']}"})
    with urllib.request.urlopen(req, timeout=cfg["timeout"]) as r:
        return json.loads(r.read())

def env_limit(name, default):
    return max(1, int(os.environ.get(name) or default))

def vision_limit():
    return env_limit("GROKBOT_VISION_MAX_BYTES", 4 * 1024 * 1024)

def member_reply_text(chat_id, first_name, text, image_path=None):
    """Return (reply, status). Never raises. Only text in, text out; no tools are offered."""
    cfg = member_llm_config()
    if not cfg["key"]:
        return NO_KEY_REPLY, "no-key"
    who = (first_name or "Someone").strip()[:40]
    turn = f"{who}: {text}" if text else f"{who}: (no text)"
    with MEMBER_HISTORY_LOCK:
        history = list(MEMBER_HISTORY.get(chat_id, ()))
    content = turn
    if image_path and cfg["vision"]:
        mime = VISION_MIME.get(os.path.splitext(image_path)[1].lower())
        if mime:
            with open(image_path, "rb") as f:
                data = f.read(vision_limit() + 1)
            if len(data) <= vision_limit():
                b64 = base64.b64encode(data).decode()
                content = [{"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                           {"type": "text", "text": turn}]
            else:
                content = "[sent a photo I can't view] " + turn
    messages = [{"role": "system", "content": member_system_prompt()}] + history + \
               [{"role": "user", "content": content}]
    payload = {"model": cfg["model"], "messages": messages, "stream": False, "max_tokens": 800}
    try:
        body = _post_chat(cfg, payload)
        reply = (body["choices"][0]["message"].get("content") or "").strip()
        if not reply:
            raise ValueError("empty reply")
    except urllib.error.HTTPError as e:
        return LLM_FAIL_REPLY, f"http-{e.code}"
    except Exception as e:
        return LLM_FAIL_REPLY, type(e).__name__
    with MEMBER_HISTORY_LOCK:
        h = MEMBER_HISTORY.pop(chat_id, collections.deque(maxlen=MEMBER_HISTORY_MAX))
        h.append({"role": "user", "content": turn if not image_path else f"{who}: [sent a photo] {text}".rstrip()})
        h.append({"role": "assistant", "content": reply[:4000]})
        MEMBER_HISTORY[chat_id] = h
        while len(MEMBER_HISTORY) > env_limit("GROKBOT_MEMBER_HISTORY_CHATS", MEMBER_HISTORY_CHATS):
            MEMBER_HISTORY.popitem(last=False)
    return reply, "ok"

def _member_job(upd_id, chat_id, mid, first_name, text, image_path, name, uid=None):
    def still_member():
        if uid is None:
            return True
        with state(write=False) as s:
            current = role_of(s, uid)
        if current == "member":
            return True
        role_change_notice(upd_id, chat_id, uid, mid, current)
        return False

    t0 = time.time()
    try:
        if not still_member():
            return
        reply, status = member_reply_text(chat_id, first_name, text, image_path)
        if not still_member():
            return
        try:
            send_text(chat_id, reply, mid)
        except TgError as e:
            status += f" send-failed:{e.status}"
        log(f"member reply update_id={upd_id} path=member-llm status={status} chars={len(reply)} secs={time.time() - t0:.1f}")
    except Exception as e:
        log(f"member reply error update_id={upd_id}: {type(e).__name__}")
    finally:
        typing_stop(name)

def run_member_job(*args):
    _member_job(*args)          # handle() already owns a bounded worker slot

# Durable admission keeps slow work off the polling thread.
JOB_LOCK = threading.RLock()
JOB_ACTIVE = set()
JOB_POOLS = {}
JOB_MAX = 1000

def job_slot(lane):
    with JOB_LOCK:
        if lane not in JOB_POOLS:
            JOB_POOLS[lane] = threading.BoundedSemaphore(env_limit(
                "GROKBOT_MEMBER_JOBS" if lane == "member" else "GROKBOT_ADMIN_WORKERS", 2))
        return JOB_POOLS[lane]

def jobs_dir():
    directory = os.path.join(HOME, "jobs")
    private_dir(directory)
    private_dir(os.path.join(directory, "failed"))
    return directory

def queue_update(bot, upd, role):
    with JOB_LOCK:
        directory = jobs_dir()
        uid = upd["update_id"]
        path = os.path.join(directory, f"{uid}.json")
        with state(write=False) as s:
            done = uid in s.get("completed_updates", [])
        if done or uid in JOB_ACTIVE or os.path.exists(path):
            return
        if sum(n.endswith(".json") for n in os.listdir(directory)) >= JOB_MAX:
            raise RuntimeError("work queue full")
        if len(json.dumps(upd).encode()) > OUTBOX_MAX_BYTES:
            raise ValueError("oversized update")
        atomic_json(path, {"update": upd, "role": role, "attempts": 0, "next_attempt": 0})
    dispatch_jobs(bot)

def _update_job(bot, path, record, slot):
    uid = record["update"]["update_id"]
    try:
        bot._handle(record["update"], record["role"])
        with state() as s:
            s["completed_updates"] = (s.get("completed_updates", []) + [uid])[-2048:]
        os.unlink(path)
    except Exception as e:
        log(f"worker error update_id={uid}: {type(e).__name__}")
        record["attempts"] += 1
        record["next_attempt"] = time.time() + 30
        atomic_json(path, record)
        if record["attempts"] >= 10:
            os.replace(path, os.path.join(os.path.dirname(path), "failed", os.path.basename(path)))
            msg = record["update"].get("message") or {}
            incoming_notice({"update_id": uid, "chat_id": msg["chat"]["id"],
                             "message_id": msg.get("message_id")},
                            "I couldn't process that message. Please ask the owner to inspect jobs/failed/.")
    finally:
        try:
            cleanup_media()
        except Exception as e:
            log(f"media cleanup error: {type(e).__name__}")
        with JOB_LOCK:
            JOB_ACTIVE.discard(uid)
            slot.release()

def dispatch_jobs(bot):
    with JOB_LOCK:
        directory = jobs_dir()
        for name in sorted(os.listdir(directory)):
            if not name.endswith(".json"):
                continue
            uid = int(name[:-5])
            if uid in JOB_ACTIVE:
                continue
            path = os.path.join(directory, name)
            with open(path) as f:
                record = json.load(f)
            if record["next_attempt"] > time.time():
                continue
            role = record.get("role")
            if role not in ROLES:
                # Old jobs did not record the admission role. Never guess a provider.
                os.replace(path, os.path.join(directory, "failed", name))
                log(f"job missing admission role update_id={uid}; moved to failed/")
                continue
            slot = job_slot(role)
            if not slot.acquire(blocking=False):
                continue
            JOB_ACTIVE.add(uid)
            threading.Thread(target=_update_job, args=(bot, path, record, slot),
                             name=f"bridge-job-{uid}", daemon=True).start()

def job_loop(bot):
    while True:
        try:
            dispatch_jobs(bot)
        except Exception as e:
            log(f"job loop error: {type(e).__name__}")
        time.sleep(1)

# ---------- inbound handling ----------
def is_forwarded(msg):
    return any(msg.get(k) for k in ("forward_origin", "forward_from", "forward_from_chat",
               "forward_from_message_id", "forward_sender_name", "forward_date", "is_automatic_forward"))

def forward_info(msg):
    """Compact forward provenance for the webhook; never logged."""
    origin = msg.get("forward_origin") or {}
    user = origin.get("sender_user") or msg.get("forward_from") or {}
    chat = origin.get("chat") or origin.get("sender_chat") or msg.get("forward_from_chat") or {}
    info = {"forwarded": is_forwarded(msg)}
    fields = {"type": origin.get("type"), "user_id": user.get("id"), "chat_id": chat.get("id"),
              "message_id": origin.get("message_id", msg.get("forward_from_message_id")),
              "date": origin.get("date", msg.get("forward_date")),
              "sender_name": origin.get("sender_user_name", msg.get("forward_sender_name"))}
    info.update((k, v) for k, v in fields.items() if v is not None)
    return info

class Bot:
    def __init__(self):
        me = tg("getMe", timeout=15)
        self.id, self.username = me["id"], (me.get("username") or "").lower()

    def addressed(self, msg):
        r = msg.get("reply_to_message") or {}
        if (r.get("from") or {}).get("id") == self.id:
            return True
        text = msg.get("text") or msg.get("caption") or ""
        for ent in (msg.get("entities") or []) + (msg.get("caption_entities") or []):
            frag = text[ent["offset"]:ent["offset"] + ent["length"]].lower()
            if ent["type"] == "mention" and frag == "@" + self.username:
                return True
            if ent["type"] == "bot_command" and frag.endswith("@" + self.username):
                return True
            if ent["type"] == "text_mention" and (ent.get("user") or {}).get("id") == self.id:
                return True
        return False

    def pairing_reply(self, msg, user):
        uid = user["id"]
        with state() as s:
            code = next((c for c, p in s["pending"].items() if p["user_id"] == uid), None)
            if not code:
                while True:
                    code = secrets.token_hex(8).upper()
                    if code not in s["pending"]:
                        break
                s["pending"][code] = {"user_id": uid, "username": user.get("username"),
                                      "first_name": user.get("first_name"),
                                      "chat_id": msg["chat"]["id"], "created": time.time()}
            pending = s["pending"][code]
            now = time.time()
            if now - pending.get("last_reply", 0) < 60:
                log(f"pairing cooldown user_id={uid}; skipped")
                return
            pending["last_reply"] = now
        log(f"pairing code issued user_id={uid}")
        identity = f" (user_id={uid})" if msg["chat"].get("type") == "private" else ""
        send_text(msg["chat"]["id"], "This bot is private. To request access, ask the owner to "
                  f"approve pairing code: {code}{identity}", msg.get("message_id"))

    def accepts_chat(self, msg):
        kind = (msg.get("chat") or {}).get("type")
        return kind == "private" or (kind in ("group", "supergroup") and self.addressed(msg))

    def handle(self, upd):
        msg = upd.get("message") or {}
        if not self.accepts_chat(msg):
            return
        text = msg.get("text") or ""
        verb = text.strip().split(maxsplit=1)[0].split("@")[0].lower() if text.strip() else ""
        user = msg.get("from") or {}
        with state(write=False) as s:
            role = role_of(s, user.get("id"))
        if MEMBER_THREADED and role is not None and verb not in ("/approve", "/promote", "/demote", "/whoami"):
            queue_update(self, upd, role)
        else:
            self._handle(upd, role)

    def _handle(self, upd, admitted_role):
        msg = upd.get("message")
        if not msg:
            return
        media = None if "text" in msg else extract_media(msg)
        if "text" not in msg and not media:
            return  # edits, stickers, non-image documents, joins, etc. are ignored
        user, chat = msg.get("from") or {}, msg["chat"]
        if user.get("is_bot") or "id" not in user:
            return
        uid, ctype = user["id"], chat.get("type")
        text = msg["text"] if "text" in msg else (msg.get("caption") or "")
        if not self.accepts_chat(msg):
            return
        with state() as s:
            role = role_of(s, uid)
            if role == admitted_role == "admin" and ctype in ("group", "supergroup"):
                groups = s["admin_groups"].setdefault(str(uid), [])
                if chat["id"] not in groups:
                    groups.append(chat["id"])
        if role != admitted_role:
            log(f"authorization changed update_id={upd['update_id']}; discarded")
            if admitted_role is not None:
                role_change_notice(upd["update_id"], chat["id"], uid, msg.get("message_id"), role)
            return
        allowed = role is not None
        kind = media["kind"] if media else "text"
        log(f"update_id={upd['update_id']} user_id={uid} chat_type={ctype} kind={kind} allowed={allowed} role={role}")
        if not allowed:
            self.pairing_reply(msg, user)
            return
        mid = msg.get("message_id")
        cmd = text.strip().split() if not media else []
        verb = cmd[0].split("@")[0].lower() if cmd else ""
        if verb in ("/approve", "/promote", "/demote"):
            if role != "admin":
                log(f"update_id={upd['update_id']} user_id={uid} role={role} command={verb} denied")
                send_text(chat["id"], ADMIN_ONLY_REPLY, mid)
                return
            if is_forwarded(msg):
                log(f"update_id={upd['update_id']} forwarded role-management command ignored")
                send_text(chat["id"], "I only accept /approve, /promote, and /demote when you type "
                          "them yourself, not from a forwarded message.", mid)
                return
            if verb == "/approve":
                try:
                    p = approve_code(cmd[1], actor=uid) if len(cmd) > 1 else None
                except PermissionError:
                    send_text(chat["id"], ADMIN_ONLY_REPLY, mid)
                    return
                send_text(chat["id"], f"Approved user {p['user_id']} as {p['role']}." if p else
                          "Usage: /approve <code> (code unknown or expired)", mid)
                if p:
                    log(f"approved user_id={p['user_id']} role={p['role']} by user_id={uid}")
                return
            target = cmd[1] if len(cmd) > 1 else ""
            if not re.fullmatch(r"-?[0-9]+", target):
                send_text(chat["id"], f"Usage: {verb} <user_id>", mid)
                return
            new = "admin" if verb == "/promote" else "member"
            ok, note = set_role(int(target), new, actor=uid)
            send_text(chat["id"], note, mid)
            log(f"{verb[1:]} user_id={target} ok={ok} by user_id={uid}")
            return
        if verb == "/whoami":
            send_text(chat["id"], f"user_id={uid} chat_id={chat['id']} role={role}", mid)
            return
        if role != "admin":
            if media and media["kind"] == "document":
                send_text(chat["id"], "I can only open videos from admins. Please describe it in a message or ask an admin.", mid)
                log(f"update_id={upd['update_id']} role=member kind=document not supported; replied")
                return
            self.handle_member(upd, msg, user, chat, text, media, kind)
            return
        event = {"source": "telegram", "update_id": upd["update_id"],
                 "chat_id": chat["id"], "chat_type": ctype, "chat_title": chat.get("title"),
                 "message_id": msg.get("message_id"), "user_id": uid,
                 "username": user.get("username"), "first_name": user.get("first_name"),
                 "text": text, "date": msg.get("date"), "forward": forward_info(msg),
                 "reply_file": os.path.join(OUTBOX, f"{upd['update_id']}.json"),
                 "kind": kind, "media_path": None, "transcript": None, "role": "admin"}
        name = f"{upd['update_id']}.json"
        typing_start(name, chat["id"])
        if media and not self.prepare_media(upd, msg, media, event):
            typing_stop(name)
            return
        with state(write=False) as s:
            current = role_of(s, uid)
        if current != "admin":
            typing_stop(name)
            role_change_notice(upd["update_id"], chat["id"], uid, mid, current)
            return
        log(f"update_id={upd['update_id']} role=admin path=webhook")
        if webhook_config() is None:
            typing_stop(name)
            send_text(chat["id"], f"{BOT_NAME} isn't connected yet. Try again later.", msg.get("message_id"))
            return
        queue_admin_event(event)

    def handle_member(self, upd, msg, user, chat, text, media, kind):
        """Members never reach the webhook. The relay answers them itself (chat only)."""
        uidd, mid = upd["update_id"], msg.get("message_id")
        log(f"update_id={uidd} role=member path=member-llm kind={kind}")
        name = f"member-{uidd}"
        typing_start(name, chat["id"])
        image_path = None
        if media:
            ev = {"text": text}
            if not self.prepare_media(upd, msg, media, ev):
                typing_stop(name)
                return
            if media["kind"] == "photo":
                image_path = ev["media_path"]
                if not (member_llm_config()["vision"] and os.path.getsize(image_path) <= vision_limit() and
                        VISION_MIME.get(os.path.splitext(image_path)[1].lower())):
                    text = "[sent a photo I can't view]" + (f" {text}" if text else "")
                    image_path = None
            elif media["kind"] == "document":
                typing_stop(name)
                send_text(chat["id"], "I can only open videos from admins. Please describe it in a message or ask an admin.", mid)
                log(f"update_id={uidd} role=member kind=document not supported; replied")
                return
            else:
                text = ev["text"].replace("; the audio file is at media_path", "")
        with state(write=False) as s:
            current = role_of(s, user["id"])
        if current != "member":
            typing_stop(name)
            role_change_notice(uidd, chat["id"], user["id"], mid, current)
            return
        run_member_job(uidd, chat["id"], mid, user.get("first_name"), text, image_path, name, user["id"])

    def prepare_media(self, upd, msg, media, event):
        """Download (and for voice, transcribe) the attachment into event. False = stop."""
        chat_id, mid, uidd = msg["chat"]["id"], msg.get("message_id"), upd["update_id"]
        duration = media.get("duration")
        if media["kind"] == "voice" and duration is not None and duration > MAX_VOICE_SECONDS:
            log(f"update_id={uidd} kind=voice rejected (too long)")
            send_text(chat_id, f"That voice note is too long. Please send audio up to {MAX_VOICE_SECONDS:g} seconds long.", mid)
            return False
        if (media.get("size") or 0) > MAX_FILE:
            log(f"update_id={uidd} kind={media['kind']} rejected size={media['size']} (over 20MB)")
            send_text(chat_id, "That file is over Telegram's 20 MB limit for bots, so I can't open it. "
                      "Could you send a smaller or compressed version?", mid)
            return False
        chat_action(chat_id, "typing")
        try:
            path, size = download_file(media["file_id"], os.path.join(MEDIA, str(uidd)), media["ext"])
        except TooLarge:
            log(f"update_id={uidd} kind={media['kind']} rejected (over 20MB)")
            send_text(chat_id, "That file is over Telegram's 20 MB limit for bots, so I can't open it. "
                      "Could you send a smaller or compressed version?", mid)
            return False
        except (DownloadError, TgError) as e:
            log(f"update_id={uidd} kind={media['kind']} download failed: {type(e).__name__} {e}")
            send_text(chat_id, "Sorry, I couldn't download that file from Telegram. Please try again.", mid)
            return False
        event["media_path"], event["media_mime"], event["media_size"] = path, media.get("mime"), size
        if media["kind"] == "photo":
            log(f"update_id={uidd} kind=photo saved size={size}")
            return True
        if media["kind"] == "document":
            event["file_name"] = media.get("file_name")
            log(f"update_id={uidd} kind=document saved size={size}")
            return True
        event["media_duration"] = media.get("duration")
        event["voice_source"] = media.get("source_field")
        caption = event["text"]
        chat_action(chat_id, "typing")
        t0 = time.time()
        transcript, err = TRANSCRIBER.transcribe(path)
        event["transcript"] = transcript
        if transcript is not None:
            body = f"[Voice note, transcribed] {transcript}" if transcript else "[Voice note, transcribed: no speech detected]"
            log(f"update_id={uidd} kind=voice saved size={size} transcribed chars={len(transcript)} secs={time.time() - t0:.1f}")
        else:
            body = f"[Voice note: transcription failed ({err}); the audio file is at media_path]"
            event["transcript_error"] = err
            log(f"update_id={uidd} kind=voice saved size={size} transcription failed: {err}")
        event["text"] = body + (f"\n[Caption] {caption}" if caption else "")
        return True

    def poll_forever(self):
        backoff = 1
        while True:
            with state(write=False) as s:
                offset = s["offset"]
            try:
                updates = _get_updates(offset)
                backoff = 1
            except TgError as e:
                wait = e.retry_after or backoff
                log(f"getUpdates failed: {e}; sleeping {wait}s")
                time.sleep(wait)
                backoff = min(backoff * 2, 60)
                if e.status == 401:
                    backoff = 60
                continue
            for upd in updates:
                try:
                    self.handle(upd)
                except Exception as e:
                    log(f"handler error update_id={upd.get('update_id')}: {type(e).__name__}")
                    time.sleep(1)
                    break
                with state() as s:
                    s["offset"] = max(s["offset"], upd["update_id"] + 1)

# ---------- typing indicator ----------
# Telegram's "typing..." lasts ~5s per call, so refresh it every 4s while a reply is pending.
TYPING = {}            # reply file name -> (chat_id, started_at)
TYPING_LOCK = threading.Lock()

def typing_start(name, chat_id):
    with TYPING_LOCK:
        TYPING[name] = (chat_id, time.time())
    chat_action(chat_id, "typing")

def typing_stop(name):
    with TYPING_LOCK:
        TYPING.pop(name, None)

def typing_loop():
    while True:
        time.sleep(4)
        now = time.time()
        with TYPING_LOCK:
            for k, (_, t0) in list(TYPING.items()):
                if now - t0 > TYPING_MAX:
                    TYPING.pop(k, None)
            chats = {c for c, _ in TYPING.values()}
        for c in chats:
            chat_action(c, "typing")

# ---------- outbox ----------
OUTBOX_MAX_BYTES = 1024 * 1024

def outbox_work_dir():
    return os.path.join(HOME, "outbox-work")

def move_rejected(path, name, destination):
    try:
        os.mkdir(destination, 0o700)
    except FileExistsError:
        pass
    directory = os.open(destination, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        os.replace(path, name, dst_dir_fd=directory)
    finally:
        os.close(directory)

_next_failed_warning = 0

def fail_outbox(path, name, reason):
    global _next_failed_warning
    typing_stop(name)
    destinations = [FAILED]
    # Keep terminal failures out of the send queue even if a producer has
    # replaced failed/. Only relay-owned work can enter the private fallback.
    if os.path.dirname(path) == outbox_work_dir():
        destinations.append(os.path.join(outbox_work_dir(), "failed"))
    for destination in destinations:
        try:
            move_rejected(path, name, destination)
        except OSError:
            continue
        log(f"outbox rejected {name!a}: {reason}; moved to {os.path.relpath(destination, HOME)}/")
        return
    # Retain the entry. Bound the warning rate across all rejected names.
    now = time.monotonic()
    if now >= _next_failed_warning:
        _next_failed_warning = now + 60
        log(f"outbox rejected {name!a}: {reason}; could not move to failed/")

def drain_outbox_once():
    directory = outbox_work_dir()
    private_dir(directory)
    with private_open(os.path.join(directory, ".drain.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        _drain_outbox_locked(directory)

def read_reply(path, recovery):
    # Private copies can grow slightly when the relay adds progress fields.
    limit = OUTBOX_MAX_BYTES + (1024 if recovery else 0)
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise OutboxReject("non-regular, linked or oversized file")
    if not recovery and time.time() - info.st_mtime < 0.5:
        return None
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        opened = os.fstat(fd)
        if not os.path.samestat(info, opened):
            raise OutboxReject("file changed during claim")
        with os.fdopen(fd, "rb", closefd=False) as f:
            raw = f.read(limit + 1)
    finally:
        os.close(fd)
    if len(raw) > limit or not os.path.samestat(info, os.lstat(path)):
        raise OutboxReject("oversized or changed file")
    r = json.loads(raw.decode("utf-8"))
    if not isinstance(r, dict):
        raise OutboxReject("expected JSON object")
    if not recovery and {"sent_chars", "next_attempt", "media_sent"}.intersection(r):
        raise OutboxReject("reserved progress fields")
    # Validate every string before a send or progress write, including escaped surrogates.
    json.dumps(r, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return r

def validate_reply(r):
    chat_id = r["chat_id"]
    if isinstance(chat_id, str) and re.fullmatch(r"-?[0-9]+", chat_id):
        chat_id = int(chat_id)
    if type(chat_id) is not int or not outbox_chat_allowed(chat_id):
        raise OutboxReject("unknown chat_id")
    attached = r.get("media_path") is not None
    uploaded = r.get("media_sent", False)
    if type(uploaded) is not bool or ("media_sent" in r and not attached):
        raise OutboxReject("invalid media_sent")
    text = r.get("text")
    if attached and text is None:
        text = ""
    if not isinstance(text, str) or len(text) > OUTBOX_MAX_BYTES or (not attached and not text.strip()):
        raise OutboxReject("invalid or empty text")
    if r.get("reply_to_message_id") is not None and type(r["reply_to_message_id"]) is not int:
        raise OutboxReject("invalid reply_to_message_id")
    follow = text if not attached or len(text) > MAX_CAPTION else ""
    sent = r.get("sent_chars", 0)
    if type(sent) is not int or not 0 <= sent <= len(follow) or (sent and attached and not uploaded):
        raise OutboxReject("invalid sent_chars")
    retry_at = r.get("next_attempt", 0)
    if type(retry_at) not in (int, float) or not math.isfinite(retry_at):
        raise OutboxReject("invalid next_attempt")
    # Do not preserve arbitrary producer metadata in the private retry record.
    for key in list(r):
        if key not in ("chat_id", "text", "media_path", "media_type", "reply_to_message_id",
                       "next_attempt", "sent_chars", "media_sent"):
            del r[key]
    return chat_id, text, follow, sent, uploaded, retry_at

def _drain_outbox_locked(directory):
    # Snapshot producer input onto a new, private inode before sending anything.
    # An outbox writer can retain an open fd even after a rename into a private directory.
    pending = {n for n in os.listdir(directory) if n.endswith(".json")}
    fresh = {n for n in os.listdir(OUTBOX) if n.endswith((".json", ".json.work"))}
    for name in sorted(pending | fresh):
        work = os.path.join(directory, name)
        source = os.path.join(OUTBOX, name)
        recovery = name in pending
        if recovery and name in fresh:
            fail_outbox(source, name, "duplicate entry already claimed")
        path = work if recovery else source
        try:
            if name.endswith(".work"):
                raise OutboxReject("untrusted legacy work file")
            r = read_reply(path, recovery)
            if r is None:
                continue
            chat_id, text, follow, sent, uploaded, retry_at = validate_reply(r)
            if retry_at > time.time():
                continue
            media = None if uploaded else outbox_media(r)
        except FileNotFoundError:
            continue
        except OutboxReject as e:
            fail_outbox(path, name, str(e))
            continue
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError, OSError) as e:
            fail_outbox(path, name, type(e).__name__)
            continue
        if not recovery:
            atomic_json(work, r)
            try:
                os.unlink(source)
            except OSError:
                # Never send if the producer copy could be picked up a second time.
                _rm(work)
                log("could not remove outbox submission; skipped")
                continue

        def progress(count):
            r["sent_chars"] = sent + count
            atomic_json(work, r)

        try:
            if media:
                send_media(chat_id, media, "" if follow else text, r.get("reply_to_message_id"))
                r["media_sent"] = True
                atomic_json(work, r)
            if follow.strip() and sent < len(follow):
                first = not sent and not media and not uploaded
                send_text(chat_id, follow[sent:], r.get("reply_to_message_id") if first else None, progress)
            typing_stop(name)
            os.remove(work)
            log(f"sent reply {name!a} chat_id={chat_id}" + (f" media={media['type']} size={media['size']}" if media else ""))
        except OutboxReject as e:
            fail_outbox(work, name, str(e))
        except TgError as e:
            if e.status == 429 or e.status == 0 or e.status >= 500:
                log(f"reply {name!a} deferred: {e}")
                r["next_attempt"] = time.time() + (e.retry_after or 5)
                atomic_json(work, r)
                return
            fail_outbox(work, name, f"Telegram {e.status}")

def incoming_loop():
    while True:
        try:
            drain_incoming_once()
        except Exception as e:
            log(f"incoming loop error: {type(e).__name__}")
        time.sleep(1)

def outbox_loop():
    while True:
        try:
            drain_outbox_once()
        except Exception as e:
            log(f"outbox loop error: {type(e).__name__}")
        global _last_cleanup
        if time.time() - _last_cleanup > 60:
            _last_cleanup = time.time()
            try:
                cleanup_media()
            except Exception as e:
                log(f"media cleanup error: {type(e).__name__}")
        time.sleep(1)

_last_cleanup = 0.0

def main():
    os.umask(0o077)
    load_dotenv()
    load_secrets()
    try:
        upload_timeout()
    except OutboxReject as e:
        sys.exit(str(e))
    configure_paths()
    tok = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if tok:
        os.environ["TELEGRAM_BOT_TOKEN"] = tok
    if not tok:
        sys.exit("TELEGRAM_BOT_TOKEN is not set")
    if "--require-webhook" in sys.argv and not pairing_only() and not webhook_config():
        sys.exit("GROKBOT_WEBHOOK_URL / GROKBOT_WEBHOOK_KEY not set. Use --pairing-only to disable forwarding.")
    secure_runtime()
    seed_allowlist()
    if "--check" in sys.argv:
        try:
            me = tg("getMe", timeout=15)
        except TgError as e:
            sys.exit(f"getMe failed: {e}")
        except (http.client.InvalidURL, ValueError):
            sys.exit("getMe failed: invalid token or URL")
        print(json.dumps({"id": me["id"], "username": me.get("username"),
                          "name": me.get("first_name"),
                          "can_read_all_group_messages": me.get("can_read_all_group_messages")}))
        print("pairing-only:", pairing_only(), "webhook configured:", bool(webhook_config()))
        return
    while True:
        try:
            bot = Bot()
            break
        except TgError as e:
            log(f"getMe failed: {e}; retrying in 30s")
            time.sleep(30)
    log(f"pairing-only={pairing_only()}; webhook disabled={pairing_only()}")
    log(f"started as @{bot.username} id={bot.id}; webhook configured={bool(webhook_config())}; "
        f"member llm key set={bool(member_llm_key())} model={member_llm_config()['model']}")
    threading.Thread(target=outbox_loop, daemon=True).start()
    threading.Thread(target=incoming_loop, daemon=True).start()
    threading.Thread(target=typing_loop, daemon=True).start()
    threading.Thread(target=job_loop, args=(bot,), daemon=True).start()
    bot.poll_forever()

if __name__ == "__main__":
    main()
