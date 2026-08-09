"""Optional audio — nav click only (BGM removed). Generates nav click if missing."""
from __future__ import annotations

import math
import struct
import threading
import wave
from pathlib import Path
from typing import Optional


def _write_click_wav(path: Path, freq: float = 880.0, ms: int = 45, vol: float = 0.85) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 22050
    n = int(rate * ms / 1000.0)
    with wave.open(str(path), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(n):
            env = 1.0 - (i / max(1, n))
            sample = int(vol * env * 32767 * math.sin(2 * math.pi * freq * i / rate))
            frames += struct.pack("<h", max(-32767, min(32767, sample)))
        w.writeframes(frames)


class AudioManager:
    def __init__(self, root: Path, settings):
        self.root = Path(root)
        self.settings = settings
        self._ok = False
        self._use_winsound = False
        self._nav_sound = None
        self._nav_path: Optional[Path] = None
        self._lock = threading.Lock()
        self._init()

    def _init(self) -> None:
        sounds = self.root / "assets" / "sounds"
        sounds.mkdir(parents=True, exist_ok=True)

        for name in ("nav.mp3", "nav.ogg", "nav.wav"):
            p = sounds / name
            if p.exists():
                self._nav_path = p
                break
        if self._nav_path is None:
            gen = sounds / "nav_click.wav"
            try:
                if not gen.exists() or gen.stat().st_size < 100:
                    _write_click_wav(gen)
                self._nav_path = gen
                print(f"[Audio] nav gerado: {gen.name}")
            except Exception as ex:
                print(f"[Audio] nao gerou nav: {ex}")

        try:
            import pygame
            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=22050, size=-16, channels=1, buffer=256)
            self._ok = True
            if self._nav_path:
                try:
                    self._nav_sound = pygame.mixer.Sound(str(self._nav_path))
                except Exception as ex:
                    print(f"[Audio] nav load: {ex}")
            print("[Audio] pygame mixer ok")
        except Exception as ex:
            print(f"[Audio] pygame mixer: {ex}")
            try:
                import winsound  # noqa: F401
                self._use_winsound = True
                self._ok = True
                print("[Audio] winsound fallback")
            except Exception:
                print("[Audio] sem backend de som")

    def set_enabled(self, nav: Optional[bool] = None, bgm: Optional[bool] = None) -> None:
        if nav is not None:
            self.settings.set("nav_sound", bool(nav))

    def play_nav(self) -> None:
        if not self.settings.get("nav_sound"):
            return
        # Aumentado bastante o som de navegação (boost ~1.6x, capped)
        base = int(self.settings.get("nav_volume", 100)) / 100.0
        vol = max(0.0, min(1.0, base * 1.6))
        if self._ok and self._nav_sound is not None:
            try:
                self._nav_sound.set_volume(vol)
                self._nav_sound.play()
                return
            except Exception as ex:
                print(f"[Audio] nav: {ex}")
        if self._ok and self._nav_path:
            try:
                import pygame
                s = pygame.mixer.Sound(str(self._nav_path))
                s.set_volume(vol)
                s.play()
                self._nav_sound = s
                return
            except Exception as ex:
                print(f"[Audio] nav reload: {ex}")
        if self._use_winsound and self._nav_path and self._nav_path.suffix.lower() == ".wav":
            try:
                import winsound
                winsound.PlaySound(
                    str(self._nav_path),
                    winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
                )
            except Exception as ex:
                print(f"[Audio] winsound: {ex}")

    def play_boot(self) -> None:
        """Play PS3-style boot intro sound once."""
        boot = self.root / "assets" / "sounds" / "ps3-slim-boot.mp3"
        if not boot.exists():
            print("[Audio] boot sound missing")
            return
        vol = max(0.0, min(1.0, int(self.settings.get("volume", 70)) / 100.0))
        def _play():
            try:
                import pygame
                if not pygame.mixer.get_init():
                    pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=512)
                s = pygame.mixer.Sound(str(boot))
                s.set_volume(vol)
                s.play()
            except Exception as ex:
                print(f"[Audio] boot: {ex}")
        threading.Thread(target=_play, daemon=True).start()

    def stop_boot(self) -> None:
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.stop()
        except Exception:
            pass

    def play_bgm(self) -> None:
        return

    def stop_bgm(self) -> None:
        return

    def update_volumes(self) -> None:
        return
