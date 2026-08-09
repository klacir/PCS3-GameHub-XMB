"""
Game Hub XMB — each category is a vertical COLUMN:
  [items above focus]
  [CATEGORY ICON + label]   ← fixed within the column
  [focused item]
  [items below]

Quem se move é a BARRA DE CATEGORIAS (horizontal). O ponto de foco
é fixo no 1.º quarto da tela (FOCUS_X_FRAC): a coluna activa e a
barra vertical de itens ancoram-se aí. cover_scale aplica-se só a
capas de jogos — nunca a thumbnails de fotos/ficheiros. Ao entrar
numa pasta, a coluna interior nasce deslocada à direita.
"""

from __future__ import annotations
import re

import json

import math
import platform
import sys
import threading
time_mod = __import__("time")
from pathlib import Path
from typing import Any, Callable, List, Optional

import flet as ft

def _app_root() -> Path:
    """Pasta do projecto (dev) ou do .exe (PyInstaller onedir, gravável)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # Preferir pasta do .exe se assets/ estiver lá (xcopy do pack_pyinstaller.bat)
        if (exe_dir / "assets").is_dir():
            return exe_dir
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return exe_dir
    return Path(__file__).resolve().parent


def _user_data_root() -> Path:
    """Pasta gravável ao lado do .exe (settings, games, etc.)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


ROOT = _app_root()
USER_ROOT = _user_data_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
# Em .exe, garantir que a pasta do utilizador também está no path
if getattr(sys, "frozen", False) and str(USER_ROOT) not in sys.path:
    sys.path.insert(0, str(USER_ROOT))

from app.theme import (
    COLORS, CATEGORIES,
    CAT_SIZE_FOCUS, CAT_SIZE_NEAR, CAT_SIZE_FAR,
    ITEM_ICON_FOCUS, ITEM_ICON_NEAR, ITEM_ICON_FAR,
    ITEM_GAP, CAT_GAP, cat_name,
)
from app.game_manager import GameManager, GameInfo
from app.photo_viewer import PhotoManager
from app.settings import AppSettings
from app.controller import ControllerManager
from app.theme_manager import ThemeManager
from app.audio_manager import AudioManager
from app.video_manager import VideoManager
from app.media_scanner import MediaScanner
from app.wave_server import WaveServer
from app import icon_pack

BG_VIDEO = ROOT / "assets" / "backgrounds" / "xmb_bg.mp4"
COL_WIDTH = 90  # width of each category column
XMB_LEFT_BIAS = 0.0  # positioning via _center_active_column (pixels)
ICON_TOP_PX = int(1.6 * ITEM_GAP)  # menos slots acima → barra mais alta
CAT_LINE_FRAC = 0.22  # linha de categorias mais acima (PS3)

# Layout XMB — ponto de foco horizontal (fração da largura da janela).
# Modo normal: categoria activa no 1.º quarto (~25%).
FOCUS_X_FRAC = 0.25
# Modo drill (subpasta): categoria + 1.ª fila vertical no 1/8;
# a subpasta (submenu) fica fixa no 1/4 da tela.
DRILL_CAT_X_FRAC = 0.15
DRILL_SUBMENU_X_FRAC = 0.25
DRILL_FOCUS_SHIFT_PX = 0.0  # legado; posição via DRILL_CAT_X_FRAC
SUBMENU_LEFT_PAD_PX = 28  # base; em drill o pad é calculado dinamicamente
DRILL_ANIM_MS = 420  # animação suave ao entrar/sair de subpasta



class MenuItem:
    def __init__(
        self,
        title: str,
        subtitle: str = "",
        icon: str = "CIRCLE",
        cover: Optional[str] = None,
        data: Any = None,
        on_activate: Optional[Callable] = None,
        swatch: Optional[str] = None,
    ):
        self.title = title
        self.subtitle = subtitle
        self.icon = icon
        self.cover = cover
        self.data = data
        self.on_activate = on_activate
        self.swatch = swatch


