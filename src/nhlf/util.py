"""Time, file and logging helpers."""
import logging
import logging.handlers
import os
import re
import secrets
import sys
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config

ET = ZoneInfo(config.EASTERN_TZ)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """UTC timestamp as 2026-12-14T03:00:00Z."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def norm_utc(s):
    """'2026-12-14T19:00:00.000Z' -> '2026-12-14T19:00:00Z' (the NHL feed's format)."""
    if not s:
        return None
    return iso(parse_iso(s))


def et_date(dt: datetime | None = None) -> date:
    """The Eastern-time date, which is how the NHL dates its games."""
    return (dt or utcnow()).astimezone(ET).date()


# Letters that don't split into a plain letter plus an accent.
_SPECIAL = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "ß": "ss", "ł": "l", "Ł": "L",
                          "đ": "d", "Đ": "D", "œ": "oe", "Œ": "OE"})


def norm_name(name: str) -> str:
    """'Montréal Canadiens' and 'Montreal Canadiens' -> 'montrealcanadiens'."""
    s = (name or "").translate(_SPECIAL)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", s.lower())


def part_path(dest: Path) -> Path:
    """A temporary name next to dest, ending in .part, that no other process will pick.
    The logger and the history download can save the same file at the same moment."""
    return dest.with_name(f"{dest.name}.{os.getpid()}-{secrets.token_hex(4)}.part")


def write_atomic(dest: Path, data: bytes) -> None:
    """Write to a private .part file, then rename it into place in one step."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = part_path(dest)
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def setup_logging(verbose: bool = False) -> None:
    root = logging.getLogger()
    if root.handlers:
        return
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(
        config.LOG_DIR / "nhlf.log", maxBytes=5_000_000, backupCount=5)
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if verbose or sys.stderr.isatty():
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
