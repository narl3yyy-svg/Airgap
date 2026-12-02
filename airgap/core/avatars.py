"""Profile pictures: your own, and the ones your contacts set.

Kept in ``avatars.json`` next to the contacts, sealed like every other data
file. Your picture only ever goes to your trusted contacts, inside the
encrypted session (see pairing.py): a contact first learns its fingerprint
and asks for the picture only when it changed. Pictures are small (the app
shrinks them to 256×256 before saving) and must be a real JPEG, PNG or WebP.
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any

from airgap.core.trusted import is_valid_hash_id
from airgap.utils.jsonstore import load_json, save_json

MAX_AVATAR = 64 * 1024  # bytes (a 256×256 JPEG is ~15–40 KB)
OWN = "me"


def image_type(data: bytes) -> str:
    """The picture's media type, or '' if it isn't a JPEG, PNG or WebP."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def check_avatar(data: bytes) -> str:
    """Raise ValueError unless ``data`` is an acceptable picture; returns its sha256."""
    if not data or len(data) > MAX_AVATAR:
        raise ValueError(f"the picture must be under {MAX_AVATAR // 1024} KB")
    if not image_type(data):
        raise ValueError("the picture must be a JPEG, PNG or WebP image")
    return hashlib.sha256(data).hexdigest()


class AvatarStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        raw = load_json(path, {})
        self._items: dict[str, dict[str, str]] = {}
        for key, item in (raw.items() if isinstance(raw, dict) else []):
            if (key == OWN or is_valid_hash_id(key)) and isinstance(item, dict):
                sha, data = str(item.get("sha", "")), str(item.get("data", ""))
                if len(sha) == 64 and data:
                    self._items[key] = {"sha": sha, "data": data}

    def _save(self) -> None:
        save_json(self.path, self._items)

    def sha(self, key: str) -> str:
        return self._items.get(key, {}).get("sha", "")

    def get(self, key: str) -> bytes | None:
        item = self._items.get(key)
        if not item:
            return None
        try:
            return base64.b64decode(item["data"], validate=True)
        except (ValueError, KeyError):
            return None

    def put(self, key: str, data: bytes) -> str:
        sha = check_avatar(data)
        self._items[key] = {"sha": sha, "data": base64.b64encode(data).decode("ascii")}
        self._save()
        return sha

    def drop(self, key: str) -> bool:
        if self._items.pop(key, None) is None:
            return False
        self._save()
        return True

    def view(self) -> dict[str, Any]:
        return {k: v["sha"] for k, v in self._items.items()}