class GameHubApp:
    def __init__(self, page: ft.Page):
        self.page = page
        self.settings = AppSettings()
        self.game_manager = GameManager()
        self.photo_manager = PhotoManager()
        self.video_manager = VideoManager()
        self.music_root = USER_ROOT / "music"
        self.controller = ControllerManager()
        self.theme_manager = ThemeManager(
            ROOT, self.settings, on_ui=lambda: self._safe_page_update()
        )
        self.audio = AudioManager(ROOT, self.settings)
        try:
            icon_pack.set_ps3_mode(bool(self.settings.get("ps3_icons")))
            icon_pack.set_src_resolver(lambda path: self.media_src(path))
        except Exception:
            pass
        self.photo_scanner = MediaScanner("photo")
        self.video_scanner = MediaScanner("video")
        self.wave_server = WaveServer(ROOT / "assets" / "xmb_wave", port=8765)
        # Limpar vídeo residual; sincronizar fullscreen com settings (não forçar OFF)
        _fs0 = bool(self.settings.fullscreen)
        try:
            self.wave_server.write_ui_state(
                video="", video_name="", video_close=1, fullscreen=_fs0, bg_blur=0
            )
        except Exception:
            pass
        try:
            import json as _j
            _ui = ROOT / "assets" / "xmb_wave" / "_ui_state.json"
            _ui.write_text(
                _j.dumps({
                    "video": "", "video_name": "", "video_close": 1,
                    "fullscreen": _fs0, "bg_blur": 0,
                }),
                encoding="utf-8",
            )
            _flag = ROOT / "assets" / "xmb_wave" / "_fullscreen.flag"
            _flag.write_text("1" if _fs0 else "0", encoding="utf-8")
        except Exception:
            pass
        # Guaranteed theme helpers (avoid AttributeError on older partial loads)
        if not hasattr(type(self), "_wave_theme_label"):
            type(self)._wave_theme_label = lambda self: str(self.settings.get("wave_theme", "auto"))
        self.nav_stack = []  # list of {title, items, index, folder}
        self.photo_folder = None
        self.photo_offset = 0
        self.photo_total = 0
        self.video_folder = None
        self.video_offset = 0
        self.video_total = 0
        # XMB drill-down: parent folder list stays visible as its own column
        self.parent_items: List[MenuItem] = []
        self.parent_index = 0
        self._drill_kind = None  # "photo" | "video" | "trophy_games" | "trophy_detail" | None
        self._trophy_game = None  # GameAchievements when inside detail
        self._trophy_scanning = False
        self._trophy_scan_token = 0
        self._trophy_root_items: List[MenuItem] = []  # PSN level (Troféus entry)
        self._trophy_games_items: List[MenuItem] = []  # games with trophies
        self._trophy_games_index: int = 0  # focused game while in detail
        self._pad_timer = None
        self._pick_mode = None  # 'exe' | 'cover'
        self._pending_exe = ""
        self._pending_cover = ""
        self._name_field = None
        self._exe_label = None
        self._cover_label = None
        self._confirm_game: Optional[GameInfo] = None
        self._confirm_focus = 0  # 0=delete, 1=cancel

        # Default focus: Game (index after users, settings, photos, video)
        self.cat_index = 4
        self.item_index = 0
        self._cat_item_memory: dict = {}  # cat_index -> last item_index
        self._fade_cat: int = -1
        self._fade_items: list = []
        self._fade_item_index: int = 0
        self.items: List[MenuItem] = []
        self.view_mode = "main"
        self._video_playing = False
        # True while a game is running — hub ignores pad/keys except home_combo
        self._game_session = False
        # True when window is minimized — pad must not drive the hub
        self._hub_minimized = False
        self._hub_focused = True
        self._last_key_ts = 0.0
        self._wave_phase = 0.0
        self._photo_idx = 0
        self._focus_pulse = 1.0
        self._focus_pulse_dir = -1
        self._focus_title_ref = None
        self._focus_title_main = None
        self._focus_title_glow = None
        self._focus_glow_layers = []
        self._focus_title_glyph = None
        self._edit_game: Optional[GameInfo] = None
        self._store_scanning = False
        self._logo_searching = False
        self._win_w = 1280.0
        self._win_h = 800.0

        self._setup_page()
        self._build_ui()
        self._bind_keys()
        self._setup_file_picker()
        self._setup_controller()
        self._reload_items()
        self._rebuild_columns()
        self._start_clock()
        self._start_wave()
        # Intro PS3-style (skipável)
        self._intro_active = False
        if bool(self.settings.get("show_intro", True)):
            self._start_intro()

    def _setup_page(self) -> None:
        import os
        # Título interno (para FindWindow / sync onda); barra de título visual oculta
        self.page.title = "PCS3"
        self.page.padding = 0
        self.page.spacing = 0
        self.page.theme_mode = ft.ThemeMode.DARK
        # Não definir window.icon / page.icon → sem foto na barra
        if os.environ.get("XMB_SHELL") == "1" or os.environ.get("XMB_DUAL") == "1":
            self.page.bgcolor = ft.Colors.TRANSPARENT
            try:
                self.page.window.bgcolor = ft.Colors.TRANSPARENT
            except Exception:
                pass
        else:
            self.page.bgcolor = "#000000"
        try:
            self.page.window.full_screen = bool(self.settings.fullscreen)
            # Sempre esconder a barra (nome + ícone) — visual limpo
            self.page.window.title_bar_hidden = True
        except Exception:
            pass
        self.page.on_resized = self._on_resized
        # Minimizar → hub não responde ao comando
        try:
            self.page.on_window_event = self._on_window_event
        except Exception:
            try:
                self.page.window.on_event = self._on_window_event
            except Exception:
                pass
        # Clique / interação no hub = foco activo
        def _mark_hub_focus(_=None):
            self._hub_minimized = False
            self._hub_focused = True
            try:
                self.controller.hub_focused = True
            except Exception:
                pass
            if getattr(self, "_game_session", False):
                try:
                    if not self.game_manager.is_game_running():
                        self._end_game_session()
                except Exception:
                    pass
        try:
            self.page.on_click = _mark_hub_focus
        except Exception:
            pass


    def _on_resized(self, e) -> None:
        try:
            self._win_w = float(self.page.width or self._win_w)
            self._win_h = float(self.page.height or getattr(self, "_win_h", 800))
        except Exception:
            pass
        self._pin_category_line()
        self._center_active_column()
        try:
            self.page.update()
        except Exception:
            pass

    def _is_hub_foreground(self) -> bool:
        """True se a janela do hub (ou o processo) está em primeiro plano no Windows.
        Em outros SO assume True (depende dos eventos de janela).

        Nota: Flet Desktop usa WebView2 (processo msedgewebview2.exe separado).
        Por isso o PID do foreground muitas vezes NÃO é o nosso — validamos
        também pelo título da janela.
        """
        if platform.system() != "Windows":
            return True
        # Teclado recente ⇒ a janela Flet tem foco (evita falso negativo do OS)
        try:
            last_key = float(getattr(self, "_last_key_ts", 0.0) or 0.0)
            if last_key and (time_mod.time() - last_key) < 2.5:
                return True
        except Exception:
            pass
        try:
            import ctypes
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            fg = user32.GetForegroundWindow()
            if not fg:
                return True  # não bloquear se o SO não reportar
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            my_pid = kernel32.GetCurrentProcessId()
            if int(pid.value) == int(my_pid):
                return True
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(fg, buf, 512)
            title = (buf.value or "").lower()
            # Títulos usados pelo hub (Flet / pywebview / edge)
            needles = (
                "game hub xmb", "game hub", "game_hub", "pcs3",
                "xmb for pc", "xmb wave",
            )
            if any(n in title for n in needles):
                return True
            # WebView2 / Edge host sem título útil — não forçar bloqueio
            if not title.strip() or "webview" in title or "edge" in title:
                return bool(getattr(self, "_hub_focused", True))
            return False
        except Exception:
            return True

    def _sync_focus_from_os(self) -> None:
        """Actualiza flags de foco a partir do SO (útil quando on_window_event falha)."""
        if getattr(self, "_game_session", False):
            # Durante jogo: pad sempre bloqueado (excepto home_combo)
            self._hub_focused = False
            try:
                self.controller.hub_focused = False
            except Exception:
                pass
            return
        fg = self._is_hub_foreground()
        prev = getattr(self, "_hub_focused", True)
        self._hub_focused = fg
        self._hub_minimized = not fg
        try:
            self.controller.hub_focused = fg
            if prev and not fg:
                self.controller.clear_queue()
        except Exception:
            pass

    def _on_window_event(self, e) -> None:
        """Hub só reage com a janela em primeiro plano."""
        try:
            data = str(getattr(e, "data", "") or getattr(e, "type", "") or "").lower()
        except Exception:
            data = ""
        if any(s in data for s in (
            "minimiz", "blur", "unfocus", "deactivate"
        )):
            self._hub_minimized = True
            self._hub_focused = False
            try:
                self.controller.hub_focused = False
                self.controller.clear_queue()
            except Exception:
                pass
            print(f"[XMB] sem foco ({data}) — input bloqueado")
        elif any(s in data for s in (
            "restore", "focus", "maximize", "normal", "shown", "unminimize", "activate", "show"
        )):
            # Não desbloquear se ainda há jogo a correr
            if getattr(self, "_game_session", False):
                try:
                    if self.game_manager.is_game_running():
                        self._hub_focused = False
                        self.controller.hub_focused = False
                        self.controller.clear_queue()
                        return
                except Exception:
                    pass
            self._hub_minimized = False
            self._hub_focused = True
            try:
                self.controller.hub_focused = True
                self.controller.clear_queue()
            except Exception:
                pass
            # Voltou ao hub: se o jogo já terminou (ou era steam:// sem PID), desbloqueia
            try:
                if getattr(self, "_game_session", False):
                    running = False
                    try:
                        running = bool(self.game_manager.is_game_running())
                    except Exception:
                        running = False
                    if not running:
                        self._end_game_session()
            except Exception as ex:
                print(f"[XMB] focus unlock: {ex}")
            print(f"[XMB] com foco ({data}) — input activo")

    def _pin_category_line(self) -> None:
        """Keep category icons at a fixed Y on screen — never moves with items."""
        if not hasattr(self, "xmb_host"):
            return
        h = float(getattr(self, "_win_h", None) or self.page.height or 800)
        self._win_h = h
        # Icon sits at ICON_TOP_PX inside each column stack.
        # Place the host so that ICON_TOP_PX maps to CAT_LINE_FRAC * height.
        icon_top = int(1.6 * ITEM_GAP)
        self.xmb_host.top = max(0, h * CAT_LINE_FRAC - icon_top)

    # ==================================================================
    def _build_ui(self) -> None:
        layers: List[ft.Control] = []

        # Dual/shell: UI transparente para ver WebGL atras.
        import os as _os
        if _os.environ.get("XMB_SHELL") == "1" or _os.environ.get("XMB_DUAL") == "1":
            self.bg_layer = ft.Container(expand=True, bgcolor=ft.Colors.TRANSPARENT)
        else:
            self.bg_layer = self._build_theme_background()
        layers.append(self.bg_layer)
        self.wave_canvas = None
        self._cv = None

        # Black veil used during game-launch zoom effect
        self.launch_veil = ft.Container(
            expand=True, bgcolor="#000000", opacity=0.0, visible=True,
            animate_opacity=ft.Animation(duration=900, curve=ft.AnimationCurve.EASE_IN),
        )
        layers.append(self.launch_veil)

        # ---- Main XMB row: one column per category ----
        self.xmb_row = ft.Row(
            spacing=0,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.START,
            # sem expand — largura = soma das colunas; offset move a partir da esquerda
        )
        # Sliding container — only moves horizontally
        self.xmb_slide = ft.Container(
            content=self.xmb_row,
            animate_offset=ft.Animation(duration=int(DRILL_ANIM_MS), curve=ft.AnimationCurve.EASE_OUT),
            offset=ft.Offset(0, 0),
        )

        # FIXED vertical position — category icons never move up/down.
        # top is set in _pin_category_line() from window height.
        self.xmb_host = ft.Container(
            content=self.xmb_slide,
            left=0,
            right=0,
            top=200,  # placeholder; corrected after first layout
            alignment=ft.Alignment(-1, -1),  # top-left — offset calcula a partir da esquerda
            scale=1.0,
            opacity=1.0,
            animate_opacity=ft.Animation(duration=900, curve=ft.AnimationCurve.EASE_IN),
            animate_scale=ft.Animation(duration=900, curve=ft.AnimationCurve.EASE_IN),
        )
        layers.append(self.xmb_host)

        # Clock estilo PS3: barra colada à direita + ícone em data-URI (não depende do servidor)
        self.clock_text = ft.Text("", size=14, color="#DADADA", no_wrap=True)
        self._clock_icon = ft.Image(
            src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAABoklEQVR4nO2bS5LDIAxEYSr3vzKzouJyIdAfiPSWSYxabQEO4FKSJEmSuFTPYK21hv1trdVFm3kQStIQlmaYNKyRNIS2GaqNWSb+RssINQOwyWOEa7a1bEPaQClzwRoiLdsXXWyduEc8tkhIjMf0pRn7b7cADlAcziBMNmB38qt4VBM+VkIwPMVy2unXSKZfUgV4zvMSKDrRBowa9S57iJEOrAkoA05OvsM1gTULnJZ8x2QavKXfQ6z0kyvg1LvfoepjdYFfYmrAu3xOv/udt85ZN8gK2C1gN6ABt4/+b6B80BVwS//vYPWK/wxxGN2N/pm30eHHAPcKWI0t3psn4SsgvAHuXaDWWr1Xk2dkBewIOlrL2/WcAQa9YRVoBlY/2AVuShYDlE/4MSANmH1JWVg4CcpCTlYA9YLTq4Cqb2nA7bPBSr/q9vhuzLbHJXtvXnAf3ERLYqeYIHlqJXWBW8YDik7xn6Fda3nP2BLU9ga9u4PWUR3V7XEvEzTPKeU5Qb6cL2FPij4JfVa4E/q0+JOw7wuMCPnGCMSJ7wwlSZKE5h/b+AB+1TVsQgAAAABJRU5ErkJggg==",
            width=16,
            height=16,
            fit=ft.BoxFit.CONTAIN,
            gapless_playback=True,
        )
        layers.append(
            ft.Container(
                content=ft.Row(
                    # data  hora  relógio  (ícone à direita)
                    [self.clock_text, self._clock_icon],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                padding=ft.Padding.only(left=14, right=16, top=6, bottom=6),
                border=ft.Border(
                    left=ft.BorderSide(1, "#AAAAAA"),
                    top=ft.BorderSide(1, "#AAAAAA"),
                    bottom=ft.BorderSide(1, "#AAAAAA"),
                ),
                border_radius=ft.BorderRadius.only(top_left=3, bottom_left=3),
                right=0,
                top=24,
            )
        )

        self.overlay = ft.Container(
            visible=False, expand=True,
            bgcolor=ft.Colors.with_opacity(0.94, "#0A1628"),
            alignment=ft.Alignment.CENTER,
        )
        layers.append(self.overlay)

        # Intro layer (PCS3 boot) — logo esquerda + título direita
        font_path = str(ROOT / "assets" / "fonts" / "font.ttf")
        boot_img = ROOT / "assets" / "ps3_boot.png"
        logo_path = ROOT / "assets" / "branding" / "logo_intro.png"
        intro_children = []
        if boot_img.is_file():
            intro_children.append(
                ft.Image(
                    src=str(boot_img),
                    fit=ft.BoxFit.COVER,
                    expand=True,
                    opacity=0.45,
                )
            )
        else:
            intro_children.append(
                ft.Container(expand=True, bgcolor="#0a0e12")
            )
        # Logo (esquerda) — ~proporcional ao título PCS3 (72px → logo ~110–130)
        logo_ctrl = None
        if logo_path.is_file():
            # data-URI: fiável em dual/shell/nativo (como o relógio)
            logo_ctrl = ft.Image(
                src="data:image/png;base64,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",
                width=200,
                height=200,
                fit=ft.BoxFit.CONTAIN,
                gapless_playback=True,
            )
        title_col = ft.Column(
            [
                ft.Text(
                    "PCS3",
                    size=72,
                    weight=ft.FontWeight.W_300,
                    color="#E8E8E8",
                    font_family="PS3",
                    text_align=ft.TextAlign.LEFT,
                ),
                ft.Text(
                    "XMB for PC",
                    size=22,
                    weight=ft.FontWeight.W_300,
                    color="#B0B0B0",
                    font_family="PS3",
                    text_align=ft.TextAlign.LEFT,
                ),
            ],
            horizontal_alignment=ft.CrossAxisAlignment.START,
            spacing=4,
            alignment=ft.MainAxisAlignment.CENTER,
            tight=True,
        )
        # Grupo logo + título juntos, alinhados à DIREITA
        intro_row_parts = []
        if logo_ctrl is not None:
            intro_row_parts.append(logo_ctrl)
            intro_row_parts.append(ft.Container(width=24))
        intro_row_parts.append(title_col)
        intro_children.append(
            ft.Container(
                content=ft.Row(
                    intro_row_parts,
                    spacing=0,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                alignment=ft.Alignment(1.0, 0.0),  # direita
                expand=True,
                padding=ft.Padding.only(right=64, left=24),
            )
        )
        self.intro_layer = ft.Stack(
            intro_children,
            expand=True,
            visible=False,
        )
        layers.append(self.intro_layer)

        self.root = ft.Stack(layers, expand=True)
        # Register PS3-style font if available
        try:
            if Path(font_path).is_file():
                self.page.fonts = {"PS3": font_path}
        except Exception:
            pass
        self.page.add(self.root)

        def _init():
            time_mod.sleep(0.2)
            try:
                self._win_w = float(self.page.width or 1280)
                self._win_h = float(self.page.height or 800)
                self._pin_category_line()
                self._center_active_column()
                self.page.update()
            except Exception:
                pass
        threading.Thread(target=_init, daemon=True).start()

    def _build_background(self) -> ft.Control:
        """
        Themeable gradient background (no video).
        Wave ribbons are drawn on the canvas above this layer.
        Colours mirror classic PS3 XMB deep navy.
        """
        # Optional: keep video only if user places a file AND setting allows it
        use_video = False
        if use_video and BG_VIDEO.exists():
            try:
                import flet_video as ftv
                return ft.Container(
                    content=ftv.Video(
                        playlist=[ftv.VideoMedia(str(BG_VIDEO.resolve()))],
                        playlist_mode=ftv.PlaylistMode.LOOP,
                        autoplay=True, muted=True, controls=None,
                        expand=True, fit=ft.BoxFit.COVER, volume=0,
                    ),
                    expand=True, bgcolor="#000",
                )
            except Exception as ex:
                print(f"[BG video] {ex}")
        # Classic XMB vertical gradient — easy to theme later
        return ft.Container(
            gradient=ft.LinearGradient(
                begin=ft.Alignment.TOP_CENTER, end=ft.Alignment.BOTTOM_CENTER,
                colors=["#0B1E38", "#0A1628", "#050B14", "#02060C"],
            ),
            expand=True,
        )


    @staticmethod
    def _is_game_cover_item(item: "MenuItem") -> bool:
        """
        cover_scale aplica-se EXCLUSIVAMENTE a capas de jogos.
        Fotos / ficheiros de media usam thumbnail de tamanho fixo —
        nunca herdam o factor de escala das capas.
        """
        data = getattr(item, "data", None)
        if isinstance(data, GameInfo):
            return True
        if isinstance(data, dict):
            kind = data.get("kind")
            if kind in ("photo", "video", "folder", "load_more", "load_more_video",
                        "colour", "language", "backup"):
                return False
        # Sem data tipada: só escala se o cover estiver sob games/
        cover = getattr(item, "cover", None)
        if cover:
            try:
                p = Path(cover).resolve()
                games_root = (ROOT / "games").resolve()
                if games_root in p.parents or p.parent == games_root:
                    return True
            except Exception:
                pass
        return False

    def _cover_dims(self, item: "MenuItem", focused: bool) -> tuple[int, int, bool]:
        """
        Retorna (width, height, is_scaled_game_cover).
        Jogos: base × cover_scale (50–150%).
        Fotos/ficheiros: thumbnail compacto fixo (sem cover_scale).
        """
        has_cover = bool(item.cover and Path(item.cover).exists())
        if not has_cover:
            return 0, 0, False
        if self._is_game_cover_item(item):
            try:
                scale_pct = int(self.settings.get("cover_scale", 100))
            except Exception:
                scale_pct = 100
            scale_pct = max(50, min(150, scale_pct))
            scale = scale_pct / 100.0
            base_h = 100 if focused else 86
            base_w = 120 if focused else 104
            return int(round(base_w * scale)), int(round(base_h * scale)), True
        # Thumbnail de ficheiro / foto — tamanho fixo, independente de cover_scale
        th = 56 if focused else 48
        tw = 72 if focused else 64
        return tw, th, False

    def _make_item_widget(
        self,
        item: MenuItem,
        index: int,
        focused: bool,
        *,
        focus_index: Optional[int] = None,
        show_drill_arrow: bool = False,
        on_click_idx: Optional[int] = None,
        dimmed: bool = False,
        icon_only: bool = False,
    ) -> ft.Control:
        """
        Capa/ícone centrado sob a categoria (eixo COL_WIDTH);
        texto à direita. Sem glow na fonte.

        cover_scale só afecta capas de jogos — nunca ícones de ficheiros/fotos.
        """
        sz = ITEM_ICON_FOCUS
        ts = 17 if focused else 15
        tw = ft.FontWeight.W_600 if focused else ft.FontWeight.W_500
        tc = "#FFFFFF"

        COVER_W, COVER_H, is_game_cover = self._cover_dims(item, focused)
        has_cover = COVER_W > 0 and COVER_H > 0
        if has_cover:
            img_kwargs = dict(
                src=self.media_src(item.cover),
                width=COVER_W,
                height=COVER_H,
                fit=ft.BoxFit.CONTAIN,
                gapless_playback=True,
            )
            try:
                fq = getattr(ft, "FilterQuality", None)
                if fq is not None and hasattr(fq, "HIGH"):
                    img_kwargs["filter_quality"] = fq.HIGH
            except Exception:
                pass
            lead = ft.Image(**img_kwargs)
            # Eixo vertical da categoria = centro de COL_WIDTH.
            # Slot com a mesma largura da capa, centrado nesse eixo
            # (se capa > COL_WIDTH, sobressai simetricamente L/R).
            lead_slot = ft.Container(
                content=lead,
                width=max(COL_WIDTH, COVER_W),
                height=COVER_H,
                alignment=ft.Alignment.CENTER,
            )
        elif getattr(item, "swatch", None):
            box = 34 if focused else 26
            lead = ft.Container(
                width=box, height=box,
                bgcolor=item.swatch,
                border_radius=3,
                border=ft.Border.all(2, "#FFFFFF") if focused else ft.Border.all(1, "#A0FFFFFF"),
            )
            lead_slot = ft.Container(
                content=lead, width=COL_WIDTH, height=box + 4,
                alignment=ft.Alignment.CENTER,
            )
        else:
            lead = icon_pack.item_icon(item.icon, sz, "#FFFFFF")
            spinning = (
                str(getattr(item, "icon", "") or "") == "SYNC"
                and bool(getattr(self, "_store_scanning", False))
            )
            if spinning:
                ang = float(getattr(self, "_store_spin_angle", 0.0) or 0.0)
                lead = ft.Container(
                    content=lead,
                    width=sz + 4,
                    height=sz + 4,
                    alignment=ft.Alignment.CENTER,
                    rotate=ang,
                    animate_rotation=ft.Animation(duration=80, curve=ft.AnimationCurve.LINEAR),
                )
            lead_slot = ft.Container(
                content=lead, width=COL_WIDTH, height=sz + 4,
                alignment=ft.Alignment.CENTER,
            )

        row_parts: List[ft.Control] = [lead_slot]
        if show_drill_arrow:
            row_parts.append(ft.Icon(ft.Icons.PLAY_ARROW, size=14, color="#FFFFFF"))

        if not icon_only:
            # Texto simples — SEM glow / SEM pulso de brilho
            data0 = getattr(item, "data", None) or {}
            is_empty_msg = isinstance(data0, dict) and str(data0.get("kind", "")).startswith("trophies_empty")
            title = ft.Text(
                item.title, size=ts, color=tc, weight=tw,
                max_lines=3 if is_empty_msg else 1,
                width=520 if is_empty_msg else None,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
            texts: List[ft.Control] = [title]
            data = getattr(item, "data", None) or {}
            is_trophy_game = isinstance(data, dict) and data.get("kind") == "trophy_game"
            if is_trophy_game:
                try:
                    tot = int(data.get("total") or 0)
                    unl = int(data.get("unlocked") or 0)
                    pct = float(data.get("completion") or 0)
                except (TypeError, ValueError):
                    tot, unl, pct = 0, 0, 0.0
                if tot <= 0:
                    ga = data.get("ga")
                    if ga is not None:
                        tot = int(getattr(ga, "total", 0) or 0)
                        unl = int(getattr(ga, "unlocked_count", 0) or 0)
                        pct = float(getattr(ga, "completion_percent", 0) or 0)
                pct = max(0.0, min(100.0, pct if pct > 0 else (100.0 * unl / tot if tot else 0)))
                bar_w = 160 if focused else 140
                fill_w = max(0, int(round(bar_w * pct / 100.0)))
                bar_h = 7
                bar = ft.Container(
                    content=ft.Stack(
                        [
                            ft.Container(
                                width=bar_w, height=bar_h,
                                bgcolor="#1A2A3A",
                                border=ft.Border.all(1, "#6A8AAB" if focused else "#4A6A88"),
                                border_radius=3,
                            ),
                            ft.Container(
                                width=max(fill_w, 0 if pct <= 0 else max(fill_w, 2)),
                                height=bar_h,
                                bgcolor="#4FC3F7" if focused else "#2A8ABB",
                                border_radius=3, left=0, top=0,
                            ),
                        ],
                        width=bar_w, height=bar_h,
                    ),
                    width=bar_w, height=bar_h,
                )
                pct_txt = ft.Text(
                    f"{pct:.0f}%",
                    size=11 if focused else 10,
                    color="#FFFFFF" if focused else "#B0BEC5",
                    weight=ft.FontWeight.W_600,
                    width=40,
                    text_align=ft.TextAlign.RIGHT,
                )
                texts.append(
                    ft.Row(
                        [bar, ft.Container(width=6), pct_txt],
                        spacing=0, tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                )
                if tot > 0:
                    texts.append(
                        ft.Text(f"{unl}/{tot}", size=10, color="#78909C", max_lines=1)
                    )
            elif item.subtitle and not getattr(item, "swatch", None):
                data0 = getattr(item, "data", None) or {}
                is_empty_msg = isinstance(data0, dict) and str(data0.get("kind", "")).startswith("trophies_empty")
                texts.append(
                    ft.Text(
                        item.subtitle,
                        size=11,
                        color="#B0BEC5",
                        max_lines=4 if is_empty_msg else 1,
                        width=520 if is_empty_msg else None,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    )
                )
            row_parts.append(ft.Container(width=8))
            row_parts.append(
                ft.Column(
                    texts, spacing=1, tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                )
            )

        click_i = index if on_click_idx is None else on_click_idx
        # Altura da linha: capas de jogo usam COVER_H; ficheiros usam ITEM_GAP fixo
        if has_cover and is_game_cover:
            row_h = max(ITEM_GAP, COVER_H + 8)
        elif has_cover:
            row_h = max(ITEM_GAP, COVER_H + 8)
        else:
            row_h = ITEM_GAP
        if focused:
            row_h += 4
        item_opacity = 1.0 if focused or show_drill_arrow else (0.28 if dimmed else 0.72)
        data_kind = ""
        try:
            _d = getattr(item, "data", None) or {}
            if isinstance(_d, dict):
                data_kind = str(_d.get("kind") or "")
        except Exception:
            pass
        is_empty_msg = data_kind.startswith("trophies_empty")
        item_w = 100 if icon_only else (560 if is_empty_msg else 400)
        if is_empty_msg:
            row_h = max(row_h, 72 if focused else 64)
        return ft.Container(
            content=ft.Row(
                row_parts,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True,
            ),
            width=item_w,
            height=row_h,
            opacity=item_opacity,
            scale=1.0 if focused or show_drill_arrow else 0.90,
            on_click=lambda e, idx=click_i: self._select_item(idx),
            animate_opacity=ft.Animation(duration=110, curve=ft.AnimationCurve.EASE_OUT),
            animate_scale=ft.Animation(duration=110, curve=ft.AnimationCurve.EASE_OUT),
        )

    def _build_category_column(self, cat_i: int) -> ft.Control:
        """
        One XMB column:
          active + item_index>0 → items[0..focus-1] ABOVE icon
          always → icon + label
          active → focused item + items below
        """
        cat = CATEGORIES[cat_i]
        active = cat_i == self.cat_index
        icon_sz = CAT_SIZE_FOCUS if active else CAT_SIZE_NEAR
        if cat.get("id") == "psn":
            icon_sz = int(icon_sz * 1.22)
        icon_op, icon_col = 1.0, "#FFFFFF"

        icon = icon_pack.category_icon(cat["id"], cat["icon"], icon_sz, icon_col, 1.0)
        label = ft.Text(
            cat_name(cat, self.settings.language) if active else "",
            size=12, color="#FFFFFF", weight=ft.FontWeight.W_500,
            text_align=ft.TextAlign.CENTER,
        )

        # Category icon block (always present, same place in column)
        cat_block = ft.Container(
            content=ft.Column(
                [icon, ft.Container(height=2), label],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True, spacing=0,
            ),
            width=COL_WIDTH,
            height=CAT_SIZE_FOCUS + 24,
            alignment=ft.Alignment.CENTER,
            on_click=lambda e, idx=cat_i: self._select_category(idx),
            animate_opacity=ft.Animation(duration=110, curve=ft.AnimationCurve.EASE_OUT),
            animate_scale=ft.Animation(duration=110, curve=ft.AnimationCurve.EASE_OUT),
            opacity=1.0 if active else 0.42,
            scale=1.0 if active else 0.88,
        )

        col_controls: List[ft.Control] = []

        if active and self.items:
            # --- items ABOVE the category icon (passed through) ---
            for i in range(0, self.item_index):
                col_controls.append(self._make_item_widget(self.items[i], i, focused=False))

            # --- category icon (fixed anchor in this column) ---
            col_controls.append(cat_block)

            # --- focused item (always immediately under the icon) ---
            col_controls.append(self._make_item_widget(self.items[self.item_index], self.item_index, focused=True))

            # --- items BELOW ---
            for i in range(self.item_index + 1, len(self.items)):
                col_controls.append(self._make_item_widget(self.items[i], i, focused=False))
        else:
            # inactive: only the icon
            col_controls.append(cat_block)

        return ft.Container(
            content=ft.Column(
                col_controls,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True,
                spacing=0,
            ),
            width=COL_WIDTH,
            # Anchor so the CATEGORY ICON stays at a consistent vertical
            # position across columns: we top-align the column, but push
            # the icon into place with a top spacer when items are above.
            # Actually items above push the icon down — BAD.
            # Fix: use a Stack inside the column width so icon is fixed
            # and items above/below are positioned relative to it.
            data=cat_i,
        )

    def _build_category_column_stacked(self, cat_i: int) -> ft.Control:
        """
        Stack-based column so the category icon NEVER moves vertically
        inside its column. Items are placed above/below via absolute top.
        """
        cat = CATEGORIES[cat_i]
        active = cat_i == self.cat_index
        icon_sz = CAT_SIZE_FOCUS if active else CAT_SIZE_NEAR
        # PSN: ícone um pouco maior
        try:
            if CATEGORIES[cat_i]["id"] == "psn":
                icon_sz = int(icon_sz * 1.22)
        except Exception:
            pass
        icon_op, icon_col = 1.0, "#FFFFFF"

        ICON_ZONE = CAT_SIZE_FOCUS + 24
        # Vertical anchor for the icon inside the stack (pixels from top of stack)
        # Leave room above for up to ~4 items
        ICON_TOP = int(1.6 * ITEM_GAP)  # must match _pin_category_line

        # Em drill: outras categorias somem (opacidade 0), activa permanece.
        drilled_any = (
            self.photo_folder is not None
            or self.video_folder is not None
            or getattr(self, "_drill_kind", None) in ("trophy_games", "trophy_detail")
            or getattr(self, "_colour_picking", False)
            or getattr(self, "_lang_picking", False)
            or getattr(self, "_cover_adjusting", False)
            or bool(getattr(self, "nav_stack", None))
        )
        if active:
            cat_opacity, cat_scale = 1.0, 1.0
        elif drilled_any:
            cat_opacity, cat_scale = 0.0, 0.85
        else:
            cat_opacity, cat_scale = 0.45, 0.88
        anim_ms = int(DRILL_ANIM_MS) if drilled_any else 160

        icon = icon_pack.category_icon(cat["id"], cat["icon"], icon_sz, icon_col, 1.0)
        label = ft.Text(
            cat_name(cat, self.settings.language) if active else "",
            size=12, color="#FFFFFF", weight=ft.FontWeight.W_500,
            text_align=ft.TextAlign.CENTER,
        )
        cat_block = ft.Container(
            content=ft.Column(
                [icon, ft.Container(height=2), label],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True, spacing=0,
            ),
            width=COL_WIDTH,
            height=ICON_ZONE,
            top=ICON_TOP,
            left=0,
            alignment=ft.Alignment.CENTER,
            on_click=lambda e, idx=cat_i: self._select_category(idx),
            opacity=cat_opacity,
            scale=cat_scale,
            animate_opacity=ft.Animation(duration=anim_ms, curve=ft.AnimationCurve.EASE_OUT),
            animate_scale=ft.Animation(duration=anim_ms, curve=ft.AnimationCurve.EASE_OUT),
        )

        stack_children: List[ft.Control] = [cat_block]

        # When drilled into a folder: keep folder ICONS, hide their NAMES.
        # Focus lives on the submenu (photos) column to the right.
        drill_kind = getattr(self, "_drill_kind", None)
        in_drill = active and (
            self.photo_folder is not None
            or self.video_folder is not None
            or drill_kind in ("trophy_games", "trophy_detail")
            or getattr(self, "_colour_picking", False) or getattr(self, "_lang_picking", False)
        ) and bool(self.parent_items)
        # Troféus detail: categoria mostra a raiz PSN (Troféus aberto), NÃO a lista de jogos
        if in_drill and drill_kind == "trophy_detail" and getattr(self, "_trophy_root_items", None):
            list_items = list(self._trophy_root_items)
            focus_i = self.parent_index
        else:
            list_items = self.parent_items if in_drill else (self.items if active else [])
            focus_i = self.parent_index if in_drill else self.item_index
        # Gap vertical: SO capas de jogos usam cover_scale no espaçamento.
        # Ficheiros / fotos / pastas mantêm ITEM_GAP fixo.
        has_game_covers = any(
            self._is_game_cover_item(it) and bool(getattr(it, "cover", None))
            for it in (list_items or [])
        )
        if has_game_covers:
            try:
                _cs = max(50, min(150, int(self.settings.get("cover_scale", 100)))) / 100.0
            except Exception:
                _cs = 1.0
            gap_y = int(round(118 * _cs)) + 20
        else:
            gap_y = ITEM_GAP

        if active and list_items:
            for i, item in enumerate(list_items):
                focused = (i == focus_i) and not in_drill
                if i < focus_i:
                    top = ICON_TOP - (focus_i - i) * gap_y
                elif i == focus_i:
                    top = ICON_TOP + ICON_ZONE + 4
                else:
                    top = ICON_TOP + ICON_ZONE + 4 + (i - focus_i) * gap_y

                is_open_folder = in_drill and i == self.parent_index
                w = self._make_item_widget(
                    item, i, focused or is_open_folder,
                    focus_index=focus_i,
                    show_drill_arrow=is_open_folder,
                    on_click_idx=i if not in_drill else None,
                    dimmed=in_drill and not is_open_folder,
                    icon_only=in_drill,
                )
                if in_drill:
                    if is_open_folder:
                        w.on_click = lambda e: self._exit_submenu()
                    else:
                        def _switch(e, it=item):
                            self._exit_submenu()
                            if it.on_activate:
                                it.on_activate()
                        w.on_click = _switch
                # Alinha o eixo do lead (centro COL_WIDTH) com o ícone da categoria.
                # Offset horizontal só para capas de JOGO mais largas que COL_WIDTH.
                lead_w = COL_WIDTH
                if not in_drill and self._is_game_cover_item(item) and getattr(item, "cover", None):
                    cw, _ch, _ = self._cover_dims(item, focused or is_open_folder)
                    lead_w = max(COL_WIDTH, cw)
                item_left = -int((lead_w - COL_WIDTH) / 2)
                stack_children.append(
                    ft.Container(
                        content=w,
                        top=top,
                        left=item_left,
                        width=120 if in_drill else 420,
                        animate_opacity=ft.Animation(duration=160, curve=ft.AnimationCurve.EASE_OUT),
                        animate_position=ft.Animation(duration=140, curve=ft.AnimationCurve.EASE_OUT),
                    )
                )

        n_for_h = max(1, len(list_items)) if list_items else 1
        _gap = gap_y
        stack_h = ICON_TOP + ICON_ZONE + 4 + n_for_h * _gap + 40
        return ft.Container(
            content=ft.Stack(
                stack_children,
                width=400 if active else COL_WIDTH,
                height=stack_h,
                clip_behavior=ft.ClipBehavior.NONE,
            ),
            width=COL_WIDTH,
            height=stack_h,
            clip_behavior=ft.ClipBehavior.NONE,
        )

    def _make_achievement_widget(self, item: "MenuItem", focused: bool) -> ft.Control:
        """
        Layout conquista (sem barra individual):
          [ícone]  título
                   descrição
        Completas = cores normais; incompletas = acinzentadas.
        """
        data = getattr(item, "data", None) or {}
        unlocked = bool(data.get("unlocked"))
        try:
            pct = float(data.get("percent") or 0)
        except (TypeError, ValueError):
            pct = 0.0
        if unlocked or pct >= 100:
            unlocked = True

        icon_sz = 40 if focused else 32
        if item.cover and Path(item.cover).exists():
            lead = ft.Image(
                src=self.media_src(item.cover),
                width=icon_sz,
                height=icon_sz,
                fit=ft.BoxFit.CONTAIN,
                gapless_playback=True,
                opacity=1.0 if unlocked else 0.40,
            )
        else:
            lead = icon_pack.item_icon(
                item.icon or "EMOJI_EVENTS",
                icon_sz,
                "#FFFFFF" if unlocked else "#6A7A8A",
            )

        if unlocked:
            title_col = "#FFFFFF" if focused else "#E0E0E0"
            desc_col = "#B0BEC5" if focused else "#78909C"
            overall_op = 1.0 if focused else 0.85
        else:
            title_col = "#9E9E9E" if focused else "#6A6A6A"
            desc_col = "#757575" if focused else "#555555"
            overall_op = 0.72 if focused else 0.50

        title_size = 15 if focused else 13
        desc_size = 11 if focused else 10
        title = (item.title or "").strip() or "—"
        desc = ""
        ach = data.get("ach") if isinstance(data, dict) else None
        if ach is not None:
            desc = (getattr(ach, "description", None) or "").strip()
        if not desc:
            sub = (item.subtitle or "").strip()
            if "·" in sub:
                desc = sub.split("·", 1)[-1].strip()
            else:
                desc = sub
        if len(desc) > 70:
            desc = desc[:67] + "…"

        text_col = ft.Column(
            [
                ft.Text(
                    title,
                    size=title_size,
                    color=title_col,
                    weight=ft.FontWeight.W_600 if focused else ft.FontWeight.W_500,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                ft.Text(
                    desc or " ",
                    size=desc_size,
                    color=desc_col,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=1,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
        )
        icon_box = ft.Container(
            content=lead,
            width=icon_sz + 4,
            height=icon_sz + 4,
            alignment=ft.Alignment.CENTER,
            margin=ft.Margin.only(top=6),
        )
        return ft.Container(
            content=ft.Row(
                [icon_box, ft.Container(width=10), text_col],
                vertical_alignment=ft.CrossAxisAlignment.START,
                tight=True,
            ),
            width=420,
            height=70 if focused else 62,
            opacity=overall_op,
        )


    def _build_submenu_column(
        self,
        *,
        items: Optional[List["MenuItem"]] = None,
        focus_index: Optional[int] = None,
        folder_name: str = "",
        open_folder_index: Optional[int] = None,
        icon_name: str = "FOLDER_OPEN",
        item_width: int = 340,
        extra_left_pad: int = 0,
        hide_header_label: bool = False,
        force_icon_only_open: bool = False,
        virtualize: bool = True,
        gap_y: Optional[int] = None,
        win_above: int = 3,
        win_below: int = 7,
        achievement_layout: bool = False,
    ) -> ft.Control:
        """
        Extra XMB column to the RIGHT of categories when inside a folder.
        Virtualiza itens longe do foco para listas grandes (ex.: 50+ conquistas)
        não travarem o hub. win_above/win_below só aplicam com virtualize=True.
        """
        ICON_ZONE = CAT_SIZE_FOCUS + 24
        ICON_TOP = int(1.6 * ITEM_GAP)
        base_pad = int(getattr(self, "_drill_submenu_pad", SUBMENU_LEFT_PAD_PX) or SUBMENU_LEFT_PAD_PX)
        pad = base_pad + max(0, int(extra_left_pad or 0))
        row_gap = int(gap_y) if gap_y is not None else ITEM_GAP
        stack_children: List[ft.Control] = []

        list_items = list(items) if items is not None else list(self.items or [])
        focus_i = self.item_index if focus_index is None else int(focus_index)
        if list_items:
            focus_i = max(0, min(focus_i, len(list_items) - 1))
        else:
            focus_i = 0

        # Lista limpa (estilo PS3 interno): SEM ícone/categoria da subpasta.
        # Itens em coluna vertical contínua — o foco desliza item a item
        # sem "salto" de ICON_ZONE (sem offset extra de categoria).
        n = len(list_items)
        if achievement_layout and n > 0:
            i0 = max(0, focus_i - 3)
            i1 = min(n, focus_i + 6 + 1)
        else:
            i0, i1 = 0, n
        # Item central da subpasta alinhado com o item da pasta aberta
        # (ICON_TOP + ICON_ZONE + 4), não com o ícone de categoria.
        focus_line = ICON_TOP + ICON_ZONE + 4
        pos_anim = None
        if not achievement_layout:
            pos_anim = ft.Animation(duration=120, curve=ft.AnimationCurve.EASE_OUT)

        for i in range(i0, i1):
            item = list_items[i]
            focused = i == focus_i
            is_open = open_folder_index is not None and i == open_folder_index
            dist = abs(i - focus_i)
            # Lista contínua: foco na altura da pasta aberta; vizinhos ± row_gap
            top = focus_line + (i - focus_i) * row_gap

            # Pasta aberta / vizinhos: só ícone (sem nome) — evita overlap na seta
            use_icon_only = bool(
                (open_folder_index is not None and not is_open)
                or (is_open and force_icon_only_open)
            )
            data = getattr(item, "data", None) or {}
            is_ach = achievement_layout or (
                isinstance(data, dict) and data.get("kind") == "achievement"
            )
            # Conquistas longe: sem capa de rede (performance). Jogos: SEMPRE com capa.
            far = achievement_layout and (not focused) and (not is_open) and dist > 2
            if is_ach and not use_icon_only:
                if far:
                    light = MenuItem(
                        item.title or "",
                        "",
                        item.icon or "EMOJI_EVENTS",
                        cover=None,
                        data={
                            "kind": "achievement",
                            "percent": (data.get("percent") if isinstance(data, dict) else 0) or 0,
                        },
                    )
                    w = self._make_achievement_widget(light, focused=False)
                else:
                    w = self._make_achievement_widget(item, focused)
            else:
                # Jogos: nunca strip cover — todos os ícones carregam
                w = self._make_item_widget(
                    item, i, focused or is_open,
                    show_drill_arrow=is_open,
                    dimmed=bool(open_folder_index is not None and not is_open),
                    icon_only=use_icon_only,
                )
            stack_children.append(
                ft.Container(
                    content=w,
                    top=top,
                    left=pad,
                    width=item_width if not use_icon_only else min(item_width, 120),
                    animate_position=pos_anim,
                )
            )

        visible = max(1, i1 - i0)
        # Altura cobre itens acima e abaixo do foco (lista contínua)
        stack_h = focus_line + max(focus_i - i0, i1 - 1 - focus_i, 1) * row_gap + row_gap + 80
        stack_h = max(stack_h, focus_line + visible * row_gap + 80)
        # Largura na ROW de categorias: compacta (evita o "buraco" enorme entre
        # ícones de categoria). O conteúdo pode ser mais largo e sobressai à direita.
        row_slot_w = int(COL_WIDTH + max(24, pad) + 12)
        content_w = item_width + pad
        return ft.Container(
            content=ft.Stack(
                stack_children,
                width=content_w,
                height=stack_h,
                clip_behavior=ft.ClipBehavior.NONE,
            ),
            width=row_slot_w,
            height=stack_h,
            clip_behavior=ft.ClipBehavior.NONE,
        )

    def _rebuild_columns(self) -> None:
        # Pad do submenu em drill: categoria no 1/8 → submenu no 1/4
        try:
            w = float(getattr(self, "_win_w", None) or 0)
            if w <= 1:
                w = float(self.page.width or 1280)
            self._win_w = w
            drilled = (
                self.photo_folder is not None
                or self.video_folder is not None
                or getattr(self, "_drill_kind", None) in ("trophy_games", "trophy_detail")
                or getattr(self, "_colour_picking", False)
                or getattr(self, "_lang_picking", False)
                or getattr(self, "_cover_adjusting", False)
                or bool(getattr(self, "nav_stack", None))
            )
            if drilled:
                self._drill_submenu_pad = int(max(
                    float(SUBMENU_LEFT_PAD_PX),
                    w * float(DRILL_SUBMENU_X_FRAC)
                    - w * float(DRILL_CAT_X_FRAC)
                    - float(COL_WIDTH) * 0.5,
                ))
            else:
                self._drill_submenu_pad = int(SUBMENU_LEFT_PAD_PX)
        except Exception:
            self._drill_submenu_pad = int(SUBMENU_LEFT_PAD_PX)

        self.xmb_row.controls.clear()
        for i in range(len(CATEGORIES)):
            self.xmb_row.controls.append(self._build_category_column_stacked(i))
            # PS3-style: submenu column(s) sit RIGHT NEXT to the active category
            drilled = (
                self.photo_folder is not None
                or self.video_folder is not None
                or getattr(self, "_drill_kind", None) in ("trophy_games", "trophy_detail")
                or getattr(self, "_colour_picking", False) or getattr(self, "_lang_picking", False)
            )
            if not (drilled and i == self.cat_index):
                continue
            kind = getattr(self, "_drill_kind", None)
            lang = self.settings.language
            if kind == "trophy_detail":
                # 3 barras: PSN(Troféus) | Jogos | Conquistas
                games = list(getattr(self, "_trophy_games_items", None) or self.parent_items or [])
                gidx = int(getattr(self, "_trophy_games_index", 0) or 0)
                if games:
                    gidx = max(0, min(gidx, len(games) - 1))
                # Coluna jogos: sem limite de virtualização
                self.xmb_row.controls.append(self._build_submenu_column(
                    items=games,
                    focus_index=gidx,
                    folder_name=self.tr("trophies"),
                    open_folder_index=gidx,
                    icon_name="EMOJI_EVENTS",
                    item_width=200,
                    force_icon_only_open=True,
                    virtualize=False,
                    gap_y=ITEM_GAP,
                ))
                # Coluna conquistas: 3 acima / 7 abaixo; layout título+desc+barra%
                self.xmb_row.controls.append(self._build_submenu_column(
                    items=list(self.items or []),
                    focus_index=self.item_index,
                    folder_name=self.tr("achievements"),
                    icon_name="EMOJI_EVENTS",
                    item_width=440,
                    extra_left_pad=55,
                    hide_header_label=False,
                    virtualize=False,
                    gap_y=88,
                    achievement_layout=True,
                ))
            elif kind == "trophy_games":
                # Lista de jogos: todos os ícones + animação suave
                self.xmb_row.controls.append(self._build_submenu_column(
                    items=list(self.items or []),
                    focus_index=self.item_index,
                    folder_name=self.tr("trophies"),
                    icon_name="EMOJI_EVENTS",
                    item_width=340,
                    virtualize=False,
                    gap_y=ITEM_GAP,
                ))
            else:
                self.xmb_row.controls.append(self._build_submenu_column())
        self._center_active_column()
        try:
            self.page.update()
        except Exception:
            pass

    def _center_active_column(self) -> None:
        """
        XMB clássico — quem se move é a BARRA DE CATEGORIAS:

          • Tela mentalmente dividida em 4 quadrantes horizontais.
          • A barra vertical de itens permanece sempre no 1.º quarto
            (FOCUS_X_FRAC ≈ 0.25 da largura).
          • Ao navegar ←/→, a row de categorias desliza para que o
            ícone da categoria activa coincida com esse ponto fixo.
          • A lista de itens está ancorada à coluna activa → não
            "salta" de sítio; só a barra horizontal se move.
          • Ao entrar numa pasta: desloca o ponto de foco + pad à
            direita para a coluna interior nascer mais à direita.

        Importante: em Flet, Container.offset é fracção do *próprio*
        tamanho do controlo (não da janela). Por isso o denominador
        tem de ser a largura real da row/slide, senão a lista vertical
        "passeia" pela tela conforme a categoria activa muda.
        """
        w = float(getattr(self, "_win_w", None) or 0)
        if w <= 1:
            try:
                w = float(self.page.width or 1280)
            except Exception:
                w = 1280.0
        self._win_w = w

        drilled = (
            self.photo_folder is not None
            or self.video_folder is not None
            or getattr(self, "_drill_kind", None) in ("trophy_games", "trophy_detail")
            or getattr(self, "_colour_picking", False)
            or getattr(self, "_lang_picking", False)
            or getattr(self, "_cover_adjusting", False)
        )

        # Ponto de foco:
        #  - normal: 1.º quarto (FOCUS_X_FRAC)
        #  - drill:  categoria no 1/8 (DRILL_CAT_X_FRAC); submenu no 1/4
        if drilled:
            focus_x = w * float(DRILL_CAT_X_FRAC)
        else:
            focus_x = w * float(FOCUS_X_FRAC)

        # Centro do ícone da categoria activa DENTRO da row (px).
        # Cada coluna de categoria = COL_WIDTH; o submenu (se existir)
        # é inserido APÓS a cat activa e não altera o centro da cat.
        active_center_in_row = (float(self.cat_index) + 0.5) * float(COL_WIDTH)

        # Pad dinâmico em drill: empurra o submenu para ~1/4 da tela
        # (centro_cat + COL_WIDTH/2 + pad ≈ DRILL_SUBMENU_X_FRAC * w)
        if drilled:
            pad_dyn = max(
                float(SUBMENU_LEFT_PAD_PX),
                w * float(DRILL_SUBMENU_X_FRAC)
                - w * float(DRILL_CAT_X_FRAC)
                - float(COL_WIDTH) * 0.5,
            )
        else:
            pad_dyn = float(SUBMENU_LEFT_PAD_PX)

        # Largura real da row (= tamanho do xmb_slide). offset é relativo a isto.
        slide_w = float(len(CATEGORIES)) * float(COL_WIDTH)
        if drilled:
            pad0 = float(COL_WIDTH + max(24, int(pad_dyn)) + 12)
            slide_w += pad0
            if getattr(self, "_drill_kind", None) == "trophy_detail":
                slide_w += pad0

        # Animação mais suave ao entrar/sair de subpasta
        try:
            anim_ms = int(DRILL_ANIM_MS) if drilled else 280
            self.xmb_slide.animate_offset = ft.Animation(
                duration=anim_ms, curve=ft.AnimationCurve.EASE_OUT
            )
        except Exception:
            pass

        # translation_px = focus_x - active_center  →  ecrã: centro da cat = focus_x
        translation_px = focus_x - active_center_in_row
        frac = translation_px / max(slide_w, 1.0)
        self.xmb_slide.offset = ft.Offset(frac, 0)

        # Guarda pad para o builder do submenu
        self._drill_submenu_pad = int(pad_dyn) if drilled else int(SUBMENU_LEFT_PAD_PX)

    # ==================================================================
    def _reload_items(self) -> None:
        cat_id = CATEGORIES[self.cat_index]["id"]
        lang = self.settings.language
        self.items = []

        if cat_id == "users":
            def tu(a, b):
                return a if lang == "pt" else b
            self.items = [
                MenuItem(
                    self.settings.username,
                    f"Nível {self.settings.get('level', 12)}",
                    "PERSON",
                    on_activate=lambda: self._edit_username(),
                ),
                MenuItem(
                    self.tr("change_name"),
                    self.settings.username,
                    "EDIT",
                    on_activate=lambda: self._edit_username(),
                ),
                MenuItem(
                    self.tr("save_backup"),
                    tu("Jogos + capas + definições", "Games + covers + settings"),
                    "SAVE",
                    on_activate=lambda: self._save_user_backup(),
                ),
                MenuItem(
                    self.tr("restore_backup"),
                    tu("Escolher ficheiro de backup", "Pick a backup file"),
                    "RESTORE",
                    on_activate=lambda: self._restore_user_backup(),
                ),
            ]
        elif cat_id == "settings":
            on_lbl = self.tr("on")
            off_lbl = self.tr("off")
            try:
                theme_lbl = self._wave_theme_label()
            except Exception:
                theme_lbl = str(self.settings.get("wave_theme", "auto"))
            try:
                cover_pct = int(self.settings.get("cover_scale", 100))
            except Exception:
                cover_pct = 100
            self.items = [
                MenuItem(self.tr("language"), self._language_label(), "LANGUAGE",
                         on_activate=lambda: self._open_language_menu()),
                MenuItem(self.tr("colour"), theme_lbl, "WALLPAPER",
                         on_activate=lambda: self._open_colour_menu()),
                MenuItem(
                    self.tr("cover_size"), f"{cover_pct}%", "PHOTO_SIZE_SELECT_LARGE",
                    on_activate=lambda: self._open_cover_scale_adjust(),
                ),
                MenuItem(
                    self.tr("nav_sound"),
                    on_lbl if self.settings.get("nav_sound") else off_lbl,
                    "MUSIC_NOTE", on_activate=lambda: self._toggle_nav_sound(),
                ),
                MenuItem(
                    "Ícones PS3" if self.settings.language == "pt" else "PS3 Icons",
                    on_lbl if self.settings.get("ps3_icons") else off_lbl,
                    "SPORTS_ESPORTS", on_activate=lambda: self._toggle_ps3_icons(),
                ),
                MenuItem(
                    self.tr("fullscreen"),
                    on_lbl if self.settings.fullscreen else off_lbl,
                    "FULLSCREEN", on_activate=lambda: self._toggle_fullscreen(),
                ),
                MenuItem(self.tr("about"), "PCS3 · XMB for PC", "INFO_OUTLINE",
                         on_activate=lambda: self._show_about()),
                MenuItem(
                    "Fechar hub" if self.settings.language == "pt" else "Close hub",
                    "Sair do PCS3" if self.settings.language == "pt" else "Exit PCS3",
                    "POWER_SETTINGS_NEW",
                    on_activate=lambda: self._close_hub(),
                ),
            ]
        elif cat_id == "photos":
            if self.photo_folder is not None:
                self._load_photo_page(reset=True)
            else:
                scanned = self.photo_scanner.snapshot()
                if not scanned:
                    self.items = [MenuItem(
                        self.tr("searching_photos"),
                        "scan em segundo plano", "HOURGLASS_EMPTY",
                    )]
                else:
                    for folder in scanned:
                        label = f"{folder.count}+ fotos" if folder.count >= 40 else f"{folder.count} fotos"
                        self.items.append(MenuItem(
                            folder.name, label, "FOLDER",
                            data={"kind": "folder", "path": folder.path},
                            on_activate=lambda f=folder.path, n=folder.name: self._enter_photo_folder(f, n),
                        ))
        elif cat_id == "video":
            if self.video_folder is not None:
                self._load_video_page(reset=True)
            else:
                scanned = self.video_scanner.snapshot()
                if not scanned:
                    self.items = [MenuItem(
                        self.tr("searching_videos"),
                        "scan em segundo plano", "HOURGLASS_EMPTY",
                    )]
                else:
                    for folder in scanned:
                        label = f"{folder.count}+ vídeos" if folder.count >= 40 else f"{folder.count} vídeos"
                        self.items.append(MenuItem(
                            folder.name, label, "FOLDER",
                            data={"kind": "folder", "path": folder.path},
                            on_activate=lambda f=folder.path, n=folder.name: self._enter_video_folder(f, n),
                        ))
        elif cat_id == "game":
            self.game_manager.scan()
            for g in self.game_manager.games:
                sub = g.subtitle
                last = self._format_last_played(g)
                if last:
                    sub = f"{sub} · {last}" if sub else last
                self.items.append(MenuItem(
                    g.name, sub, "SPORTS_ESPORTS", cover=g.cover_path, data=g,
                    on_activate=lambda game=g: self._open_game(game),
                ))
            self.items.append(MenuItem(
                self.tr("add_game"), "", "ADD",
                on_activate=lambda: self._open_add_game(),
            ))
            scanning = bool(getattr(self, "_store_scanning", False))
            if scanning:
                sub_imp = "A escanear…" if self.settings.language == "pt" else "Scanning…"
            else:
                sub_imp = "Scanner automático" if self.settings.language == "pt" else "Auto scanner"
            self.items.append(MenuItem(
                "Importar Steam / Epic" if self.settings.language == "pt" else "Import Steam / Epic",
                sub_imp,
                "SYNC",
                data={"kind": "import_store"},
                on_activate=lambda: self._import_store_games(),
            ))
        elif cat_id == "psn":
            lang = self.settings.language
            self.items = [
                MenuItem(
                    "Steam",
                    "Abrir cliente" if lang == "pt" else "Open client",
                    "STEAM",
                    data={"kind": "open_steam"},
                    on_activate=lambda: self._open_store_client("steam"),
                ),
                MenuItem(
                    "Epic Games",
                    "Abrir cliente" if lang == "pt" else "Open client",
                    "EPIC",
                    data={"kind": "open_epic"},
                    on_activate=lambda: self._open_store_client("epic"),
                ),
                MenuItem(
                    self.tr("trophies"),
                    f"Steam · Epic · {self.tr('achievements').lower()}",
                    "EMOJI_EVENTS",
                    data={"kind": "trophies"},
                    on_activate=lambda: self._enter_trophies(),
                ),
            ]
        else:
            self.items = [MenuItem(cat_id, "", "CIRCLE")]

        if self.item_index >= len(self.items):
            self.item_index = max(0, len(self.items) - 1)

    def _select_category(self, index: int) -> None:
        if not (0 <= index < len(CATEGORIES)) or index == self.cat_index:
            return
        # Memorizar posição da categoria que vamos deixar
        try:
            self._cat_item_memory[int(self.cat_index)] = int(self.item_index)
        except Exception:
            pass
        # Limpar fade e invalidar scan de troféus em curso
        self._fade_cat = -1
        self._fade_items = []
        self._trophy_scan_token = getattr(self, "_trophy_scan_token", 0) + 1
        self._trophy_scanning = False

        self.cat_index = index
        # Restaurar posição memorizada (ou 0 se primeira visita)
        try:
            self.item_index = int(self._cat_item_memory.get(index, 0) or 0)
        except Exception:
            self.item_index = 0
        self.photo_folder = None
        self.video_folder = None
        self.parent_items = []
        self.parent_index = 0
        self._drill_kind = None
        self._trophy_game = None
        self._trophy_root_items = []
        self._trophy_games_items = []
        self._trophy_games_index = 0
        self._colour_picking = False
        self._lang_picking = False
        self.nav_stack.clear()
        try:
            self._sync_bg_blur()
        except Exception:
            pass
        try:
            self._reload_items()
            if self.item_index >= len(self.items):
                self.item_index = max(0, len(self.items) - 1)
            self._rebuild_columns()
        except Exception as ex:
            print(f"[Nav] select_category: {ex}")
            self.items = [MenuItem(str(ex)[:80], "erro", "ERROR")]
            try:
                self._rebuild_columns()
            except Exception:
                pass

    def _select_item(self, index: int) -> None:
        if not (0 <= index < len(self.items)):
            return
        self.item_index = index
        self._rebuild_columns()

    def _move_cat(self, d: int) -> None:
        # Horizontal navigation while inside a folder/colour: Left exits the submenu
        if (
            self.photo_folder is not None
            or self.video_folder is not None
            or getattr(self, "_drill_kind", None) in ("trophy_games", "trophy_detail")
            or getattr(self, "_colour_picking", False) or getattr(self, "_lang_picking", False)
        ):
            if d < 0:
                self._exit_submenu()
                self.audio.play_nav()
            return
        self._select_category((self.cat_index + d) % len(CATEGORIES))
        self.audio.play_nav()

    def _move_item(self, d: int) -> None:
        if not self.items:
            return
        self.item_index = (self.item_index + d) % len(self.items)
        try:
            self._cat_item_memory[int(self.cat_index)] = int(self.item_index)
        except Exception:
            pass
        if self.items:
            it = self.items[self.item_index]
            kind = it.data.get("kind") if isinstance(getattr(it, "data", None), dict) else None
            if kind == "load_more":
                self._load_more_photos()
                if self.item_index >= len(self.items):
                    self.item_index = max(0, len(self.items) - 1)
            elif kind == "load_more_video":
                self._load_more_videos()
                if self.item_index >= len(self.items):
                    self.item_index = max(0, len(self.items) - 1)
        self._rebuild_columns()
        self.audio.play_nav()
        # ícones de conquistas sob demanda (não bloqueia a navegação)
        if getattr(self, "_drill_kind", None) == "trophy_detail":
            ga = getattr(self, "_trophy_game", None)
            if ga is not None:
                import threading
                snap = list(self.items)
                threading.Thread(
                    target=self._prefetch_achievement_icons,
                    args=(ga, snap),
                    daemon=True,
                ).start()

    def _safe_page_update(self) -> None:
        """UI-thread-safe update. Avoid calling page.update from pad/clock threads."""
        try:
            page = self.page
            if page is None:
                return
            async def _u():
                try:
                    page.update()
                except Exception:
                    pass
            if hasattr(page, "run_task"):
                try:
                    page.run_task(_u)
                    return
                except Exception:
                    pass
            page.update()
        except Exception:
            pass

    def media_src(self, path) -> str:
        """Caminho local para Flet nativo (sem servidor HTTP)."""
        from pathlib import Path as P
        import os
        path = P(path)
        if os.environ.get("XMB_DUAL") == "1" or os.environ.get("XMB_SHELL") == "1":
            try:
                if getattr(self, "wave_server", None) is not None:
                    self.wave_server.start()
                    return self.wave_server.media_url(path)
            except Exception:
                pass
        return str(path.resolve())




    def _build_theme_background(self) -> ft.Control:
        """Paleta oficial PS3 (mês) — gradiente fullscreen, uma janela nativa."""
        from datetime import datetime
        month, night = f"{datetime.now().month:02d}", not (7 <= datetime.now().hour < 19)
        try:
            tid = self.settings.get("wave_theme", "auto")
            for th in self._load_wave_themes():
                if th.get("id") == tid:
                    if th.get("month"):
                        month = str(th["month"])
                    if th.get("night") is not None:
                        night = bool(th["night"])
                    break
        except Exception:
            pass
        start, end = [20, 70, 140], [40, 150, 220]
        try:
            data = json.loads((ROOT / "assets" / "xmb_wave" / "gradients.json").read_text(encoding="utf-8"))
            bank = data.get("night" if night else "day", {})
            preset = bank.get(month) or bank.get("08") or {}
            start = list((preset.get("start") or start)[:3])
            end = list((preset.get("end") or end)[:3])
        except Exception:
            pass

        def _lift(c, amount=28):
            return [min(255, int(v) + amount) for v in c]

        lift = 12 if night else 36
        start = _lift(start, lift)
        end = _lift(end, lift + 8)
        deep = [max(8, start[0] // 5), max(12, start[1] // 4), max(28, start[2] // 3)]

        def hx(c):
            return f"#{int(c[0]):02x}{int(c[1]):02x}{int(c[2]):02x}"

        return ft.Container(
            expand=True,
            gradient=ft.LinearGradient(
                begin=ft.Alignment(-0.3, -1),
                end=ft.Alignment(0.4, 1),
                colors=[hx(start), hx(end), hx(deep)],
                stops=[0.0, 0.52, 1.0],
            ),
        )


    # ---- Idiomas (submenu estilo pasta XMB) ----
    LANGUAGES = (
        ("pt", "Português", "Português (Brasil)"),
        ("en", "English", "English (US)"),
        ("ru", "Русский", "Русский"),
        ("ja", "日本語", "日本語"),
        ("es", "Español", "Español"),
        ("zh", "中文", "中文 (简体)"),
    )

    def tr(self, key: str) -> str:
        """Tradução UI — apenas pt/en/ru/ja/es/zh."""
        lang = self.settings.language
        if lang not in ("pt", "en", "ru", "ja", "es", "zh"):
            lang = "en"
        table = {
            "language": {
                "pt": "Idioma", "en": "Language", "ru": "Язык",
                "ja": "言語", "es": "Idioma", "zh": "语言",
            },
            "trophies": {
                "pt": "Troféus", "en": "Trophies", "ru": "Трофеи",
                "ja": "トロフィー", "es": "Trofeos", "zh": "奖杯",
            },
            "achievements": {
                "pt": "Conquistas", "en": "Achievements", "ru": "Достижения",
                "ja": "実績", "es": "Logros", "zh": "成就",
            },
            "trophies_scanning": {
                "pt": "A procurar conquistas…", "en": "Scanning achievements…",
                "ru": "Поиск достижений…", "ja": "実績を検索中…",
                "es": "Buscando logros…", "zh": "正在扫描成就…",
            },
            "trophies_loading": {
                "pt": "A carregar troféus…", "en": "Loading trophies…",
                "ru": "Загрузка трофеев…", "ja": "トロフィー読込中…",
                "es": "Cargando trofeos…", "zh": "正在加载奖杯…",
            },
            "hidden_achievement": {
                "pt": "Conquista secreta", "en": "Hidden achievement",
                "ru": "Секретное достижение", "ja": "隠し実績",
                "es": "Logro secreto", "zh": "隐藏成就",
            },
            "colour": {
                "pt": "Cor", "en": "Colour", "ru": "Цвет",
                "ja": "カラー", "es": "Color", "zh": "颜色",
            },
            "volume": {
                "pt": "Volume", "en": "Volume", "ru": "Громкость",
                "ja": "音量", "es": "Volumen", "zh": "音量",
            },
            "nav_sound": {
                "pt": "Som de navegação", "en": "Nav sound", "ru": "Звук навигации",
                "ja": "ナビ音", "es": "Sonido de navegación", "zh": "导航音",
            },
            "fullscreen": {
                "pt": "Tela cheia", "en": "Fullscreen", "ru": "Полный экран",
                "ja": "フルスクリーン", "es": "Pantalla completa", "zh": "全屏",
            },
            "about": {
                "pt": "Sobre", "en": "About", "ru": "О программе",
                "ja": "情報", "es": "Acerca de", "zh": "关于",
            },
            "cover_size": {
                "pt": "Tamanho da capa", "en": "Cover size", "ru": "Размер обложки",
                "ja": "カバーサイズ", "es": "Tamaño de portada", "zh": "封面大小",
            },
            "on": {
                "pt": "Ativado", "en": "On", "ru": "Вкл.",
                "ja": "オン", "es": "Activado", "zh": "开",
            },
            "off": {
                "pt": "Desativado", "en": "Off", "ru": "Выкл.",
                "ja": "オフ", "es": "Desactivado", "zh": "关",
            },
            "add_game": {
                "pt": "Adicionar jogo", "en": "Add Game", "ru": "Добавить игру",
                "ja": "ゲームを追加", "es": "Añadir juego", "zh": "添加游戏",
            },
            "apply": {
                "pt": "Aplicar", "en": "Apply", "ru": "Применить",
                "ja": "適用", "es": "Aplicar", "zh": "应用",
            },
            "cancel": {
                "pt": "Cancelar", "en": "Cancel", "ru": "Отмена",
                "ja": "キャンセル", "es": "Cancelar", "zh": "取消",
            },
            "change_name": {
                "pt": "Alterar nome", "en": "Change name", "ru": "Изменить имя",
                "ja": "名前を変更", "es": "Cambiar nombre", "zh": "更改名称",
            },
            "save_backup": {
                "pt": "Guardar backup", "en": "Save backup", "ru": "Сохранить резервную копию",
                "ja": "バックアップ保存", "es": "Guardar copia", "zh": "保存备份",
            },
            "restore_backup": {
                "pt": "Restaurar backup", "en": "Restore backup", "ru": "Восстановить",
                "ja": "バックアップ復元", "es": "Restaurar copia", "zh": "恢复备份",
            },
            "searching_photos": {
                "pt": "Procurando fotos…", "en": "Searching photos…", "ru": "Поиск фото…",
                "ja": "写真を検索中…", "es": "Buscando fotos…", "zh": "正在搜索照片…",
            },
            "searching_videos": {
                "pt": "Procurando vídeos…", "en": "Searching videos…", "ru": "Поиск видео…",
                "ja": "動画を検索中…", "es": "Buscando vídeos…", "zh": "正在搜索视频…",
            },
            "controls": {
                "pt": "Controles",
                "en": "Controls",
                "ru": "Управление",
                "ja": "コントローラー",
                "es": "Controles",
                "zh": "控制器",
            },
            "controls_hint": {
                "pt": "Mapear botões do comando",
                "en": "Remap controller buttons",
                "ru": "Назначить кнопки",
                "ja": "ボタン割り当て",
                "es": "Asignar botones",
                "zh": "映射手柄按键",
            },
            "pad_confirm": {
                "pt": "Confirmar (entrar)",
                "en": "Confirm (enter)",
                "ru": "Подтвердить",
                "ja": "決定",
                "es": "Confirmar",
                "zh": "确认",
            },
            "pad_back": {
                "pt": "Voltar",
                "en": "Back",
                "ru": "Назад",
                "ja": "戻る",
                "es": "Volver",
                "zh": "返回",
            },
            "pad_square": {
                "pt": "Editar (□)",
                "en": "Edit (□)",
                "ru": "Редактировать",
                "ja": "編集",
                "es": "Editar",
                "zh": "编辑",
            },
            "pad_triangle": {
                "pt": "Excluir (△)",
                "en": "Delete (△)",
                "ru": "Удалить",
                "ja": "削除",
                "es": "Eliminar",
                "zh": "删除",
            },
            "pad_up": {
                "pt": "Cima",
                "en": "Up",
                "ru": "Вверх",
                "ja": "上",
                "es": "Arriba",
                "zh": "上",
            },
            "pad_down": {
                "pt": "Baixo",
                "en": "Down",
                "ru": "Вниз",
                "ja": "下",
                "es": "Abajo",
                "zh": "下",
            },
            "pad_left": {
                "pt": "Esquerda",
                "en": "Left",
                "ru": "Влево",
                "ja": "左",
                "es": "Izquierda",
                "zh": "左",
            },
            "pad_right": {
                "pt": "Direita",
                "en": "Right",
                "ru": "Вправо",
                "ja": "右",
                "es": "Derecha",
                "zh": "右",
            },
            "pad_reset": {
                "pt": "Restaurar padrão",
                "en": "Reset to default",
                "ru": "Сброс",
                "ja": "リセット",
                "es": "Restablecer",
                "zh": "恢复默认",
            },
            "pad_press": {
                "pt": "Pressione um botão…",
                "en": "Press a button…",
                "ru": "Нажмите кнопку…",
                "ja": "ボタンを押して…",
                "es": "Pulsa un botón…",
                "zh": "请按一个键…",
            },
        }
        entry = table.get(key, {})
        return entry.get(lang) or entry.get("en") or key

    def _language_label(self) -> str:
        code = self.settings.language
        for c, short, _full in self.LANGUAGES:
            if c == code:
                return short
        return code

    def _open_language_menu(self) -> None:
        """Pasta de idiomas — coluna à direita (igual Cor)."""
        self.parent_items = list(self.items)
        self.parent_index = self.item_index
        self._lang_picking = True
        cur = self.settings.language
        items: list = []
        for code, short, full in self.LANGUAGES:
            items.append(MenuItem(
                short,
                full if code != cur else ("● " + full),
                "LANGUAGE",
                data={"kind": "language", "id": code},
                on_activate=lambda c=code, s=short: self._apply_language(c, s),
            ))
        self.items = items
        try:
            self.item_index = next(
                i for i, it in enumerate(items)
                if isinstance(it.data, dict) and it.data.get("id") == cur
            )
        except StopIteration:
            self.item_index = 0
        self._rebuild_columns()
        self._sync_bg_blur()

    def _apply_language(self, code: str, label: str) -> None:
        self.settings.set("language", code)
        try:
            save = getattr(self.settings, "save", None)
            if callable(save):
                save()
        except Exception:
            pass
        # refresh marks
        for it in self.items:
            if isinstance(it.data, dict) and it.data.get("kind") == "language":
                full = next((f for c, _s, f in self.LANGUAGES if c == it.data.get("id")), "")
                it.subtitle = ("● " + full) if it.data.get("id") == code else full
                it.title = next((s for c, s, _f in self.LANGUAGES if c == it.data.get("id")), it.title)
        self._rebuild_columns()
        self._toast(label)

    def _exit_language_menu(self) -> bool:
        if not getattr(self, "_lang_picking", False):
            return False
        self._lang_picking = False
        if self.parent_items:
            self.items = list(self.parent_items)
            self.item_index = min(self.parent_index, max(0, len(self.items) - 1))
        else:
            self.item_index = 0
            self._reload_items()
        self.parent_items = []
        self.parent_index = 0
        # parent list may still show old language labels — reload settings cat
        try:
            if CATEGORIES[self.cat_index]["id"] == "settings":
                self._reload_items()
        except Exception:
            pass
        self._rebuild_columns()
        self._sync_bg_blur()
        return True

    def _open_colour_menu(self) -> None:
        """
        Menu de cores estilo PS3 XMB:
          coluna de swatches à direita do item 'Cor'.
        """
        lang = self.settings.language
        themes = self._load_wave_themes()
        if not themes:
            self._toast("Sem temas" if lang == "pt" else "No themes")
            return
        self.parent_items = list(self.items)
        self.parent_index = self.item_index
        self._colour_picking = True
        # Reuse photo_folder-like drill flag so submenu column appears
        # We mark via _colour_picking; rebuild will show colour column.
        cur = self.settings.get("wave_theme", "original")
        items: list = []
        for th in themes:
            tid = th.get("id", "")
            name = th.get("name", tid)
            sw = th.get("swatch") or self._swatch_for_theme(th)
            items.append(MenuItem(
                name,
                "●" if tid == cur else "",
                "CIRCLE",
                swatch=sw,
                data={"kind": "colour", "id": tid},
                on_activate=lambda i=tid, n=name: self._apply_colour(i, n),
            ))
        self.items = items
        # focus current
        try:
            self.item_index = next(i for i, it in enumerate(items) if it.data and it.data.get("id") == cur)
        except StopIteration:
            self.item_index = 0
        self._rebuild_columns()
        self._sync_bg_blur()

    def _swatch_for_theme(self, th: dict) -> str:
        """Deriva cor de amostra a partir de gradients.json / month."""
        month = str(th.get("month") or "08").zfill(2)
        night = bool(th.get("night"))
        try:
            data = json.loads((ROOT / "assets" / "xmb_wave" / "gradients.json").read_text(encoding="utf-8"))
            bank = data.get("night" if night else "day", {})
            preset = bank.get(month) or bank.get("08") or {}
            end = preset.get("end") or [40, 150, 220]
            return f"#{int(end[0]):02x}{int(end[1]):02x}{int(end[2]):02x}"
        except Exception:
            return "#4FC3F7"

    def _apply_colour(self, theme_id: str, name: str) -> None:
        self.settings.set("wave_theme", theme_id)
        try:
            save = getattr(self.settings, "save", None)
            if callable(save):
                save()
        except Exception:
            pass
        try:
            self._push_live_wave_theme()
        except Exception as ex:
            print(f"[Colour] push: {ex}")
        # Update marks inside the colour submenu without rebuilding parent
        try:
            cur = theme_id
            for it in self.items:
                if isinstance(getattr(it, "data", None), dict) and it.data.get("kind") == "colour":
                    base = it.title
                    # title stays; subtitle marks selection
                    tid = it.data.get("id")
                    full = next(
                        (th.get("name", tid) for th in self._load_wave_themes() if th.get("id") == tid),
                        str(tid),
                    )
                    it.subtitle = ("● " + full) if tid == cur else full
            self._rebuild_columns()
        except Exception as ex:
            print(f"[Colour] marks: {ex}")
        self._toast(("Tema: " if self.settings.language == "pt" else "Theme: ") + name)


    def _exit_colour_menu(self) -> bool:
        if not getattr(self, "_colour_picking", False):
            return False
        self._colour_picking = False
        if self.parent_items:
            self.items = list(self.parent_items)
            self.item_index = min(self.parent_index, max(0, len(self.items) - 1))
        else:
            self.item_index = 0
            self._reload_items()
        self.parent_items = []
        self.parent_index = 0
        self._rebuild_columns()
        self._sync_bg_blur()
        return True

    def _sync_bg_blur(self) -> None:
        """Blur the WebGL wave when inside a real subfolder (not Cor/Idioma)."""
        try:
            if getattr(self, "_colour_picking", False) or getattr(self, "_lang_picking", False):
                on = False
            else:
                on = bool(
                    getattr(self, "nav_stack", None)
                    or getattr(self, "_drill_kind", None)
                    or getattr(self, "photo_folder", None)
                    or getattr(self, "video_folder", None)
                )
            if hasattr(self, "wave_server") and self.wave_server:
                self.wave_server.write_ui_state(bg_blur=1 if on else 0)
        except Exception as ex:
            print(f"[XMB] bg_blur: {ex}")


    def _safe_cycle_wave_theme(self) -> None:
        try:
            self._cycle_wave_theme()
        except Exception as ex:
            print(f"[Theme] {ex}")
            self._toast(str(ex))

    def _load_wave_themes(self):
        path = ROOT / "assets" / "xmb_wave" / "themes.json"
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("themes") or []
        except Exception:
            return [{"id": "auto", "name": "Automático", "month": None, "night": None}]

    def _wave_theme_label(self) -> str:
        tid = self.settings.get("wave_theme", "auto")
        for th in self._load_wave_themes():
            if th.get("id") == tid:
                return th.get("name", tid)
        return str(tid)

    def _cycle_wave_theme(self) -> None:
        themes = self._load_wave_themes()
        if not themes:
            return
        ids = [th["id"] for th in themes]
        cur = self.settings.get("wave_theme", "auto")
        try:
            i = (ids.index(cur) + 1) % len(ids)
        except ValueError:
            i = 0
        self.settings.set("wave_theme", ids[i])
        # força flush do settings (tema WebGL le /theme.json em tempo real)
        try:
            save = getattr(self.settings, "save", None) or getattr(self.settings, "flush", None)
            if callable(save):
                save()
        except Exception:
            pass
        try:
            self._push_live_wave_theme()
        except Exception as ex:
            print(f"[Theme] push: {ex}")
        try:
            if getattr(self, "bg_layer", None) is not None and not (
                __import__("os").environ.get("XMB_DUAL") == "1"
                or __import__("os").environ.get("XMB_SHELL") == "1"
            ):
                new_bg = self._build_theme_background()
                self.bg_layer.gradient = new_bg.gradient
                try:
                    self.bg_layer.update()
                except Exception:
                    self.page.update()
        except Exception as ex:
            print(f"[Theme] {ex}")
        self._reload_items()
        self._rebuild_columns()
        self._toast("Tema da onda: " + themes[i].get("name", ids[i]))

    def _push_live_wave_theme(self) -> None:
        """Escreve preset atual para a onda WebGL ler sem reiniciar."""
        import json as _json
        from datetime import datetime
        month = f"{datetime.now().month:02d}"
        night = not (7 <= datetime.now().hour < 19)
        tid = self.settings.get("wave_theme", "auto")
        for th in self._load_wave_themes():
            if th.get("id") == tid:
                if th.get("month"):
                    month = str(th["month"]).zfill(2)
                if th.get("night") is not None:
                    night = bool(th["night"])
                break
        preset = f"{month}_{'night' if night else 'day'}"
        payload = {"preset": preset, "month": month, "night": night, "id": tid}
        for path in (
            ROOT / "assets" / "xmb_wave" / "_live_theme.json",
            ROOT / "assets" / "xmb_wave" / "_ui_state.json",
        ):
            try:
                if path.name == "_ui_state.json" and path.exists():
                    try:
                        data = _json.loads(path.read_text(encoding="utf-8"))
                    except Exception:
                        data = {}
                    data.update(payload)
                    path.write_text(_json.dumps(data), encoding="utf-8")
                else:
                    path.write_text(_json.dumps(payload), encoding="utf-8")
            except Exception:
                pass

    def _open_webgl_wave(self) -> None:
        self._toast("Onda WebGL: use o tema em Configurações")

    def _toggle_bg_mode(self) -> None:
        cur = self.settings.get("bg_mode", "wave")
        new = "video" if cur == "wave" else "wave"
        self.settings.set("bg_mode", new)
        self._reload_items()
        self._rebuild_columns()
        self._toast("Reinicie o app para aplicar o fundo")


    def _on_media_scan_update(self, kind: str) -> None:
        """Scanner thread: only set a flag — UI refresh happens on pad/UI tick."""
        self._scan_dirty = kind


    def _flush_scan_ui(self) -> None:
        kind = getattr(self, "_scan_dirty", None)
        if not kind:
            return
        self._scan_dirty = None
        try:
            cat_id = CATEGORIES[self.cat_index]["id"]
            if kind == "photo" and cat_id == "photos" and self.photo_folder is None:
                self._reload_items()
                self._rebuild_columns()
            elif kind == "video" and cat_id == "video" and self.video_folder is None:
                self._reload_items()
                self._rebuild_columns()
        except Exception:
            pass


    def _cycle_theme(self) -> None:
        th = self.theme_manager.cycle()
        self._reload_items()
        self._rebuild_columns()
        self._toast(f"Tema: {th.name}")

    def _toggle_bg_video(self) -> None:
        val = not bool(self.settings.get("bg_video", True))
        self.settings.set("bg_video", val)
        self.theme_manager.set_theme(self.theme_manager.current_id)
        self._reload_items()
        self._rebuild_columns()
        self._toast("Vídeo de fundo: ON" if val else "Vídeo de fundo: OFF")

    def _toggle_nav_sound(self) -> None:
        val = not bool(self.settings.get("nav_sound"))
        self.audio.set_enabled(nav=val)
        self._reload_items()
        self._rebuild_columns()
        if val:
            self.audio.play_nav()
        self._toast("Som de navegação: ON" if val else "Som de navegação: OFF")

    def _toggle_ps3_icons(self) -> None:
        val = not bool(self.settings.get("ps3_icons"))
        self.settings.set("ps3_icons", val)
        try:
            icon_pack.set_ps3_mode(val)
            icon_pack.set_src_resolver(lambda path: self.media_src(path))
        except Exception as ex:
            print(f"[Icons] set_ps3_mode: {ex}")
        self._reload_items()
        self._rebuild_columns()
        try:
            self.page.update()
        except Exception:
            pass
        self._toast("Ícones PS3: ON" if val else "Ícones PS3: OFF")

    def _sync_all(self) -> None:
        """Re-scan stores + media folders."""
        lang = self.settings.language
        self._toast("A sincronizar…" if lang == "pt" else "Syncing…")
        try:
            self._import_store_games()
        except Exception as ex:
            print(f"[Sync] store: {ex}")
        try:
            if getattr(self, "photo_scanner", None):
                self.photo_scanner.start()
            if getattr(self, "video_scanner", None):
                self.video_scanner.start()
        except Exception as ex:
            print(f"[Sync] media: {ex}")
        try:
            self.game_manager.scan()
        except Exception as ex:
            print(f"[Sync] games: {ex}")
        self._reload_items()
        self._rebuild_columns()
        self._toast("Sincronização concluída" if lang == "pt" else "Sync complete")

    def _close_hub(self) -> None:
        """Fecha a aplicação / hub (Flet nativo, dual ou shell/pywebview)."""
        import os
        import sys
        try:
            self.audio.stop_boot()
        except Exception:
            pass
        try:
            self.wave_server.stop()
        except Exception:
            pass
        # Sinal para o processo pywebview / compose fechar
        try:
            flag = ROOT / "assets" / "xmb_wave" / "_quit.flag"
            flag.write_text("1", encoding="utf-8")
        except Exception:
            pass
        try:
            self.wave_server.write_ui_state(video_close=1, quit=1)
        except Exception:
            pass
        # Flet window
        for fn_name in ("destroy", "close"):
            try:
                fn = getattr(getattr(self.page, "window", None), fn_name, None)
                if callable(fn):
                    fn()
            except Exception:
                pass
        try:
            self.page.window.prevent_close = False
        except Exception:
            pass
        try:
            # Alguns builds Flet
            self.page.window.visible = False
        except Exception:
            pass
        # Último recurso: terminar processo
        def _force():
            import time as _t
            _t.sleep(0.4)
            try:
                os._exit(0)
            except Exception:
                try:
                    sys.exit(0)
                except Exception:
                    pass
        import threading
        threading.Thread(target=_force, daemon=True).start()

    def _start_intro(self) -> None:
        """Show PCS3 boot intro with boot music; skippable."""
        self._intro_active = True
        self.view_mode = "intro"
        try:
            # Hide XMB until intro ends
            if getattr(self, "xmb_host", None):
                self.xmb_host.opacity = 0.0
                self.xmb_host.visible = False
            if getattr(self, "intro_layer", None):
                self.intro_layer.visible = True
                self.intro_layer.opacity = 1.0
            self.page.update()
        except Exception as ex:
            print(f"[Intro] show: {ex}")
        try:
            self.audio.play_boot()
        except Exception as ex:
            print(f"[Intro] audio: {ex}")

        def _auto_end():
            time_mod.sleep(7.0)
            if getattr(self, "_intro_active", False):
                self._skip_intro()
        threading.Thread(target=_auto_end, daemon=True).start()

    def _skip_intro(self) -> None:
        if not getattr(self, "_intro_active", False):
            return
        self._intro_active = False
        self.view_mode = "main"
        try:
            self.audio.stop_boot()
        except Exception:
            pass
        try:
            if getattr(self, "intro_layer", None):
                self.intro_layer.visible = False
            if getattr(self, "xmb_host", None):
                self.xmb_host.visible = True
                self.xmb_host.opacity = 1.0
            self._pin_category_line()
            self._center_active_column()
            self.page.update()
        except Exception as ex:
            print(f"[Intro] skip: {ex}")







    def _begin_game_session(self) -> None:
        """Lock hub input while a game is in the foreground."""
        self._game_session = True
        self._hub_focused = False
        try:
            self.controller.hub_focused = False
            self.controller.clear_queue()
        except Exception:
            pass
        print("[XMB] game session ON — hub pad locked")

    def _end_game_session(self) -> None:
        self._game_session = False
        # Só devolve o pad se a janela do hub estiver de volta em foco
        try:
            focused = self._is_hub_foreground()
        except Exception:
            focused = True
        self._hub_focused = focused
        try:
            self.controller.hub_focused = focused
            self.controller.clear_queue()
        except Exception:
            pass
        try:
            self.xmb_host.scale = 1.0
            self.xmb_host.opacity = 1.0
            self.launch_veil.opacity = 0.0
            self.view_mode = "main"
            self.page.update()
        except Exception:
            pass
        print("[XMB] game session OFF")

    def _watch_game_process(self) -> None:
        """When the launched process exits, unlock hub. steam:// has no PID — unlock on focus."""
        def run():
            time_mod.sleep(1.2)
            idle_ticks = 0
            while getattr(self, "_game_session", False):
                try:
                    # Mantém pad bloqueado enquanto jogo corre
                    try:
                        self.controller.hub_focused = False
                    except Exception:
                        pass
                    proc = getattr(self.game_manager, "_running_proc", None)
                    pid = getattr(self.game_manager, "_running_pid", None)
                    if proc is None and pid is None:
                        # No tracked process (Steam URL, .lnk): wait until hub is foreground
                        idle_ticks += 1
                        if idle_ticks > 3 and self._is_hub_foreground():
                            print("[XMB] sem PID + hub em primeiro plano — a libertar")
                            self._end_game_session()
                            return
                        time_mod.sleep(0.8)
                        continue
                    if not self.game_manager.is_game_running():
                        # Só liberta quando o hub volta ao primeiro plano
                        if self._is_hub_foreground():
                            print("[XMB] jogo terminou — a libertar hub")
                            self._end_game_session()
                            try:
                                self._toast(
                                    "De volta ao hub"
                                    if self.settings.language == "pt"
                                    else "Back to hub"
                                )
                            except Exception:
                                pass
                            return
                        # jogo saiu mas outra janela tem foco — espera
                        time_mod.sleep(0.8)
                        continue
                except Exception:
                    pass
                time_mod.sleep(0.8)
        threading.Thread(target=run, daemon=True, name="watch-game").start()


    def _home_combo(self) -> None:
        """Alias — ver _kill_game_return."""
        self._kill_game_return()

    def _kill_game_return(self) -> None:
        """Fecha o jogo à força e devolve o controlo ao hub (comando).

        Atalhos (segurar):
          • L1 + R1 (~1 s)
          • START + SELECT (~0.7 s)
          • L1 + R1 + SELECT (~1 s)
        """
        was = getattr(self, "_game_session", False)
        lang = self.settings.language
        print("[XMB] kill_game_return — a fechar jogo…")
        ok, msg = self.game_manager.stop_running_game()
        # Trazer hub para a frente (Windows)
        try:
            self._bring_hub_foreground()
        except Exception as ex:
            print(f"[XMB] bring foreground: {ex}")
        self._end_game_session()
        # Forçar pad activo
        try:
            self._hub_focused = True
            self.controller.hub_focused = True
            self.controller.clear_queue()
        except Exception:
            pass
        try:
            self.view_mode = "main"
            if getattr(self, "xmb_host", None):
                self.xmb_host.visible = True
                self.xmb_host.opacity = 1.0
                self.xmb_host.scale = 1.0
            if getattr(self, "launch_veil", None):
                self.launch_veil.opacity = 0.0
            self.page.update()
        except Exception:
            pass
        if was or ok:
            self._toast(msg if ok else (
                "Jogo fechado — hub activo" if lang == "pt" else "Game closed — hub active"
            ))
        else:
            self._toast(
                "Hub desbloqueado" if lang == "pt" else "Hub unlocked"
            )

    def _bring_hub_foreground(self) -> None:
        """Restaura/foca a janela do hub (Windows: AttachThreadInput + SetForeground)."""
        import sys
        try:
            self.page.window.visible = True
            try:
                self.page.window.to_front()
            except Exception:
                pass
        except Exception:
            pass
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            pid = kernel32.GetCurrentProcessId()
            found = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            def _enum(hwnd, _l):
                if not user32.IsWindowVisible(hwnd):
                    return True
                p = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
                if p.value == pid:
                    found.append(hwnd)
                return True

            user32.EnumWindows(_enum, 0)
            fg = user32.GetForegroundWindow()
            fg_tid = user32.GetWindowThreadProcessId(fg, None)
            cur_tid = kernel32.GetCurrentThreadId()
            for hwnd in found:
                try:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    if fg_tid and fg_tid != cur_tid:
                        user32.AttachThreadInput(cur_tid, fg_tid, True)
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                    if fg_tid and fg_tid != cur_tid:
                        user32.AttachThreadInput(cur_tid, fg_tid, False)
                except Exception:
                    pass
        except Exception as ex:
            print(f"[XMB] foreground win32: {ex}")

    def _tick_focus_pulse(self) -> None:
        """Glow desativado — no-op."""
        return

    def _request_edit_focused(self) -> None:
        """□ / X / tecla P — editar jogo focado (nome, executável, capa)."""
        if CATEGORIES[self.cat_index]["id"] != "game":
            return
        if not self.items or self.view_mode not in ("main",):
            return
        item = self.items[self.item_index]
        if not isinstance(item.data, GameInfo):
            return
        self._open_edit_game(item.data)

    def _open_edit_game(self, game: GameInfo) -> None:
        """Formulário de edição in-place do jogo selecionado (PC ou emulador/ROM)."""
        from app.game_manager import (
            SUPPORTED_EMULATORS,
            detect_emulator_from_exe,
            detect_emulator_from_rom,
            build_emulator_launch_args,
            _normalize_rom_path,
        )

        self.view_mode = "edit"
        self._edit_game = game
        self._form_focus = 0
        self._form_actions = []
        self._pending_exe = game.executable or ""
        self._pending_cover = game.cover_path or ""
        self._pending_rom = getattr(game, "rom_path", "") or ""
        self._pending_emu_id = getattr(game, "emulator_id", "") or ""
        is_emu = (getattr(game, "game_type", "pc") or "pc") == "emulator" or bool(self._pending_rom)
        self._add_mode = "emulator" if is_emu else "pc"
        lang = self.settings.language

        self._name_field = ft.TextField(
            label="Nome do jogo" if lang == "pt" else "Game name",
            value=game.name,
            width=400,
            bgcolor="#0A1628",
            color="#FFF",
            border_color="#4FC3F7",
            autofocus=True,
        )
        self._desc_field = ft.TextField(
            label="Descrição (opcional)" if lang == "pt" else "Description (optional)",
            value=getattr(game, "description", "") or "",
            width=400,
            bgcolor="#0A1628",
            color="#FFF",
            border_color="#4FC3F7",
            multiline=True,
            min_lines=2,
            max_lines=4,
        )
        self._exe_label = ft.Text(
            self._pending_exe or ("Nenhum executável" if lang == "pt" else "No executable"),
            size=12, color="#90A4AE", width=400,
            max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._rom_label = ft.Text(
            self._pending_rom or ("Nenhuma ROM" if lang == "pt" else "No ROM"),
            size=12, color="#90A4AE", width=400,
            max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._cover_label = ft.Text(
            self._pending_cover or ("Sem capa" if lang == "pt" else "No cover"),
            size=12, color="#90A4AE", width=400,
            max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._detect_label = ft.Text("", size=12, color="#81C784", width=400, max_lines=3)

        self._pc_section = ft.Column(spacing=6, visible=(self._add_mode == "pc"))
        self._emu_section = ft.Column(spacing=6, visible=(self._add_mode == "emulator"))

        def _refresh_detect():
            parts = []
            emu = detect_emulator_from_exe(self._pending_exe) if self._pending_exe else None
            if emu:
                self._pending_emu_id = emu["id"]
                parts.append(
                    f"Emulador: {emu['name']} ({emu['platform']})" if lang == "pt"
                    else f"Emulator: {emu['name']} ({emu['platform']})"
                )
            elif self._pending_exe and self._add_mode == "emulator":
                parts.append(
                    "Emulador não reconhecido — será usado como genérico"
                    if lang == "pt" else "Unknown emulator — will use generic args"
                )
            if self._pending_rom:
                matches = detect_emulator_from_rom(self._pending_rom)
                if matches:
                    names = ", ".join(m["name"] for m in matches[:4])
                    parts.append(
                        f"ROM compatível com: {names}" if lang == "pt"
                        else f"ROM matches: {names}"
                    )
                    if not emu and matches:
                        self._pending_emu_id = matches[0]["id"]
            self._detect_label.value = "\n".join(parts) if parts else ""
            try:
                self._detect_label.update()
            except Exception:
                pass

        def set_mode_pc(_=None):
            self._add_mode = "pc"
            self._pc_section.visible = True
            self._emu_section.visible = False
            _rebuild_edit_form_actions()
            _rebuild_edit_overlay_body()
            self._toast("Modo PC" if lang == "pt" else "PC mode")

        def set_mode_emu(_=None):
            self._add_mode = "emulator"
            self._pc_section.visible = False
            self._emu_section.visible = True
            _rebuild_edit_form_actions()
            _rebuild_edit_overlay_body()
            self._toast("Modo Emulador" if lang == "pt" else "Emulator mode")

        def pick_exe(_=None):
            title = (
                "Selecione o executável do jogo" if self._add_mode == "pc"
                else "Selecione o executável do emulador"
            )
            if lang != "pt":
                title = (
                    "Select game executable" if self._add_mode == "pc"
                    else "Select emulator executable"
                )
            path = self._pick_file_dialog(
                title,
                [
                    ("Executáveis", "*.exe *.bat *.cmd *.lnk *.msi"),
                    ("Todos", "*.*"),
                ],
            )
            if path:
                self._apply_picked_path(path, "exe")
                _refresh_detect()
                try:
                    self.overlay.update()
                except Exception:
                    pass

        def pick_rom(_=None):
            path = self._pick_file_dialog(
                "Selecione a ROM / imagem do jogo" if lang == "pt" else "Select ROM / game image",
                [
                    ("ROMs / Imagens",
                     "*.iso *.bin *.cue *.chd *.cso *.wbfs *.gcm *.gcz *.rvz "
                     "*.xci *.nsp *.nca *.3ds *.cia *.pbp *.xex *.wud *.wux *.wua "
                     "*.nes *.sfc *.smc *.gba *.nds *.n64 *.z64 *.zip *.rar *.7z"),
                    ("Todos", "*.*"),
                ],
            )
            if path:
                self._pending_rom = path
                if self._rom_label:
                    self._rom_label.value = path
                    try:
                        self._rom_label.update()
                    except Exception:
                        pass
                # Auto-fill name from ROM filename if empty
                if self._name_field and not (self._name_field.value or "").strip():
                    stem = Path(path).stem
                    import re as _re
                    import unicodedata as _ud
                    clean = _re.sub(r"[\(\[\{].*?[\)\]\}]", "", stem).strip()
                    clean = "".join(
                        c for c in _ud.normalize("NFD", clean)
                        if not _ud.combining(c)
                    )
                    clean = _re.sub(r"\s*[-_]\s*", " ", clean)
                    clean = _re.sub(r"\s+", " ", clean).strip(" -_.")
                    if clean:
                        self._name_field.value = clean
                        try:
                            self._name_field.update()
                        except Exception:
                            pass
                _refresh_detect()
                try:
                    self.overlay.update()
                except Exception:
                    pass

        def pick_cover(_=None):
            path = self._pick_file_dialog(
                "Selecione a capa" if lang == "pt" else "Select cover",
                [
                    ("Imagens", "*.png *.jpg *.jpeg *.webp *.bmp"),
                    ("Todos", "*.*"),
                ],
            )
            if path:
                self._apply_picked_path(path, "cover")
                try:
                    self.overlay.update()
                except Exception:
                    pass

        def clear_cover(_=None):
            self._pending_cover = ""
            if self._cover_label:
                self._cover_label.value = "Sem capa" if lang == "pt" else "No cover"
                try:
                    self._cover_label.update()
                except Exception:
                    pass

        def search_logo(_=None):
            self._search_logo_for_edit(game)

        def save(_=None):
            name = (self._name_field.value or "").strip()
            if not name:
                self._toast("Informe o nome do jogo" if lang == "pt" else "Enter game name")
                return
            exe = (self._pending_exe or game.executable or "").strip()
            if not exe:
                self._toast("Selecione o executável" if lang == "pt" else "Select executable")
                return
            if self._pending_cover == (game.cover_path or ""):
                cover_arg = None
            else:
                cover_arg = self._pending_cover
            desc = ""
            try:
                desc = (self._desc_field.value or "").strip()
            except Exception:
                desc = getattr(game, "description", "") or ""

            platform = getattr(game, "platform", "PC") or "PC"
            game_type = "pc"
            emu_id = ""
            rom = ""
            launch_args = None
            if self._add_mode == "emulator":
                if not self._pending_rom:
                    self._toast("Selecione a ROM" if lang == "pt" else "Select the ROM")
                    return
                game_type = "emulator"
                rom = _normalize_rom_path(self._pending_rom)
                if not Path(rom).exists():
                    self._toast(
                        f"ROM não encontrada:\n{rom}" if lang == "pt"
                        else f"ROM not found:\n{rom}"
                    )
                    return
                emu = detect_emulator_from_exe(exe)
                if emu:
                    emu_id = emu["id"]
                    platform = emu["platform"]
                elif self._pending_emu_id:
                    emu_id = self._pending_emu_id
                    for e in SUPPORTED_EMULATORS:
                        if e["id"] == emu_id:
                            platform = e["platform"]
                            break
                else:
                    matches = detect_emulator_from_rom(rom)
                    if matches:
                        emu_id = matches[0]["id"]
                        platform = matches[0]["platform"]
                launch_args = build_emulator_launch_args(emu_id, rom, exe)
            else:
                # switching emulator → PC: clear rom
                rom = ""
                emu_id = ""
                launch_args = []

            ok, msg = self.game_manager.update_game(
                game,
                name=name,
                executable=exe,
                cover_path=cover_arg,
                description=desc,
                platform=platform,
                game_type=game_type,
                emulator_id=emu_id,
                rom_path=rom,
                launch_args=launch_args,
            )
            self._toast(msg)
            if ok:
                self._close_overlay()
                self._reload_items()
                self._rebuild_columns()

        # Build sections
        self._pc_section.controls = [
            ft.Text("Executável (.exe)" if lang == "pt" else "Executable (.exe)", size=13, color="#B0BEC5"),
            ft.Row([ft.Button(
                "Escolher arquivo…" if lang == "pt" else "Choose file…",
                icon=ft.Icons.FOLDER_OPEN, on_click=pick_exe,
            )]),
            self._exe_label,
        ]
        self._emu_section.controls = [
            ft.Text(
                "Executável do emulador" if lang == "pt" else "Emulator executable",
                size=13, color="#B0BEC5",
            ),
            ft.Row([ft.Button(
                "Colocar EXE do emulador…" if lang == "pt" else "Set emulator EXE…",
                icon=ft.Icons.MEMORY, on_click=pick_exe,
            )]),
            self._exe_label,
            ft.Container(height=6),
            ft.Text(
                "ROM / imagem do jogo" if lang == "pt" else "ROM / game image",
                size=13, color="#B0BEC5",
            ),
            ft.Row([ft.Button(
                "Colocar ROM…" if lang == "pt" else "Set ROM…",
                icon=ft.Icons.STORAGE, on_click=pick_rom,
            )]),
            self._rom_label,
            self._detect_label,
        ]

        def _rebuild_edit_form_actions():
            if self._add_mode == "pc":
                self._form_actions = [
                    ("mode_pc", "Modo: PC ✓" if lang == "pt" else "Mode: PC ✓", set_mode_pc),
                    ("mode_emu", "Modo: Emulador" if lang == "pt" else "Mode: Emulator", set_mode_emu),
                    ("pick_exe", "Escolher executável" if lang == "pt" else "Choose executable", pick_exe),
                    ("search_logo", "Procurar logo" if lang == "pt" else "Search logo", search_logo),
                    ("pick_cover", "Escolher imagem" if lang == "pt" else "Choose image", pick_cover),
                    ("clear_cover", "Remover capa" if lang == "pt" else "Clear cover", clear_cover),
                    ("save", "Salvar" if lang == "pt" else "Save", save),
                    ("cancel", "Cancelar" if lang == "pt" else "Cancel", lambda _=None: self._close_overlay()),
                ]
            else:
                self._form_actions = [
                    ("mode_pc", "Modo: PC" if lang == "pt" else "Mode: PC", set_mode_pc),
                    ("mode_emu", "Modo: Emulador ✓" if lang == "pt" else "Mode: Emulator ✓", set_mode_emu),
                    ("pick_exe", "EXE do emulador" if lang == "pt" else "Emulator EXE", pick_exe),
                    ("pick_rom", "Colocar ROM" if lang == "pt" else "Set ROM", pick_rom),
                    ("search_logo", "Procurar logo" if lang == "pt" else "Search logo", search_logo),
                    ("pick_cover", "Escolher imagem" if lang == "pt" else "Choose image", pick_cover),
                    ("clear_cover", "Remover capa" if lang == "pt" else "Clear cover", clear_cover),
                    ("save", "Salvar" if lang == "pt" else "Save", save),
                    ("cancel", "Cancelar" if lang == "pt" else "Cancel", lambda _=None: self._close_overlay()),
                ]
            self._form_focus = 0

        def _rebuild_edit_overlay_body():
            title = "Editar jogo" if lang == "pt" else "Edit game"
            body = ft.Column(
                [
                    ft.Text(title, size=22, weight=ft.FontWeight.BOLD, color="#FFF"),
                    ft.Text(game.id, size=11, color="#607D8B"),
                    ft.Container(height=8),
                    ft.Row(
                        [
                            ft.Button(
                                "PC",
                                bgcolor="#1A4A7A" if self._add_mode == "pc" else None,
                                color="#FFF",
                                on_click=set_mode_pc,
                            ),
                            ft.Button(
                                "Emulador" if lang == "pt" else "Emulator",
                                bgcolor="#1A4A7A" if self._add_mode == "emulator" else None,
                                color="#FFF",
                                on_click=set_mode_emu,
                            ),
                        ],
                        spacing=10,
                    ),
                    ft.Container(height=10),
                    self._name_field,
                    ft.Container(height=8),
                    self._desc_field,
                    ft.Container(height=10),
                    self._pc_section,
                    self._emu_section,
                    ft.Container(height=10),
                    ft.Text("Logo / Capa" if lang == "pt" else "Logo / Cover", size=13, color="#B0BEC5"),
                    ft.Row(
                        [
                            ft.Button(
                                "Procurar logo" if lang == "pt" else "Search logo",
                                icon=ft.Icons.SEARCH, on_click=search_logo,
                                bgcolor="#1B5E20", color="#FFF",
                            ),
                            ft.Button(
                                "Escolher imagem…" if lang == "pt" else "Choose image…",
                                icon=ft.Icons.IMAGE, on_click=pick_cover,
                            ),
                        ],
                        spacing=8,
                        wrap=True,
                    ),
                    ft.Container(height=6),
                    ft.OutlinedButton(
                        "Remover capa" if lang == "pt" else "Clear cover",
                        on_click=clear_cover,
                    ),
                    self._cover_label,
                    ft.Container(height=16),
                    ft.Row([
                        ft.Button(
                            "Salvar" if lang == "pt" else "Save",
                            icon=ft.Icons.SAVE, bgcolor="#1A4A7A", color="#FFF", on_click=save,
                        ),
                        ft.OutlinedButton(
                            "Cancelar" if lang == "pt" else "Cancel",
                            on_click=lambda _: self._close_overlay(),
                        ),
                    ], spacing=12),
                    ft.Text(
                        "Comando: ↑↓ opções  ·  ✕ activar  ·  ○ voltar"
                        if lang == "pt"
                        else "Pad: ↑↓ options  ·  ✕ activate  ·  ○ back",
                        size=11, color="#607D8B",
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.START,
                scroll=ft.ScrollMode.AUTO,
                tight=True,
            )
            self.overlay.content = ft.Container(
                content=body,
                width=480, padding=28, bgcolor="#0F1C2E", border_radius=14,
                border=ft.Border.all(1, "#4FC3F7"),
            )
            try:
                self.overlay.update()
            except Exception:
                try:
                    self.page.update()
                except Exception:
                    pass

        _rebuild_edit_form_actions()
        _refresh_detect()
        self.overlay.bgcolor = ft.Colors.with_opacity(0.78, "#000000")
        self.overlay.visible = True
        _rebuild_edit_overlay_body()

    def _request_delete_focused(self) -> None:

        """Triangle / Backspace — only for games (not the Add entry)."""
        if CATEGORIES[self.cat_index]["id"] != "game":
            return
        if not self.items or self.view_mode not in ("main",):
            return
        item = self.items[self.item_index]
        if not isinstance(item.data, GameInfo):
            return
        self._show_delete_confirm(item.data)

    def _show_delete_confirm(self, game: GameInfo) -> None:
        self.view_mode = "confirm"
        self._confirm_game = game
        self._confirm_focus = 0  # 0 = Excluir, 1 = Cancelar
        self._render_delete_confirm()

    def _render_delete_confirm(self) -> None:
        game = self._confirm_game
        if game is None:
            return
        lang = self.settings.language
        title = "Excluir jogo?" if lang == "pt" else "Delete game?"
        body = (
            f"Remover permanentemente \"{game.name}\"?"
            if lang == "pt"
            else f"Permanently remove \"{game.name}\"?"
        )
        yes = "Excluir" if lang == "pt" else "Delete"
        no = "Cancelar" if lang == "pt" else "Cancel"
        focus = self._confirm_focus

        def style_btn(label: str, icon, is_yes: bool, focused: bool):
            if is_yes:
                bg = "#E53935" if focused else "#5D1A1A"
                border = ft.Border.all(2, "#FFCDD2") if focused else None
            else:
                bg = "#37474F" if focused else "#1A237E00"
                border = ft.Border.all(2, "#4FC3F7") if focused else ft.Border.all(1, "#546E7A")
            return ft.Container(
                content=ft.Row(
                    [
                        ft.Icon(icon, color="#FFF", size=20),
                        ft.Text(label, color="#FFF", size=15, weight=ft.FontWeight.W_600),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=8,
                ),
                padding=ft.Padding.symmetric(horizontal=22, vertical=12),
                bgcolor=bg,
                border_radius=10,
                border=border,
                scale=1.06 if focused else 1.0,
                animate_scale=ft.Animation(duration=120, curve=ft.AnimationCurve.EASE_OUT),
                on_click=lambda e, y=is_yes: self._confirm_delete(y),
            )

        card = ft.Container(
            content=ft.Column(
                [
                    ft.Icon(ft.Icons.DELETE_FOREVER, size=48, color="#EF5350"),
                    ft.Text(title, size=22, weight=ft.FontWeight.BOLD, color="#FFF"),
                    ft.Container(height=8),
                    ft.Text(body, size=14, color="#B0BEC5", text_align=ft.TextAlign.CENTER),
                    ft.Container(height=20),
                    ft.Row(
                        [
                            style_btn(yes, ft.Icons.DELETE, True, focus == 0),
                            style_btn(no, ft.Icons.CLOSE, False, focus == 1),
                        ],
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=16,
                    ),
                    ft.Container(height=8),
                    ft.Text(
                        "← →  selecionar   ·   Enter confirmar   ·   Esc cancelar"
                        if lang == "pt"
                        else "← →  select   ·   Enter confirm   ·   Esc cancel",
                        size=11, color="#607D8B",
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True,
            ),
            padding=32,
            bgcolor="#0F1C2E",
            border_radius=16,
            border=ft.Border.all(1, "#4FC3F7"),
            opacity=1.0,
            scale=1.0,
            animate_opacity=ft.Animation(duration=280, curve=ft.AnimationCurve.EASE_OUT),
            animate_scale=ft.Animation(duration=280, curve=ft.AnimationCurve.EASE_OUT),
        )
        first = self.overlay.content is None or not self.overlay.visible
        self.overlay.content = card
        self.overlay.bgcolor = ft.Colors.with_opacity(0.72, "#000000")
        self.overlay.visible = True
        if first:
            card.opacity = 0.0
            card.scale = 0.92
            try:
                self.page.update()
            except Exception:
                pass

            def fade_in():
                time_mod.sleep(0.03)
                try:
                    card.opacity = 1.0
                    card.scale = 1.0
                    self.page.update()
                except Exception:
                    pass

            threading.Thread(target=fade_in, daemon=True).start()
        else:
            try:
                self.page.update()
            except Exception:
                pass

    def _confirm_move_focus(self, delta: int) -> None:
        if self.view_mode != "confirm":
            return
        self._confirm_focus = (self._confirm_focus + delta) % 2
        self.audio.play_nav()
        self._render_delete_confirm()

    def _confirm_delete(self, yes: bool) -> None:
        game = self._confirm_game
        self._confirm_game = None

        def finish():
            try:
                if self.overlay.content:
                    self.overlay.content.opacity = 0.0
                    self.overlay.content.scale = 0.94
                self.overlay.opacity = 0.0
                self.page.update()
            except Exception:
                pass
            time_mod.sleep(0.22)
            self.view_mode = "main"
            self.overlay.visible = False
            self.overlay.content = None
            self.overlay.opacity = 1.0
            self.overlay.bgcolor = ft.Colors.with_opacity(0.94, "#0A1628")
            try:
                self.page.update()
            except Exception:
                pass
            if yes and game is not None:
                ok, msg = self.game_manager.delete_game(game)
                self._toast(msg)
                if ok:
                    self._reload_items()
                    self._rebuild_columns()

        threading.Thread(target=finish, daemon=True).start()

    def _activate(self) -> None:
        if not self.items:
            return
        item = self.items[self.item_index]
        if item.on_activate:
            item.on_activate()

    def _load_photo_page(self, *, reset: bool = False) -> None:
        """Fill self.items with a page of photos from the current folder."""
        if self.photo_folder is None:
            return
        if reset:
            self.photo_offset = 0
            self.items = []
        entries, total = self.photo_manager.list_images(
            self.photo_folder, offset=self.photo_offset, limit=30
        )
        self.photo_total = total
        if reset and not entries:
            self.items = [MenuItem("Pasta vazia", str(self.photo_folder), "FOLDER")]
            return
        for e in entries:
            self.items.append(MenuItem(
                e.name, e.path.suffix.upper().lstrip("."),
                "IMAGE", cover=str(e.path.resolve()),
                data={"path": e.path, "kind": "photo"},
                on_activate=lambda p=e.path: self._open_photo_path(p),
            ))
        self.photo_offset += len(entries)
        if self.photo_offset < total:
            self.items.append(MenuItem(
                f"Carregar mais… ({self.photo_offset}/{total})",
                "", "EXPAND_MORE",
                data={"kind": "load_more"},
                on_activate=lambda: self._load_more_photos(),
            ))

    def _enter_photo_folder(self, folder_path, name: str = "") -> None:
        """Drill into a photo folder — XMB shift + new column."""
        from pathlib import Path as P
        self.parent_items = list(self.items)
        self.parent_index = self.item_index
        self.photo_folder = P(folder_path)
        self.video_folder = None
        self._drill_kind = "photo"
        self.nav_stack.append({
            "title": name or self.photo_folder.name,
            "folder": self.photo_folder,
            "parent_index": self.parent_index,
            "kind": "photo",
        })
        self.item_index = 0
        self._load_photo_page(reset=True)
        self._rebuild_columns()
        self._sync_bg_blur()

    def _enter_video_folder(self, folder_path, name: str = "") -> None:
        """Drill into a video folder — same XMB pattern as photos."""
        from pathlib import Path as P
        self.parent_items = list(self.items)
        self.parent_index = self.item_index
        self.video_folder = P(folder_path)
        self.photo_folder = None
        self._drill_kind = "video"
        self.nav_stack.append({
            "title": name or self.video_folder.name,
            "folder": self.video_folder,
            "parent_index": self.parent_index,
            "kind": "video",
        })
        self.item_index = 0
        self._load_video_page(reset=True)
        self._rebuild_columns()
        self._sync_bg_blur()

    # ------------------------------------------------------------------
    # PSN → Troféus (Steam + Epic achievements)
    # ------------------------------------------------------------------

    def _open_store_client(self, store: str) -> None:
        """Abre Steam/Epic: se já estiver a correr, traz para a frente; senão inicia."""
        import os
        import subprocess

        store = (store or "").lower().strip()
        lang = self.settings.language

        def _find_and_focus(process_names) -> bool:
            try:
                import ctypes
                from ctypes import wintypes
                user32 = ctypes.windll.user32
                found = []

                @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
                def enum_proc(hwnd, lparam):
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    try:
                        import psutil
                        pname = (psutil.Process(pid.value).name() or "").lower()
                    except Exception:
                        return True
                    for n in process_names:
                        nl = n.lower()
                        if pname == nl or pname.startswith(nl.replace(".exe", "")):
                            found.append(hwnd)
                            break
                    return True

                user32.EnumWindows(enum_proc, 0)
                if not found:
                    # still running but no visible window?
                    try:
                        import psutil
                        for n in process_names:
                            for p in psutil.process_iter(["name"]):
                                pname = (p.info.get("name") or "").lower()
                                if pname == n.lower():
                                    return True
                    except Exception:
                        pass
                    return False
                hwnd = found[0]
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
                return True
            except Exception as ex:
                print(f"[Store] focus: {ex}")
                try:
                    import psutil
                    for n in process_names:
                        for p in psutil.process_iter(["name"]):
                            if (p.info.get("name") or "").lower() == n.lower():
                                return True
                except Exception:
                    pass
                return False

        def _launch(paths, url=None) -> bool:
            for pth in paths:
                if pth and os.path.isfile(pth):
                    try:
                        subprocess.Popen([pth], shell=False)
                        return True
                    except Exception as ex:
                        print(f"[Store] launch {pth}: {ex}")
            if url:
                try:
                    os.startfile(url)  # type: ignore[attr-defined]
                    return True
                except Exception:
                    try:
                        subprocess.Popen(["cmd", "/c", "start", "", url], shell=False)
                        return True
                    except Exception as ex:
                        print(f"[Store] url {url}: {ex}")
            return False

        if store == "steam":
            if _find_and_focus(["steam.exe", "steam"]):
                self._toast("Steam: em primeiro plano" if lang == "pt" else "Steam: brought to front")
                return
            pf86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
            pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
            paths = [
                os.path.join(pf86, "Steam", "steam.exe"),
                os.path.join(pf, "Steam", "steam.exe"),
            ]
            if _launch(paths, "steam://open/main"):
                self._toast("Steam: a abrir…" if lang == "pt" else "Steam: opening…")
            else:
                self._toast("Steam não encontrado" if lang == "pt" else "Steam not found")
            return

        if store == "epic":
            if _find_and_focus(["EpicGamesLauncher.exe", "EpicGamesLauncher"]):
                self._toast("Epic Games: em primeiro plano" if lang == "pt" else "Epic Games: brought to front")
                return
            local = os.environ.get("LOCALAPPDATA") or ""
            pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
            paths = [
                os.path.join(local, "EpicGamesLauncher", "Portal", "Binaries", "Win64", "EpicGamesLauncher.exe"),
                os.path.join(local, "EpicGamesLauncher", "Portal", "Binaries", "Win32", "EpicGamesLauncher.exe"),
                os.path.join(pf, "Epic Games", "Launcher", "Portal", "Binaries", "Win64", "EpicGamesLauncher.exe"),
                os.path.join(pf, "Epic Games", "Launcher", "Portal", "Binaries", "Win32", "EpicGamesLauncher.exe"),
            ]
            if _launch(paths, "com.epicgames.launcher://"):
                self._toast("Epic Games: a abrir…" if lang == "pt" else "Epic Games: opening…")
            else:
                self._toast("Epic Games não encontrado" if lang == "pt" else "Epic Games not found")
            return

        self._toast(f"Store desconhecida: {store}")

    def _enter_trophies(self) -> None:
        """PSN → Troféus: list games that have Steam/Epic achievement data."""
        if getattr(self, "_trophy_scanning", False):
            self._toast(self.tr("trophies_loading"))
            return
        lang = self.settings.language
        self._trophy_scanning = True
        # Token: se o utilizador sair de Troféus, o apply() é ignorado
        self._trophy_scan_token = getattr(self, "_trophy_scan_token", 0) + 1
        token = self._trophy_scan_token
        # Guardar contexto no momento do clique (para não sobrescrever outra categoria)
        snap_items = list(self.items)
        snap_index = int(self.item_index)
        self._toast(self.tr("trophies_scanning"))

        def work():
            games_data = []
            err = None
            try:
                from app.achievement_scanner import scan_hub_games_with_achievements
                # scan() de jogos pode ser pesado — só se lista vazia
                try:
                    if not getattr(self.game_manager, "games", None):
                        self.game_manager.scan()
                except Exception:
                    self.game_manager.scan()
                games_data = scan_hub_games_with_achievements(
                    self.game_manager.games,
                    lang=lang,
                    include_orphan_schemas=False,  # rápido: só jogos do hub
                )
            except Exception as ex:
                err = ex
                print(f"[Trophies] scan: {ex}")

            def apply():
                self._trophy_scanning = False
                # Ignorar se já não é este scan ou utilizador saiu
                if token != getattr(self, "_trophy_scan_token", 0):
                    return
                cat_id = ""
                try:
                    cat_id = CATEGORIES[self.cat_index]["id"]
                except Exception:
                    pass
                if cat_id != "psn":
                    return  # está noutra categoria — não injeta lista
                if err:
                    self._toast(f"Troféus: {err}")
                    return
                if not games_data:
                    # Subpasta vazia — mensagem estilo PS3 + dica Steam/Epic
                    self.parent_items = list(snap_items)
                    self.parent_index = snap_index
                    self._drill_kind = "trophy_games"
                    self._trophy_root_items = list(snap_items)
                    self._trophy_games_items = []
                    if not self.nav_stack or self.nav_stack[-1].get("kind") != "trophy_games":
                        self.nav_stack.append({
                            "title": self.tr("trophies"),
                            "kind": "trophy_games",
                            "parent_index": snap_index,
                        })
                    if lang == "pt":
                        self.items = [
                            MenuItem(
                                "Não há nenhum troféu",
                                "Se você jogar uma partida de um jogo que aceite o recurso de troféu "
                                "e colecionar troféus, eles serão mostrados aqui.",
                                "EMOJI_EVENTS",
                                data={"kind": "trophies_empty"},
                            ),
                            MenuItem(
                                '"Adicione e entre num jogo Steam/Epic para carregar as conquistas."',
                                "",
                                "INFO_OUTLINE",
                                data={"kind": "trophies_empty_hint"},
                            ),
                        ]
                    else:
                        self.items = [
                            MenuItem(
                                "There are no trophies",
                                "If you play a game that supports trophies and collect them, "
                                "they will be shown here.",
                                "EMOJI_EVENTS",
                                data={"kind": "trophies_empty"},
                            ),
                            MenuItem(
                                '"Add and launch a Steam/Epic game to load achievements."',
                                "",
                                "INFO_OUTLINE",
                                data={"kind": "trophies_empty_hint"},
                            ),
                        ]
                    self.item_index = 0
                    self._rebuild_columns()
                    self._sync_bg_blur()
                    return
                self._trophy_root_items = list(snap_items)
                self.parent_items = list(snap_items)
                self.parent_index = snap_index
                self.photo_folder = None
                self.video_folder = None
                self._trophy_game = None
                self._drill_kind = "trophy_games"
                # Evitar empilhar várias vezes se reentrado
                if not self.nav_stack or self.nav_stack[-1].get("kind") != "trophy_games":
                    self.nav_stack.append({
                        "title": self.tr("trophies"),
                        "kind": "trophy_games",
                        "parent_index": snap_index,
                    })
                self.items = []
                for ga in games_data:
                    cover = ga.cover_path or None
                    src = (getattr(ga, "source", "") or "steam").lower()
                    src_lbl = "Epic" if src == "epic" else "Steam"
                    tot = int(getattr(ga, "total", 0) or 0)
                    unl = int(getattr(ga, "unlocked_count", 0) or 0)
                    try:
                        pct = float(getattr(ga, "completion_percent", 0) or 0)
                    except (TypeError, ValueError):
                        pct = 100.0 * unl / tot if tot else 0.0
                    sub = f"{src_lbl} · {unl}/{tot}" if tot else src_lbl
                    self.items.append(MenuItem(
                        ga.name,
                        sub,
                        "EMOJI_EVENTS",
                        cover=cover,
                        data={
                            "kind": "trophy_game",
                            "app_id": ga.app_id,
                            "ga": ga,
                            "source": src,
                            "total": tot,
                            "unlocked": unl,
                            "completion": pct,
                        },
                        on_activate=lambda g=ga: self._enter_trophy_detail(g),
                    ))
                self._trophy_games_items = list(self.items)
                self._trophy_games_index = 0
                self.item_index = 0
                self._rebuild_columns()
                self._sync_bg_blur()
                self._toast(
                    f"{len(games_data)} jogo(s) com troféus"
                    if lang == "pt"
                    else f"{len(games_data)} game(s) with trophies"
                )

            try:
                if hasattr(self.page, "run_task"):
                    async def _a():
                        apply()
                    self.page.run_task(_a)
                else:
                    apply()
            except Exception:
                try:
                    apply()
                except Exception as ex2:
                    print(f"[Trophies] apply: {ex2}")
                    self._trophy_scanning = False

        import threading
        threading.Thread(target=work, daemon=True).start()

    def _enter_trophy_detail(self, ga) -> None:
        """Troféus → jogo: lista de conquistas (nome, ícone, descrição, %)."""
        lang = self.settings.language
        if not ga:
            self._toast(
                "Sem conquistas neste jogo" if lang == "pt" else "No achievements for this game"
            )
            return
        # Recarregar conquistas sob demanda se lista vazia
        if not getattr(ga, "achievements", None):
            try:
                src = (getattr(ga, "source", "") or "steam").lower()
                if src == "epic" and getattr(ga, "app_id", None):
                    from app.achievement_scanner import fetch_epic_achievements, GameAchievements
                    locale = "pt-BR" if (lang or "")[:2].lower() in ("pt", "br") else "en-US"
                    achs = fetch_epic_achievements(str(ga.app_id), locale=locale)
                    if achs:
                        ga = GameAchievements(
                            app_id=ga.app_id, name=ga.name, achievements=achs,
                            cover_path=getattr(ga, "cover_path", "") or "", source="epic",
                        )
                elif getattr(ga, "app_id", None):
                    from app.achievement_scanner import load_achievements_for_app
                    fresh = load_achievements_for_app(
                        str(ga.app_id), lang=lang, game_name=ga.name,
                        cover_path=getattr(ga, "cover_path", "") or "",
                        fetch_percent=True,
                    )
                    if fresh and fresh.achievements:
                        ga = fresh
            except Exception as ex:
                print(f"[Trophies] reload detail: {ex}")
        if not getattr(ga, "achievements", None):
            self._toast(
                "Sem conquistas neste jogo" if lang == "pt" else "No achievements for this game"
            )
            return
        # Reaplicar progresso do jogador ao abrir (binário local + XML perfil)
        src = (getattr(ga, "source", "") or "steam").lower()
        if src != "epic" and getattr(ga, "app_id", None):
            try:
                from app.achievement_scanner import load_player_achievement_state
                player = load_player_achievement_state(str(ga.app_id))
                if player:
                    pl = {k.lower(): v for k, v in player.items()}
                    for ach in ga.achievements:
                        st = player.get(ach.id) or pl.get((ach.id or "").lower())
                        if st is None:
                            st = player.get(ach.name) or pl.get((ach.name or "").lower())
                        if not st:
                            continue
                        ach.unlocked = bool(st.get("unlocked"))
                        ach.percent = 100.0 if ach.unlocked else float(st.get("progress") or 0)
                        ach.unlock_time = int(st.get("unlock_time") or 0)
                    print(f"[Trophies] detail refresh unlocked="
                          f"{sum(1 for a in ga.achievements if a.unlocked)}/{len(ga.achievements)}")
            except Exception as ex:
                print(f"[Trophies] player refresh: {ex}")
        # push current games list so Back returns here
        self.nav_stack.append({
            "title": ga.name,
            "kind": "trophy_detail",
            "items": list(self.items),
            "index": self.item_index,
            "parent_items": list(self.parent_items),
            "parent_index": self.parent_index,
        })
        # Coluna do meio = jogos; categoria continua a mostrar raiz PSN (Troféus)
        self._trophy_games_items = list(self.items)
        self._trophy_games_index = self.item_index
        # Esconde o nome do jogo aberto (só capa + seta) — evita bugs de layout
        try:
            gi = self._trophy_games_index
            if 0 <= gi < len(self._trophy_games_items):
                opened = self._trophy_games_items[gi]
                self._trophy_games_items[gi] = MenuItem(
                    "",  # nome some enquanto a pasta de conquistas está aberta
                    "",
                    opened.icon,
                    cover=opened.cover,
                    data=opened.data,
                    on_activate=opened.on_activate,
                )
        except Exception:
            pass
        # parent_items = raiz PSN para a coluna da categoria
        if getattr(self, "_trophy_root_items", None):
            self.parent_items = list(self._trophy_root_items)
            # parent_index já aponta para "Troféus" na raiz
        else:
            self.parent_items = list(self.items)
            self.parent_index = self.item_index
        self._trophy_game = ga
        self._drill_kind = "trophy_detail"
        self.items = []
        for ach in ga.achievements:
            # use cached icon only (background thread fills the rest)
            icon_path = self._achievement_icon_path(ga.app_id, ach, download=False)
            title = ach.name or ach.id
            if ach.hidden and not ach.unlocked:
                title = "???"
            desc = (ach.description or "").strip()
            if ach.hidden and not ach.unlocked and not desc:
                desc = self.tr("hidden_achievement")
            pct = ach.percent_label
            sub = desc
            if pct and pct != "—":
                sub = f"{pct} · {desc}" if desc else pct
            if len(sub) > 90:
                sub = sub[:87] + "…"
            self.items.append(MenuItem(
                title,
                sub,
                "EMOJI_EVENTS",
                cover=icon_path,
                data={
                    "kind": "achievement",
                    "app_id": ga.app_id,
                    "ach_id": ach.id,
                    "percent": ach.percent,
                    "unlocked": bool(getattr(ach, "unlocked", False)),
                    "ach": ach,
                },
                on_activate=lambda a=ach, g=ga: self._show_achievement_detail(g, a),
            ))
        self.item_index = 0
        self._rebuild_columns()
        self._sync_bg_blur()
        # fill icons in background without blocking navigation
        import threading
        threading.Thread(
            target=self._prefetch_achievement_icons,
            args=(ga, list(self.items)),
            daemon=True,
        ).start()

    def _achievement_icon_path(self, app_id: str, ach, download: bool = True) -> Optional[str]:
        """Return cached achievement icon path; optionally download from CDN."""
        url = (getattr(ach, "icon_url", None) or getattr(ach, "icon_gray_url", None) or "").strip()
        if not url:
            return None
        cache = ROOT / "assets" / "achievement_cache" / str(app_id)
        try:
            cache.mkdir(parents=True, exist_ok=True)
        except Exception:
            return None
        safe = re.sub(r"[^\w\-]+", "_", str(getattr(ach, "id", "ach")))[:80]
        ext = ".jpg"
        low = url.lower()
        if ".png" in low:
            ext = ".png"
        elif ".webp" in low:
            ext = ".webp"
        dest = cache / f"{safe}{ext}"
        if dest.exists() and dest.stat().st_size > 200:
            return str(dest)
        if not download:
            return None
        try:
            import urllib.request
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                    )
                },
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
            if len(data) > 200:
                dest.write_bytes(data)
                return str(dest)
        except Exception as ex:
            print(f"[Trophies] icon {getattr(ach, 'id', '?')}: {ex}")
        return str(dest) if dest.exists() else None

    def _prefetch_achievement_icons(self, ga, items_snapshot) -> None:
        """Background: download a few icons near the current focus (never all at once)."""
        if not ga or getattr(self, "_drill_kind", None) != "trophy_detail":
            return
        # Só os primeiros ~16 (zona inicial); resto sob demanda ao navegar
        focus = int(getattr(self, "item_index", 0) or 0)
        n = len(items_snapshot or [])
        if n == 0:
            return
        i0 = max(0, focus - 2)
        i1 = min(n, focus + 14)
        changed = False
        for i in range(i0, i1):
            it = items_snapshot[i]
            data = getattr(it, "data", None) or {}
            ach = data.get("ach")
            if not ach or getattr(it, "cover", None):
                continue
            path = self._achievement_icon_path(ga.app_id, ach, download=True)
            if path:
                it.cover = path
                changed = True
        if not changed:
            return
        if getattr(self, "_drill_kind", None) != "trophy_detail":
            return
        if getattr(self, "_trophy_game", None) is not ga:
            return
        # Um único refresh no fim — não por cada ícone
        try:
            if hasattr(self.page, "run_task"):
                async def _u():
                    try:
                        self._rebuild_columns()
                    except Exception:
                        pass
                self.page.run_task(_u)
            else:
                self._rebuild_columns()
        except Exception as ex:
            print(f"[Trophies] icon refresh: {ex}")

    def _show_achievement_detail(self, ga, ach) -> None:
        """Toast / snack with full achievement info."""
        lang = self.settings.language
        lines = [
            ach.name or ach.id,
            "",
            (ach.description or (
                "Sem descrição" if lang == "pt" else "No description"
            )).strip(),
            "",
            f"{'Desbloqueio global' if lang == 'pt' else 'Global unlock'}: {ach.percent_label}",
        ]
        if ach.hidden:
            lines.append("🔒 " + ("Secreta" if lang == "pt" else "Hidden"))
        self.page.snack_bar = ft.SnackBar(
            content=ft.Text("\n".join(lines), color="#FFF", size=13),
            bgcolor="#0F1C2E",
            duration=6000,
        )
        self.page.snack_bar.open = True
        try:
            self.page.update()
        except Exception:
            pass

    def _load_video_page(self, *, reset: bool = False) -> None:
        if self.video_folder is None:
            return
        if reset:
            self.video_offset = 0
            self.items = []
        entries, total = self.video_manager.list_videos(
            self.video_folder, offset=self.video_offset, limit=30
        )
        self.video_total = total
        if reset and not entries:
            self.items = [MenuItem("Pasta vazia", str(self.video_folder), "FOLDER")]
            return
        for e in entries:
            self.items.append(MenuItem(
                e.name, e.path.suffix.upper().lstrip("."),
                "VIDEOCAM",
                data={"path": e.path, "kind": "video"},
                on_activate=lambda p=e.path: self._open_video_path(p),
            ))
        self.video_offset += len(entries)
        if self.video_offset < total:
            self.items.append(MenuItem(
                f"Carregar mais… ({self.video_offset}/{total})",
                "", "EXPAND_MORE",
                data={"kind": "load_more_video"},
                on_activate=lambda: self._load_more_videos(),
            ))

    def _load_more_videos(self) -> None:
        if self.video_folder is None:
            return
        if self.items and isinstance(getattr(self.items[-1], "data", None), dict):
            if self.items[-1].data.get("kind") == "load_more_video":
                self.items.pop()
        before = len(self.items)
        self._load_video_page(reset=False)
        if len(self.items) == before:
            self._toast("Não há mais vídeos")
            return
        self._rebuild_columns()

    def _post_to_shell(self, payload: dict) -> bool:
        """Mensagem ao compose.html (parent) — vídeo / fullscreen."""
        import json
        try:
            msg = json.dumps(payload, ensure_ascii=False)
            js = (
                "try{"
                "var p=window.parent;"
                "if(p&&p!==window){p.postMessage(" + msg + ",'*');}"
                "else{window.postMessage(" + msg + ",'*');}"
                "}catch(e){console.error(e);}"
            )
            for name in ("run_javascript", "run_js"):
                fn = getattr(self.page, name, None)
                if callable(fn):
                    try:
                        fn(js)
                        return True
                    except Exception as ex:
                        print(f"[Shell JS {name}] {ex}")
            # Flet 0.8x: page.context / session
            try:
                if hasattr(self.page, "eval"):
                    self.page.eval(js)
                    return True
            except Exception as ex:
                print(f"[Shell eval] {ex}")
            return False
        except Exception as ex:
            print(f"[Shell post] {ex}")
            return False

    def _open_video_path(self, path) -> None:
        """Reproduz vídeo no compose (HTML5) ou overlay Flet / SO."""
        from pathlib import Path as P
        import os
        path = P(path)
        if not path.exists():
            self._toast("Arquivo não encontrado")
            return

        media_url = None
        try:
            if getattr(self, "wave_server", None) is not None:
                self.wave_server.start()
                media_url = self.wave_server.media_url(path)
        except Exception as ex:
            print(f"[Video media_url] {ex}")
            self._toast(f"URL vídeo: {ex}")

        if os.environ.get("XMB_SHELL") == "1" and media_url:
            # 1) estado JSON (compose faz poll) — fiável
            try:
                self.wave_server.write_ui_state(
                    video=media_url, video_name=path.name, video_close=0
                )
            except Exception as ex:
                print(f"[Video ui_state] {ex}")
            # 2) postMessage se a API JS existir
            self._post_to_shell({
                "type": "xmb-video-open",
                "url": media_url,
                "name": path.name,
            })
            self._video_playing = True
            self.view_mode = "video"
            self._toast("Esc para sair do vídeo")
            return

        src = media_url or str(path.resolve())
        self.view_mode = "video"
        self._video_playing = True
        self._video_player = None
        player = None
        try:
            import flet_video as ftv
            player = ftv.Video(
                playlist=[ftv.VideoMedia(src)],
                autoplay=True,
                expand=True,
                fit=ft.BoxFit.CONTAIN,
                volume=100,
            )
            self._video_player = player
        except Exception as ex:
            print(f"[Video flet] {ex}")
            try:
                import subprocess
                if os.name == "nt":
                    os.startfile(str(path.resolve()))
                else:
                    subprocess.Popen(["xdg-open", str(path.resolve())])
                self._toast("Aberto no leitor do sistema")
            except Exception as e2:
                self._toast(f"Erro vídeo: {e2}")
            self._video_playing = False
            self.view_mode = "main"
            return

        def close_btn(_=None):
            self._close_video_shell()

        self.overlay.bgcolor = "#000000"
        self.overlay.content = ft.Container(
            content=ft.Column(
                [
                    ft.Container(
                        content=ft.Row([
                            ft.TextButton("← Voltar (Esc)", on_click=close_btn),
                            ft.Text(path.name, color="#B0BEC5", expand=True),
                        ]),
                        padding=ft.Padding.symmetric(horizontal=12, vertical=6),
                        bgcolor="#0A1628",
                    ),
                    ft.Container(
                        content=player,
                        expand=True,
                        alignment=ft.Alignment.CENTER,
                        bgcolor="#000000",
                        clip_behavior=ft.ClipBehavior.HARD_EDGE,
                    ),
                ],
                expand=True,
                spacing=0,
                tight=True,
            ),
            expand=True,
            bgcolor="#000000",
            alignment=ft.Alignment.CENTER,
        )
        self.overlay.visible = True
        try:
            self.overlay.update()
        except Exception:
            self.page.update()

    def _close_video_shell(self) -> None:
        import os
        try:
            if os.environ.get("XMB_SHELL") == "1":
                self._post_to_shell({"type": "xmb-video-close"})
                if getattr(self, "wave_server", None):
                    try:
                        self.wave_server.write_ui_state(video="", video_name="", video_close=1)
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            p = getattr(self, "_video_player", None)
            if p is not None:
                for meth in ("pause", "stop"):
                    if hasattr(p, meth):
                        try:
                            getattr(p, meth)()
                        except Exception:
                            pass
        except Exception:
            pass
        self._video_player = None
        self._video_playing = False
        if self.view_mode == "video":
            self.view_mode = "main"
        try:
            if getattr(self, "overlay", None) is not None and self.overlay.visible:
                # so limpa overlay se era player Flet
                if self.overlay.content is not None:
                    self.overlay.visible = False
                    self.overlay.content = None
                    self.overlay.bgcolor = ft.Colors.with_opacity(0.94, "#0A1628")
                    self.overlay.update()
        except Exception:
            pass


    def _exit_submenu(self) -> bool:
        """Back one level to the folder list. Returns True if handled."""
        if getattr(self, "_lang_picking", False):
            return self._exit_language_menu()
        if getattr(self, "_colour_picking", False):
            return self._exit_colour_menu()
        # Trophy drill: detail → games list → PSN root
        if getattr(self, "_drill_kind", None) == "trophy_detail":
            self._trophy_game = None
            games = list(getattr(self, "_trophy_games_items", None) or [])
            gidx = int(getattr(self, "_trophy_games_index", 0) or 0)
            if self.nav_stack:
                state = self.nav_stack.pop()
                if state.get("items"):
                    games = list(state["items"])
                    gidx = int(state.get("index") or 0)
                if state.get("parent_items"):
                    self.parent_items = list(state["parent_items"])
                    self.parent_index = int(state.get("parent_index") or 0)
                elif getattr(self, "_trophy_root_items", None):
                    self.parent_items = list(self._trophy_root_items)
            elif getattr(self, "_trophy_root_items", None):
                self.parent_items = list(self._trophy_root_items)
            self._trophy_games_items = games
            self.items = list(games)
            if self.items:
                self.item_index = min(gidx, max(0, len(self.items) - 1))
            else:
                self.item_index = 0
            self._trophy_games_index = self.item_index
            self._drill_kind = "trophy_games"
            self._rebuild_columns()
            self._sync_bg_blur()
            return True
        if getattr(self, "_drill_kind", None) == "trophy_games":
            self._trophy_game = None
            self._trophy_games_items = []
            self._trophy_root_items = []
            if self.nav_stack:
                self.nav_stack.pop()
            restore_idx = self.parent_index
            if self.parent_items:
                self.items = list(self.parent_items)
                self.item_index = min(restore_idx, max(0, len(self.items) - 1))
            else:
                self.item_index = 0
                self._reload_items()
            self.parent_items = []
            self.parent_index = 0
            self._drill_kind = None
            self._rebuild_columns()
            self._sync_bg_blur()
            return True
        if self.photo_folder is None and self.video_folder is None:
            return False
        if self.nav_stack:
            self.nav_stack.pop()
        restore_idx = self.parent_index
        if self.parent_items:
            self.items = list(self.parent_items)
            self.item_index = min(restore_idx, max(0, len(self.items) - 1))
        else:
            self.photo_folder = None
            self.video_folder = None
            self.photo_offset = 0
            self.video_offset = 0
            self.parent_items = []
            self.parent_index = 0
            self._drill_kind = None
            self.item_index = 0
            self._reload_items()
            self._rebuild_columns()
            self._sync_bg_blur()
            return True
        self.photo_folder = None
        self.video_folder = None
        self.photo_offset = 0
        self.video_offset = 0
        self.parent_items = []
        self.parent_index = 0
        self._drill_kind = None
        self._rebuild_columns()
        self._sync_bg_blur()
        return True


    def _load_more_photos(self) -> None:
        if self.photo_folder is None:
            return
        # Remove trailing "Carregar mais" if present
        if self.items and getattr(self.items[-1], "data", None) and isinstance(self.items[-1].data, dict):
            if self.items[-1].data.get("kind") == "load_more":
                self.items.pop()
        before = len(self.items)
        self._load_photo_page(reset=False)
        if len(self.items) == before:
            self._toast("Não há mais fotos")
            return
        self._rebuild_columns()

    def _open_photo_path(self, path) -> None:
        """Open a single image by path (from folder listing)."""
        from pathlib import Path as P
        path = P(path)
        if not path.exists():
            self._toast("Arquivo não encontrado")
            return
        # Build local list from current items for next/prev
        paths = []
        for it in self.items:
            if isinstance(it.data, dict) and it.data.get("kind") == "photo":
                paths.append(P(it.data["path"]))
        if path not in paths:
            paths = [path]
        try:
            idx = paths.index(path)
        except ValueError:
            idx = 0
        self._photo_paths = paths
        self._photo_idx = idx
        self._show_photo_viewer()

    def _show_photo_viewer(self) -> None:
        self.view_mode = "photo"
        paths = getattr(self, "_photo_paths", [])
        if not paths:
            return
        self._photo_idx %= len(paths)

        def render():
            path = paths[self._photo_idx]

            def prev(_):
                self._photo_idx = (self._photo_idx - 1) % len(paths)
                render()

            def nxt(_):
                self._photo_idx = (self._photo_idx + 1) % len(paths)
                render()

            self.overlay.content = ft.Container(
                content=ft.Column(
                    [
                        ft.Row(
                            [
                                ft.IconButton(ft.Icons.ARROW_BACK, icon_color="#FFF",
                                              on_click=lambda _: self._close_overlay()),
                                ft.Text(f"{path.name}  ({self._photo_idx+1}/{len(paths)})",
                                        color="#B0BEC5", expand=True, text_align=ft.TextAlign.CENTER),
                                ft.Container(width=40),
                            ],
                        ),
                        ft.Container(
                            content=ft.Image(src=self.media_src(path), fit=ft.BoxFit.CONTAIN, expand=True),
                            expand=True, alignment=ft.Alignment.CENTER,
                        ),
                        ft.Row(
                            [
                                ft.IconButton(ft.Icons.CHEVRON_LEFT, icon_size=36, icon_color="#4FC3F7", on_click=prev),
                                ft.IconButton(ft.Icons.CHEVRON_RIGHT, icon_size=36, icon_color="#4FC3F7", on_click=nxt),
                            ],
                            alignment=ft.MainAxisAlignment.CENTER,
                        ),
                    ],
                    expand=True,
                ),
                expand=True, padding=16,
            )
            self.overlay.visible = True
            self.overlay.update()

        render()

    # --- actions ---

    def _edit_username(self) -> None:
        """Nickname editor with controller-friendly virtual keyboard."""
        self.view_mode = "vkb"
        self._vkb_text = list(self.settings.username or "")
        self._vkb_shift = False
        # Flat grid of keys for D-pad navigation
        self._vkb_keys = self._vkb_build_layout()
        self._vkb_focus = 0
        self._render_virtual_keyboard()

    def _vkb_build_layout(self):
        """Return list of (label, value, width) rows flattened later."""
        rows = [
            [("1","1"),("2","2"),("3","3"),("4","4"),("5","5"),("6","6"),("7","7"),("8","8"),("9","9"),("0","0"),("-","-"),("=","=")],
            [("Q","q"),("W","w"),("E","e"),("R","r"),("T","t"),("Y","y"),("U","u"),("I","i"),("O","o"),("P","p")],
            [("A","a"),("S","s"),("D","d"),("F","f"),("G","g"),("H","h"),("J","j"),("K","k"),("L","l")],
            [("Z","z"),("X","x"),("C","c"),("V","v"),("B","b"),("N","n"),("M","m")],
            [("⇧","SHIFT",90),("Espaço"," ",200),("⌫","BACK",70),("✓","ENTER",80)],
        ]
        flat = []
        self._vkb_row_ranges = []  # (start_idx, end_idx exclusive) per row
        for row in rows:
            start_i = len(flat)
            for item in row:
                if len(item) == 2:
                    flat.append((item[0], item[1], 42))
                else:
                    flat.append(item)
            self._vkb_row_ranges.append((start_i, len(flat)))
        return flat

    def _render_virtual_keyboard(self) -> None:
        lang = self.settings.language
        display = "".join(self._vkb_text)
        shown = (display if display else "") + "▌"
        keys = getattr(self, "_vkb_keys", None) or self._vkb_build_layout()
        self._vkb_keys = keys
        focus = int(getattr(self, "_vkb_focus", 0))
        focus = max(0, min(focus, len(keys) - 1))
        self._vkb_focus = focus
        shift_on = bool(getattr(self, "_vkb_shift", False))

        def make_key(i, label, value, width):
            focused = (i == focus)
            # show upper when shift for letters
            lab = label
            if value.isalpha() and len(value) == 1:
                lab = value.upper() if shift_on else value.lower()
            bg = "#4FC3F7" if focused else ("#0D47A1" if value == "SHIFT" and shift_on else "#1A2332")
            if value == "BACK" and not focused:
                bg = "#4A1515"
            if value == "ENTER" and not focused:
                bg = "#1B5E20"
            fg = "#0A1220" if focused else "#FFFFFF"
            border_c = "#FFFFFF" if focused else "#2A3A4E"
            return ft.Container(
                content=ft.Text(lab, size=14, color=fg, text_align=ft.TextAlign.CENTER, weight=ft.FontWeight.W_600 if focused else None),
                width=width, height=44,
                bgcolor=bg, border_radius=6,
                alignment=ft.Alignment.CENTER,
                border=ft.Border.all(2 if focused else 1, border_c),
                on_click=lambda e, idx=i: self._vkb_click_index(idx),
            )

        row_controls = []
        for (a, b) in self._vkb_row_ranges:
            cells = [make_key(i, keys[i][0], keys[i][1], keys[i][2]) for i in range(a, b)]
            row_controls.append(ft.Row(cells, spacing=4, alignment=ft.MainAxisAlignment.CENTER))

        title = "Alterar nome" if lang == "pt" else "Change name"
        hint = (
            "D-pad mover · ✕ escrever · □ apagar · ○ cancelar · Start/Enter gravar"
            if lang == "pt" else
            "D-pad move · ✕ type · □ backspace · ○ cancel · Start/Enter save"
        )
        self.overlay.content = ft.Container(
            content=ft.Column(
                [
                    ft.Text(title, size=20, color="#FFF", weight=ft.FontWeight.W_600),
                    ft.Container(
                        content=ft.Text(shown, size=28, color="#4FC3F7", weight=ft.FontWeight.W_500),
                        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
                        bgcolor="#0A1220", border_radius=8,
                        border=ft.Border.all(1, "#4FC3F7"), width=560,
                    ),
                    ft.Text(hint, size=11, color="#90A4AE"),
                    ft.Container(height=6),
                    *row_controls,
                    ft.Container(height=6),
                    ft.Row(
                        [ft.OutlinedButton("Cancelar" if lang == "pt" else "Cancel", on_click=lambda _: self._vkb_cancel())],
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                ],
                spacing=5, tight=True, horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            width=620, padding=18, bgcolor="#0D1B2A", border_radius=14,
            border=ft.Border.all(1, "#1E3A5F"),
        )
        self.overlay.bgcolor = ft.Colors.with_opacity(0.88, "#000000")
        self.overlay.visible = True
        try:
            self.overlay.update()
        except Exception:
            try:
                self.page.update()
            except Exception:
                pass

    def _vkb_click_index(self, idx: int) -> None:
        self._vkb_focus = idx
        keys = self._vkb_keys
        if 0 <= idx < len(keys):
            self._vkb_press(keys[idx][1])

    def _vkb_move(self, drow: int, dcol: int) -> None:
        keys = self._vkb_keys
        focus = self._vkb_focus
        ranges = self._vkb_row_ranges
        # find current row
        row_i = 0
        for i, (a, b) in enumerate(ranges):
            if a <= focus < b:
                row_i = i
                col = focus - a
                break
        else:
            return
        if drow:
            row_i = max(0, min(len(ranges) - 1, row_i + drow))
            a, b = ranges[row_i]
            col = min(col, b - a - 1)
            self._vkb_focus = a + col
        if dcol:
            a, b = ranges[row_i]
            col = focus - a if drow == 0 else col
            # recompute if only dcol
            for i, (a2, b2) in enumerate(ranges):
                if a2 <= self._vkb_focus < b2:
                    row_i = i
                    col = self._vkb_focus - a2
                    a, b = a2, b2
                    break
            col = max(0, min(b - a - 1, col + dcol))
            self._vkb_focus = a + col
        self._render_virtual_keyboard()

    def _vkb_press(self, value: str) -> None:
        if value == "SHIFT":
            self._vkb_shift = not self._vkb_shift
            self._render_virtual_keyboard()
            return
        if value == "BACK":
            if self._vkb_text:
                self._vkb_text.pop()
            self._render_virtual_keyboard()
            return
        if value == "ENTER":
            self._vkb_commit()
            return
        if len(self._vkb_text) >= 24:
            return
        ch = value
        if len(ch) == 1 and ch.isalpha():
            ch = ch.upper() if self._vkb_shift else ch.lower()
            # CapsLock stays on; only clear one-shot Shift
            if getattr(self, "_vkb_shift_once", False):
                self._vkb_shift = False
                self._vkb_shift_once = False
        self._vkb_text.append(ch)
        self._render_virtual_keyboard()

    def _vkb_commit(self) -> None:
        lang = self.settings.language
        name = ("".join(self._vkb_text)).strip() or "Player"
        name = name[:32]
        self.settings.set("username", name)
        self.view_mode = "main"
        self._close_overlay()
        self._reload_items()
        self._rebuild_columns()
        self._toast(("Nome: " if lang == "pt" else "Name: ") + name)

    def _vkb_cancel(self) -> None:
        self.view_mode = "main"
        self._close_overlay()

    def _vkb_handle_key(self, key: str) -> bool:
        """Physical keyboard while VKB is open.

        Letters/numbers always TYPE (including WASD) — navigation is Arrow keys only.
        Controller uses D-pad via _vkb_pad. CapsLock / Shift toggle case.
        """
        if self.view_mode != "vkb":
            return False
        if key in ("Escape", "Esc"):
            self._vkb_cancel()
            return True
        if key in ("Caps Lock", "CapsLock", "Capital"):
            self._vkb_shift = not bool(getattr(self, "_vkb_shift", False))
            self._render_virtual_keyboard()
            return True
        if key in ("Shift", "Shift Left", "Shift Right", "ShiftLeft", "ShiftRight"):
            self._vkb_shift = True
            self._vkb_shift_once = True
            self._render_virtual_keyboard()
            return True
        if key == "Enter":
            self._vkb_commit()
            return True
        # Only arrow keys move focus (not WASD — those type letters)
        if key == "Arrow Up":
            self._vkb_move(-1, 0)
            return True
        if key == "Arrow Down":
            self._vkb_move(1, 0)
            return True
        if key == "Arrow Left":
            self._vkb_move(0, -1)
            return True
        if key == "Arrow Right":
            self._vkb_move(0, 1)
            return True
        if key in ("Backspace",):
            self._vkb_press("BACK")
            return True
        if key == " ":
            self._vkb_press(" ")
            return True
        # Single character keys: type them (W A S D Q E etc.)
        if len(key) == 1:
            self._vkb_press(key)
            return True
        # Absorb everything else so hub does not navigate underneath
        return True

    def _vkb_pad(self, action: str) -> None:
        """Controller input while virtual keyboard is open — hub frozen."""
        if action == "up":
            self._vkb_move(-1, 0)
        elif action == "down":
            self._vkb_move(1, 0)
        elif action == "left":
            self._vkb_move(0, -1)
        elif action == "right":
            self._vkb_move(0, 1)
        elif action == "confirm":
            keys = self._vkb_keys
            fi = self._vkb_focus
            if 0 <= fi < len(keys):
                self._vkb_press(keys[fi][1])
        elif action == "square":
            self._vkb_press("BACK")
        elif action == "back":
            self._vkb_cancel()
        elif action == "triangle":
            self._vkb_press("ENTER")
        # home_combo ignored while typing

    def _pick_save_path(self, title: str, default_name: str, filetypes: list) -> str:
        """Native Save As dialog."""
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            try:
                root.attributes("-topmost", True)
            except Exception:
                pass
            path = filedialog.asksaveasfilename(
                title=title,
                initialfile=default_name,
                defaultextension=".zip",
                filetypes=filetypes or [("Backup ZIP", "*.zip"), ("All", "*.*")],
            )
            try:
                root.destroy()
            except Exception:
                pass
            return path or ""
        except Exception as ex:
            print(f"[Dialog save] {ex}")
            return ""

    def _pick_open_path(self, title: str, filetypes: list) -> str:
        """Native Open file dialog."""
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            try:
                root.attributes("-topmost", True)
            except Exception:
                pass
            path = filedialog.askopenfilename(
                title=title,
                filetypes=filetypes or [("Backup ZIP", "*.zip"), ("All", "*.*")],
            )
            try:
                root.destroy()
            except Exception:
                pass
            return path or ""
        except Exception as ex:
            print(f"[Dialog open] {ex}")
            return ""

    def _save_user_backup(self) -> None:
        """Backup: settings + jogos + capas — utilizador escolhe onde guardar (Guardar como)."""
        import json
        import shutil
        import time
        import zipfile
        import tempfile
        from pathlib import Path as P
        lang = self.settings.language
        root = ROOT
        stamp = time.strftime("%Y%m%d_%H%M%S")
        user = re.sub(r"[^\w\-]+", "_", self.settings.username) or "player"
        default_name = f"{user}_{stamp}.zip"
        save_path = self._pick_save_path(
            "Guardar backup como…" if lang == "pt" else "Save backup as…",
            default_name,
            [
                ("Backup ZIP", "*.zip"),
                ("Todos", "*.*"),
            ],
        )
        if not save_path:
            self._toast("Cancelado" if lang == "pt" else "Cancelled")
            return
        save_path = P(save_path)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dest = P(tmp) / "backup"
                dest.mkdir(parents=True, exist_ok=True)
                if (root / "settings.json").exists():
                    shutil.copy2(root / "settings.json", dest / "settings.json")
                games_meta = []
                games_root = root / "games"
                if games_root.exists():
                    for folder in sorted(games_root.iterdir()):
                        if not folder.is_dir():
                            continue
                        info = folder / "info.json"
                        if not info.exists():
                            continue
                        try:
                            data = json.loads(info.read_text(encoding="utf-8"))
                        except Exception:
                            data = {}
                        entry = {
                            "folder": folder.name,
                            "path": str(folder.resolve()),
                            "info": data,
                        }
                        games_meta.append(entry)
                        for cn in ("cover.png", "cover.jpg", "cover.jpeg", "cover.webp"):
                            c = folder / cn
                            if c.exists():
                                covers = dest / "covers"
                                covers.mkdir(exist_ok=True)
                                shutil.copy2(c, covers / f"{folder.name}_{cn}")
                                entry["cover"] = f"covers/{folder.name}_{cn}"
                                break
                (dest / "games.json").write_text(
                    json.dumps(games_meta, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                (dest / "profile.json").write_text(
                    json.dumps({
                        "username": self.settings.username,
                        "level": self.settings.get("level", 12),
                        "created": stamp,
                    }, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                # also keep a copy under project backups/
                local = root / "backups" / f"{user}_{stamp}"
                try:
                    if local.exists():
                        shutil.rmtree(local, ignore_errors=True)
                    shutil.copytree(dest, local)
                except Exception:
                    pass
                with zipfile.ZipFile(save_path, "w", zipfile.ZIP_DEFLATED) as zf:
                    for f in dest.rglob("*"):
                        if f.is_file():
                            zf.write(f, f.relative_to(dest).as_posix())
            self._toast(
                ("Backup guardado: " if lang == "pt" else "Backup saved: ") + str(save_path.name)
            )
        except Exception as ex:
            self._toast(f"Backup erro: {ex}")

    def _restore_user_backup(self) -> None:
        """Abre diálogo para escolher ficheiro .zip de backup em qualquer pasta."""
        import zipfile
        import tempfile
        import shutil
        from pathlib import Path as P
        lang = self.settings.language
        path = self._pick_open_path(
            "Escolher ficheiro de backup" if lang == "pt" else "Choose backup file",
            [
                ("Backup ZIP", "*.zip"),
                ("Todos", "*.*"),
            ],
        )
        if not path:
            self._toast("Cancelado" if lang == "pt" else "Cancelled")
            return
        p = P(path)
        if p.suffix.lower() == ".zip":
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    with zipfile.ZipFile(p, "r") as zf:
                        zf.extractall(tmp)
                    # backup may be at root of zip or one level down
                    extracted = P(tmp)
                    candidates = [extracted]
                    for sub in extracted.iterdir():
                        if sub.is_dir():
                            candidates.append(sub)
                    target = None
                    for c in candidates:
                        if (c / "profile.json").exists() or (c / "settings.json").exists() or (c / "games.json").exists():
                            target = c
                            break
                    if target is None:
                        self._toast("Backup inválido" if lang == "pt" else "Invalid backup")
                        return
                    self._do_restore_backup(str(target))
            except Exception as ex:
                self._toast(f"Restore erro: {ex}")
        else:
            # folder selected via *.* edge case or future
            self._do_restore_backup(str(p))

    def _do_restore_backup(self, path: str) -> None:
        import json
        import shutil
        from pathlib import Path as P
        lang = self.settings.language
        b = P(path)
        try:
            # profile
            prof = b / "profile.json"
            if prof.exists():
                data = json.loads(prof.read_text(encoding="utf-8"))
                if data.get("username"):
                    self.settings.set("username", data["username"])
                if data.get("level") is not None:
                    self.settings.set("level", data["level"])
            # settings
            st = b / "settings.json"
            if st.exists():
                shutil.copy2(st, ROOT / "settings.json")
                try:
                    self.settings.load()
                except Exception:
                    pass
            # games — recreate folders from games.json
            games_json = b / "games.json"
            games_root = ROOT / "games"
            games_root.mkdir(parents=True, exist_ok=True)
            if games_json.exists():
                try:
                    games_meta = json.loads(games_json.read_text(encoding="utf-8"))
                except Exception:
                    games_meta = []
                if not isinstance(games_meta, list):
                    games_meta = []
                for entry in games_meta:
                    if not isinstance(entry, dict):
                        continue
                    folder_name = entry.get("folder") or ""
                    info = entry.get("info") or {}
                    if not folder_name:
                        # derive from name
                        name = (info.get("name") or "game").strip()
                        folder_name = re.sub(r"[^\w\-]+", "_", name).strip("_").lower() or "game"
                    dest_dir = games_root / folder_name
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    # merge info.json
                    info_path = dest_dir / "info.json"
                    existing = {}
                    if info_path.exists():
                        try:
                            existing = json.loads(info_path.read_text(encoding="utf-8"))
                        except Exception:
                            existing = {}
                    if isinstance(info, dict):
                        existing.update(info)
                    # ensure name
                    if not existing.get("name"):
                        existing["name"] = folder_name
                    info_path.write_text(
                        json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8"
                    )
                    # cover from backup
                    cover_rel = entry.get("cover") or ""
                    if cover_rel:
                        src = b / cover_rel
                        if src.exists():
                            ext = src.suffix.lower() or ".png"
                            for old in dest_dir.glob("cover.*"):
                                try:
                                    old.unlink()
                                except OSError:
                                    pass
                            shutil.copy2(src, dest_dir / f"cover{ext}")
            # also copy loose covers/ matching folder_cover.ext
            covers = b / "covers"
            if covers.exists():
                for c in covers.iterdir():
                    if not c.is_file():
                        continue
                    name = c.name
                    for sep in ("_cover.png", "_cover.jpg", "_cover.jpeg", "_cover.webp"):
                        if name.endswith(sep):
                            folder = name[: -len(sep)]
                            dest_dir = games_root / folder
                            dest_dir.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(c, dest_dir / ("cover" + sep[len("_cover"):]))
                            break
            try:
                self.game_manager.scan()
            except Exception:
                pass
            self._reload_items()
            self._rebuild_columns()
            self._toast("Backup restaurado" if lang == "pt" else "Backup restored")
        except Exception as ex:
            self._toast(f"Restore erro: {ex}")


    def _toggle_language(self) -> None:
        new = "en" if self.settings.language == "pt" else "pt"
        self.settings.set("language", new)
        self._reload_items()
        self._rebuild_columns()
        self._toast("Português" if new == "pt" else "English")

    def _open_cover_scale_adjust(self) -> None:
        """
        Ajuste de tamanho da capa via direcionais (XMB):
          ← / →  ou  ↑ / ↓  → ±5%
          Enter → Aplicar
          Esc   → Cancelar (restaura valor anterior)
        Preview ao vivo na lista de jogos após aplicar e
        no próprio overlay enquanto ajusta.
        """
        lang = self.settings.language
        try:
            cur = int(self.settings.get("cover_scale", 100))
        except Exception:
            cur = 100
        cur = max(50, min(150, cur))
        self._cover_scale_backup = cur
        self._cover_scale_temp = cur
        self.view_mode = "cover_scale"
        self._render_cover_scale_overlay()

    def _render_cover_scale_overlay(self) -> None:
        val = int(getattr(self, "_cover_scale_temp", 100))
        self._cover_scale_label = ft.Text(
            f"{val}%", size=36, weight=ft.FontWeight.BOLD, color="#FFFFFF",
            text_align=ft.TextAlign.CENTER,
        )
        # Mini preview of cover size
        prev_h = int(round(100 * (val / 100.0)))
        prev_w = int(round(120 * (val / 100.0)))
        preview = ft.Container(
            width=prev_w, height=prev_h,
            bgcolor="#1A4A7A",
            border_radius=6,
            border=ft.Border.all(1, "#4FC3F7"),
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(ft.Icons.SPORTS_ESPORTS, size=min(40, prev_h - 8), color="#FFFFFF"),
            animate_size=ft.Animation(duration=120, curve=ft.AnimationCurve.EASE_OUT),
        )
        self._cover_preview_box = preview
        self.overlay.content = ft.Container(
            content=ft.Column(
                [
                    ft.Text(self.tr("cover_size"), size=22, weight=ft.FontWeight.BOLD, color="#FFF"),
                    ft.Container(height=8),
                    preview,
                    ft.Container(height=8),
                    self._cover_scale_label,
                    ft.Text(
                        "← →  ±5%    ·    Enter "
                        + self.tr("apply")
                        + "    ·    Esc "
                        + self.tr("cancel"),
                        size=12, color="#90A4AE",
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Container(height=12),
                    ft.Row(
                        [
                            ft.Button(
                                self.tr("apply"),
                                icon=ft.Icons.CHECK, bgcolor="#1A4A7A", color="#FFF",
                                on_click=lambda _: self._cover_scale_apply(),
                            ),
                            ft.OutlinedButton(
                                self.tr("cancel"),
                                on_click=lambda _: self._cover_scale_cancel(),
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.CENTER,
                        spacing=12,
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True,
            ),
            width=420, padding=28, bgcolor="#0F1C2E", border_radius=14,
            border=ft.Border.all(1, "#4FC3F7"),
        )
        self.overlay.bgcolor = ft.Colors.with_opacity(0.72, "#000000")
        self.overlay.visible = True
        try:
            self.overlay.update()
        except Exception:
            try:
                self.page.update()
            except Exception:
                pass

    def _cover_scale_nudge(self, delta: int) -> None:
        if self.view_mode != "cover_scale":
            return
        val = int(getattr(self, "_cover_scale_temp", 100)) + delta
        val = max(50, min(150, val))
        self._cover_scale_temp = val
        # update label + preview without full rebuild when possible
        try:
            if getattr(self, "_cover_scale_label", None) is not None:
                self._cover_scale_label.value = f"{val}%"
                self._cover_scale_label.update()
        except Exception:
            pass
        try:
            box = getattr(self, "_cover_preview_box", None)
            if box is not None:
                box.width = int(round(120 * (val / 100.0)))
                box.height = int(round(100 * (val / 100.0)))
                box.update()
        except Exception:
            # fallback full re-render
            self._render_cover_scale_overlay()
        try:
            self.audio.play_nav()
        except Exception:
            pass

    def _cover_scale_apply(self) -> None:
        val = int(getattr(self, "_cover_scale_temp", 100))
        val = max(50, min(150, val))
        self.settings.set("cover_scale", val)
        self.view_mode = "main"
        self.overlay.visible = False
        self.overlay.content = None
        try:
            self.overlay.update()
        except Exception:
            pass
        self._reload_items()
        self._rebuild_columns()
        self._toast(f"{self.tr('cover_size')}: {val}%")

    def _cover_scale_cancel(self) -> None:
        # restore backup (never applied)
        self.view_mode = "main"
        self.overlay.visible = False
        self.overlay.content = None
        try:
            self.overlay.update()
        except Exception:
            pass

    def _cycle_volume(self) -> None:
        vol = (self.settings.volume + 10) % 110
        if vol > 100:
            vol = 0
        self.settings.set("volume", vol)
        self._reload_items()
        self._rebuild_columns()
        self._toast(f"Volume: {vol}%")

    def _toggle_fullscreen(self) -> None:
        """
        Fullscreen multi-backend:
          1) settings persist
          2) shell mode → ui_state.json + postMessage (compose.html + pywebview poll)
          3) Flet window.full_screen / maximized fallback
        Label "Ativado" = settings.fullscreen True = janela em tela cheia real.
        """
        import os
        val = not bool(self.settings.fullscreen)
        self.settings.set("fullscreen", val)
        # Always persist flag for outer pywebview watcher
        try:
            if getattr(self, "wave_server", None):
                self.wave_server.start()
                payload = {"fullscreen": bool(val)}
                # Não reabrir player: se não estamos em vídeo, força limpeza
                if not getattr(self, "_video_playing", False) and self.view_mode != "video":
                    payload.update(video="", video_name="", video_close=1)
                self.wave_server.write_ui_state(**payload)
        except Exception as ex:
            print(f"[FS ui_state] {ex}")
        # Also write a dedicated flag file the outer process can poll
        try:
            flag = ROOT / "assets" / "xmb_wave" / "_fullscreen.flag"
            flag.write_text("1" if val else "0", encoding="utf-8")
        except Exception:
            pass
        shell = os.environ.get("XMB_SHELL") == "1"
        if shell:
            self._post_to_shell({"type": "xmb-fs", "on": bool(val)})
        try:
            # Flet native / dual — estado explícito (sem toggle cego)
            self.page.window.full_screen = bool(val)
            try:
                # Barra de título sempre oculta (sem nome/ícone)
                self.page.window.title_bar_hidden = True
            except Exception:
                pass
            if not val:
                # Ao sair de FS, maximizar (borda normal + ocupa ecrã)
                try:
                    self.page.window.maximized = True
                except Exception:
                    pass
            self.page.update()
        except Exception as ex:
            print(f"[Fullscreen] {ex}")
        self._toast(
            ("Tela cheia: Ativado" if val else "Tela cheia: Desativado")
            if self.settings.language == "pt"
            else ("Fullscreen: On" if val else "Fullscreen: Off")
        )
        self._reload_items()
        self._rebuild_columns()

    def _play_history(self) -> dict:
        h = self.settings.get("play_history")
        return dict(h) if isinstance(h, dict) else {}

    def _record_play(self, game: "GameInfo") -> None:
        import time as _t
        h = self._play_history()
        key = getattr(game, "id", None) or getattr(game, "name", "")
        if not key:
            return
        h[str(key)] = int(_t.time())
        # keep last 200
        if len(h) > 200:
            items = sorted(h.items(), key=lambda kv: kv[1], reverse=True)[:200]
            h = dict(items)
        try:
            self.settings.data["play_history"] = h
            self.settings.save()
        except Exception:
            pass

    def _format_last_played(self, game: "GameInfo") -> str:
        """'Jogou há 5 min' / 'Jogou há 3 h' / 'Jogou em 12/03/2026'."""
        import time as _t
        from datetime import datetime
        h = self._play_history()
        key = str(getattr(game, "id", "") or "")
        ts = h.get(key)
        if not ts:
            return ""
        try:
            ts = int(ts)
        except Exception:
            return ""
        now = int(_t.time())
        delta = max(0, now - ts)
        lang = self.settings.language
        if delta < 3600:
            mins = max(1, delta // 60)
            return (f"Jogou há {mins} min" if lang == "pt" else f"Played {mins} min ago")
        if delta < 86400:
            hours = max(1, delta // 3600)
            return (f"Jogou há {hours} h" if lang == "pt" else f"Played {hours} h ago")
        dt = datetime.fromtimestamp(ts)
        if lang == "pt":
            return f"Jogou em {dt.strftime('%d/%m/%Y')}"
        return f"Played on {dt.strftime('%Y-%m-%d')}"

    def _open_game(self, game: GameInfo) -> None:
        """
        PS3-style launch: no dialog / no Play button.
        Categories + lists zoom in and fade out while a black veil rises,
        then the executable is started.
        """
        self.view_mode = "launch"
        self._launch_game_effect(game)

    def _launch_game_effect(self, game: GameInfo) -> None:
        """Animate zoom + fade → black → launch executable."""
        # Bloquear pad imediatamente (antes da animação)
        self._begin_game_session()

        def run():
            try:
                host = self.xmb_host
                veil = self.launch_veil
                # Ensure animatable properties
                host.animate_opacity = ft.Animation(duration=900, curve=ft.AnimationCurve.EASE_IN)
                host.animate_scale = ft.Animation(duration=900, curve=ft.AnimationCurve.EASE_IN)
                veil.animate_opacity = ft.Animation(duration=900, curve=ft.AnimationCurve.EASE_IN)

                # Zoom in + fade the XMB chrome
                host.scale = 1.55
                host.opacity = 0.0
                veil.opacity = 1.0
                try:
                    self.page.update()
                except Exception:
                    pass

                time_mod.sleep(0.95)

                # Launch
                try:
                    self._record_play(game)
                    ok, msg = self.game_manager.launch(game)
                    print(f"[Launch] {ok} {msg}")
                except Exception as ex:
                    print(f"[Launch] {ex}")
                    msg = f"Falha: {ex}"
                    ok = False

                # Hold black briefly, then restore UI chrome (input stays locked)
                time_mod.sleep(0.35)
                host.scale = 1.0
                host.opacity = 1.0
                veil.opacity = 0.0
                self.view_mode = "main"
                try:
                    self.page.update()
                except Exception:
                    pass
                if not ok:
                    self._end_game_session()
                    self._toast(msg)
                else:
                    # Steam/URL: descobrir PIDs do jogo em background
                    def _track():
                        try:
                            self.game_manager.track_steam_processes(wait_s=12.0)
                        except Exception as ex:
                            print(f"[Launch] track_steam: {ex}")
                    threading.Thread(target=_track, daemon=True, name="track-steam").start()
                    self._watch_game_process()
            except Exception as ex:
                print(f"[Launch effect] {ex}")
                try:
                    self.xmb_host.scale = 1.0
                    self.xmb_host.opacity = 1.0
                    self.launch_veil.opacity = 0.0
                    self.page.update()
                except Exception:
                    pass
                try:
                    self.game_manager.launch(game)
                    self._begin_game_session()
                    self._watch_game_process()
                except Exception as ex2:
                    self._end_game_session()
                    self._toast(f"Falha ao abrir: {ex2}")

        threading.Thread(target=run, daemon=True, name="launch-fx").start()


    def _start_store_spin(self) -> None:
        """Gira o ícone SYNC até o scan Steam/Epic terminar."""
        self._store_spin_angle = float(getattr(self, "_store_spin_angle", 0.0) or 0.0)
        self._store_spin_stop = False

        def tick():
            import math
            import time
            while getattr(self, "_store_scanning", False) and not getattr(self, "_store_spin_stop", False):
                try:
                    self._store_spin_angle = (float(getattr(self, "_store_spin_angle", 0.0)) + 0.45) % (math.pi * 2)
                except Exception:
                    self._store_spin_angle = 0.0
                try:
                    # Só refresca a coluna de jogos se ainda estivermos nela
                    if CATEGORIES[self.cat_index]["id"] == "game":
                        def _ui():
                            try:
                                self._reload_items()
                                self._rebuild_columns()
                            except Exception as ex:
                                print(f"[StoreSpin] ui: {ex}")
                        if hasattr(self.page, "run_thread"):
                            self.page.run_thread(_ui)
                        else:
                            _ui()
                except Exception as ex:
                    print(f"[StoreSpin] {ex}")
                time.sleep(0.09)
            # frame final sem rotação
            try:
                self._store_spin_angle = 0.0
                if CATEGORIES[self.cat_index]["id"] == "game":
                    def _ui2():
                        try:
                            self._reload_items()
                            self._rebuild_columns()
                        except Exception:
                            pass
                    if hasattr(self.page, "run_thread"):
                        self.page.run_thread(_ui2)
                    else:
                        _ui2()
            except Exception:
                pass

        import threading
        threading.Thread(target=tick, daemon=True, name="store-spin").start()

    def _stop_store_spin(self) -> None:
        self._store_spin_stop = True
        self._store_scanning = False
        self._store_spin_angle = 0.0

    def _import_store_games(self) -> None:
        """Scan Steam + Epic libraries and import all found games in one go."""
        if getattr(self, "_store_scanning", False):
            lang = self.settings.language
            self._toast(
                "Ainda a procurar jogos… aguarde"
                if lang == "pt" else "Still scanning… please wait"
            )
            return
        self._store_scanning = True
        self._store_spin_angle = 0.0
        try:
            self._reload_items()
            self._rebuild_columns()
        except Exception:
            pass
        self._start_store_spin()
        lang = self.settings.language
        # Toast longo para o utilizador ver que está a carregar (não travou)
        self.page.snack_bar = ft.SnackBar(
            content=ft.Text(
                "A procurar jogos Steam/Epic… aguarde (não clique de novo)"
                if lang == "pt"
                else "Scanning Steam/Epic games… please wait (do not click again)",
                color="#FFF",
            ),
            bgcolor="#0F1C2E",
            duration=60000,  # fica até o fim do scan (ou timeout longo)
        )
        self.page.snack_bar.open = True
        try:
            self.page.update()
        except Exception:
            pass

        def work():
            try:
                from app.store_scanner import scan_all
                found = scan_all()
            except Exception as ex:
                found = []
                print(f"[StoreScan] {ex}")
                try:
                    self._toast(f"Scanner: {ex}")
                except Exception:
                    pass
                self._stop_store_spin()
                return
            if not found:
                try:
                    self._toast(
                        "Nenhum jogo Steam/Epic encontrado"
                        if lang == "pt" else "No Steam/Epic games found"
                    )
                except Exception:
                    pass
                self._stop_store_spin()
                return
            # skip already imported (by name or executable)
            existing_names = {g.name.lower() for g in self.game_manager.games}
            existing_exe = {str(g.executable).lower() for g in self.game_manager.games}
            added = 0
            skipped = 0
            for sg in found:
                if sg.name.lower() in existing_names or sg.executable.lower() in existing_exe:
                    skipped += 1
                    continue
                desc = sg.description or ""
                # Preserve Steam AppID + Epic namespace for achievements lookup
                aid = str(getattr(sg, "app_id", "") or "").strip()
                src = (getattr(sg, "source", "") or "").lower()
                if aid and aid.isdigit() and f"AppID:{aid}" not in desc.replace(" ", ""):
                    desc = f"{desc} · AppID:{aid}".strip(" ·")
                ns = str(getattr(sg, "namespace", "") or "").strip()
                if ns and "namespace:" not in desc.lower():
                    desc = f"{desc} · namespace:{ns}".strip(" ·")
                # Prefer real paths; protocol only when scanner gave URI (no local exe)
                exe = sg.executable or ""
                if src == "steam" and aid.isdigit():
                    # steam:// is reliable for AppID extraction + launch
                    exe = f"steam://rungameid/{aid}"
                elif src == "epic":
                    # Keep local .exe from scanner; do NOT replace with protocol
                    if str(exe).lower().startswith("com.epicgames.launcher://"):
                        pass  # already URI fallback from scanner
                    elif not exe and ns and aid:
                        exe = (
                            f"com.epicgames.launcher://apps/"
                            f"{ns}%3A{aid}%3A{aid}?action=launch&silent=true"
                        )
                ok, msg = self.game_manager.add_game(
                    name=sg.name,
                    executable=exe,
                    cover_path=sg.cover_path or "",
                    description=desc,
                    platform=sg.platform or ("Epic" if src == "epic" else sg.source.title()),
                )
                if ok:
                    added += 1
                    existing_names.add(sg.name.lower())
                    existing_exe.add(sg.executable.lower())
                else:
                    print(f"[StoreScan] skip {sg.name}: {msg}")
            try:
                self.game_manager.scan()
                self._reload_items()
                self._rebuild_columns()
            except Exception:
                pass
            try:
                self._toast(
                    f"Importados: {added}  ·  já existiam: {skipped}"
                    if lang == "pt"
                    else f"Imported: {added}  ·  existing: {skipped}"
                )
            except Exception:
                pass
            self._stop_store_spin()

        import threading
        threading.Thread(target=work, daemon=True, name="store-scan").start()

    def _import_emulator_games(self) -> None:
        """Detecta emuladores, guarda caminhos e importa ROMs (abaixo do scan Steam/Epic)."""
        if getattr(self, "_emu_scanning", False):
            lang = self.settings.language
            self._toast(
                "Ainda a procurar emuladores… aguarde"
                if lang == "pt" else "Still scanning emulators… please wait"
            )
            return
        self._emu_scanning = True
        lang = self.settings.language
        self.page.snack_bar = ft.SnackBar(
            content=ft.Text(
                "A procurar emuladores e ROMs… aguarde"
                if lang == "pt"
                else "Scanning emulators and ROMs… please wait",
                color="#FFF",
            ),
            bgcolor="#0F1C2E",
            duration=60000,
        )
        self.page.snack_bar.open = True
        try:
            self.page.update()
        except Exception:
            pass

        def work():
            added = 0
            msg = ""
            err = None
            try:
                added, msg = self.game_manager.import_roms_from_emulators(self.settings)
            except Exception as ex:
                err = ex
                print(f"[EmuScan] {ex}")

            def apply():
                self._emu_scanning = False
                try:
                    self.game_manager.scan()
                    self._reload_items()
                    self._rebuild_columns()
                except Exception:
                    pass
                if err:
                    self._toast(f"Emuladores: {err}")
                    return
                if added <= 0:
                    self._toast(
                        msg or (
                            "Nenhum emulador/ROM novo encontrado.\n"
                            "Instale PCSX2, Dolphin, Yuzu, RetroArch… e coloque ROMs na pasta roms/"
                            if lang == "pt"
                            else "No new emulator/ROM found.\n"
                            "Install PCSX2, Dolphin, Yuzu, RetroArch… and put ROMs in roms/"
                        )
                    )
                else:
                    self._toast(
                        f"Importados: {added} ROM(s) · {msg}"
                        if lang == "pt"
                        else f"Imported: {added} ROM(s) · {msg}"
                    )

            try:
                if hasattr(self.page, "run_task"):
                    async def _a():
                        apply()
                    self.page.run_task(_a)
                else:
                    apply()
            except Exception:
                try:
                    apply()
                except Exception as ex2:
                    print(f"[EmuScan] apply: {ex2}")
                    self._emu_scanning = False

        import threading
        threading.Thread(target=work, daemon=True, name="emu-scan").start()

    def _search_logo_for_edit(self, game: "GameInfo") -> None:
        """Search SteamGridDB for a LOGO matching the game name and apply as cover."""
        if getattr(self, "_logo_searching", False):
            lang = self.settings.language
            self._toast(
                "Ainda a procurar logo… aguarde"
                if lang == "pt" else "Still searching logo… please wait"
            )
            return
        self._logo_searching = True
        lang = self.settings.language
        name = ""
        try:
            name = (self._name_field.value or "").strip() or game.name
        except Exception:
            name = game.name
        # Toast longo para feedback de carregamento
        self.page.snack_bar = ft.SnackBar(
            content=ft.Text(
                "A procurar logo… aguarde"
                if lang == "pt" else "Searching logo… please wait",
                color="#FFF",
            ),
            bgcolor="#0F1C2E",
            duration=30000,
        )
        self.page.snack_bar.open = True
        try:
            self.page.update()
        except Exception:
            pass

        def work():
            path = ""
            err = None
            try:
                from app.cover_fetcher import fetch_cover_for_game, search_steam_store
                cache = ROOT / "assets" / "cover_cache"
                # 1) AppID do executável steam://rungameid/N
                app_id = ""
                exe = (getattr(game, "executable", "") or self._pending_exe or "")
                if "rungameid/" in exe.lower():
                    app_id = exe.split("rungameid/")[-1].strip().split("&")[0].split("?")[0]
                # 2) AppID na descrição (ex.: "Steam · AppID 1055540")
                if not app_id:
                    desc = ""
                    try:
                        desc = (self._desc_field.value or "").strip()
                    except Exception:
                        desc = getattr(game, "description", "") or ""
                    m = re.search(r"(?:appid|app\s*id)\s*[:#]?\s*(\d{3,10})", desc, re.I)
                    if not m:
                        m = re.search(r"\b(\d{5,10})\b", desc)
                    if m:
                        app_id = m.group(1)
                # 3) Se ainda sem AppID, resolve via Steam Store search pelo nome
                if not app_id and name:
                    try:
                        ranked = search_steam_store(name)
                        if ranked and ranked[0][2] >= 0.5:
                            app_id = ranked[0][0]
                            print(f"[Logo] Steam store resolve '{name}' → app {app_id} ({ranked[0][1]})")
                    except Exception as ex:
                        print(f"[Logo] steam resolve: {ex}")
                # Always force_refresh so we search SGDB for THIS name
                path = fetch_cover_for_game(
                    name, steam_app_id=app_id, cache_dir=cache, force_refresh=True
                )
            except Exception as ex:
                err = ex
                print(f"[Logo] error: {ex}")
            finally:
                self._logo_searching = False

            def apply_ui():
                try:
                    if err:
                        self._toast(f"Logo: {err}")
                        return
                    if not path:
                        self._toast("Logo não encontrada" if lang == "pt" else "Logo not found")
                        return
                    self._pending_cover = path
                    if self._cover_label is not None:
                        self._cover_label.value = path
                        try:
                            self._cover_label.update()
                        except Exception:
                            pass
                    try:
                        if getattr(self, "overlay", None) is not None and self.overlay.visible:
                            self.overlay.update()
                    except Exception:
                        try:
                            self.page.update()
                        except Exception:
                            pass
                    self._toast("Logo aplicada" if lang == "pt" else "Logo applied")
                except Exception as ex2:
                    print(f"[Logo] apply_ui: {ex2}")

            try:
                if hasattr(self.page, "run_thread"):
                    self.page.run_thread(apply_ui)
                else:
                    apply_ui()
            except Exception:
                apply_ui()

        import threading
        threading.Thread(target=work, daemon=True, name="sgdb-logo").start()

    def _form_pad(self, action: str) -> None:
        """Navigate edit/add form with controller."""
        actions = getattr(self, "_form_actions", None) or []
        if not actions:
            if action == "back":
                self._close_overlay()
            return
        n = len(actions)
        fi = int(getattr(self, "_form_focus", 0)) % n
        if action in ("up", "left"):
            self._form_focus = (fi - 1) % n
            self._toast(f"▸ {actions[self._form_focus][1]}")
        elif action in ("down", "right"):
            self._form_focus = (fi + 1) % n
            self._toast(f"▸ {actions[self._form_focus][1]}")
        elif action == "confirm":
            fn = actions[fi][2]
            try:
                fn(None)
            except TypeError:
                fn()
        elif action in ("back", "triangle"):
            self._close_overlay()

    def _open_add_game(self) -> None:
        """Add game form: PC mode (exe) or Emulator mode (emu + ROM), controller-ready + cover scan."""
        from app.game_manager import (
            SUPPORTED_EMULATORS,
            detect_emulator_from_exe,
            detect_emulator_from_rom,
            build_emulator_launch_args,
            supported_emulators_text,
        )

        self.view_mode = "form"
        self._pending_exe = ""
        self._pending_cover = ""
        self._pending_rom = ""
        self._pending_emu_id = ""
        self._add_mode = "pc"  # "pc" | "emulator"
        self._form_focus = 0
        lang = self.settings.language

        self._name_field = ft.TextField(
            label="Nome do jogo" if lang == "pt" else "Game name",
            width=400, bgcolor="#0A1628", color="#FFF",
            border_color="#4FC3F7",
            autofocus=True,
        )
        self._exe_label = ft.Text(
            "Nenhum executável" if lang == "pt" else "No executable",
            size=12, color="#90A4AE", width=400,
            max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._rom_label = ft.Text(
            "Nenhuma ROM" if lang == "pt" else "No ROM",
            size=12, color="#90A4AE", width=400,
            max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._cover_label = ft.Text(
            "Nenhuma capa (opcional)" if lang == "pt" else "No cover (optional)",
            size=12, color="#90A4AE", width=400,
            max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
        )
        self._detect_label = ft.Text(
            "", size=12, color="#81C784", width=400, max_lines=3,
        )
        self._mode_hint = ft.Text(
            supported_emulators_text(lang),
            size=11, color="#607D8B", width=400, max_lines=4,
        )

        # Dynamic sections (containers we swap visibility on)
        self._pc_section = ft.Column(spacing=6, visible=True)
        self._emu_section = ft.Column(spacing=6, visible=False)

        def _refresh_detect():
            """Update detection label from current exe/rom."""
            parts = []
            emu = detect_emulator_from_exe(self._pending_exe) if self._pending_exe else None
            if emu:
                self._pending_emu_id = emu["id"]
                parts.append(
                    (f"Emulador: {emu['name']} ({emu['platform']})" if lang == "pt"
                     else f"Emulator: {emu['name']} ({emu['platform']})")
                )
            elif self._pending_exe and self._add_mode == "emulator":
                parts.append(
                    "Emulador não reconhecido — será usado como genérico"
                    if lang == "pt" else "Unknown emulator — will use generic args"
                )
                self._pending_emu_id = ""
            if self._pending_rom:
                matches = detect_emulator_from_rom(self._pending_rom)
                if matches:
                    names = ", ".join(m["name"] for m in matches[:4])
                    parts.append(
                        (f"ROM compatível com: {names}" if lang == "pt"
                         else f"ROM matches: {names}")
                    )
                    if not emu and matches:
                        # suggest first match
                        self._pending_emu_id = matches[0]["id"]
            self._detect_label.value = "\n".join(parts) if parts else ""
            try:
                self._detect_label.update()
            except Exception:
                pass

        def set_mode_pc(_=None):
            self._add_mode = "pc"
            self._pc_section.visible = True
            self._emu_section.visible = False
            self._rebuild_add_form_actions()
            self._rebuild_add_overlay_body()
            self._toast("Modo PC" if lang == "pt" else "PC mode")

        def set_mode_emu(_=None):
            self._add_mode = "emulator"
            self._pc_section.visible = False
            self._emu_section.visible = True
            self._rebuild_add_form_actions()
            self._rebuild_add_overlay_body()
            self._toast("Modo Emulador" if lang == "pt" else "Emulator mode")

        def pick_exe(_=None):
            title = (
                "Selecione o executável do jogo" if self._add_mode == "pc"
                else "Selecione o executável do emulador"
            )
            if lang != "pt":
                title = (
                    "Select game executable" if self._add_mode == "pc"
                    else "Select emulator executable"
                )
            p = self._pick_file_dialog(
                title,
                [
                    ("Executáveis", "*.exe *.bat *.cmd *.lnk *.msi"),
                    ("Todos", "*.*"),
                ],
            )
            if p:
                self._apply_picked_path(p, "exe")
                _refresh_detect()

        def pick_rom(_=None):
            p = self._pick_file_dialog(
                "Selecione a ROM / imagem do jogo" if lang == "pt" else "Select ROM / game image",
                [
                    ("ROMs / Imagens",
                     "*.iso *.bin *.cue *.chd *.cso *.wbfs *.gcm *.gcz *.rvz "
                     "*.xci *.nsp *.nca *.3ds *.cia *.pbp *.xex *.wud *.wux *.wua "
                     "*.nes *.sfc *.smc *.gba *.nds *.n64 *.z64 *.zip *.rar *.7z"),
                    ("Todos", "*.*"),
                ],
            )
            if p:
                self._pending_rom = p
                if self._rom_label:
                    self._rom_label.value = p
                    try:
                        self._rom_label.update()
                    except Exception:
                        pass
                # Auto-fill name from ROM filename if empty
                if self._name_field and not (self._name_field.value or "").strip():
                    stem = Path(p).stem
                    # clean common dump tags: (USA), [!], (Rev A), etc.
                    import re as _re
                    import unicodedata as _ud
                    clean = _re.sub(r"[\(\[\{].*?[\)\]\}]", "", stem).strip()
                    # normalize accents: Pokémon → Pokemon (helps logo search)
                    clean = "".join(
                        c for c in _ud.normalize("NFD", clean)
                        if not _ud.combining(c)
                    )
                    clean = _re.sub(r"\s*[-_]\s*", " ", clean)
                    clean = _re.sub(r"\s+", " ", clean).strip(" -_.")
                    if clean:
                        self._name_field.value = clean
                        try:
                            self._name_field.update()
                        except Exception:
                            pass
                _refresh_detect()

        def pick_cover(_=None):
            p = self._pick_file_dialog(
                "Selecione a capa" if lang == "pt" else "Select cover",
                [
                    ("Imagens", "*.png *.jpg *.jpeg *.webp *.bmp"),
                    ("Todos", "*.*"),
                ],
            )
            if p:
                self._apply_picked_path(p, "cover")

        def search_logo(_=None):
            # Reuse edit path with a dummy GameInfo-like object
            class _G:
                name = ""
                executable = ""
                description = ""
            g = _G()
            g.name = (self._name_field.value or "").strip() or "game"
            g.executable = self._pending_exe or ""
            self._search_logo_for_edit(g)

        def save(_=None):
            name = (self._name_field.value or "").strip()
            if not name:
                self._toast("Informe o nome do jogo" if lang == "pt" else "Enter game name")
                return
            if not self._pending_exe:
                self._toast(
                    "Selecione o executável" if lang == "pt" else "Select the executable"
                )
                return
            launch_args: list = []
            platform = "PC"
            game_type = "pc"
            emu_id = ""
            rom = ""
            if self._add_mode == "emulator":
                if not self._pending_rom:
                    self._toast(
                        "Selecione a ROM" if lang == "pt" else "Select the ROM"
                    )
                    return
                from app.game_manager import _normalize_rom_path
                game_type = "emulator"
                rom = _normalize_rom_path(self._pending_rom)
                if not Path(rom).exists():
                    self._toast(
                        f"ROM não encontrada:\n{rom}" if lang == "pt"
                        else f"ROM not found:\n{rom}"
                    )
                    return
                emu = detect_emulator_from_exe(self._pending_exe)
                if emu:
                    emu_id = emu["id"]
                    platform = emu["platform"]
                elif self._pending_emu_id:
                    emu_id = self._pending_emu_id
                    for e in SUPPORTED_EMULATORS:
                        if e["id"] == emu_id:
                            platform = e["platform"]
                            break
                else:
                    # try rom-based
                    matches = detect_emulator_from_rom(rom)
                    if matches:
                        emu_id = matches[0]["id"]
                        platform = matches[0]["platform"]
                launch_args = build_emulator_launch_args(emu_id, rom, self._pending_exe)
            ok, msg = self.game_manager.add_game(
                name=name,
                executable=self._pending_exe,
                cover_path=self._pending_cover or "",
                platform=platform,
                launch_args=launch_args,
                game_type=game_type,
                emulator_id=emu_id,
                rom_path=rom,
            )
            self._toast(msg)
            if ok:
                self._close_overlay()
                self._reload_items()
                self._rebuild_columns()

        # Build PC section
        self._pc_section.controls = [
            ft.Text("Executável (.exe)" if lang == "pt" else "Executable (.exe)", size=13, color="#B0BEC5"),
            ft.Row([ft.Button(
                "Adicionar EXE…" if lang == "pt" else "Add EXE…",
                icon=ft.Icons.FOLDER_OPEN, on_click=pick_exe,
            )]),
            self._exe_label,
        ]

        # Build Emulator section
        self._emu_section.controls = [
            ft.Text(
                "Executável do emulador" if lang == "pt" else "Emulator executable",
                size=13, color="#B0BEC5",
            ),
            ft.Row([ft.Button(
                "Colocar EXE do emulador…" if lang == "pt" else "Set emulator EXE…",
                icon=ft.Icons.MEMORY, on_click=pick_exe,
            )]),
            self._exe_label,
            ft.Container(height=6),
            ft.Text(
                "ROM / imagem do jogo" if lang == "pt" else "ROM / game image",
                size=13, color="#B0BEC5",
            ),
            ft.Row([ft.Button(
                "Colocar ROM…" if lang == "pt" else "Set ROM…",
                icon=ft.Icons.STORAGE, on_click=pick_rom,
            )]),
            self._rom_label,
            self._detect_label,
            self._mode_hint,
        ]

        def _rebuild_add_form_actions():
            if self._add_mode == "pc":
                self._form_actions = [
                    ("mode_pc", "Modo: PC ✓" if lang == "pt" else "Mode: PC ✓", set_mode_pc),
                    ("mode_emu", "Modo: Emulador" if lang == "pt" else "Mode: Emulator", set_mode_emu),
                    ("pick_exe", "Adicionar EXE" if lang == "pt" else "Add EXE", pick_exe),
                    ("search_logo", "Procurar capa" if lang == "pt" else "Search cover", search_logo),
                    ("pick_cover", "Escolher imagem" if lang == "pt" else "Choose image", pick_cover),
                    ("save", "Salvar" if lang == "pt" else "Save", save),
                    ("cancel", "Cancelar" if lang == "pt" else "Cancel", lambda _=None: self._close_overlay()),
                ]
            else:
                self._form_actions = [
                    ("mode_pc", "Modo: PC" if lang == "pt" else "Mode: PC", set_mode_pc),
                    ("mode_emu", "Modo: Emulador ✓" if lang == "pt" else "Mode: Emulator ✓", set_mode_emu),
                    ("pick_exe", "EXE do emulador" if lang == "pt" else "Emulator EXE", pick_exe),
                    ("pick_rom", "Colocar ROM" if lang == "pt" else "Set ROM", pick_rom),
                    ("search_logo", "Procurar capa" if lang == "pt" else "Search cover", search_logo),
                    ("pick_cover", "Escolher imagem" if lang == "pt" else "Choose image", pick_cover),
                    ("save", "Salvar" if lang == "pt" else "Save", save),
                    ("cancel", "Cancelar" if lang == "pt" else "Cancel", lambda _=None: self._close_overlay()),
                ]
            self._form_focus = 0

        def _rebuild_add_overlay_body():
            title = "Adicionar Jogo" if lang == "pt" else "Add Game"
            body = ft.Column(
                [
                    ft.Text(title, size=22, weight=ft.FontWeight.BOLD, color="#FFF"),
                    ft.Container(height=8),
                    ft.Row(
                        [
                            ft.Button(
                                "PC",
                                bgcolor="#1A4A7A" if self._add_mode == "pc" else None,
                                color="#FFF",
                                on_click=set_mode_pc,
                            ),
                            ft.Button(
                                "Emulador" if lang == "pt" else "Emulator",
                                bgcolor="#1A4A7A" if self._add_mode == "emulator" else None,
                                color="#FFF",
                                on_click=set_mode_emu,
                            ),
                        ],
                        spacing=10,
                    ),
                    ft.Container(height=12),
                    self._name_field,
                    ft.Container(height=10),
                    self._pc_section,
                    self._emu_section,
                    ft.Container(height=10),
                    ft.Text("Logo / Capa" if lang == "pt" else "Logo / Cover", size=13, color="#B0BEC5"),
                    ft.Row(
                        [
                            ft.Button(
                                "Procurar capa" if lang == "pt" else "Search cover",
                                icon=ft.Icons.SEARCH, on_click=search_logo,
                                bgcolor="#1B5E20", color="#FFF",
                            ),
                            ft.Button(
                                "Escolher imagem…" if lang == "pt" else "Choose image…",
                                icon=ft.Icons.IMAGE, on_click=pick_cover,
                            ),
                        ],
                        spacing=8,
                        wrap=True,
                    ),
                    self._cover_label,
                    ft.Container(height=16),
                    ft.Row(
                        [
                            ft.Button(
                                "Salvar" if lang == "pt" else "Save",
                                icon=ft.Icons.SAVE, bgcolor="#1A4A7A", color="#FFF",
                                on_click=save,
                            ),
                            ft.OutlinedButton(
                                "Cancelar" if lang == "pt" else "Cancel",
                                on_click=lambda _: self._close_overlay(),
                            ),
                        ],
                        spacing=12,
                    ),
                    ft.Text(
                        "Controle: ↑↓ opções  ·  ✕ activar  ·  ○ voltar"
                        if lang == "pt"
                        else "Pad: ↑↓ options  ·  ✕ activate  ·  ○ back",
                        size=11, color="#607D8B",
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.START,
                scroll=ft.ScrollMode.AUTO,
                tight=True,
            )
            self.overlay.content = ft.Container(
                content=body,
                width=460, padding=28, bgcolor="#0F1C2E", border_radius=14,
            )
            try:
                self.overlay.update()
            except Exception:
                try:
                    self.page.update()
                except Exception:
                    pass

        self._rebuild_add_form_actions = _rebuild_add_form_actions
        self._rebuild_add_overlay_body = _rebuild_add_overlay_body
        _rebuild_add_form_actions()
        _rebuild_add_overlay_body()
        self.overlay.visible = True
        try:
            self.overlay.update()
        except Exception:
            self.page.update()

    def _open_photo(self, index: int) -> None:
        """Legacy wrapper — prefer _open_photo_path."""
        paths = []
        for it in self.items:
            if isinstance(getattr(it, "data", None), dict) and it.data.get("kind") == "photo":
                paths.append(it.data["path"])
        if not paths:
            self._toast("Nenhuma foto na lista")
            return
        self._photo_paths = paths
        self._photo_idx = index % len(paths)
        self._show_photo_viewer()

    def _show_about(self) -> None:
        self.view_mode = "about"
        pt = self.settings.language == "pt"
        about_lines = [
            "□ (Square) / tecla de editar — editar o jogo focado (nome, exe, capa…)" if pt
            else "□ (Square) / Edit key — edit focused game (name, exe, cover…)",
            "△ (Triangle) / tecla de apagar — pedir para apagar o jogo focado" if pt
            else "△ (Triangle) / Delete key — request to delete focused game",
            "F12 ou Ctrl+Shift+K — forçar fechar o jogo e voltar ao hub" if pt
            else "F12 or Ctrl+Shift+K — force close game and return to hub",
            "L1 + R1 + Select/Share (manter ~1 s) — matar o jogo e regressar ao XMB" if pt
            else "L1 + R1 + Select/Share (hold ~1 s) — kill game and return to XMB",
            "",
            "F11 ou Alt+Enter — tela cheia" if pt else "F11 or Alt+Enter — fullscreen",
        ]
        logo_path = ROOT / "assets" / "branding" / "app_icon.png"
        logo_ctrl = ft.Icon(ft.Icons.SPORTS_ESPORTS, size=56, color="#B388FF")
        try:
            if logo_path.is_file():
                logo_ctrl = ft.Image(src=str(logo_path), width=72, height=72, fit=ft.BoxFit.CONTAIN)
        except Exception:
            pass
        self.overlay.content = ft.Container(
            content=ft.Column(
                [
                    logo_ctrl,
                    ft.Text("Game Hub XMB", size=26, weight=ft.FontWeight.BOLD, color="#FFF"),
                    ft.Text(
                        "Cross Media Bar — itens ligados à categoria" if pt
                        else "Cross Media Bar — items linked to category",
                        size=13, color="#B0BEC5",
                    ),
                    ft.Container(height=16),
                    ft.Text(
                        "Controles / Atalhos" if pt else "Controls / Shortcuts",
                        size=15, weight=ft.FontWeight.BOLD, color="#CE93D8",
                    ),
                    *[
                        ft.Text(line, size=12, color="#E0E0E0", text_align=ft.TextAlign.CENTER)
                        for line in about_lines
                    ],
                    ft.Container(height=20),
                    ft.OutlinedButton("Voltar" if pt else "Back", on_click=lambda _: self._close_overlay()),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                scroll=ft.ScrollMode.AUTO,
            ),
            padding=40,
            width=520,
        )
        self.overlay.visible = True
        self.overlay.update()


    def _close_overlay(self) -> None:
        if getattr(self, "_video_playing", False) or self.view_mode == "video":
            self._close_video_shell()
            return
        self.view_mode = "main"
        self.overlay.visible = False
        self.overlay.content = None
        try:
            self.overlay.update()
        except Exception:
            try:
                self.page.update()
            except Exception:
                pass

    def _toast(self, msg: str) -> None:
        self.page.snack_bar = ft.SnackBar(content=ft.Text(msg, color="#FFF"), bgcolor="#0F1C2E", duration=2200)
        self.page.snack_bar.open = True
        self.page.update()

    def _start_clock(self) -> None:
        self._clock_pending = False

        def tick():
            while True:
                try:
                    txt = time_mod.strftime("%d/%m  %H:%M")
                    if getattr(self, "clock_text", None) is not None:
                        self.clock_text.value = txt
                        self._clock_pending = True
                except Exception:
                    pass
                time_mod.sleep(2)

        def drain_clock():
            """Called from pad poll / UI path — applies pending clock text."""
            if not getattr(self, "_clock_pending", False):
                return
            self._clock_pending = False
            try:
                if self.clock_text is not None and self.clock_text.page:
                    self.clock_text.update()
            except Exception:
                pass

        self._drain_clock = drain_clock
        threading.Thread(target=tick, daemon=True, name="xmb-clock").start()

    def _start_wave(self) -> None:
        """Scanners + pulso do título focado (independente do pad tick)."""
        try:
            self.photo_scanner.set_on_update(lambda: self._on_media_scan_update("photo"))
            self.video_scanner.set_on_update(lambda: self._on_media_scan_update("video"))
            self.photo_scanner.start()
            self.video_scanner.start()
        except Exception as ex:
            print(f"[Scan] {ex}")
        # Daemon de pulso — garante animação mesmo sem run_task do pad
        def _pulse_loop():
            while True:
                try:
                    self._tick_focus_pulse()
                except Exception:
                    pass
                # Secondary pad poll attempt (UI-safe if page.run_thread exists)
                try:
                    if hasattr(self.page, "run_thread"):
                        self.page.run_thread(lambda: self.controller.poll())
                    elif not hasattr(self.page, "run_task"):
                        # Last resort: direct poll (may be limited on some Flet builds)
                        self.controller.poll()
                except Exception:
                    pass
                time_mod.sleep(0.05)
        threading.Thread(target=_pulse_loop, daemon=True, name="xmb-pulse").start()
        # Limpa vídeo residual outra vez após UI pronta
        try:
            if getattr(self, "wave_server", None):
                self.wave_server.write_ui_state(
                    video="", video_name="", video_close=1
                )
        except Exception:
            pass




    def _pick_file_dialog(self, title: str, filetypes: list) -> str:
        """Native OS file dialog fallback (works when Flet FilePicker API differs)."""
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            path = filedialog.askopenfilename(title=title, filetypes=filetypes)
            root.destroy()
            return path or ""
        except Exception as ex:
            print(f"[Dialog] {ex}")
            return ""

    def _setup_file_picker(self) -> None:
        """Flet 0.86+: FilePicker is used via await pick_files() — no on_result."""
        self.file_picker = None  # created per-call in async helpers
        print("[FilePicker] modo async (Flet 0.86+)")

    def _apply_picked_path(self, path: str, mode: str) -> None:
        if not path:
            return
        if mode == "exe":
            self._pending_exe = path
            if self._exe_label is not None:
                self._exe_label.value = path
                try:
                    self._exe_label.update()
                except Exception:
                    pass
        elif mode == "cover":
            self._pending_cover = path
            if self._cover_label is not None:
                self._cover_label.value = path
                try:
                    self._cover_label.update()
                except Exception:
                    pass
        # Force overlay refresh so labels always reflect pending paths
        # (Flet sometimes fails silent update on nested controls)
        try:
            if getattr(self, "overlay", None) is not None and self.overlay.visible:
                self.overlay.update()
        except Exception:
            try:
                self.page.update()
            except Exception:
                pass
        # If in add/edit form, also rebuild body so sections stay in sync
        try:
            if self.view_mode == "form" and callable(getattr(self, "_rebuild_add_overlay_body", None)):
                self._rebuild_add_overlay_body()
            elif self.view_mode == "edit" and callable(getattr(self, "_rebuild_edit_overlay_body", None)):
                # rebuild function is local to _open_edit_game; ensure labels are current
                pass
        except Exception:
            pass

    def _setup_controller(self) -> None:
        """
        Hardware thread only enqueues actions.
        poll() is driven from the UI-side animation loop (_start_wave) so
        callbacks run in the same context that already successfully updates
        Flet controls (avoids silent cross-thread failures).
        """
        self.controller.on("left", lambda: self._pad_action("left"))
        self.controller.on("right", lambda: self._pad_action("right"))
        self.controller.on("up", lambda: self._pad_action("up"))
        self.controller.on("down", lambda: self._pad_action("down"))
        self.controller.on("confirm", lambda: self._pad_action("confirm"))
        self.controller.on("back", lambda: self._pad_action("back"))
        self.controller.on("triangle", lambda: self._pad_action("triangle"))
        self.controller.on("square", lambda: self._pad_action("square"))
        self.controller.on("home_combo", lambda: self._pad_action("kill_game"))
        self.controller.on("kill_game", lambda: self._pad_action("kill_game"))
        # Kill directo no thread do pad — funciona mesmo com jogo em ecrã inteiro
        # (o poll do Flet pode ficar parado quando o hub perde o foco).
        def _direct_kill():
            # Crítico: correr no thread do pad. O poll do Flet pode estar
            # parado com o jogo em ecrã inteiro — o antigo hub matava via queue
            # processada no poll; aqui matamos o processo já e só a UI vai ao Flet.
            print("[XMB] direct_kill (pad thread)")
            try:
                self.game_manager.stop_running_game()
            except Exception as ex:
                print(f"[XMB] direct_kill stop: {ex}")
            try:
                self._game_session = False
                self._hub_focused = True
                self.controller.hub_focused = True
                self.controller.clear_queue()
            except Exception:
                pass
            try:
                self._bring_hub_foreground()
            except Exception as ex:
                print(f"[XMB] direct_kill foreground: {ex}")

            def _ui():
                try:
                    self._end_game_session()
                except Exception:
                    pass
                try:
                    self.view_mode = "main"
                    if getattr(self, "xmb_host", None):
                        self.xmb_host.visible = True
                        self.xmb_host.opacity = 1.0
                        self.xmb_host.scale = 1.0
                    if getattr(self, "launch_veil", None):
                        self.launch_veil.opacity = 0.0
                    self.page.update()
                except Exception as ex:
                    print(f"[XMB] direct_kill ui: {ex}")
                try:
                    lang = self.settings.language
                    self._toast(
                        "Jogo fechado — hub activo" if lang == "pt" else "Game closed — hub active"
                    )
                except Exception:
                    pass

            try:
                if hasattr(self.page, "run_thread"):
                    self.page.run_thread(_ui)
                else:
                    _ui()
            except Exception as ex:
                print(f"[XMB] direct_kill schedule ui: {ex}")
                try:
                    _ui()
                except Exception:
                    pass
        try:
            self.controller.set_direct_kill(_direct_kill)
        except Exception as ex:
            print(f"[XMB] set_direct_kill: {ex}")
        self.controller.start()
        # Dual poll paths for responsiveness:
        # 1) asyncio run_task  2) daemon thread that schedules page.run_thread / direct poll
        try:
            import asyncio

            async def _pad_tick():
                _focus_tick = 0
                while True:
                    try:
                        # Revalida foco no SO a cada ~200ms (eventos de janela falham com frequência)
                        _focus_tick += 1
                        if _focus_tick >= 10:
                            _focus_tick = 0
                            try:
                                self._sync_focus_from_os()
                            except Exception:
                                pass
                        self.controller.poll()
                        getattr(self, "_drain_clock", lambda: None)()
                        self._flush_scan_ui()
                        self._tick_focus_pulse()
                    except Exception as ex:
                        print(f"[Pad poll] {ex}")
                    await asyncio.sleep(0.02)

            if hasattr(self.page, "run_task"):
                self.page.run_task(_pad_tick)
                print("[Pad] poll via page.run_task")
            else:
                print("[Pad] run_task missing — using timer fallback")
        except Exception as ex:
            print(f"[Pad] run_task unavailable ({ex})")

        print(f"[Pad] backend={self.controller.backend}")

    def _pad_action(self, action: str) -> None:
        """Handle a pad action. Prefer being called from UI/session context."""
        try:
            # Intro: só confirm (X / Cross / A) — não direcionais
            if getattr(self, "_intro_active", False):
                if action == "confirm":
                    self._skip_intro()
                return
            # Jogo a correr: só kill_game fecha o jogo e volta ao hub
            if getattr(self, "_game_session", False):
                if action in ("kill_game", "home_combo"):
                    self._kill_game_return()
                    return
                # Outros botões ignorados enquanto o jogo corre
                return
            # Sem foco / minimizado: só kill_game/home_combo passam
            # (pad_require_focus=False desactiva este bloqueio)
            require_focus = True
            try:
                require_focus = bool(self.settings.get("pad_require_focus", True))
            except Exception:
                pass
            if require_focus and (
                getattr(self, "_hub_minimized", False)
                or not getattr(self, "_hub_focused", True)
            ):
                if action in ("kill_game", "home_combo"):
                    self._kill_game_return()
                return
            if getattr(self, "view_mode", "") == "vkb":
                self._vkb_pad(action)
                return
            # Cover size adjust: direcionais mudam %, confirm aplica, back cancela
            if self.view_mode == "cover_scale":
                if action in ("left", "down"):
                    self._cover_scale_nudge(-5)
                elif action in ("right", "up"):
                    self._cover_scale_nudge(+5)
                elif action == "confirm":
                    self._cover_scale_apply()
                elif action in ("back", "triangle"):
                    self._cover_scale_cancel()
                return
            # Video: only close — up/down/left/right frozen (no list navigation)
            if getattr(self, "_video_playing", False) or self.view_mode == "video":
                if action in ("back", "triangle"):
                    self._close_video_shell()
                return
            if getattr(self, "overlay", None) is not None and self.overlay.visible:
                if self.view_mode == "confirm":
                    if action in ("left", "right"):
                        self._confirm_move_focus(-1 if action == "left" else 1)
                    elif action == "confirm":
                        self._confirm_delete(self._confirm_focus == 0)
                    elif action in ("back", "triangle"):
                        self._confirm_delete(False)
                    # up/down frozen on confirm dialog vertical axis (only L/R)
                    return
                if self.view_mode == "photo":
                    # Photo: only L/R change image; up/down frozen
                    paths = getattr(self, "_photo_paths", [])
                    if action == "back":
                        self._close_overlay()
                    elif action == "left" and paths:
                        self._photo_idx = (self._photo_idx - 1) % len(paths)
                        self._show_photo_viewer()
                    elif action == "right" and paths:
                        self._photo_idx = (self._photo_idx + 1) % len(paths)
                        self._show_photo_viewer()
                    return
                if self.view_mode in ("form", "edit"):
                    self._form_pad(action)
                    return
                if self.view_mode == "about":
                    if action == "back":
                        self._close_overlay()
                    return
                if action == "back":
                    self._close_overlay()
                return
            if action == "home_combo":
                self._home_combo()
                return
            if action == "triangle":
                self._request_delete_focused()
                return
            if action == "square":
                self._request_edit_focused()
                return
            if action == "left":
                self._move_cat(-1)
            elif action == "right":
                self._move_cat(1)
            elif action == "up":
                self._move_item(-1)
            elif action == "down":
                self._move_item(1)
            elif action == "confirm":
                self._activate()
            elif action == "back":
                self._exit_submenu()
        except Exception as ex:
            print(f"[Pad] {ex}")

    def _bind_keys(self) -> None:
        self.page.on_keyboard_event = self._on_key

    def _on_key(self, e: ft.KeyboardEvent) -> None:
        # Evento de teclado do Flet ⇒ a janela tem foco (WebView2 confunde o OS)
        try:
            self._last_key_ts = time_mod.time()
            self._hub_focused = True
            self._hub_minimized = False
            if getattr(self, "controller", None) is not None:
                self.controller.hub_focused = True
        except Exception:
            pass
        # Kill game via teclado (F12 ou Ctrl+Shift+K) — backup do combo do pad
        try:
            key = (getattr(e, "key", None) or "").lower()
            ctrl = bool(getattr(e, "ctrl", False) or getattr(e, "meta", False))
            shift = bool(getattr(e, "shift", False))
            alt = bool(getattr(e, "alt", False))
            if key in ("f12",) or (ctrl and shift and key in ("k", "q")):
                if getattr(self, "_game_session", False):
                    self._kill_game_return()
                    return
            # Tela cheia: F11 ou Alt+Enter
            if key in ("f11",) or (alt and key in ("enter", "return")):
                self._toggle_fullscreen()
                return
        except Exception:
            pass
        key = e.key
        # Intro: Enter / Space / X (letra) / Cross — NÃO direcionais
        if getattr(self, "_intro_active", False):
            k = (key or "").lower()
            if key in ("Enter", " ", "Return") or k in ("x", "cross", "confirm"):
                self._skip_intro()
            return
        # Durante jogo: só Escape força saída
        if getattr(self, "_game_session", False):
            if key in ("Escape", "Esc"):
                self._home_combo()
                return
            try:
                still = bool(self.game_manager.is_game_running())
            except Exception:
                still = True
            if still:
                return
            self._end_game_session()
        # Virtual keyboard for nickname
        if getattr(self, "view_mode", "") == "vkb":
            if self._vkb_handle_key(key):
                return
        if self.view_mode == "cover_scale":
            if key in ("Arrow Left", "A", "Arrow Down", "S"):
                self._cover_scale_nudge(-5)
            elif key in ("Arrow Right", "D", "Arrow Up", "W"):
                self._cover_scale_nudge(+5)
            elif key in ("Enter", " "):
                self._cover_scale_apply()
            elif key in ("Escape", "Esc", "Backspace"):
                self._cover_scale_cancel()
            return
        # Video: up/down/left/right frozen; Esc/Backspace close
        if getattr(self, "_video_playing", False) or self.view_mode == "video":
            if key in ("Escape", "Esc", "Backspace"):
                self._close_video_shell()
            return
        if self.overlay.visible:
            if self.view_mode == "confirm":
                if key in ("Arrow Left", "A"):
                    self._confirm_move_focus(-1)
                elif key in ("Arrow Right", "D"):
                    self._confirm_move_focus(1)
                elif key in ("Enter", " "):
                    self._confirm_delete(self._confirm_focus == 0)
                elif key in ("Escape", "Backspace"):
                    self._confirm_delete(False)
                return
            if self.view_mode == "photo":
                # Photo: only L/R navigate; up/down frozen
                paths = getattr(self, "_photo_paths", [])
                if key in ("Escape", "Esc", "Backspace"):
                    self._close_overlay()
                elif key in ("Arrow Left", "A") and paths:
                    self._photo_idx = (self._photo_idx - 1) % len(paths)
                    self._show_photo_viewer()
                elif key in ("Arrow Right", "D") and paths:
                    self._photo_idx = (self._photo_idx + 1) % len(paths)
                    self._show_photo_viewer()
                return
            if key == "Escape":
                self._close_overlay()
            return
        if key == "Escape":
            if self._exit_submenu():
                return
        if key == "Backspace":
            self._request_delete_focused()
            return
        if key in ("P", "p"):
            self._request_edit_focused()
            return
        if key in ("Arrow Left", "A"):
            self._move_cat(-1)
        elif key in ("Arrow Right", "D"):
            self._move_cat(1)
        elif key in ("Arrow Up", "W"):
            self._move_item(-1)
        elif key in ("Arrow Down", "S"):
            self._move_item(1)
        elif key in ("Enter", " "):
            self._activate()





def main(page: ft.Page):
    GameHubApp(page)


def _theme_query_from_settings() -> tuple:
    from datetime import datetime
    month = f"{datetime.now().month:02d}"
    night = "0" if 7 <= datetime.now().hour < 19 else "1"
    try:
        sp = ROOT / "settings.json"
        tid = "auto"
        if sp.exists():
            tid = json.loads(sp.read_text(encoding="utf-8")).get("wave_theme", "auto")
        themes_path = ROOT / "assets" / "xmb_wave" / "themes.json"
        themes = json.loads(themes_path.read_text(encoding="utf-8")).get("themes") or []
        th = next((x for x in themes if x.get("id") == tid), {})
        if th.get("month"):
            month = str(th["month"])
        if th.get("night") is not None:
            night = "1" if th["night"] else "0"
    except Exception:
        pass
    return month, night





def _hide_console_window() -> None:
    """Esconde / desliga a janela preta do Prompt de Comando no Windows."""
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            # SW_HIDE = 0
            user32.ShowWindow(hwnd, 0)
            # Desanexar completamente a consola do processo
            try:
                kernel32.FreeConsole()
            except Exception:
                pass
        # Em .exe (frozen) redirecionar stdout/stderr para /dev/null lógico
        if getattr(sys, "frozen", False):
            try:
                import os
                devnull = open(os.devnull, "w")
                sys.stdout = devnull
                sys.stderr = devnull
            except Exception:
                pass
    except Exception:
        pass


def _popen_no_console(cmd, **kwargs):
    """subprocess.Popen sem abrir nova janela de consola no Windows."""
    import sys
    import subprocess
    if sys.platform == "win32":
        # CREATE_NO_WINDOW = 0x08000000
        flags = kwargs.pop("creationflags", 0) | 0x08000000
        kwargs["creationflags"] = flags
        si = kwargs.get("startupinfo")
        if si is None:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE
            kwargs["startupinfo"] = si
    return subprocess.Popen(cmd, **kwargs)


def _free_port(port: int) -> None:
    """Kill leftover listeners on Windows (WinError 10048)."""
    import sys
    import subprocess
    try:
        if sys.platform == "win32":
            out = subprocess.check_output(
                ["netstat", "-ano"], text=True, errors="ignore"
            )
            pids = set()
            for line in out.splitlines():
                if f":{port}" not in line:
                    continue
                up = line.upper()
                if "LISTEN" not in up and "OUVINTE" not in up:
                    continue
                parts = line.split()
                pid = parts[-1] if parts else ""
                if pid.isdigit() and int(pid) > 0:
                    pids.add(pid)
            for pid in pids:
                subprocess.run(
                    ["taskkill", "/PID", pid, "/F", "/T"],
                    capture_output=True, check=False,
                )
                print(f"[XMB] liberou porta {port} (pid {pid})")
        else:
            subprocess.run(
                ["fuser", "-k", f"{port}/tcp"],
                capture_output=True, check=False,
            )
    except Exception as ex:
        print(f"[XMB] free_port {port}: {ex}")


def _wait_http(url: str, timeout: float = 45.0) -> bool:
    import time
    import urllib.request
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as r:
                if getattr(r, "status", 200) < 500:
                    return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


def _wait_port(host: str, port: int, timeout: float = 40.0) -> bool:
    import socket
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.25)
    return False


def _run_single_window() -> None:
    """
    UMA janela pywebview:
      compose.html = ondas (bg.html) em baixo + UI Flet web em cima (iframe transparente).

    Renderer Flet = HTML (não CanvasKit) para reduzir conflito GPU com WebGL.
    """
    import os
    import sys
    import time
    import subprocess

    # HTML renderer — crítico para coexistir com WebGL no mesmo WebView2
    os.environ["FLET_WEB_RENDERER"] = (os.environ.get("FLET_WEB_RENDERER") or "auto").strip().lower()
    if os.environ["FLET_WEB_RENDERER"] in ("html",):
        os.environ["FLET_WEB_RENDERER"] = "auto"
    os.environ["FLET_FORCE_WEB_SERVER"] = "true"
    os.environ["XMB_SHELL"] = "1"
    os.environ.pop("XMB_DUAL", None)

    ui_port = int(os.environ.get("XMB_UI_PORT", "8550"))
    wave_port = int(os.environ.get("XMB_WAVE_PORT", "8765"))

    print("=" * 56, flush=True)
    print("Game Hub XMB — 1 JANELA (ondas atrás + UI)", flush=True)
    print("  renderer Flet:", os.environ.get("FLET_WEB_RENDERER", "auto"), flush=True)
    print("  LOG UI:", ROOT / "ui_server.log", flush=True)
    print("=" * 56, flush=True)

    try:
        _free_port(ui_port)
        _free_port(wave_port)
    except Exception as ex:
        print("[XMB] free_port:", ex, flush=True)
    time.sleep(0.35)

    server = WaveServer(ROOT / "assets" / "xmb_wave", port=wave_port)
    try:
        server.start()
        # Limpa estado de vídeo residual (evita abrir player ao boot)
        try:
            server.write_ui_state(video="", video_name="", video_close=1)
        except Exception:
            pass
        try:
            (ROOT / "assets" / "xmb_wave" / "_ui_state.json").write_text(
                '{"video":"","video_name":"","video_close":1}', encoding="utf-8"
            )
        except Exception:
            pass
    except Exception as ex:
        print("[XMB] wave server FAIL:", ex, flush=True)
        print("[XMB] fallback dual…", flush=True)
        _run_dual_window()
        return

    log_path = (USER_ROOT if getattr(sys, "frozen", False) else ROOT) / "ui_server.log"
    try:
        log_path.write_text("", encoding="utf-8")
    except Exception:
        pass
    log_f = open(log_path, "a", encoding="utf-8")
    # Em .exe: mesmo executável com --ui-server; em dev: run_ui_server.py
    if getattr(sys, "frozen", False):
        ui_cmd = [sys.executable, "--ui-server"]
        ui_cwd = str(USER_ROOT)
    else:
        ui_script = ROOT / "run_ui_server.py"
        ui_cmd = [sys.executable, "-u", str(ui_script)]
        ui_cwd = str(ROOT)
    ui_proc = _popen_no_console(
        ui_cmd,
        cwd=ui_cwd,
        env={
            **os.environ,
            "XMB_SHELL": "1",
            "XMB_UI_PORT": str(ui_port),
            "FLET_FORCE_WEB_SERVER": "true",
            "FLET_SERVER_PORT": str(ui_port),
            "FLET_SERVER_IP": "127.0.0.1",
            "FLET_WEB_RENDERER": os.environ.get("FLET_WEB_RENDERER", "auto"),
            "PYTHONUNBUFFERED": "1",
            "XMB_UI_ONLY": "1",
        },
        stdout=log_f,
        stderr=subprocess.STDOUT,
    )
    print(f"[XMB] UI pid={ui_proc.pid}", flush=True)

    ui_ok = False
    try:
        ui_ok = _wait_http(f"http://127.0.0.1:{ui_port}/", timeout=50)
    except Exception as ex:
        print("[XMB] wait UI:", ex, flush=True)
    if ui_proc.poll() is not None:
        ui_ok = False
        try:
            print(log_path.read_text(encoding="utf-8")[-3000:], flush=True)
        except Exception:
            pass

    # Confirmar que a UI responde 200 (não só que a porta abre — 500 = flet_web em falta)
    if ui_ok:
        try:
            import urllib.request
            with urllib.request.urlopen(f"http://127.0.0.1:{ui_port}/", timeout=3) as r:
                body = (r.read(200) or b"").decode("utf-8", errors="ignore").lower()
                code = getattr(r, "status", 200)
                if code >= 400 or "internal server error" in body or "web root path not found" in body:
                    ui_ok = False
                    print(f"[XMB] UI HTTP {code} inválido (flet_web em falta?)", flush=True)
        except Exception as ex:
            print(f"[XMB] UI probe: {ex}", flush=True)
            ui_ok = False

    if not ui_ok:
        print("[XMB] Flet web falhou — fallback para dual (ondas + UI, 2 processos sincronizados)", flush=True)
        try:
            log_f.close()
        except Exception:
            pass
        try:
            if ui_proc.poll() is None:
                ui_proc.terminate()
        except Exception:
            pass
        try:
            server.stop()
        except Exception:
            pass
        _run_dual_window()
        return
    else:
        print("[XMB] Flet UI OK", flush=True)

    month, night = _theme_query_from_settings()
    compose = (
        f"http://127.0.0.1:{wave_port}/compose.html"
        f"?ui={ui_port}&month={month}&night={night}"
    )
    print("[XMB] janela única:", compose, flush=True)

    try:
        import webview
        import logging
        logging.getLogger("pywebview").setLevel(logging.CRITICAL)

        win = webview.create_window(
            "Game Hub XMB",
            compose,
            width=1280,
            height=720,
            background_color="#000000",
        )
        try:
            win.maximized = True
        except Exception:
            pass

        def _fs_watcher():
            """Poll ui_state / flag and apply pywebview native fullscreen.
            Não faz toggle cego: só altera quando o estado real difere do desejado.
            """
            import time as _t
            import json as _j
            state_path = ROOT / "assets" / "xmb_wave" / "_ui_state.json"
            flag_path = ROOT / "assets" / "xmb_wave" / "_fullscreen.flag"
            quit_path = ROOT / "assets" / "xmb_wave" / "_quit.flag"
            last = None
            # Wait for window to exist
            _t.sleep(1.2)
            while True:
                try:
                    # Fechar hub pedido pela UI
                    if quit_path.exists():
                        try:
                            if quit_path.read_text(encoding="utf-8").strip() == "1":
                                try:
                                    quit_path.unlink(missing_ok=True)
                                except Exception:
                                    pass
                                try:
                                    win.destroy()
                                except Exception:
                                    pass
                                try:
                                    import os as _os
                                    _os._exit(0)
                                except Exception:
                                    return
                        except Exception:
                            pass
                    desired = None
                    if flag_path.exists():
                        try:
                            desired = flag_path.read_text(encoding="utf-8").strip() == "1"
                        except Exception:
                            pass
                    if desired is None and state_path.exists():
                        try:
                            st = _j.loads(state_path.read_text(encoding="utf-8"))
                            if isinstance(st.get("fullscreen"), bool):
                                desired = bool(st["fullscreen"])
                        except Exception:
                            pass
                    if desired is not None and desired != last:
                        last = desired
                        try:
                            # Estado real da janela pywebview
                            is_fs = bool(getattr(win, "fullscreen", False))
                            if desired and not is_fs:
                                # Entrar em tela cheia
                                if hasattr(win, "toggle_fullscreen"):
                                    win.toggle_fullscreen()
                                try:
                                    win.fullscreen = True
                                except Exception:
                                    pass
                            elif not desired and is_fs:
                                # Sair de tela cheia
                                if hasattr(win, "toggle_fullscreen"):
                                    win.toggle_fullscreen()
                                try:
                                    win.fullscreen = False
                                except Exception:
                                    pass
                                try:
                                    if hasattr(win, "maximize"):
                                        win.maximize()
                                except Exception:
                                    pass
                            elif not desired and not is_fs:
                                # Janela normal: maximizar se possível
                                try:
                                    if hasattr(win, "maximize"):
                                        win.maximize()
                                except Exception:
                                    pass
                            print(f"[XMB] pywebview fullscreen → {desired} (was {is_fs})", flush=True)
                        except Exception as ex:
                            print(f"[XMB] fs watcher: {ex}", flush=True)
                except Exception:
                    pass
                _t.sleep(0.35)

        def _on_start():
            threading.Thread(target=_fs_watcher, daemon=True, name="xmb-fs").start()

        try:
            webview.start(gui="edgechromium", debug=False, func=_on_start)
        except TypeError:
            try:
                webview.start(gui="edgechromium", func=_on_start)
            except TypeError:
                try:
                    webview.start(gui="edgechromium")
                    _on_start()
                except Exception:
                    webview.start()
                    _on_start()
            except Exception:
                webview.start()
                _on_start()
        except Exception:
            try:
                webview.start(func=_on_start)
            except Exception:
                webview.start()
    except Exception as ex:
        print("[XMB] pywebview:", ex, flush=True)
        print("Abra no Edge:", compose, flush=True)
        try:
            while ui_proc.poll() is None:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        try:
            log_f.close()
        except Exception:
            pass
        try:
            if ui_proc.poll() is None:
                ui_proc.terminate()
                try:
                    ui_proc.wait(timeout=3)
                except Exception:
                    ui_proc.kill()
        except Exception:
            pass
        try:
            server.stop()
        except Exception:
            pass


def _run_dual_window() -> None:
    """Fallback: UI Flet nativo + ondas noutro processo (2 janelas SO)."""
    import os
    import sys
    import time
    import subprocess
    import flet as ft

    os.environ.pop("XMB_SHELL", None)
    os.environ.pop("FLET_FORCE_WEB_SERVER", None)
    os.environ.pop("FLET_WEB_RENDERER", None)
    os.environ["XMB_DUAL"] = "1"

    print("=" * 56, flush=True)
    print("Game Hub XMB — dual (fallback)", flush=True)
    print("=" * 56, flush=True)

    wave_port = 8765
    try:
        _free_port(wave_port)
    except Exception:
        pass
    time.sleep(0.3)

    server = WaveServer(ROOT / "assets" / "xmb_wave", port=wave_port)
    try:
        server.start()
        try:
            server.write_ui_state(video="", video_name="", video_close=1)
        except Exception:
            pass
    except Exception as ex:
        print("[XMB] wave FAIL:", ex, flush=True)
        _run_native_window()
        return

    month, night = _theme_query_from_settings()
    bg_url = f"{server.base_url}/bg.html?month={month}&night={night}"
    # Em .exe: relançar o mesmo executável com --wave-bg (PyInstaller não corre .py soltos)
    # Em dev: run_wave_bg.py
    if getattr(sys, "frozen", False):
        wave_cmd = [
            sys.executable, "--wave-bg",
            "--url", bg_url, "--width", "1280", "--height", "720",
        ]
    else:
        wave_script = ROOT / "run_wave_bg.py"
        wave_cmd = [
            sys.executable, "-u", str(wave_script),
            "--url", bg_url, "--width", "1280", "--height", "720",
        ]
    wave_proc = _popen_no_console(
        wave_cmd,
        cwd=str(USER_ROOT if getattr(sys, "frozen", False) else ROOT),
        env={**os.environ, "PYTHONUNBUFFERED": "1", "XMB_WAVE_ONLY": "1"},
    )
    time.sleep(0.6)

    run = getattr(ft, "run", None) or getattr(ft, "app", None)
    if not callable(run):
        return

    def _wrapped(page: ft.Page):
        try:
            page.title = "PCS3"
            page.bgcolor = ft.Colors.TRANSPARENT
            page.window.bgcolor = ft.Colors.TRANSPARENT
            page.window.width = 1280
            page.window.height = 720
            page.window.maximized = True
            try:
                page.window.title_bar_hidden = True
            except Exception:
                pass
        except Exception:
            pass
        main(page)

    try:
        AppView = getattr(ft, "AppView", None)
        if AppView is not None and hasattr(AppView, "FLET_APP"):
            run(_wrapped, view=AppView.FLET_APP)
        else:
            run(_wrapped)
    except TypeError:
        run(_wrapped)
    except Exception as ex:
        print("[XMB] Flet FAIL:", ex, flush=True)
    finally:
        try:
            if wave_proc.poll() is None:
                wave_proc.terminate()
                try:
                    wave_proc.wait(timeout=3)
                except Exception:
                    wave_proc.kill()
        except Exception:
            pass
        try:
            server.stop()
        except Exception:
            pass


def _run_wave_bg_only() -> int:
    """Processo só de ondas (usado pelo dual mode no .exe via --wave-bg)."""
    import argparse
    try:
        _hide_console_window()
    except Exception:
        pass
    # Reutiliza a lógica de run_wave_bg.py (importável ou inline)
    wave_script = ROOT / "run_wave_bg.py"
    if wave_script.is_file() and not getattr(sys, "frozen", False):
        # Dev: delegar ao script
        import runpy
        sys.argv = [str(wave_script)] + [a for a in sys.argv[1:] if a != "--wave-bg"]
        runpy.run_path(str(wave_script), run_name="__main__")
        return 0

    ap = argparse.ArgumentParser()
    ap.add_argument("--wave-bg", action="store_true")
    ap.add_argument("--url", required=True)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=800)
    args, _unknown = ap.parse_known_args()

    try:
        import webview
    except ImportError:
        print("[WaveBG] pywebview em falta", flush=True)
        return 1

    print("[WaveBG] url=", args.url, flush=True)
    try:
        win = webview.create_window(
            "XMB Wave BG",
            args.url,
            width=args.width,
            height=args.height,
            frameless=True,
            on_top=False,
            focus=False,
            background_color="#000000",
            easy_drag=False,
        )
    except TypeError:
        win = webview.create_window(
            "XMB Wave BG",
            args.url,
            width=args.width,
            height=args.height,
            frameless=True,
            on_top=False,
            background_color="#000000",
        )

    def _sync_to_flet_inline(w) -> None:
        """Copia geometria da janela Flet para esta janela de ondas (versão embutida)."""
        import threading
        import time as _t
        try:
            import ctypes
            from ctypes import wintypes
        except Exception:
            return
        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_NOACTIVATE = 0x08000000
        HWND_BOTTOM = 1
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        FLET_TITLES = ("Game Hub XMB", "Game Hub", "PCS3", "flet", "Flet")
        WAVE_TITLE = "XMB Wave BG"

        def _title(hwnd: int) -> str:
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            return buf.value or ""

        def _find_hwnds():
            wave_hwnd = None
            flet_hwnd = None
            found = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
            def enum_cb(h, _):
                nonlocal wave_hwnd, flet_hwnd
                if not user32.IsWindowVisible(h):
                    return True
                t = _title(h)
                if not t:
                    return True
                if WAVE_TITLE in t:
                    wave_hwnd = int(h)
                elif any(x in t for x in FLET_TITLES) and WAVE_TITLE not in t:
                    found.append((t, int(h)))
                return True

            user32.EnumWindows(enum_cb, 0)
            for t, h in found:
                if "Game Hub" in t or "PCS3" in t:
                    flet_hwnd = h
                    break
            if flet_hwnd is None and found:
                flet_hwnd = found[0][1]
            return wave_hwnd, flet_hwnd

        last = None
        styled = False
        while True:
            try:
                wave_hwnd, flet_hwnd = _find_hwnds()
                if wave_hwnd and not styled:
                    try:
                        style = user32.GetWindowLongW(wave_hwnd, GWL_EXSTYLE)
                        style = (style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
                        user32.SetWindowLongW(wave_hwnd, GWL_EXSTYLE, style)
                    except Exception:
                        pass
                    styled = True
                if wave_hwnd and flet_hwnd:
                    r = wintypes.RECT()
                    user32.GetWindowRect(flet_hwnd, ctypes.byref(r))
                    x, y, ww, hh = r.left, r.top, r.right - r.left, r.bottom - r.top
                    if ww > 50 and hh > 50:
                        key = (x, y, ww, hh)
                        if key != last:
                            last = key
                            user32.SetWindowPos(
                                wave_hwnd, HWND_BOTTOM, int(x), int(y), int(ww), int(hh),
                                SWP_NOACTIVATE | SWP_SHOWWINDOW,
                            )
                        else:
                            user32.SetWindowPos(
                                wave_hwnd, HWND_BOTTOM, 0, 0, 0, 0,
                                SWP_NOACTIVATE | 0x0001 | 0x0002,
                            )
                if styled and flet_hwnd is None and last is not None:
                    _t.sleep(1.0)
                    _, flet2 = _find_hwnds()
                    if flet2 is None:
                        try:
                            w.destroy()
                        except Exception:
                            pass
                        break
            except Exception:
                pass
            _t.sleep(0.05)

    def _on_start():
        import threading
        threading.Thread(target=_sync_to_flet_inline, args=(win,), daemon=True).start()

    try:
        webview.start(gui="edgechromium", func=_on_start)
    except TypeError:
        try:
            webview.start(gui="edgechromium")
        except Exception:
            webview.start()
    except Exception as ex:
        print("[WaveBG]", ex, flush=True)
        try:
            webview.start()
        except Exception:
            return 1
    return 0


def _run_ui_server_only() -> int:
    """Servidor Flet web (iframe da compose.html) — processo filho no .exe."""
    import os
    import traceback

    try:
        _hide_console_window()
    except Exception:
        pass

    os.environ["XMB_SHELL"] = "1"
    os.environ["FLET_FORCE_WEB_SERVER"] = "true"
    port = int(os.environ.get("XMB_UI_PORT", os.environ.get("FLET_SERVER_PORT", "8550")))
    host = os.environ.get("FLET_SERVER_IP", "127.0.0.1")
    os.environ["FLET_SERVER_PORT"] = str(port)
    os.environ["FLET_SERVER_IP"] = host

    log_path = USER_ROOT / "ui_server.log"

    def log(msg: str) -> None:
        line = msg.rstrip() + "\n"
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
        except Exception:
            pass
        try:
            sys.stdout.write(line)
            sys.stdout.flush()
        except Exception:
            pass

    # Garantir que flet_web/web existe (PyInstaller por vezes omite a pasta)
    try:
        import flet_web
        from pathlib import Path as _P
        fw = _P(flet_web.__file__).resolve().parent
        web = fw / "web"
        log("[UI] flet_web=%s web_exists=%s" % (fw, web.is_dir()))
        if not web.is_dir():
            # tentar copiar de locais alternativos no bundle
            candidates = []
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                candidates.append(_P(meipass) / "flet_web" / "web")
            candidates.append(USER_ROOT / "_internal" / "flet_web" / "web")
            for c in candidates:
                if c.is_dir():
                    log("[UI] web encontrado em %s" % c)
                    break
            else:
                log("[UI] AVISO: pasta flet_web/web em falta — recompile com pack_pyinstaller.bat actualizado")
    except Exception as ex:
        log("[UI] flet_web probe: %s" % ex)

    # Preferir o script se existir (dev / pasta completa)
    ui_script = ROOT / "run_ui_server.py"
    if ui_script.is_file() and not getattr(sys, "frozen", False):
        import runpy
        sys.argv = [str(ui_script)]
        runpy.run_path(str(ui_script), run_name="__main__")
        return 0

    log("[UI] start port=%s host=%s (frozen=%s)" % (port, host, getattr(sys, "frozen", False)))

    try:
        import flet as ft
    except Exception as ex:
        log("[UI] FATAL flet: %s" % ex)
        return 1

    def hub_entry(page):
        page.bgcolor = ft.Colors.TRANSPARENT
        try:
            page.theme = ft.Theme(scaffold_bgcolor=ft.Colors.TRANSPARENT)
        except Exception:
            pass
        try:
            main(page)
        except Exception as ex:
            log("[UI] hub_main CRASH: %s" % ex)
            traceback.print_exc()
            try:
                page.add(ft.Text("Erro UI: %s" % ex, color="red", size=16))
                page.update()
            except Exception:
                pass

    run = getattr(ft, "run", None) or getattr(ft, "app", None)
    if not callable(run):
        log("[UI] FATAL: ft.run missing")
        return 1

    # Tentar ASGI + uvicorn; fallback ft.run web
    flet_asgi = None
    for kwargs in (
        {"export_asgi_app": True},
        {},
    ):
        try:
            flet_asgi = run(hub_entry, **kwargs) if kwargs else None
            if kwargs and flet_asgi is not None:
                log("[UI] ASGI ok")
                break
        except TypeError:
            try:
                flet_asgi = run(target=hub_entry, **kwargs)
                if flet_asgi is not None:
                    break
            except Exception:
                flet_asgi = None
        except Exception as ex:
            log("[UI] asgi: %s" % ex)
            flet_asgi = None

    if flet_asgi is not None:
        try:
            import uvicorn
            log("[UI] uvicorn http://%s:%s" % (host, port))
            uvicorn.run(flet_asgi, host=host, port=port, log_level="warning")
            return 0
        except Exception as ex:
            log("[UI] uvicorn fail: %s" % ex)

    try:
        log("[UI] fallback ft.run web port=%s" % port)
        try:
            run(hub_entry, port=port, host=host, view=None)
        except TypeError:
            try:
                run(hub_entry, port=port, host=host)
            except TypeError:
                run(hub_entry)
        return 0
    except Exception as ex:
        log("[UI] FATAL: %s" % ex)
        traceback.print_exc()
        return 1


def _run_native_window() -> None:
    """UI Flet nativa. Sem ondas a menos que dual mode esteja activo."""
    import os
    import flet as ft

    # Pastas graváveis ao lado do .exe
    try:
        for d in ("games", "photos", "music", "videos", "backups"):
            (USER_ROOT / d).mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    os.environ.pop("XMB_SHELL", None)
    os.environ.pop("FLET_FORCE_WEB_SERVER", None)
    os.environ.pop("FLET_WEB_RENDERER", None)
    # Não remover XMB_DUAL aqui — dual mode precisa dele para UI transparente

    print("Game Hub XMB — nativo", flush=True)
    run = getattr(ft, "run", None) or getattr(ft, "app", None)
    if not callable(run):
        raise SystemExit("ft.run indisponível")

    def _wrapped(page: ft.Page):
        try:
            page.title = "PCS3"
            page.window.width = 1280
            page.window.height = 720
            page.window.maximized = True
            try:
                page.window.title_bar_hidden = True
            except Exception:
                pass
        except Exception:
            pass
        main(page)

    try:
        AppView = getattr(ft, "AppView", None)
        if AppView is not None and hasattr(AppView, "FLET_APP"):
            run(_wrapped, view=AppView.FLET_APP)
        else:
            run(_wrapped)
    except TypeError:
        run(_wrapped)


if __name__ == "__main__":
    import os
    import sys
    # Processos filhos no .exe
    if "--wave-bg" in sys.argv or os.environ.get("XMB_WAVE_ONLY") == "1":
        raise SystemExit(_run_wave_bg_only())
    if "--ui-server" in sys.argv or os.environ.get("XMB_UI_ONLY") == "1":
        raise SystemExit(_run_ui_server_only())

    # Esconde o Prompt de Comando preto (cmd.exe) se o hub foi aberto por aí
    try:
        _hide_console_window()
    except Exception:
        pass

    frozen = getattr(sys, "frozen", False)
    mode = (os.environ.get("XMB_MODE") or "").strip().lower()
    # .exe: UMA janela (compose = ondas + UI) por omissão
    if frozen and not mode:
        mode = "single"
    if "--native" in sys.argv:
        mode = "native"
    if "--dual" in sys.argv:
        mode = "dual"
    if "--single" in sys.argv:
        mode = "single"

    if mode in ("native", "flet"):
        os.environ.pop("XMB_DUAL", None)
        _run_native_window()
    elif mode in ("dual", "2"):
        _run_dual_window()
    elif mode in ("single", "shell"):
        _run_single_window()
    else:
        if frozen:
            _run_single_window()
        else:
            _run_single_window()
