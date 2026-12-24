"""Data-only configuration and descriptor-relative file access for the Linux bridge."""
import os
import re
import shlex
import stat

DEFAULT_SECRETS = "/workspace/.secrets/grokbot-telegram.env"
DOTENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
CREDENTIALS = ("TELEGRAM_BOT_TOKEN", "GROKBOT_WEBHOOK_URL", "GROKBOT_WEBHOOK_KEY",
               "GROKBOT_MEMBER_LLM_API_KEY")


def open_nofollow(path):
    """Open a file via pinned directories, rejecting links even in parent components."""
    if not os.path.isabs(path) or ".." in path.split("/"):
        raise ValueError("expected absolute path without traversal")
    dirs, name = os.path.split(path)
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH
    parent = os.open("/", flags)
    try:
        for part in dirs.split("/"):
            if part and part != ".":
                child = os.open(part, flags, dir_fd=parent)
                os.close(parent)
                parent = child
        return os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    finally:
        os.close(parent)


def _lines(path, label):
    try:
        try:
            fd = open_nofollow(path)
        except FileNotFoundError:
            return []
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or info.st_nlink != 1):
                raise SystemExit(f"Unsafe {label}: require a private regular file owned by this user (chmod 600)")
            with os.fdopen(fd, encoding="utf-8", closefd=False) as f:
                content = f.read(65537)
            if len(content) > 65536 or "\0" in content:
                raise ValueError()
            return content.splitlines()
        finally:
            os.close(fd)
    except (OSError, ValueError):
        raise SystemExit(f"Cannot read {label} safely. Check path, symlinks, size and encoding.") from None


def load_dotenv(path=None):
    for line in _lines(path or DOTENV_PATH, ".env"):
        line = line.strip().removeprefix("export ")
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = (part.strip() for part in line.split("=", 1))
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) and not os.environ.get(k):
            os.environ[k] = v


def secrets_path():
    return os.environ.get("GROKBOT_SECRETS_FILE") or DEFAULT_SECRETS


def load_secrets():
    values = {}
    for line in _lines(secrets_path(), "secrets file"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        k, sep, value = line.removeprefix("export ").partition("=")
        if k not in CREDENTIALS or not sep or k in values:
            raise SystemExit("Invalid or duplicate secrets file assignment")
        # Accept printable Bash printf %q output from older installs. No evaluation,
        # variable interpolation, command substitution or ANSI-C quoting.
        try:
            if value.startswith("$'") or not value.isprintable():
                raise ValueError()
            words = shlex.split(value, posix=True)
            if len(words) > 1:
                raise ValueError()
        except ValueError:
            raise SystemExit("Invalid secrets file value. Use a single quoted or escaped word.") from None
        values[k] = words[0] if words else ""
    for k, v in values.items():
        if not os.environ.get(k):
            os.environ[k] = v


if __name__ == "__main__":
    # Shell scripts need only these non-credential settings. Keep credentials in Python.
    load_dotenv()
    for key in ("GROKBOT_DATA_DIR", "GROKBOT_PAIRING_ONLY", "GROKBOT_ASR_PYTHON"):
        print(key + "=" + os.environ.get(key, ""))
