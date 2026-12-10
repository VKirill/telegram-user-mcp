"""Telethon-facing file helpers and media download gateway."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from telethon import types, utils


def ogg_opus_duration(path: str | Path) -> float | None:
    """Exact length of an Ogg Opus file from its last granule position; None if not Ogg Opus."""
    with open(path, "rb") as f:
        head = f.read(4096)
        i = head.find(b"OpusHead")
        if i < 0 or len(head) < i + 12:
            return None
        pre_skip = int.from_bytes(head[i + 10 : i + 12], "little")
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 65536))
        tail = f.read()
    j = tail.rfind(b"OggS")
    if j < 0 or len(tail) < j + 14:
        return None
    granule = int.from_bytes(tail[j + 6 : j + 14], "little", signed=True)
    return max(0.0, (granule - pre_skip) / 48000)


def voice_attributes(path: str | Path) -> list[types.DocumentAttributeAudio] | None:
    """Telethon reads a wrong voice length from some Ogg files; set the exact one."""
    seconds = ogg_opus_duration(path)
    if seconds is None:
        return None
    return [types.DocumentAttributeAudio(duration=max(1, round(seconds)), voice=True)]


def rich_media(m: Any) -> list[tuple[str, Any]]:
    """(kind, Photo/Document) pairs embedded in a rich message: photos, videos, audio, files."""
    rich = getattr(m, "rich_message", None)
    if rich is None:
        return []
    out: list[tuple[str, Any]] = [("photo", p) for p in rich.photos if isinstance(p, types.Photo)]
    for d in rich.documents:
        if not isinstance(d, types.Document):
            continue
        attrs = {type(a).__name__: a for a in d.attributes}
        kind = (
            "video_note"
            if getattr(attrs.get("DocumentAttributeVideo"), "round_message", False)
            else "video"
            if "DocumentAttributeVideo" in attrs
            else "voice"
            if getattr(attrs.get("DocumentAttributeAudio"), "voice", False)
            else "audio"
            if "DocumentAttributeAudio" in attrs
            else "document"
        )
        out.append((kind, d))
    return out


def media_ext(kind: str, media: Any) -> str:
    """Return a safe file extension for a rich-media Photo or Document."""
    if isinstance(media, types.Photo):
        return ".jpg"
    ext = utils.get_extension(media) or ""
    return ext if re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", ext) else ".bin"


class FilesGateway:
    """Thin Telethon wrapper for downloading media."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def download_media(self, target: Any, file: str) -> str | None:
        """Download media from a message or media object to the given file path."""
        return await self._client.download_media(target, file=file)
