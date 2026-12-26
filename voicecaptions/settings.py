"""The person's choices, saved in settings.json next to the program."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .languages import CAPTION_LANGUAGES


@dataclass
class Settings:
    # Listening
    source: str = "default"        # a Source.id
    language: str = "auto"         # "auto" or a Whisper code such as "de"
    caption_language: str = "en"  # text after a sentence ends
    model: str = "best"            # "best" (large-v3) or "fast" (medium)
    live: bool = True              # show words while the person is still talking
    safe_graphics: bool = False    # for graphics drivers that give wrong text or crash

    # Sound labels
    sounds: bool = True
    sounds_off: list[str] = field(default_factory=list)  # category keys turned off

    # Caption window
    font_size: int = 26
    on_top: bool = True
    show_language: bool = True
    geometry: list[int] = field(default_factory=list)    # x, y, width, height

    # VRChat chatbox. Everyone near you can read the chatbox.
    vrchat: bool = True              # allow typed messages to be sent
    vrchat_captions: bool = False    # also send other people's translated words
    vrchat_sounds: bool = False      # also send sound labels
    vrchat_host: str = "127.0.0.1"
    vrchat_port: int = 9000

    # XSOverlay pop-ups
    xs_sounds: bool = True
    xs_captions: bool = False

    @classmethod
    def load(cls, path: Path) -> "Settings":
        """Read the file. A missing, broken or partly wrong file never stops the program."""
        settings = cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings
        if not isinstance(data, dict):
            return settings
        for f in fields(cls):
            if f.name not in data:
                continue
            value, default = data[f.name], getattr(settings, f.name)
            if type(value) is not type(default):
                continue
            if isinstance(default, list):
                item = int if f.name == "geometry" else str
                if not all(type(v) is item for v in value):
                    continue
            setattr(settings, f.name, value)
        settings.font_size = min(max(settings.font_size, 14), 72)
        if settings.caption_language not in CAPTION_LANGUAGES:
            settings.caption_language = "en"
        if settings.model not in ("best", "fast"):
            settings.model = "best"
        if len(settings.geometry) not in (0, 4):
            settings.geometry = []
        if not 1 <= settings.vrchat_port <= 65535:
            settings.vrchat_port = 9000
        return settings

    def save(self, path: Path) -> None:
        part = path.with_name(path.name + ".part")
        part.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(part, path)
