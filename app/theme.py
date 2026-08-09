"""
Theme constants — PS3 XMB faithful palette and sizing.
"""

from dataclasses import dataclass
from typing import Dict, List


@dataclass
class XMBColors:
    bg: str = "#0A1628"
    bg_mid: str = "#0D2847"
    bg_deep: str = "#050B14"
    wave1: str = "#1A4A7A"
    wave2: str = "#2A6AAA"
    wave3: str = "#3A8ACC"
    icon_active: str = "#FFFFFF"
    icon_inactive: str = "#6A8AAB"
    text_active: str = "#FFFFFF"
    text_inactive: str = "#7A9AB8"
    text_dim: str = "#4A6A88"
    accent: str = "#A8D8FF"
    focus_glow: str = "#4FC3F7"
    card: str = "#0F1C2E"


COLORS = XMBColors()

CAT_SIZE_FOCUS = 72
CAT_SIZE_NEAR = 52
CAT_SIZE_FAR = 36

ITEM_ICON_FOCUS = 64
ITEM_ICON_NEAR = 40
ITEM_ICON_FAR = 28
ITEM_GAP = 100

CAT_GAP = 90

# Categories — names per language (pt/en/ru/ja/es/zh)
CATEGORIES: List[Dict] = [
    {
        "id": "users", "icon": "PERSON",
        "name": "Users",
        "names": {
            "pt": "Usuários", "en": "Users", "ru": "Пользователи",
            "ja": "ユーザー", "es": "Usuarios", "zh": "用户",
        },
    },
    {
        "id": "settings", "icon": "SETTINGS",
        "name": "Settings",
        "names": {
            "pt": "Configurações", "en": "Settings", "ru": "Настройки",
            "ja": "設定", "es": "Ajustes", "zh": "设置",
        },
    },
    {
        "id": "photos", "icon": "PHOTO_LIBRARY",
        "name": "Photo",
        "names": {
            "pt": "Fotos", "en": "Photo", "ru": "Фото",
            "ja": "フォト", "es": "Fotos", "zh": "照片",
        },
    },
    {
        "id": "video", "icon": "VIDEOCAM",
        "name": "Video",
        "names": {
            "pt": "Vídeo", "en": "Video", "ru": "Видео",
            "ja": "ビデオ", "es": "Vídeo", "zh": "视频",
        },
    },
    {
        "id": "game", "icon": "SPORTS_ESPORTS",
        "name": "Game",
        "names": {
            "pt": "Jogos", "en": "Game", "ru": "Игры",
            "ja": "ゲーム", "es": "Juegos", "zh": "游戏",
        },
    },
    {
        "id": "psn", "icon": "CLOUD",
        "name": "PSN",
        "names": {
            "pt": "PlayStation Network", "en": "PlayStation Network",
            "ru": "PlayStation Network", "ja": "PlayStation Network",
            "es": "PlayStation Network", "zh": "PlayStation Network",
        },
    },
]


def cat_name(cat: Dict, lang: str = "pt") -> str:
    names = cat.get("names") or {}
    if lang in names:
        return names[lang]
    if lang == "pt" and cat.get("name_pt"):
        return cat["name_pt"]
    return cat.get("name", cat.get("id", "?"))
