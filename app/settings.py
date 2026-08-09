"""
Application settings (theme, language, volume, fullscreen, audio…).
Persisted to a simple JSON file in the project root.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict


class AppSettings:
    """Simple key-value settings with disk persistence."""

    DEFAULTS: Dict[str, Any] = {
        "theme": "default",
        "language": "pt",
        "volume": 70,
        "fullscreen": False,
        "username": "Player 1",
        "avatar": "default",
        "level": 12,
        "show_wave": True,
        "bg_video": True,
        "bg_mode": "wave",
        "wave_theme": "auto",
        "nav_sound": True,
        "nav_volume": 100,
        "cover_scale": 100,
        "pad_require_focus": True,
        "play_history": {},
        "steamgriddb_api_key": "",
        "ps3_icons": False,
        "show_intro": True,
        "emulator_paths": {},
    }

    def __init__(self, path: Path | None = None):
        if path is None:
            from app import get_user_data_root
            path = get_user_data_root() / "settings.json"
        self.path = path
        self.data: Dict[str, Any] = dict(self.DEFAULTS)
        self.load()

    def load(self) -> None:
        if self.path.exists():
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    stored = json.load(f)
                for k, v in stored.items():
                    if k in self.DEFAULTS:
                        self.data[k] = v
            except (json.JSONDecodeError, OSError):
                pass

    def save(self) -> None:
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            print(f"[Settings] Could not save: {e}")

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default if default is not None else self.DEFAULTS.get(key))

    def set(self, key: str, value: Any) -> None:
        if key in self.DEFAULTS:
            self.data[key] = value
            self.save()

    @property
    def language(self) -> str:
        return self.get("language", "pt")

    @property
    def username(self) -> str:
        return self.get("username", "Player 1")

    @property
    def volume(self) -> int:
        return int(self.get("volume", 70))

    @property
    def fullscreen(self) -> bool:
        return bool(self.get("fullscreen", False))

    @property
    def theme(self) -> str:
        return str(self.get("theme", "default"))
