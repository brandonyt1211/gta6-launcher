import gc
import os
import re
import sys
import json
import glob
import shutil
import tempfile
import queue
import threading
import subprocess
from urllib.parse import urljoin
from datetime import datetime
import requests
from PIL import Image, ImageDraw, ImageFont
from tkinter import filedialog, messagebox
import customtkinter as ctk

ctk.set_appearance_mode("dark")

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

APP_NAME = "Xbox PC · Lanzador"
CONFIG_FILE = os.path.join(BASE_DIR, "launcher_config.json")
META_FILE = os.path.join(BASE_DIR, "versions_meta.json")
EMULATORS_DIR = os.path.join(BASE_DIR, "emulators")
RUNTIME_DATA_DIR = os.path.join(BASE_DIR, "runtime_data")
PORTWATCH_URL = "https://portwatch-vi.xyz/"
# Fuente de datos real de la web (la misma que usa la página para dibujar el ranking).
PORTWATCH_DATA_URL = "https://portwatch-vi.xyz/data/tracker.json"
# PortWatch se actualiza cada ~3 h; el lanzador vuelve a consultar cada 30 min.
PORTWATCH_REFRESH_MS = 30 * 60 * 1000

# --- Modelo de puntuación de PortWatch (copia fiel de assets/js/scoring.js) ---
PW_MILESTONES = (
    ("groundwork", "Groundwork", 0),
    ("loads", "Exe runs", 10),
    ("boots", "First frame", 20),
    ("menu", "Main menu", 30),
    ("world", "In the world", 40),
    ("playable", "Playable", 50),
    ("complete", "Complete", 100),
)
PW_TICK = {k: at for k, _, at in PW_MILESTONES}
PW_LABEL = {k: label for k, label, _ in PW_MILESTONES}
PW_LADDER = ("loads", "boots", "menu", "world", "playable")
PW_TRACK_WEIGHTS = {"story": 0.35, "render": 0.25, "perf": 0.2, "stability": 0.2}
PW_GROUNDWORK_WEIGHTS = {"loader": 0.2, "shaders": 0.28, "graphics": 0.32, "proven": 0.2}
PW_STABILITY = {
    "unknown": 0.0, "constant": 0.0, "often": 0.25,
    "sometimes": 0.55, "rarely": 0.8, "stable": 1.0,
}


def _pw_clamp01(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    if f != f or f in (float("inf"), float("-inf")):
        return 0.0
    return min(1.0, max(0.0, f))


def _pw_ladder_value(v):
    if v is True:
        return 1.0
    if v is False or v is None:
        return 0.0
    return _pw_clamp01(v)


def pw_score_effort(effort):
    """Devuelve (score 0-100, etapa) exactamente como lo calcula portwatch-vi.xyz."""
    gw_raw = effort.get("groundwork") or {}
    gw = sum(w * _pw_clamp01(gw_raw.get(k)) for k, w in PW_GROUNDWORK_WEIGHTS.items()) if isinstance(gw_raw, dict) else 0.0
    gta = effort.get("gta") or {}
    score = PW_TICK["loads"] * gw
    reached = "groundwork"
    prev_tick = score

    for key in PW_LADDER:
        v = _pw_ladder_value(gta.get(key))
        if v >= 1:
            score = PW_TICK[key]
            prev_tick = score
            reached = key
            continue
        if v > 0:
            score = max(score, prev_tick + v * (PW_TICK[key] - prev_tick))
        break

    stab = gta.get("stability")
    if isinstance(stab, (int, float)) and not isinstance(stab, bool):
        stab_v = _pw_clamp01(stab)
    else:
        stab_v = PW_STABILITY.get(stab, 0.0)
    tracks = {
        "story": _pw_clamp01(gta.get("story")),
        "render": _pw_clamp01(gta.get("render")),
        "perf": _pw_clamp01((float(gta.get("fps") or 0) if isinstance(gta.get("fps"), (int, float)) else 0.0) / 30.0),
        "stability": stab_v,
    }
    quality = sum(PW_TRACK_WEIGHTS[k] * tracks[k] for k in PW_TRACK_WEIGHTS)
    if reached == "playable":
        score = PW_TICK["playable"] + quality * (PW_TICK["complete"] - PW_TICK["playable"])
        if quality >= 1:
            reached = "complete"

    manual = effort.get("manualScore")
    if isinstance(manual, (int, float)) and not isinstance(manual, bool):
        score = min(100.0, max(0.0, float(manual)))

    # Math.round(score * 10) / 10 de JS (redondeo hacia arriba en .5)
    import math
    return math.floor(score * 10 + 0.5) / 10, PW_LABEL[reached]

# Repos retirados: se limpian de la configuración y del caché al iniciar.
REMOVED_REPO_KEYS = ("leonida_gh", "leonida_nite")

# Claves que PortWatch puede usar para el % de avance (HTML, JSON o bundles JS).
PW_SCORE_KEYS = ("score", "progress", "pct", "percent", "percentage", "rating", "completion", "avance")
PW_SCORE_RE = re.compile(
    r'(?:["\']?(?:' + "|".join(PW_SCORE_KEYS) + r')["\']?\s*[:=]\s*["\']?(\d{1,3}(?:\.\d{1,2})?)(?!\d))'
    r'|(?<![\w.])(\d{1,3}(?:\.\d{1,2})?)\s*%',
    re.IGNORECASE,
)

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
HTML_TAG_RE = re.compile(r"<[^>]+>")

COLORS = {
    "bg_root": "#090a0f",
    "card_bg": "#11131d",
    "card_hover": "#161926",
    "card_border": "#1f2335",
    "card_border_glow": "#3b356b",
    "accent": "#8b5cf6",
    "accent_hover": "#7c3aed",
    "play_bg": "#10b981",
    "play_hover": "#059669",
    "play_text": "#04130d",
    "btn_secondary": "#181b28",
    "btn_secondary_hover": "#23283b",
    "danger_bg": "#2a1215",
    "danger_hover": "#3f181d",
    "danger_border": "#7f1d1d",
    "danger_text": "#f87171",
    "text_primary": "#f8fafc",
    "text_secondary": "#94a3b8",
    "text_muted": "#64748b",
    "console_bg": "#07080c",
}

DEFAULT_REPOS = {
    "victory_belobug_amd": {
        "title": "Victory Belobug AMD",
        "subtitle": "Fork de Victory optimizado para GPUs AMD (Belobug/VIctory-Belobug-AMD)",
        "url": "https://github.com/Belobug/VIctory-Belobug-AMD.git",
        "api_commits": "https://api.github.com/repos/Belobug/VIctory-Belobug-AMD/commits",
        "folder": os.path.join(EMULATORS_DIR, "victory-belobug-amd"),
        "exe_hints": ["victory", "belobug", "amd", "vict"],
        "has_safe_mode": True,
        "cli_mode": "victory_run",
        "pw_slug": "Belobug/VIctory-Belobug-AMD",
        "pw_aliases": ["effort-belobug", "belobug/victory-belobug-amd", "belobug"],
        "default_score": 91.3,
        "default_stage": "Playable",
        "builtin": True,
    },
    "victory_7900xtx": {
        "title": "Victory 7900XTX",
        "subtitle": "Fork de Victory por avatarmanz (avatarmanz/VIctory-7900XTX)",
        "url": "https://github.com/avatarmanz/VIctory-7900XTX.git",
        "api_commits": "https://api.github.com/repos/avatarmanz/VIctory-7900XTX/commits",
        "folder": os.path.join(EMULATORS_DIR, "victory-7900xtx"),
        "exe_hints": ["victory", "7900xtx", "vict"],
        "has_safe_mode": True,
        "cli_mode": "victory_run",
        "pw_slug": "avatarmanz/VIctory-7900XTX",
        "pw_aliases": ["effort-avatarmanz", "avatarmanz/victory-7900xtx", "avatarmanz"],
        "default_score": 83.1,
        "default_stage": "Playable",
        "builtin": True,
    },
    "dexnom": {
        "title": "DexNom",
        "subtitle": "Fork de Victory con ray-tracing, shaders y streaming (DexNom/VIctory)",
        "url": "https://github.com/DexNom/VIctory.git",
        "api_commits": "https://api.github.com/repos/DexNom/VIctory/commits",
        "folder": os.path.join(EMULATORS_DIR, "dexnom"),
        "exe_hints": ["victory-play", "dexnom", "victory", "vict"],
        "has_safe_mode": True,
        "cli_mode": "dexnom_play",
        "setup_script": "Setup.cmd",
        "pw_slug": "DexNom/VIctory",
        "pw_aliases": ["effort-dexnom", "dexnom/victory", "dexnom"],
        "default_score": 78.0,
        "default_stage": "Playable",
        "builtin": True,
    },
    "victory_fork": {
        "title": "Victory Fork",
        "subtitle": "Fork experimental con mejoras de GPU y pipeline (fxceless/victory-fork)",
        "url": "https://github.com/fxceless/victory-fork.git",
        "api_commits": "https://api.github.com/repos/fxceless/victory-fork/commits",
        "folder": os.path.join(EMULATORS_DIR, "victory-fork"),
        "exe_hints": ["victory", "fork", "vict"],
        "has_safe_mode": True,
        "cli_mode": "victory_run",
        "pw_slug": "fxceless/victory-fork",
        "pw_aliases": ["effort-hyphennn", "fxceless/victory-fork", "hyphennn"],
        "default_score": 59.8,
        "default_stage": "Playable",
        "builtin": True,
    },
    "victory": {
        "title": "Victory",
        "subtitle": "Emulador HLE de Xbox Series rama principal (Marvisak/VIctory)",
        "url": "https://github.com/Marvisak/VIctory.git",
        "api_commits": "https://api.github.com/repos/Marvisak/VIctory/commits",
        "folder": os.path.join(EMULATORS_DIR, "victory"),
        "exe_hints": ["victory", "vict"],
        "has_safe_mode": True,
        "cli_mode": "victory_run",
        "pw_slug": "Marvisak/VIctory",
        "pw_aliases": ["effort-victory", "marvisak/victory"],
        "default_score": 40.0,
        "default_stage": "In the world",
        "builtin": True,
    },
    "xcl": {
        "title": "xcl",
        "subtitle": "Capa de compatibilidad Xbox Series X|S → Windows (xcl-dev/xcl)",
        "url": "https://github.com/xcl-dev/xcl.git",
        "api_commits": "https://api.github.com/repos/xcl-dev/xcl/commits",
        "folder": os.path.join(EMULATORS_DIR, "xcl"),
        "exe_hints": ["xcl"],
        "has_safe_mode": False,
        "cli_mode": "dir",
        "pw_slug": "xcl-dev/xcl",
        "pw_aliases": ["effort-xcl", "xcl-dev/xcl"],
        "default_score": 35.0,
        "default_stage": "Main menu",
        "builtin": True,
    },
    "ztrx": {
        "title": "ztrx",
        "subtitle": "Proyecto Xbox Series de Zettrox (Zettrox/ztrx)",
        "url": "https://github.com/Zettrox/ztrx.git",
        "api_commits": "https://api.github.com/repos/Zettrox/ztrx/commits",
        "folder": os.path.join(EMULATORS_DIR, "ztrx"),
        "exe_hints": ["ztrx", "zettrox", "victory", "vict"],
        "has_safe_mode": True,
        "cli_mode": "victory_run",
        "pw_slug": "Zettrox/ztrx",
        "pw_aliases": ["effort-ztrx", "zettrox/ztrx", "ztrx"],
        "default_score": 10.0,
        "default_stage": "",
        "builtin": True,
    },
}


def load_font(size, bold=False):
    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf" if bold else r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arialbd.ttf" if bold else r"C:\Windows\Fonts\arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


BANNER_STOPS = ((236, 72, 153), (139, 92, 246), (59, 130, 246), (16, 185, 129))


def _lerp_color(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _gradient_at(t):
    """Color cíclico a lo largo de BANNER_STOPS (t en [0, 1), envuelve)."""
    t = t % 1.0
    n = len(BANNER_STOPS)
    pos = t * n
    i = int(pos)
    return _lerp_color(BANNER_STOPS[i % n], BANNER_STOPS[(i + 1) % n], pos - i)


def make_banner_frame(width, height, phase, scale=1.0):
    """Un fotograma del banner animado. phase en [0, 1): desplaza el degradado y los orbes."""
    import math

    W, H = int(width * scale), int(height * scale)
    s = scale
    base = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    draw = ImageDraw.Draw(base)
    # Degradado diagonal que se desliza con la fase
    for x in range(W):
        draw.line([(x, 0), (x, H)], fill=(*_gradient_at(x / W * 0.55 + phase), 255))

    # Orbes de luz flotantes (capa compuesta con alfa real)
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    ang = phase * 2 * math.pi
    orbs = (
        (0.80, 0.10, 125, 30, 1.0),
        (0.93, 0.85, 95, 24, -1.0),
        (0.45, 1.10, 80, 16, 1.0),
        (0.10, -0.20, 70, 14, -1.0),
    )
    for ox, oy, r, alpha, direction in orbs:
        cx = (ox + 0.035 * math.cos(ang * direction)) * W
        cy = (oy + 0.12 * math.sin(ang * direction)) * H
        rr = r * s
        gd.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=(255, 255, 255, alpha))
    # Recuadro del icono "play" con brillo pulsante (en la capa con alfa para que se mezcle)
    pulse = 0.5 + 0.5 * math.sin(ang * 2)
    bx0, by0, bx1, by1 = (width - 92) * s, 30 * s, (width - 24) * s, 98 * s
    gd.rounded_rectangle([bx0, by0, bx1, by1], radius=int(18 * s), fill=(255, 255, 255, int(45 + 35 * pulse)))
    # Oscurecido inferior para que el texto se lea bien
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(H):
        sd.line([(0, y), (W, y)], fill=(9, 10, 15, int(70 * (y / H) ** 1.6)))
    img = Image.alpha_composite(Image.alpha_composite(base, glow), shade)
    draw = ImageDraw.Draw(img)

    font_kicker = load_font(int(11 * s), bold=True)
    font_title = load_font(int(32 * s), bold=True)
    font_sub = load_font(int(14 * s), bold=False)
    draw.text((26 * s, 20 * s), "LANZADOR · PORTWATCH VI", font=font_kicker, fill=(255, 255, 255, 200))
    draw.text((25 * s, 36 * s), "Xbox en PC", font=font_title, fill=(255, 255, 255, 255))
    draw.text(
        (27 * s, 82 * s),
        "Emuladores ordenados en vivo por su % de avance real",
        font=font_sub,
        fill=(248, 250, 252, 230),
    )

    cx, cy = (bx0 + bx1) / 2 + 3 * s, (by0 + by1) / 2
    k = 15 * s
    draw.polygon([(cx - k * 0.7, cy - k), (cx + k, cy), (cx - k * 0.7, cy + k)], fill=(254, 240, 138, 255))
    return img


def make_banner_image(width=796, height=130, phase=0.0, scale=1.0):
    img = make_banner_frame(width, height, phase, scale)
    return ctk.CTkImage(light_image=img, dark_image=img, size=(width, height))


def score_palette(score, nuked=False):
    """(color de acento, fondo del chip, texto del chip) según el % de avance."""
    if nuked:
        return "#f87171", "#2a1215", "#fca5a5"
    if score >= 75:
        return "#22c55e", "#0f2e1c", "#4ade80"
    if score >= 50:
        return "#14b8a6", "#0d2a2a", "#5eead4"
    if score >= 30:
        return "#3b82f6", "#132036", "#93c5fd"
    return "#64748b", "#181b28", "#94a3b8"


RANK_MEDALS = {1: ("#fbbf24", "#2b2210"), 2: ("#e2e8f0", "#1f2330"), 3: ("#f59e0b", "#2a1a0e")}


def ease_out_cubic(t):
    return 1 - (1 - t) ** 3


def read_user_env_var(var_name):
    val = os.environ.get(var_name, "").strip()
    if val:
        return val
    if os.name == "nt":
        try:
            import winreg
            for hive, subkey in (
                (winreg.HKEY_CURRENT_USER, r"Environment"),
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            ):
                try:
                    with winreg.OpenKey(hive, subkey) as k:
                        reg_val, _ = winreg.QueryValueEx(k, var_name)
                        if reg_val and str(reg_val).strip():
                            return str(reg_val).strip()
                except Exception:
                    pass
        except Exception:
            pass
    return ""


def parse_github_url(raw_url):
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        return None
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]

    match = re.match(r"^https?://github\.com/([^/\s]+)/([^/\s?#]+)$", cleaned, re.IGNORECASE)
    if not match:
        return None

    owner, repo = match.group(1), match.group(2)
    safe_slug = re.sub(r"[^a-z0-9_]+", "_", f"{owner}_{repo}".lower()).strip("_")
    if not safe_slug:
        return None

    folder_name = re.sub(r"[^a-zA-Z0-9._-]+", "-", f"{owner}-{repo}").strip("-")
    return {
        "owner": owner,
        "repo": repo,
        "slug": f"{owner}/{repo}",
        "key": safe_slug,
        "title": repo,
        "subtitle": f"Repositorio GitHub ({owner}/{repo})",
        "url": f"https://github.com/{owner}/{repo}.git",
        "api_commits": f"https://api.github.com/repos/{owner}/{repo}/commits",
        "folder": os.path.join(EMULATORS_DIR, folder_name or safe_slug),
        "exe_hints": [repo.lower(), owner.lower(), "victory", "vict", "xcl", "leonida"],
        "has_safe_mode": True,
        "cli_mode": "victory_run",
        "pw_slug": f"{owner}/{repo}",
        "pw_aliases": [f"{owner}/{repo}".lower(), repo.lower(), owner.lower()],
        "default_score": 0.0,
        "default_stage": "",
        "builtin": False,
    }


class AddGithubRepoDialog(ctk.CTkToplevel):
    def __init__(self, parent, on_add):
        super().__init__(parent)
        self.title("Añadir repositorio desde GitHub")
        self.geometry("520x235")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["bg_root"])
        self.transient(parent)
        self.grab_set()

        self.on_add = on_add

        card = ctk.CTkFrame(
            self,
            fg_color=COLORS["card_bg"],
            corner_radius=14,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            card,
            text="Añadir proyecto desde URL de GitHub",
            font=("Segoe UI", 16, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(anchor="w", padx=16, pady=(14, 4))

        ctk.CTkLabel(
            card,
            text="Pega solo la URL del repositorio. Se descargará, configurará y compilará automáticamente:",
            font=("Segoe UI", 11),
            text_color=COLORS["text_secondary"],
        ).pack(anchor="w", padx=16, pady=(0, 10))

        self.url_entry = ctk.CTkEntry(
            card,
            height=38,
            font=("Consolas", 12),
            fg_color=COLORS["console_bg"],
            border_color="#2a3047",
            text_color=COLORS["text_primary"],
            placeholder_text="https://github.com/usuario/repositorio",
        )
        self.url_entry.pack(fill="x", padx=16, pady=(0, 16))
        self.url_entry.focus_set()

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))

        ctk.CTkButton(
            btn_row,
            text="Añadir y compilar",
            height=36,
            corner_radius=9,
            font=("Segoe UI", 12, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#ffffff",
            command=self._submit,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="Cancelar",
            width=90,
            height=36,
            corner_radius=9,
            font=("Segoe UI", 12),
            fg_color=COLORS["btn_secondary"],
            hover_color=COLORS["btn_secondary_hover"],
            text_color=COLORS["text_secondary"],
            command=self.destroy,
        ).pack(side="right")

        self.bind("<Return>", lambda _: self._submit())
        self.bind("<Escape>", lambda _: self.destroy())

    def _submit(self):
        raw = self.url_entry.get().strip()
        parsed = parse_github_url(raw)
        if not parsed:
            messagebox.showwarning(
                "URL no válida",
                "Ingresa una URL válida de GitHub, por ejemplo:\nhttps://github.com/autor/proyecto",
                parent=self,
            )
            return
        self.on_add(parsed)
        self.destroy()


class ConfirmDeleteDialog(ctk.CTkToplevel):
    def __init__(self, parent, title, folder_path, runtime_path, on_confirm):
        super().__init__(parent)
        self.title("Confirmar eliminación")
        self.geometry("510x265")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["bg_root"])
        self.transient(parent)
        self.grab_set()

        self.on_confirm = on_confirm
        self.confirm_var = ctk.BooleanVar(value=False)

        card = ctk.CTkFrame(
            self,
            fg_color=COLORS["card_bg"],
            corner_radius=14,
            border_width=1,
            border_color=COLORS["danger_border"],
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            card,
            text=f"¿Eliminar '{title}' y todos sus archivos?",
            font=("Segoe UI", 16, "bold"),
            text_color="#fca5a5",
        ).pack(anchor="w", padx=16, pady=(14, 6))

        ctk.CTkLabel(
            card,
            text=(
                "Esta acción eliminará permanentemente del disco:\n"
                f"• Repositorio y compilación: {folder_path}\n"
                f"• Datos/binarios en caché: {runtime_path}"
            ),
            font=("Segoe UI", 11),
            justify="left",
            text_color=COLORS["text_secondary"],
        ).pack(anchor="w", padx=16, pady=(0, 10))

        self.chk = ctk.CTkCheckBox(
            card,
            text="Estoy seguro de eliminar todos los archivos de este proyecto",
            variable=self.confirm_var,
            font=("Segoe UI", 12, "bold"),
            text_color=COLORS["text_primary"],
            fg_color="#dc2626",
            hover_color="#b91c1c",
            border_color="#7f1d1d",
            command=self._toggle_delete_btn,
        )
        self.chk.pack(anchor="w", padx=16, pady=(0, 12))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 12))

        self.btn_delete = ctk.CTkButton(
            btn_row,
            text="Eliminar todo",
            width=120,
            height=35,
            corner_radius=9,
            font=("Segoe UI", 12, "bold"),
            fg_color="#991b1b",
            hover_color="#dc2626",
            text_color="#ffffff",
            state="disabled",
            command=self._confirm,
        )
        self.btn_delete.pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="Cancelar",
            width=90,
            height=35,
            corner_radius=9,
            font=("Segoe UI", 12),
            fg_color=COLORS["btn_secondary"],
            hover_color=COLORS["btn_secondary_hover"],
            text_color=COLORS["text_secondary"],
            command=self.destroy,
        ).pack(side="right")

        self.bind("<Escape>", lambda _: self.destroy())

    def _toggle_delete_btn(self):
        self.btn_delete.configure(state="normal" if self.confirm_var.get() else "disabled")

    def _confirm(self):
        if not self.confirm_var.get():
            return
        self.on_confirm()
        self.destroy()


class ArgsEditorDialog(ctk.CTkToplevel):
    def __init__(self, parent, title, current_args, presets, on_save, on_inspect_help=None):
        super().__init__(parent)
        self.title(f"Argumentos · {title}")
        self.geometry("500x265")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["bg_root"])
        self.transient(parent)
        self.grab_set()

        self.on_save = on_save
        self.on_inspect_help = on_inspect_help

        card = ctk.CTkFrame(
            self,
            fg_color=COLORS["card_bg"],
            corner_radius=14,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            card,
            text=f"Argumentos CLI para {title}",
            font=("Segoe UI", 16, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(anchor="w", padx=16, pady=(14, 4))

        ctk.CTkLabel(
            card,
            text="Se pasan al ejecutable al iniciar (puedes combinar varios separados por espacio):",
            font=("Segoe UI", 11),
            text_color=COLORS["text_secondary"],
        ).pack(anchor="w", padx=16, pady=(0, 10))

        self.entry = ctk.CTkEntry(
            card,
            height=36,
            font=("Consolas", 12),
            fg_color=COLORS["console_bg"],
            border_color="#2a3047",
            text_color=COLORS["text_primary"],
            placeholder_text="Ej: --rt --warp",
        )
        self.entry.pack(fill="x", padx=16, pady=(0, 10))
        if current_args:
            self.entry.insert(0, current_args)
        self.entry.focus_set()

        presets_row = ctk.CTkFrame(card, fg_color="transparent")
        presets_row.pack(fill="x", padx=16, pady=(0, 14))

        for label, flag in presets:
            ctk.CTkButton(
                presets_row,
                text=label,
                height=26,
                width=76,
                corner_radius=7,
                font=("Segoe UI", 11),
                fg_color=COLORS["btn_secondary"],
                hover_color=COLORS["btn_secondary_hover"],
                text_color=COLORS["text_secondary"],
                command=lambda f=flag: self._toggle_flag(f),
            ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            presets_row,
            text="Limpiar",
            height=26,
            width=64,
            corner_radius=7,
            font=("Segoe UI", 11),
            fg_color="transparent",
            hover_color=COLORS["btn_secondary"],
            text_color="#f87171",
            command=lambda: self.entry.delete(0, "end"),
        ).pack(side="right")

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))

        if on_inspect_help:
            ctk.CTkButton(
                btn_row,
                text="Ver --help en consola",
                height=34,
                corner_radius=9,
                font=("Segoe UI", 12),
                fg_color=COLORS["btn_secondary"],
                hover_color=COLORS["btn_secondary_hover"],
                text_color=COLORS["text_secondary"],
                command=self._run_help,
            ).pack(side="left")

        ctk.CTkButton(
            btn_row,
            text="Guardar",
            width=96,
            height=34,
            corner_radius=9,
            font=("Segoe UI", 12, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#ffffff",
            command=self._save,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            btn_row,
            text="Cancelar",
            width=84,
            height=34,
            corner_radius=9,
            font=("Segoe UI", 12),
            fg_color=COLORS["btn_secondary"],
            hover_color=COLORS["btn_secondary_hover"],
            text_color=COLORS["text_secondary"],
            command=self.destroy,
        ).pack(side="right")

        self.bind("<Return>", lambda _: self._save())
        self.bind("<Escape>", lambda _: self.destroy())

    def _toggle_flag(self, flag):
        tokens = self.entry.get().strip().split()
        if flag in tokens:
            tokens = [t for t in tokens if t != flag]
        else:
            tokens.append(flag)
        self.entry.delete(0, "end")
        self.entry.insert(0, " ".join(tokens))

    def _run_help(self):
        if self.on_inspect_help:
            self.on_inspect_help()
        self.destroy()

    def _save(self):
        self.on_save(self.entry.get().strip())
        self.destroy()


class XboxPCLauncher(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("850x940")
        self.minsize(790, 770)
        self.configure(fg_color=COLORS["bg_root"])

        self.active_tasks = 0
        self.current_mode = "play"
        self.is_minimized_to_idle = False

        self._log_buffer = []
        self._flush_scheduled = False
        self._lock = threading.Lock()
        self._pw_sync_lock = threading.Lock()

        self.repos = {k: dict(v) for k, v in DEFAULT_REPOS.items()}
        self.config_data = self.load_config()
        self.versions_meta = self.load_versions_meta()
        self._load_custom_repos_into_state()
        self.ordered_keys = self.compute_sorted_emu_keys()

        self.build_layout()
        self.refresh_all_statuses()
        self.update_status_indicator()

        self.after(500, gc.collect)

        # Sincronizar ranking automáticamente desde PortWatch VI al iniciar
        threading.Thread(target=self.sync_portwatch_leaderboard, args=(False,), daemon=True).start()
        # ...y volver a sincronizar periódicamente mientras el lanzador esté abierto
        self._schedule_portwatch_refresh()

        if self.config_data.get("auto_update", False):
            threading.Thread(target=self.auto_check_and_update_all, daemon=True).start()

    def _load_custom_repos_into_state(self):
        custom_map = self.config_data.get("custom_repos", {})
        if not isinstance(custom_map, dict):
            return
        for key, item in custom_map.items():
            if not isinstance(item, dict) or not item.get("url"):
                continue
            parsed = parse_github_url(item["url"])
            base = parsed or {}
            folder = item.get("folder") or base.get("folder") or os.path.join(EMULATORS_DIR, key)
            self.repos[key] = {
                "title": item.get("title") or base.get("title") or key,
                "subtitle": item.get("subtitle") or base.get("subtitle") or item["url"],
                "url": item["url"],
                "api_commits": item.get("api_commits") or base.get("api_commits") or "",
                "folder": folder,
                "exe_hints": item.get("exe_hints") or base.get("exe_hints") or [key.lower()],
                "has_safe_mode": bool(item.get("has_safe_mode", True)),
                "cli_mode": item.get("cli_mode") or "victory_run",
                "pw_slug": item.get("pw_slug") or base.get("pw_slug") or "",
                "pw_aliases": item.get("pw_aliases") or base.get("pw_aliases") or [key.lower()],
                "default_score": float(item.get("default_score", 0.0)),
                "default_stage": item.get("default_stage", ""),
                "builtin": False,
            }
            self.config_data.setdefault(key, {"subcommand": "run", "args": "--execute"})

    def open_add_github_repo_dialog(self):
        def _on_add(repo_spec):
            key = repo_spec["key"]
            if key in self.repos:
                messagebox.showinfo("Ya existe", f"El repositorio '{repo_spec['title']}' ya está en la lista.")
                return

            self.repos[key] = repo_spec
            self.config_data.setdefault("custom_repos", {})[key] = {
                "title": repo_spec["title"],
                "subtitle": repo_spec["subtitle"],
                "url": repo_spec["url"],
                "api_commits": repo_spec["api_commits"],
                "folder": repo_spec["folder"],
                "exe_hints": repo_spec["exe_hints"],
                "has_safe_mode": repo_spec["has_safe_mode"],
                "cli_mode": repo_spec["cli_mode"],
                "pw_slug": repo_spec["pw_slug"],
                "pw_aliases": repo_spec["pw_aliases"],
                "default_score": repo_spec["default_score"],
                "default_stage": repo_spec["default_stage"],
            }
            self.config_data.setdefault(key, {"subcommand": "run", "args": "--execute"})
            self.save_config()

            self.ordered_keys = self.compute_sorted_emu_keys()
            self._rerender_current_view()
            self.write_log(key, f"Añadido {repo_spec['title']} ({repo_spec['url']}). Iniciando descarga, configuración y compilación...")
            self.show_toast(f"{repo_spec['title']} añadido · comprobando en PortWatch…", "info")

            def _setup_and_build():
                self.sync_portwatch_leaderboard(manual=False)
                self.check_and_update_one(key, force_build_if_missing=True)

            threading.Thread(target=_setup_and_build, daemon=True).start()

        AddGithubRepoDialog(self, _on_add)

    def _force_remove_dir(self, path):
        if not path or not os.path.exists(path):
            return

        def _on_rm_error(func, p, _exc_info):
            try:
                os.chmod(p, 0o777)
                func(p)
            except Exception:
                pass

        shutil.rmtree(path, onerror=_on_rm_error)

    def confirm_delete_repo(self, key):
        if key not in self.repos:
            return
        info = self.repos[key]
        folder_path = info.get("folder", "")
        runtime_path = os.path.join(RUNTIME_DATA_DIR, key)

        def _do_delete():
            threading.Thread(
                target=self._delete_repo_worker,
                args=(key, info["title"], folder_path, runtime_path),
                daemon=True,
            ).start()

        ConfirmDeleteDialog(self, info["title"], folder_path, runtime_path, _do_delete)

    def _delete_repo_worker(self, key, title, folder_path, runtime_path):
        self.set_task_delta(1)
        try:
            self.write_log("system", f"Eliminando todos los archivos de '{title}'...")
            self._force_remove_dir(folder_path)
            self._force_remove_dir(runtime_path)

            log_file = os.path.join(BASE_DIR, f"logs_{key}.txt")
            if os.path.exists(log_file):
                try:
                    os.remove(log_file)
                except Exception:
                    pass

            if key in self.repos:
                del self.repos[key]

            custom_map = self.config_data.get("custom_repos")
            if isinstance(custom_map, dict) and key in custom_map:
                del custom_map[key]
            if key in self.config_data:
                del self.config_data[key]
            safe_k = self.safe_key_for(key)
            if safe_k in self.config_data:
                del self.config_data[safe_k]
            self.save_config()

            if key in self.versions_meta:
                del self.versions_meta[key]
            for cache_name in ("_portwatch", "_portwatch_manual"):
                pw_cache = self.versions_meta.get(cache_name)
                if isinstance(pw_cache, dict) and key in pw_cache:
                    del pw_cache[key]
            self.save_versions_meta()

            self.ordered_keys = self.compute_sorted_emu_keys()
            self.write_log("system", f"'{title}' y todos sus archivos fueron eliminados.")
            self.show_toast(f"'{title}' eliminado", "warn")
            self.run_on_ui(self._rerender_current_view)
        except Exception as e:
            self.write_log("system", f"Error eliminando '{title}': {e}")
        finally:
            self.set_task_delta(-1)
            gc.collect()

    def get_portwatch_entry(self, key):
        manual = self.versions_meta.get("_portwatch_manual", {}).get(key)
        if isinstance(manual, dict) and manual.get("score") is not None:
            return float(manual["score"]), str(manual.get("stage", ""))
        pw_cache = self.versions_meta.get("_portwatch", {})
        cached = pw_cache.get(key, {})
        info = self.repos.get(key, {})
        score = cached.get("score")
        if score is None:
            score = info.get("default_score", 0.0)
        stage = cached.get("stage")
        if stage is None:
            stage = info.get("default_stage", "")
        return float(score), str(stage)

    def compute_sorted_emu_keys(self):
        keys = tuple(self.repos.keys())
        base_idx = {k: idx for idx, k in enumerate(keys)}
        return tuple(
            sorted(
                keys,
                key=lambda k: (-self.get_portwatch_entry(k)[0], base_idx[k]),
            )
        )

    def _normalize_stage(self, raw_text):
        low = raw_text.lower()
        mapping = (
            (("playable", "jugable"), "Playable"),
            (("in the world", "en el mundo"), "In the world"),
            (("main menu", "menú principal", "menu principal"), "Main menu"),
            (("first frame", "primer frame"), "First frame"),
            (("exe runs", "exe en marcha"), "Exe runs"),
            (("groundwork", "preparación", "preparacion"), "Groundwork"),
        )
        for tokens, canonical in mapping:
            if any(t in low for t in tokens):
                return canonical
        return ""

    def _collect_portwatch_corpus(self, html_text, headers):
        chunks = [html_text]
        fetched = set()
        site_host = PORTWATCH_URL.split("/")[2]

        def _fetch(url, timeout=10):
            full_url = urljoin(PORTWATCH_URL, url)
            if full_url in fetched or site_host not in full_url:
                return
            fetched.add(full_url)
            try:
                resp = requests.get(full_url, timeout=timeout, headers=headers)
                if resp.status_code == 200 and resp.text:
                    chunks.append(resp.text)
            except Exception:
                pass

        # 1. Bundles de la SPA (scripts y modulepreload de Vite / Next / Astro)
        srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html_text, re.IGNORECASE)
        srcs += re.findall(r'<link[^>]+rel=["\']modulepreload["\'][^>]+href=["\']([^"\']+)["\']', html_text, re.IGNORECASE)
        srcs += re.findall(r'<link[^>]+href=["\']([^"\']+\.js)["\'][^>]+rel=["\']modulepreload["\']', html_text, re.IGNORECASE)
        for src in srcs[:12]:
            _fetch(src)

        # 2. Rutas JSON / API embebidas en el código (relativas o absolutas al mismo sitio)
        combined = "\n".join(chunks)
        api_paths = re.findall(
            r'["\'`]((?:https?://[^"\'`\s]+)?/(?:api|data)/[^"\'`\s]*|(?:https?://[^"\'`\s]+)?/[\w./-]+\.json)["\'`]',
            combined,
        )
        for path in list(dict.fromkeys(api_paths))[:10]:
            _fetch(path, timeout=8)

        return "\n".join(chunks)

    def _aliases_for(self, key):
        info = self.repos.get(key, {})
        aliases = []
        candidates = [info.get("pw_slug", ""), *info.get("pw_aliases", [])]
        url = info.get("url", "")
        m = re.search(r"github\.com/([^/\s]+/[^/\s]+?)(?:\.git)?$", url, re.IGNORECASE)
        if m:
            candidates.append(m.group(1))
        for a in candidates:
            a = (a or "").strip().lower()
            if len(a) >= 3 and a not in aliases:
                aliases.append(a)
        # Más específicos primero (owner/repo antes que el nombre suelto)
        aliases.sort(key=lambda a: ("/" not in a, -len(a)))
        return aliases

    @staticmethod
    def _alias_positions(lower_text, alias):
        positions = []
        start = 0
        while True:
            pos = lower_text.find(alias, start)
            if pos == -1:
                break
            start = pos + 1
            before = lower_text[pos - 1] if pos > 0 else " "
            after_i = pos + len(alias)
            after = lower_text[after_i] if after_i < len(lower_text) else " "
            # Coincidencia completa: evita que "victory" coincida dentro de "victory-nvidia"
            # o de "dexnom/victory"
            if before.isalnum() or before in "-_/" or after.isalnum() or after in "-_":
                continue
            positions.append(pos)
        return positions

    def _parse_portwatch_corpus(self, corpus_text):
        results = {}
        clean_text = HTML_TAG_RE.sub(" ", corpus_text)
        lower_text = clean_text.lower()

        # Todas las posiciones donde aparece un % o un campo de puntaje
        score_hits = []
        for m in PW_SCORE_RE.finditer(clean_text):
            raw = m.group(1) or m.group(2)
            try:
                val = float(raw)
            except (TypeError, ValueError):
                continue
            if 0.5 <= val <= 100.0:
                score_hits.append((m.start(), val))
        if not score_hits:
            return results

        # Posiciones de todos los alias de todos los repos (para no robar el % del vecino)
        alias_pos = {}
        all_alias_starts = []
        for key in self.repos:
            positions = []
            for alias in self._aliases_for(key):
                positions.extend(self._alias_positions(lower_text, alias))
            alias_pos[key] = sorted(set(positions))
            all_alias_starts.extend((p, key) for p in alias_pos[key])
        all_alias_starts.sort()

        import bisect
        hit_positions = [h[0] for h in score_hits]
        alias_only = [p for p, _ in all_alias_starts]

        for key, positions in alias_pos.items():
            best = None  # (distancia, valor, pos_alias)
            for pos in positions:
                # Límite: el siguiente alias de OTRO repo después de éste
                nxt = bisect.bisect_right(alias_only, pos)
                limit = pos + 900
                while nxt < len(all_alias_starts):
                    p2, k2 = all_alias_starts[nxt]
                    if k2 != key and p2 > pos:
                        limit = min(limit, p2)
                        break
                    nxt += 1
                # Límite hacia atrás: alias previo de OTRO repo
                prv = bisect.bisect_left(alias_only, pos) - 1
                back_limit = max(0, pos - 250)
                while prv >= 0:
                    p0, k0 = all_alias_starts[prv]
                    if k0 != key:
                        back_limit = max(back_limit, p0 + 1)
                        break
                    prv -= 1

                i = bisect.bisect_left(hit_positions, pos)
                if i < len(score_hits) and score_hits[i][0] < limit:
                    d = score_hits[i][0] - pos
                    if best is None or d < best[0]:
                        best = (d, score_hits[i][1], pos, score_hits[i][0])
                if i - 1 >= 0 and score_hits[i - 1][0] >= back_limit:
                    # Penaliza un poco los valores anteriores al nombre
                    d = (pos - score_hits[i - 1][0]) * 2
                    if best is None or d < best[0]:
                        best = (d, score_hits[i - 1][1], pos, score_hits[i - 1][0])

            if best is not None:
                _, val, pos, hit_pos = best
                # La etapa se busca solo entre el nombre y el % (más un margen corto)
                snippet = clean_text[min(pos, hit_pos): max(pos, hit_pos) + 120]
                results[key] = {
                    "score": round(val, 1),
                    "stage": self._normalize_stage(snippet) or self.repos[key].get("default_stage", ""),
                }

        return results

    def _repo_slugs_for(self, key):
        """owner/repo (en minúsculas) con los que se identifica un repo del lanzador."""
        info = self.repos.get(key, {})
        slugs = set()
        if info.get("pw_slug") and "/" in info["pw_slug"]:
            slugs.add(info["pw_slug"].strip().lower())
        m = re.search(r"github\.com/([^/\s]+/[^/\s]+?)(?:\.git)?/?$", info.get("url", ""), re.IGNORECASE)
        if m:
            slugs.add(m.group(1).lower())
        return slugs

    def _effort_ids_for(self, key):
        """IDs de esfuerzo de PortWatch declarados en los alias ('effort-dexnom' -> 'dexnom')."""
        info = self.repos.get(key, {})
        return {
            a.strip().lower()[len("effort-"):]
            for a in info.get("pw_aliases", [])
            if isinstance(a, str) and a.strip().lower().startswith("effort-")
        }

    def _match_tracker_data(self, data):
        """Cruza tracker.json con todos los repos del lanzador (incluidos los añadidos por URL)."""
        efforts = [e for e in data.get("efforts", []) if isinstance(e, dict)]
        by_slug, by_id = {}, {}
        for e in efforts:
            if e.get("id"):
                by_id[str(e["id"]).lower()] = e
            repos = []
            if isinstance(e.get("repo"), str):
                repos.append(e["repo"])
            if isinstance(e.get("related"), list):
                repos.extend(r for r in e["related"] if isinstance(r, str))
            for r in repos:
                # La entrada que tiene el repo como principal gana sobre la que solo lo cita en "related"
                slug = r.strip().lower()
                if slug and (slug not in by_slug or (e.get("repo") or "").lower() == slug):
                    by_slug[slug] = e

        candidates = {
            str(c.get("repo", "")).lower(): c
            for c in data.get("candidates", []) if isinstance(c, dict) and c.get("repo")
        }
        ignored = {
            str(c.get("repo", "")).lower(): c
            for c in data.get("ignored", []) if isinstance(c, dict) and c.get("repo")
        }

        results, not_listed = {}, []
        for key in self.repos:
            slugs = self._repo_slugs_for(key)
            effort = next((by_slug[s] for s in slugs if s in by_slug), None)
            if effort is None:
                effort = next((by_id[i] for i in self._effort_ids_for(key) if i in by_id), None)

            if effort is not None:
                score, stage = pw_score_effort(effort)
                nuked = effort.get("nuked")
                if nuked:
                    stage = f"{stage} · retirado" if stage else "retirado"
                elif effort.get("tier") == "watchlist":
                    stage = f"{stage} · vigilado" if stage else "vigilado"
                results[key] = {
                    "score": score,
                    "stage": stage,
                    "pw_id": effort.get("id", ""),
                    "pw_name": effort.get("name", ""),
                    "nuked": bool(nuked),
                }
                continue

            cand = next((candidates[s] for s in slugs if s in candidates), None)
            ign = next((ignored[s] for s in slugs if s in ignored), None)
            if cand is not None:
                stage = "En revisión (PortWatch)"
            elif ign is not None:
                stage = "Ignorado por PortWatch"
            else:
                stage = "No listado en PortWatch"
                not_listed.append(key)
            results[key] = {"score": 0.0, "stage": stage, "pw_id": "", "pw_name": "", "nuked": False}
        return results, not_listed

    def _fetch_tracker_json(self, headers):
        r = requests.get(
            PORTWATCH_DATA_URL,
            timeout=15,
            headers={**headers, "Accept": "application/json", "Cache-Control": "no-cache"},
            params={"_": int(datetime.now().timestamp())},  # evita cachés intermedias
        )
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} en tracker.json")
        data = r.json()
        if not isinstance(data, dict) or not isinstance(data.get("efforts"), list):
            raise RuntimeError("tracker.json sin lista de esfuerzos")
        return data

    def _schedule_portwatch_refresh(self):
        def _tick():
            threading.Thread(target=self.sync_portwatch_leaderboard, args=(False,), daemon=True).start()
            self._schedule_portwatch_refresh()
        try:
            self.after(PORTWATCH_REFRESH_MS, _tick)
        except Exception:
            pass

    def sync_portwatch_leaderboard(self, manual=False):
        # Evita dos consultas a la vez (inicio + repo nuevo + botón + temporizador)
        with self._pw_sync_lock:
            self._sync_portwatch_locked(manual)

    def _sync_portwatch_locked(self, manual=False):
        if manual:
            self.write_log("system", "Consultando ranking en vivo desde PortWatch VI (portwatch-vi.xyz)...")
        try:
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) XboxPCLauncher/1.0"}
            pw_cache = self.versions_meta.setdefault("_portwatch", {})
            changed = False
            source = "tracker.json"
            parsed, not_listed = {}, []
            site_updated = ""

            try:
                data = self._fetch_tracker_json(headers)
                parsed, not_listed = self._match_tracker_data(data)
                site_updated = str(data.get("updated", ""))
            except Exception as json_err:
                # Plan B: rascar el HTML / bundles de la web
                source = "HTML"
                if manual:
                    self.write_log("system", f"No se pudo leer tracker.json ({json_err}); probando con el HTML...")
                r = requests.get(PORTWATCH_URL, timeout=12, headers=headers)
                if r.status_code != 200:
                    if manual:
                        self.write_log("system", f"PortWatch VI respondió con HTTP {r.status_code}.")
                    return
                corpus = self._collect_portwatch_corpus(r.text, headers)
                parsed = self._parse_portwatch_corpus(corpus)
                not_listed = [k for k in self.repos if k not in parsed]

            for k, entry in parsed.items():
                if pw_cache.get(k) != entry:
                    pw_cache[k] = entry
                    changed = True
            # Limpia del caché los repos que ya no están en el lanzador
            for stale in [k for k in pw_cache if k not in self.repos]:
                del pw_cache[stale]
                changed = True

            manual_map = self.versions_meta.get("_portwatch_manual", {})
            if not parsed and manual:
                self.write_log("system", "PortWatch VI no devolvió datos; se mantiene el último ranking conocido.")
            elif manual or (not_listed and changed):
                missing = [self.repos[k]["title"] for k in not_listed if k not in manual_map]
                if missing:
                    self.write_log(
                        "system",
                        "No aparece en PortWatch: " + ", ".join(missing)
                        + ". Haz clic en su % para fijarlo a mano.",
                    )

            if changed or manual:
                for k in self.repos:
                    if k in parsed and k not in manual_map:
                        sc, st = self.get_portwatch_entry(k)
                        self.write_log("system", f"  PortWatch · {self.repos[k]['title']}: {sc:.1f}%" + (f" ({st})" if st else ""))

            self.versions_meta["_portwatch_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            if site_updated:
                self.versions_meta["_portwatch_site_updated"] = site_updated
            self.versions_meta["_portwatch_source"] = source
            self.save_versions_meta()

            new_order = self.compute_sorted_emu_keys()
            order_changed = new_order != self.ordered_keys
            self.ordered_keys = new_order

            if self.ordered_keys:
                top_k = self.ordered_keys[0]
                top_score, top_stage = self.get_portwatch_entry(top_k)
                stage_txt = f" ({top_stage})" if top_stage else ""
                self.write_log(
                    "system",
                    f"Ranking actualizado · Líder: {self.repos[top_k]['title']} con {top_score:.1f}%{stage_txt}.",
                )

            if order_changed or changed or manual:
                self.run_on_ui(self._rerender_current_view)
            else:
                self.run_on_ui(self.update_stats_strip)
            if self.ordered_keys and (changed or manual):
                top_k = self.ordered_keys[0]
                self.show_toast(
                    f"PortWatch actualizado · Líder {self.repos[top_k]['title']} "
                    f"({self.get_portwatch_entry(top_k)[0]:.1f}%)",
                    "ok",
                )
        except Exception as e:
            if manual:
                self.write_log("system", f"Error consultando PortWatch VI: {e}")
                self.show_toast("No se pudo conectar con PortWatch", "error")

    def _rerender_current_view(self):
        if self.current_mode == "play":
            self.render_play_tab()
        else:
            self.render_install_tab()

    def load_config(self):
        default = {
            "game_dir": "",
            "auto_update": False,
            "hide_on_play": True,
            "custom_repos": {},
            "safe_mode_victory_7900xtx": False,
            "safe_mode_dexnom": False,
            "safe_mode_victory": False,
            "safe_mode_victory_fork": False,
            "safe_mode_victory_belobug_amd": False,
            "safe_mode_ztrx": False,
            "victory_7900xtx": {"subcommand": "run", "args": "--execute"},
            "xcl": {"subcommand": "run", "args": ""},
            "dexnom": {"subcommand": "", "args": ""},
            "victory": {"subcommand": "run", "args": "--execute"},
            "victory_fork": {"subcommand": "run", "args": "--execute"},
            "victory_belobug_amd": {"subcommand": "run", "args": "--execute"},
            "ztrx": {"subcommand": "run", "args": "--execute"},
        }
        migrated = False
        file_existed = os.path.exists(CONFIG_FILE)
        if file_existed:
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for k, v in default.items():
                        if isinstance(v, dict) and isinstance(data.get(k), dict):
                            v.update(data[k])
                        elif k in data:
                            default[k] = data[k]
                        else:
                            migrated = True
                    if isinstance(data.get("custom_repos"), dict):
                        default["custom_repos"] = data["custom_repos"]
                        for ck in data["custom_repos"]:
                            if isinstance(data.get(ck), dict):
                                default[ck] = data[ck]
            except Exception:
                pass

        for vkey in ("victory_7900xtx", "victory", "victory_fork", "victory_belobug_amd", "ztrx"):
            if vkey in default and isinstance(default[vkey], dict):
                if not default[vkey].get("subcommand"):
                    default[vkey]["subcommand"] = "run"
                    migrated = True
                if "--execute" not in default[vkey].get("args", ""):
                    cur_args = default[vkey].get("args", "").strip()
                    default[vkey]["args"] = f"{cur_args} --execute".strip()
                    migrated = True

        if "dexnom" in default and isinstance(default["dexnom"], dict):
            if default["dexnom"].get("subcommand") == "run":
                default["dexnom"]["subcommand"] = ""
                migrated = True
            clean_dex_args = default["dexnom"].get("args", "").replace("--execute", "").strip()
            if clean_dex_args != default["dexnom"].get("args", ""):
                default["dexnom"]["args"] = clean_dex_args
                migrated = True

        # Limpieza de entradas obsoletas (Leonida fue retirado del lanzador)
        for obsolete in REMOVED_REPO_KEYS:
            for ok in (obsolete, f"safe_mode_{obsolete}"):
                if ok in default:
                    del default[ok]
                    migrated = True
            if isinstance(default.get("custom_repos"), dict) and obsolete in default["custom_repos"]:
                del default["custom_repos"][obsolete]
                migrated = True

        if migrated or not file_existed:
            try:
                with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                    json.dump(default, f, indent=4, ensure_ascii=False)
            except Exception:
                pass

        return default

    def save_config(self):
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(self.config_data, f, indent=4, ensure_ascii=False)

    def load_versions_meta(self):
        data = {}
        if os.path.exists(META_FILE):
            try:
                with open(META_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        for obsolete in REMOVED_REPO_KEYS:
            data.pop(obsolete, None)
            for cache_name in ("_portwatch", "_portwatch_manual"):
                if isinstance(data.get(cache_name), dict):
                    data[cache_name].pop(obsolete, None)
        return data

    def save_versions_meta(self):
        with open(META_FILE, "w", encoding="utf-8") as f:
            json.dump(self.versions_meta, f, indent=4, ensure_ascii=False)

    def set_task_delta(self, delta):
        self.active_tasks = max(0, self.active_tasks + delta)
        self.run_on_ui(self.update_status_indicator)

    def update_status_indicator(self):
        if not hasattr(self, "status_dot") or not self.status_dot.winfo_exists():
            return
        if self.active_tasks > 0:
            self.status_state_lbl.configure(
                text=f"Trabajando · {self.active_tasks} tarea(s)", text_color="#c084fc"
            )
            if not self._activity_running:
                self._activity_running = True
                self.activity_bar.pack(fill="x", padx=14, pady=(0, 6), before=self.console_box_holder)
                self.activity_bar.start()
                self._pulse_status_dot()
        else:
            self._activity_running = False
            self.status_dot.configure(text_color="#22c55e")
            self.status_state_lbl.configure(text="En reposo", text_color=COLORS["text_muted"])
            try:
                self.activity_bar.stop()
                self.activity_bar.pack_forget()
            except Exception:
                pass

    def _pulse_status_dot(self, step=0):
        if not self._activity_running or not self.status_dot.winfo_exists():
            return
        shades = ("#a855f7", "#b57bf8", "#c4a1fa", "#b57bf8")
        self.status_dot.configure(text_color=shades[step % len(shades)])
        self.after(180, lambda: self._pulse_status_dot(step + 1))

    # ---------- Animaciones y elementos dinámicos ----------

    def _start_banner_animation(self):
        """Pre-calcula los fotogramas del banner en segundo plano y los va ciclando."""
        scale = 1.0
        try:
            scale = max(1.0, min(2.0, float(self._get_window_scaling())))
        except Exception:
            pass
        n_frames = 18

        def _build():
            frames = []
            for i in range(n_frames):
                try:
                    frames.append(make_banner_frame(796, 130, i / n_frames, scale))
                except Exception:
                    return
            self._banner_frames_raw = frames
            self.run_on_ui(self._banner_frames_ready)

        threading.Thread(target=_build, daemon=True).start()

    def run_on_ui(self, fn):
        """Encola una función para ejecutarla en el hilo de Tk (seguro desde cualquier hilo)."""
        self._ui_queue.put(fn)

    def _drain_ui_queue(self):
        try:
            while True:
                fn = self._ui_queue.get_nowait()
                try:
                    fn()
                except Exception:
                    pass
        except queue.Empty:
            pass
        self.after(60, self._drain_ui_queue)

    def _banner_frames_ready(self):
        self._banner_frames = [
            ctk.CTkImage(light_image=f, dark_image=f, size=(796, 130)) for f in self._banner_frames_raw
        ]
        self._banner_frames_raw = None
        self._banner_idx = 0
        self._tick_banner()

    def _tick_banner(self):
        if not self.banner_label.winfo_exists():
            return
        # Pausa la animación con el lanzador oculto o minimizado (0% CPU mientras juegas)
        if not self.is_minimized_to_idle and self.state() != "iconic":
            self._banner_idx = (self._banner_idx + 1) % len(self._banner_frames)
            self.banner_label.configure(image=self._banner_frames[self._banner_idx])
        self.after(110, self._tick_banner)

    def show_toast(self, text, kind="info", duration=3200):
        """Notificación que entra deslizándose desde arriba a la derecha. Seguro llamarla desde hilos."""
        if threading.current_thread() is not threading.main_thread():
            self.run_on_ui(lambda: self.show_toast(text, kind, duration))
            return
        accent = {"info": COLORS["accent"], "ok": "#22c55e", "warn": "#f59e0b", "error": "#ef4444"}.get(kind, COLORS["accent"])
        icon = {"info": "ℹ", "ok": "✓", "warn": "!", "error": "✕"}.get(kind, "ℹ")
        slot = len([t for t in self._toasts if t.winfo_exists()])
        toast = ctk.CTkFrame(self, fg_color="#151826", corner_radius=12, border_width=1, border_color=accent)
        ctk.CTkLabel(
            toast, text=icon, width=24, height=24, corner_radius=12,
            fg_color=accent, text_color="#0b0c12", font=("Segoe UI", 12, "bold"),
        ).pack(side="left", padx=(12, 8), pady=10)
        ctk.CTkLabel(
            toast, text=text, font=("Segoe UI", 12, "bold"), text_color=COLORS["text_primary"],
            wraplength=300, justify="left",
        ).pack(side="left", padx=(0, 14), pady=10)
        self._toasts.append(toast)
        target_y = 16 + slot * 58

        def _slide(frame_i, start, end, on_done=None, frames=12):
            if not toast.winfo_exists():
                return
            t = ease_out_cubic(frame_i / frames)
            toast.place(relx=1.0, x=-22, y=int(start + (end - start) * t), anchor="ne")
            if frame_i < frames:
                self.after(16, lambda: _slide(frame_i + 1, start, end, on_done, frames))
            elif on_done:
                on_done()

        def _dismiss():
            _slide(0, target_y, -80, on_done=lambda: (toast.destroy(), self._toasts.remove(toast) if toast in self._toasts else None))

        _slide(0, -80, target_y, on_done=lambda: self.after(duration, _dismiss))
        toast.lift()

    def _animate_card_fill(self, bar, label, score, delay_ms, nuked=False):
        """Rellena la barra de progreso y cuenta el % hacia arriba con easing."""
        frames = 26

        def _step(i):
            if not bar.winfo_exists():
                return
            t = ease_out_cubic(i / frames)
            bar.set(max(0.0, min(1.0, score / 100.0 * t)))
            if label is not None and label.winfo_exists():
                label.configure(text=f"{score * t:.1f}%")
            if i < frames:
                self.after(16, lambda: _step(i + 1))

        bar.set(0)
        self.after(delay_ms, lambda: _step(1))

    def _relative_time(self, stamp):
        try:
            then = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
        except Exception:
            return "nunca"
        mins = int((datetime.now() - then).total_seconds() // 60)
        if mins < 1:
            return "ahora mismo"
        if mins < 60:
            return f"hace {mins} min"
        if mins < 60 * 24:
            return f"hace {mins // 60} h"
        return f"hace {mins // (60 * 24)} d"

    def update_stats_strip(self, statuses=None):
        if not hasattr(self, "stat_tiles") or not self.stat_tiles["leader"][0].winfo_exists():
            return
        if self.ordered_keys:
            top = self.ordered_keys[0]
            sc, _ = self.get_portwatch_entry(top)
            self.stat_tiles["leader"][0].configure(text=f"{sc:.1f}%")
            self.stat_tiles["leader"][1].configure(text=self.repos[top]["title"])
        if statuses is not None:
            total = len(self.repos)
            ready = sum(1 for k in self.repos if statuses.get(k))
            self.stat_tiles["ready"][0].configure(text=f"{ready}/{total}")
            self.stat_tiles["ready"][1].configure(text="emuladores compilados")
        stamp = self.versions_meta.get("_portwatch_updated", "")
        self.stat_tiles["sync"][0].configure(text=self._relative_time(stamp))
        src = self.versions_meta.get("_portwatch_source", "")
        self.stat_tiles["sync"][1].configure(text=f"última sync PortWatch{' · ' + src if src else ''}")

    def _tick_stats(self):
        try:
            self.update_stats_strip()
        except Exception:
            pass
        self.after(30_000, self._tick_stats)

    def toggle_console(self):
        self._console_open = not self._console_open
        if self._console_open:
            self.console_box_holder.pack(fill="x", padx=14, pady=(0, 10))
            self.console_toggle_btn.configure(text="▾")
        else:
            self.console_box_holder.pack_forget()
            self.console_toggle_btn.configure(text="▸")
        self.config_data["console_open"] = self._console_open
        self.save_config()

    def write_log(self, channel, text):
        clean_text = ANSI_ESCAPE_RE.sub("", text)
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {clean_text}\n"
        try:
            with open(os.path.join(BASE_DIR, f"logs_{channel}.txt"), "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

        if self.is_minimized_to_idle:
            return

        with self._lock:
            self._log_buffer.append((channel, stamp, clean_text))
            if not self._flush_scheduled:
                self._flush_scheduled = True
                self.after(250, self._flush_log_buffer)

    def _flush_log_buffer(self):
        with self._lock:
            entries = list(self._log_buffer)
            self._log_buffer.clear()
            self._flush_scheduled = False

        if not entries or not hasattr(self, "console_box") or not self.console_box.winfo_exists():
            return

        self.console_box.configure(state="normal")
        tb = self.console_box._textbox
        for channel, stamp, text in entries:
            low = text.lower()
            body_tag = ()
            if "error" in low or "falló" in low or "fallo" in low:
                body_tag = ("err",)
            elif "listo" in low or "completad" in low or "actualizado" in low:
                body_tag = ("ok",)
            tb.insert("end", f"{stamp} ", ("stamp",))
            chan_name = "SISTEMA" if channel == "system" else self.repos.get(channel, {}).get("title", channel)
            tb.insert("end", f"[{chan_name}] ", ("chan_system" if channel == "system" else "chan_repo",))
            tb.insert("end", f"{text}\n", body_tag)
        line_count = int(self.console_box.index("end-1c").split(".")[0])
        if line_count > 300:
            self.console_box.delete("1.0", f"{line_count - 300}.0")
        self.console_box.see("end")
        self.console_box.configure(state="disabled")

    def clear_console(self):
        if hasattr(self, "console_box") and self.console_box.winfo_exists():
            self.console_box.configure(state="normal")
            self.console_box.delete("1.0", "end")
            self.console_box.configure(state="disabled")
        gc.collect()

    def build_layout(self):
        self._ui_queue = queue.Queue()
        self._drain_ui_queue()
        self._toasts = []
        self._activity_running = False
        self._console_open = bool(self.config_data.get("console_open", True))

        banner_container = ctk.CTkFrame(self, fg_color="transparent", corner_radius=20)
        banner_container.pack(fill="x", padx=22, pady=(18, 10))

        self.banner_img = make_banner_image(796, 130)
        self.banner_label = ctk.CTkLabel(banner_container, image=self.banner_img, text="", corner_radius=18)
        self.banner_label.pack(fill="both", expand=True)
        self._start_banner_animation()

        # Franja de estadísticas en vivo
        stats = ctk.CTkFrame(self, fg_color="transparent")
        stats.pack(fill="x", padx=22, pady=(0, 10))
        stats.grid_columnconfigure((0, 1, 2), weight=1, uniform="stat")
        self.stat_tiles = {}
        for col, (key, title, accent) in enumerate((
            ("leader", "LÍDER", "#fbbf24"),
            ("ready", "LISTOS", "#22c55e"),
            ("sync", "PORTWATCH", COLORS["accent"]),
        )):
            tile = ctk.CTkFrame(stats, fg_color=COLORS["card_bg"], corner_radius=14,
                                border_width=1, border_color=COLORS["card_border"])
            tile.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 5, 0 if col == 2 else 5))
            self.bind_card_hover(tile)
            top = ctk.CTkFrame(tile, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(10, 0))
            ctk.CTkFrame(top, width=8, height=8, corner_radius=4, fg_color=accent).pack(side="left", padx=(0, 6))
            ctk.CTkLabel(top, text=title, font=("Segoe UI", 10, "bold"), text_color=COLORS["text_muted"]).pack(side="left")
            value = ctk.CTkLabel(tile, text="—", font=("Segoe UI", 20, "bold"), text_color=COLORS["text_primary"])
            value.pack(anchor="w", padx=14)
            sub = ctk.CTkLabel(tile, text="", font=("Segoe UI", 11), text_color=COLORS["text_secondary"])
            sub.pack(anchor="w", padx=14, pady=(0, 10))
            self.stat_tiles[key] = (value, sub)
        self.after(30_000, self._tick_stats)

        mode_bar = ctk.CTkFrame(
            self,
            fg_color=COLORS["card_bg"],
            corner_radius=14,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        mode_bar.pack(fill="x", padx=22, pady=(0, 14))
        mode_bar.grid_columnconfigure((0, 1), weight=1)

        self.btn_tab_play = ctk.CTkButton(
            mode_bar,
            text="▶  Jugar",
            height=42,
            corner_radius=10,
            font=("Segoe UI", 14, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#ffffff",
            command=lambda: self.switch_mode("play"),
        )
        self.btn_tab_play.grid(row=0, column=0, padx=6, pady=6, sticky="ew")

        self.btn_tab_install = ctk.CTkButton(
            mode_bar,
            text="⚙  Instalar",
            height=42,
            corner_radius=10,
            font=("Segoe UI", 14, "bold"),
            fg_color="transparent",
            hover_color=COLORS["card_hover"],
            text_color=COLORS["text_secondary"],
            command=lambda: self.switch_mode("install"),
        )
        self.btn_tab_install.grid(row=0, column=1, padx=6, pady=6, sticky="ew")

        self.main_scroll = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color="#23283d",
            scrollbar_button_hover_color="#384061",
        )
        self.main_scroll.pack(fill="both", expand=True, padx=22, pady=(0, 10))

        console_card = ctk.CTkFrame(
            self,
            fg_color=COLORS["card_bg"],
            corner_radius=14,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        console_card.pack(fill="x", padx=22, pady=(0, 18))

        console_top = ctk.CTkFrame(console_card, fg_color="transparent")
        console_top.pack(fill="x", padx=14, pady=(8, 4))

        self.console_toggle_btn = ctk.CTkButton(
            console_top,
            text="▾" if self._console_open else "▸",
            width=24,
            height=22,
            corner_radius=6,
            font=("Segoe UI", 12, "bold"),
            fg_color="transparent",
            hover_color=COLORS["btn_secondary_hover"],
            text_color=COLORS["text_secondary"],
            command=self.toggle_console,
        )
        self.console_toggle_btn.pack(side="left", padx=(0, 4))

        self.status_dot = ctk.CTkLabel(console_top, text="●", font=("Segoe UI", 13, "bold"), text_color="#22c55e")
        self.status_dot.pack(side="left", padx=(0, 6))

        ctk.CTkLabel(console_top, text="Registro en vivo", font=("Segoe UI", 12, "bold"), text_color=COLORS["text_secondary"]).pack(side="left")

        self.status_state_lbl = ctk.CTkLabel(console_top, text="En reposo", font=("Segoe UI", 11), text_color=COLORS["text_muted"])
        self.status_state_lbl.pack(side="left", padx=(10, 0))

        ctk.CTkButton(
            console_top,
            text="Limpiar",
            width=64,
            height=22,
            corner_radius=6,
            font=("Segoe UI", 11),
            fg_color=COLORS["btn_secondary"],
            hover_color=COLORS["btn_secondary_hover"],
            text_color=COLORS["text_secondary"],
            command=self.clear_console,
        ).pack(side="right", padx=(10, 0))

        self.hide_switch = ctk.CTkSwitch(
            console_top,
            text="Ocultar al jugar",
            font=("Segoe UI", 11),
            progress_color="#10b981",
            command=self.toggle_hide_on_play,
        )
        if self.config_data.get("hide_on_play", True):
            self.hide_switch.select()
        self.hide_switch.pack(side="right", padx=(10, 0))

        self.auto_switch = ctk.CTkSwitch(
            console_top,
            text="Auto-actualizar",
            font=("Segoe UI", 11),
            progress_color=COLORS["accent"],
            command=self.toggle_auto_update,
        )
        if self.config_data.get("auto_update", False):
            self.auto_switch.select()
        self.auto_switch.pack(side="right")

        # Barra "trabajando" que solo aparece mientras hay tareas en curso
        self.activity_bar = ctk.CTkProgressBar(
            console_card, mode="indeterminate", height=3, corner_radius=2,
            progress_color=COLORS["accent"], fg_color="#141724",
        )

        self.console_box_holder = ctk.CTkFrame(console_card, fg_color="transparent")
        if self._console_open:
            self.console_box_holder.pack(fill="x", padx=14, pady=(0, 10))
        self.console_box = ctk.CTkTextbox(
            self.console_box_holder,
            height=105,
            font=("Consolas", 11),
            fg_color=COLORS["console_bg"],
            text_color="#cbd5e1",
            border_width=1,
            border_color="#171a26",
        )
        self.console_box.pack(fill="x")
        self.console_box.configure(state="disabled")
        # Colores por canal en el registro
        try:
            tb = self.console_box._textbox
            tb.tag_configure("chan_system", foreground="#a78bfa")
            tb.tag_configure("chan_repo", foreground="#38bdf8")
            tb.tag_configure("stamp", foreground="#475569")
            tb.tag_configure("err", foreground="#f87171")
            tb.tag_configure("ok", foreground="#4ade80")
        except Exception:
            pass

        self.switch_mode("play")

    def toggle_auto_update(self):
        self.config_data["auto_update"] = bool(self.auto_switch.get())
        self.save_config()

    def toggle_hide_on_play(self):
        self.config_data["hide_on_play"] = bool(self.hide_switch.get())
        self.save_config()

    def switch_mode(self, mode):
        self.current_mode = mode
        if mode == "play":
            self.btn_tab_play.configure(fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"], text_color="#ffffff")
            self.btn_tab_install.configure(fg_color="transparent", hover_color=COLORS["card_hover"], text_color=COLORS["text_secondary"])
            self.render_play_tab()
        else:
            self.btn_tab_install.configure(fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"], text_color="#ffffff")
            self.btn_tab_play.configure(fg_color="transparent", hover_color=COLORS["card_hover"], text_color=COLORS["text_secondary"])
            self.render_install_tab()

    def clear_scroll(self):
        for w in self.main_scroll.winfo_children():
            w.destroy()

    def bind_card_hover(self, card):
        def _on_enter(_):
            if card.winfo_exists():
                card.configure(border_color=COLORS["card_border_glow"], fg_color=COLORS["card_hover"])

        def _on_leave(_):
            if card.winfo_exists():
                card.configure(border_color=COLORS["card_border"], fg_color=COLORS["card_bg"])

        card.bind("<Enter>", _on_enter)
        card.bind("<Leave>", _on_leave)

    def render_play_tab(self):
        self.clear_scroll()
        self.emu_widgets = {}

        game_bar = ctk.CTkFrame(
            self.main_scroll,
            fg_color=COLORS["card_bg"],
            corner_radius=16,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        game_bar.pack(fill="x", pady=(0, 14))
        self.bind_card_hover(game_bar)

        ctk.CTkLabel(game_bar, text="CARPETA DEL JUEGO", font=("Segoe UI", 11, "bold"), text_color=COLORS["text_muted"]).pack(
            side="left", padx=(16, 10), pady=16
        )

        has_game = bool(self.config_data.get("game_dir")) and os.path.exists(self.config_data.get("game_dir", ""))
        self.game_status_lbl = ctk.CTkLabel(
            game_bar,
            text="● Juego encontrado" if has_game else "● Carpeta no seleccionada",
            font=("Segoe UI", 13, "bold"),
            text_color="#22c55e" if has_game else "#f59e0b",
        )
        self.game_status_lbl.pack(side="left", pady=16)

        ctk.CTkButton(
            game_bar,
            text="Cambiar",
            width=82,
            height=30,
            corner_radius=8,
            fg_color=COLORS["btn_secondary"],
            hover_color=COLORS["btn_secondary_hover"],
            text_color="#e2e8f0",
            command=self.select_game_folder,
        ).pack(side="right", padx=(4, 14), pady=14)

        ctk.CTkButton(
            game_bar,
            text="Mostrar ▾",
            width=82,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=COLORS["btn_secondary"],
            text_color=COLORS["text_secondary"],
            command=self.open_game_folder,
        ).pack(side="right", padx=4, pady=14)

        ctk.CTkButton(
            game_bar,
            text="+ Añadir repo",
            width=108,
            height=30,
            corner_radius=8,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#ffffff",
            command=self.open_add_github_repo_dialog,
        ).pack(side="right", padx=4, pady=14)

        ctk.CTkButton(
            game_bar,
            text="⟳ Sync PortWatch",
            width=126,
            height=30,
            corner_radius=8,
            fg_color="#1d1b36",
            hover_color="#2a264f",
            border_width=1,
            border_color="#3b356b",
            text_color="#c4b5fd",
            command=lambda: threading.Thread(target=self.sync_portwatch_leaderboard, args=(True,), daemon=True).start(),
        ).pack(side="right", padx=4, pady=14)

        rank_head = ctk.CTkFrame(self.main_scroll, fg_color="transparent")
        rank_head.pack(fill="x", pady=(2, 8))
        ctk.CTkLabel(
            rank_head, text="RANKING EN VIVO", font=("Segoe UI", 11, "bold"), text_color=COLORS["text_muted"]
        ).pack(side="left", padx=(4, 8))
        site_upd = self.versions_meta.get("_portwatch_site_updated", "")
        if site_upd:
            try:
                site_dt = datetime.fromisoformat(site_upd.replace("Z", "+00:00")).astimezone()
                site_txt = f"datos de PortWatch del {site_dt.strftime('%d/%m %H:%M')}"
            except Exception:
                site_txt = ""
            if site_txt:
                ctk.CTkLabel(rank_head, text=site_txt, font=("Segoe UI", 11), text_color=COLORS["text_muted"]).pack(side="left")
        ctk.CTkLabel(
            rank_head, text=f"{len(self.ordered_keys)} proyectos", font=("Segoe UI", 11), text_color=COLORS["text_muted"]
        ).pack(side="right", padx=4)

        for rank_idx, key in enumerate(self.ordered_keys, start=1):
            self.build_emulator_card(key, rank_idx)

        tools_head = ctk.CTkFrame(self.main_scroll, fg_color="transparent")
        tools_head.pack(fill="x", pady=(6, 8))
        ctk.CTkLabel(
            tools_head, text="REGISTROS Y CARPETAS", font=("Segoe UI", 11, "bold"), text_color=COLORS["text_muted"]
        ).pack(side="left", padx=4)

        bottom_bar = ctk.CTkFrame(
            self.main_scroll,
            fg_color=COLORS["card_bg"],
            corner_radius=16,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        bottom_bar.pack(fill="x", pady=(0, 8))
        bottom_bar.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="logbtn")

        # Un botón de log por cada repo del lanzador (incluidos los añadidos por URL)
        logs_buttons = [("📄 Último run.log", self.open_latest_dexnom_run_log)]
        for k in self.ordered_keys:
            title = self.repos[k]["title"]
            short = title if len(title) <= 16 else title[:15] + "…"
            logs_buttons.append((f"Log {short}", lambda key_ref=k: self.open_log_file(key_ref)))
        logs_buttons += [
            ("Log sistema", lambda: self.open_log_file("system")),
            ("📁 Caché", lambda: self.open_folder(RUNTIME_DATA_DIR)),
            ("📁 Emuladores", lambda: self.open_folder(EMULATORS_DIR)),
        ]
        last_row = (len(logs_buttons) - 1) // 4
        for idx, (label, cmd) in enumerate(logs_buttons):
            r = idx // 4
            c = idx % 4
            ctk.CTkButton(
                bottom_bar,
                text=label,
                height=34,
                corner_radius=10,
                font=("Segoe UI", 11),
                fg_color=COLORS["btn_secondary"],
                hover_color=COLORS["btn_secondary_hover"],
                text_color=COLORS["text_secondary"],
                command=cmd,
            ).grid(row=r, column=c, padx=6, pady=(10 if r == 0 else 4, 10 if r == last_row else 4), sticky="ew")

        self.refresh_all_statuses()

    def build_emulator_card(self, key, rank_idx=1):
        repo_info = self.repos[key]
        score, stage = self.get_portwatch_entry(key)

        card = ctk.CTkFrame(
            self.main_scroll,
            fg_color=COLORS["card_bg"],
            corner_radius=18,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        card.pack(fill="x", pady=(0, 14))

        pw_entry = self.versions_meta.get("_portwatch", {}).get(key, {})
        nuked = bool(pw_entry.get("nuked"))
        is_manual = key in self.versions_meta.get("_portwatch_manual", {})
        accent, chip_bg, chip_fg = score_palette(score, nuked)

        # Franja de color a la izquierda según el % de avance
        ctk.CTkFrame(card, width=5, corner_radius=3, fg_color=accent).pack(side="left", fill="y", padx=(8, 0), pady=16)
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(side="left", fill="both", expand=True)

        def _hover_in(_e=None):
            if card.winfo_exists():
                card.configure(border_color=accent, fg_color=COLORS["card_hover"])

        def _hover_out(_e=None):
            if card.winfo_exists():
                card.configure(border_color=COLORS["card_border"], fg_color=COLORS["card_bg"])

        card.bind("<Enter>", _hover_in)
        card.bind("<Leave>", _hover_out)

        header_row = ctk.CTkFrame(body, fg_color="transparent")
        header_row.pack(fill="x", padx=(14, 18), pady=(14, 0))

        medal_fg, medal_bg = RANK_MEDALS.get(rank_idx, (COLORS["text_secondary"], COLORS["btn_secondary"]))
        ctk.CTkLabel(
            header_row,
            text=("🏆 " if rank_idx == 1 else "") + f"#{rank_idx}",
            height=26,
            corner_radius=8,
            padx=8,
            font=("Segoe UI", 12, "bold"),
            fg_color=medal_bg,
            text_color=medal_fg,
        ).pack(side="left", padx=(0, 10))

        ctk.CTkLabel(
            header_row,
            text=repo_info["title"],
            font=("Segoe UI", 20, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(side="left")

        chip_txt = stage or "Sin datos"
        if is_manual:
            chip_txt += " · manual"
        ctk.CTkLabel(
            header_row,
            text=chip_txt,
            height=22,
            corner_radius=11,
            padx=10,
            font=("Segoe UI", 10, "bold"),
            fg_color=chip_bg,
            text_color=chip_fg,
        ).pack(side="left", padx=(10, 0), pady=(3, 0))

        del_btn = ctk.CTkButton(
            header_row,
            text="✕",
            width=28,
            height=26,
            corner_radius=7,
            font=("Segoe UI", 12, "bold"),
            fg_color="transparent",
            hover_color=COLORS["danger_hover"],
            border_width=1,
            border_color=COLORS["danger_border"],
            text_color=COLORS["danger_text"],
            command=lambda k=key: self.confirm_delete_repo(k),
        )
        del_btn.pack(side="right", padx=(6, 0))

        args_btn = ctk.CTkButton(
            header_row,
            text="⚙ Args",
            width=64,
            height=26,
            corner_radius=7,
            font=("Segoe UI", 11, "bold"),
            fg_color=COLORS["btn_secondary"],
            hover_color=COLORS["btn_secondary_hover"],
            text_color=COLORS["text_secondary"],
            command=lambda k=key: self.edit_emu_args(k),
        )
        args_btn.pack(side="right", padx=(6, 0))

        subtitle_txt = repo_info.get("subtitle", "")
        if subtitle_txt:
            ctk.CTkLabel(
                body,
                text=subtitle_txt,
                font=("Segoe UI", 11),
                text_color=COLORS["text_muted"],
            ).pack(anchor="w", padx=(14, 18), pady=(2, 0))

        # Barra de avance PortWatch con % que cuenta hacia arriba (clic = fijar a mano)
        prog_row = ctk.CTkFrame(body, fg_color="transparent")
        prog_row.pack(fill="x", padx=(14, 18), pady=(8, 2))
        pct_lbl = ctk.CTkLabel(
            prog_row,
            text="0.0%",
            width=64,
            anchor="e",
            font=("Segoe UI", 16, "bold"),
            text_color=accent,
            cursor="hand2",
        )
        pct_lbl.pack(side="right", padx=(10, 0))
        pct_lbl.bind("<Button-1>", lambda _e, k=key: self.edit_manual_score(k))
        prog = ctk.CTkProgressBar(prog_row, height=8, corner_radius=4, progress_color=accent, fg_color="#1a1e2c")
        prog.pack(side="left", fill="x", expand=True)
        self._animate_card_fill(prog, pct_lbl, score, delay_ms=60 * min(rank_idx, 10), nuked=nuked)

        cur_args = self.config_data.get(key, {}).get("args", "").strip()
        ver_text = self.versions_meta.get(key, {}).get("label", "Sin instalar")
        if cur_args:
            ver_text = f"{ver_text} · args: {cur_args}"
        ver_lbl = ctk.CTkLabel(body, text=ver_text, font=("Segoe UI", 11), text_color=COLORS["text_secondary"])
        ver_lbl.pack(anchor="w", padx=(14, 18), pady=(0, 10))

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", padx=(14, 18), pady=(0, 12))
        row.grid_columnconfigure(0, weight=3)
        row.grid_columnconfigure(1, weight=1)

        play_btn = ctk.CTkButton(
            row,
            text=f"▶  Jugar con {repo_info['title']}",
            height=46,
            corner_radius=12,
            font=("Segoe UI", 15, "bold"),
            fg_color=COLORS["play_bg"],
            hover_color=COLORS["play_hover"],
            text_color=COLORS["play_text"],
            command=lambda k=key: self.launch_emulator(k),
        )
        play_btn.grid(row=0, column=0, padx=(0, 10), sticky="ew")

        upd_btn = ctk.CTkButton(
            row,
            text="⟳  Actualizar",
            height=46,
            corner_radius=12,
            font=("Segoe UI", 13, "bold"),
            fg_color=COLORS["btn_secondary"],
            hover_color=COLORS["btn_secondary_hover"],
            border_width=1,
            border_color="#2a3047",
            text_color="#e2e8f0",
            command=lambda k=key: threading.Thread(target=self.check_and_update_one, args=(k, True), daemon=True).start(),
        )
        upd_btn.grid(row=0, column=1, sticky="ew")

        safe_btn = None
        if repo_info.get("has_safe_mode"):
            safe_btn = ctk.CTkButton(
                body,
                text="Modo seguro · más lento, no cuelga la placa",
                height=34,
                corner_radius=10,
                font=("Segoe UI", 12),
                fg_color="#151824",
                hover_color="#212638",
                text_color=COLORS["text_secondary"],
                command=lambda k=key: self.toggle_safe_mode(k),
            )
            safe_btn.pack(fill="x", padx=(14, 18), pady=(0, 14))
            self.update_safe_button_style(key, safe_btn)
        else:
            ctk.CTkFrame(body, height=4, fg_color="transparent").pack()

        self.emu_widgets[key] = {
            "ver_lbl": ver_lbl, "play_btn": play_btn, "upd_btn": upd_btn,
            "safe_btn": safe_btn, "progress": prog, "pct_lbl": pct_lbl,
        }

    def edit_manual_score(self, key):
        if key not in self.repos:
            return
        cur, _ = self.get_portwatch_entry(key)
        dlg = ctk.CTkInputDialog(
            title="Fijar % de PortWatch",
            text=(
                f"% de avance para {self.repos[key]['title']} (actual: {cur:.1f}%).\n"
                "Déjalo vacío para volver al valor automático de PortWatch."
            ),
        )
        raw = dlg.get_input()
        if raw is None:
            return
        manual_map = self.versions_meta.setdefault("_portwatch_manual", {})
        raw = raw.strip().replace("%", "").replace(",", ".")
        if not raw:
            manual_map.pop(key, None)
            self.write_log("system", f"{self.repos[key]['title']}: vuelve al % automático de PortWatch.")
        else:
            try:
                val = max(0.0, min(100.0, float(raw)))
            except ValueError:
                messagebox.showerror("Valor inválido", "Escribe un número entre 0 y 100.")
                return
            manual_map[key] = {"score": round(val, 1), "stage": self.get_portwatch_entry(key)[1]}
            self.write_log("system", f"{self.repos[key]['title']}: % fijado manualmente en {val:.1f}%.")
        self.save_versions_meta()
        self.ordered_keys = self.compute_sorted_emu_keys()
        self._rerender_current_view()

    def edit_emu_args(self, key):
        entry = self.config_data.setdefault(key, {"subcommand": "", "args": ""})
        current = entry.get("args", "")
        cli_mode = self.repos[key].get("cli_mode", "")

        if cli_mode == "dexnom_play":
            presets = [("--rt", "--rt"), ("--warp", "--warp"), ("--help", "--help")]
        elif cli_mode == "leonida":
            presets = [("--dry-run", "--dry-run"), ("--init", "--init"), ("--help", "--help")]
        else:
            presets = [("--execute", "--execute"), ("--safe-mode", "--safe-mode"), ("--help", "--help")]

        def _on_save(new_val):
            entry["args"] = new_val
            self.save_config()
            self.write_log(key, f"Argumentos guardados: '{entry['args']}'")
            self.refresh_all_statuses()

        def _on_help():
            exe_path = self.find_exe(key)
            if exe_path:
                threading.Thread(target=self.dump_cli_help, args=(key, exe_path), daemon=True).start()
            else:
                self.write_log(key, "Aún no está compilado para consultar --help.")

        ArgsEditorDialog(self, self.repos[key]["title"], current, presets, _on_save, on_inspect_help=_on_help)

    def safe_key_for(self, key):
        return f"safe_mode_{key}"

    def toggle_safe_mode(self, key):
        skey = self.safe_key_for(key)
        current = self.config_data.get(skey, False)
        self.config_data[skey] = not current
        self.save_config()
        btn = self.emu_widgets.get(key, {}).get("safe_btn")
        if btn and btn.winfo_exists():
            self.update_safe_button_style(key, btn)

    def update_safe_button_style(self, key, btn):
        active = self.config_data.get(self.safe_key_for(key), False)
        if active:
            btn.configure(
                text="✓ Modo seguro ACTIVADO · más lento, no cuelga la placa",
                fg_color="#291f14",
                hover_color="#362819",
                border_width=1,
                border_color="#f59e0b",
                text_color="#fbbf24",
            )
        else:
            btn.configure(
                text="Modo seguro · más lento, no cuelga la placa",
                fg_color="#151824",
                hover_color="#212638",
                border_width=0,
                text_color=COLORS["text_secondary"],
            )

    def render_install_tab(self):
        self.clear_scroll()
        self.install_rows = {}

        top_add_bar = ctk.CTkFrame(
            self.main_scroll,
            fg_color=COLORS["card_bg"],
            corner_radius=14,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        top_add_bar.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            top_add_bar,
            text="Añadir nuevo repositorio de GitHub (clona, configura y compila)",
            font=("Segoe UI", 12, "bold"),
            text_color=COLORS["text_secondary"],
        ).pack(side="left", padx=16, pady=12)

        ctk.CTkButton(
            top_add_bar,
            text="+ Añadir por URL",
            height=32,
            corner_radius=8,
            font=("Segoe UI", 12, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#ffffff",
            command=self.open_add_github_repo_dialog,
        ).pack(side="right", padx=16, pady=10)

        card = ctk.CTkFrame(
            self.main_scroll,
            fg_color=COLORS["card_bg"],
            corner_radius=18,
            border_width=1,
            border_color=COLORS["card_border"],
        )
        card.pack(fill="x", pady=(0, 14))

        steps = [
            ("git", "Git", "Para bajar el código de los proyectos", self.install_git),
            ("rust", "Rust", "El lenguaje con el que están hechos (cargo / rustup)", self.install_rust),
            ("msvc", "Compilador de C++ y Windows SDK", "Visual Studio Build Tools · tarda unos minutos", self.install_vs_build_tools),
            ("dxc", "DirectX Shader Compiler (dxc / dxil.dll)", "Validador DXIL requerido por DexNom y shaders de Xbox", self.install_dxc),
        ]

        for rank_idx, k in enumerate(self.ordered_keys, start=1):
            score, stage = self.get_portwatch_entry(k)
            stage_part = f" · {stage}" if stage else ""
            ver_part = self.versions_meta.get(k, {}).get("label", "No descargado")
            steps.append(
                (
                    k,
                    f"#{rank_idx} · {self.repos[k]['title']} ({score:.1f}%{stage_part})",
                    ver_part,
                    lambda key_ref=k: threading.Thread(
                        target=self.check_and_update_one, args=(key_ref, True), daemon=True
                    ).start(),
                )
            )

        steps.append(
            ("game_dir", "Carpeta del juego", self.config_data.get("game_dir") or "Selecciona la carpeta del juego extraído", self.select_game_folder)
        )

        def _section_of(k):
            if k in ("git", "rust", "msvc", "dxc"):
                return "REQUISITOS DEL SISTEMA"
            if k == "game_dir":
                return "JUEGO"
            return "EMULADORES · ORDEN PORTWATCH"

        prev_section = None
        for idx, (step_key, title, desc, action_fn) in enumerate(steps):
            section = _section_of(step_key)
            if section != prev_section:
                ctk.CTkLabel(
                    card, text=section, font=("Segoe UI", 10, "bold"), text_color=COLORS["accent"],
                ).pack(anchor="w", padx=18, pady=(16 if idx == 0 else 18, 0))
                prev_section = section
            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=18, pady=(14 if idx == 0 else 8, 14 if idx == len(steps) - 1 else 8))

            check_badge = ctk.CTkLabel(
                row,
                text="✓",
                width=26,
                height=26,
                corner_radius=13,
                font=("Segoe UI", 13, "bold"),
                fg_color="#14532d",
                text_color="#4ade80",
            )
            check_badge.pack(side="left", padx=(0, 12))

            info_box = ctk.CTkFrame(row, fg_color="transparent")
            info_box.pack(side="left", fill="x", expand=True)

            ctk.CTkLabel(info_box, text=title, font=("Segoe UI", 16, "bold"), text_color=COLORS["text_primary"]).pack(anchor="w")
            sub_lbl = ctk.CTkLabel(info_box, text=desc, font=("Segoe UI", 12), text_color=COLORS["text_secondary"])
            sub_lbl.pack(anchor="w")

            if step_key in self.ordered_keys:
                ctk.CTkButton(
                    row,
                    text="Eliminar",
                    width=82,
                    height=34,
                    corner_radius=9,
                    font=("Segoe UI", 12, "bold"),
                    fg_color=COLORS["danger_bg"],
                    hover_color=COLORS["danger_hover"],
                    border_width=1,
                    border_color=COLORS["danger_border"],
                    text_color=COLORS["danger_text"],
                    command=lambda key_ref=step_key: self.confirm_delete_repo(key_ref),
                ).pack(side="right", padx=(6, 0))

            act_btn = ctk.CTkButton(
                row,
                text="Instalar",
                width=105,
                height=34,
                corner_radius=9,
                font=("Segoe UI", 12, "bold"),
                fg_color=COLORS["btn_secondary"],
                hover_color=COLORS["btn_secondary_hover"],
                border_width=1,
                border_color="#2b3044",
                text_color="#e2e8f0",
                command=action_fn,
            )
            act_btn.pack(side="right", padx=(10, 0))

            self.install_rows[step_key] = {"badge": check_badge, "sub": sub_lbl, "btn": act_btn}

            if idx < len(steps) - 1:
                ctk.CTkFrame(card, height=1, fg_color="#1c2030").pack(fill="x", padx=18)

        self.all_installed_btn = ctk.CTkButton(
            self.main_scroll,
            text="Todo instalado",
            height=44,
            corner_radius=12,
            font=("Segoe UI", 14, "bold"),
            fg_color=COLORS["card_bg"],
            hover_color="#16241d",
            border_width=1,
            border_color="#1f3b2b",
            text_color="#22c55e",
            command=self.refresh_all_statuses,
        )
        self.all_installed_btn.pack(fill="x", pady=(2, 10))

        self.refresh_all_statuses()

    def _has_dxc_dxil(self):
        if shutil.which("dxc"):
            return True
        kits_bin = r"C:\Program Files (x86)\Windows Kits\10\bin"
        if os.path.isdir(kits_bin):
            for entry in sorted(os.listdir(kits_bin), reverse=True):
                x64_dir = os.path.join(kits_bin, entry, "x64")
                if os.path.exists(os.path.join(x64_dir, "dxc.exe")) and os.path.exists(os.path.join(x64_dir, "dxil.dll")):
                    return True
        for repo_key in ("victory_7900xtx", "dexnom", "victory", "victory_belobug_amd"):
            repo_info = self.repos.get(repo_key)
            if not repo_info:
                continue
            repo_dir = repo_info["folder"]
            if os.path.isdir(repo_dir):
                for root, _, files in os.walk(repo_dir):
                    lower_files = {f.lower() for f in files}
                    if "dxil.dll" in lower_files or "dxcompiler.dll" in lower_files:
                        return True
        return False

    def _detect_win_sdk_x64_bin(self):
        kits_bin = r"C:\Program Files (x86)\Windows Kits\10\bin"
        if os.path.isdir(kits_bin):
            for entry in sorted(os.listdir(kits_bin), reverse=True):
                x64_dir = os.path.join(kits_bin, entry, "x64")
                if os.path.exists(os.path.join(x64_dir, "dxc.exe")):
                    return x64_dir
        return ""

    def _has_dotnet8_sdk(self):
        dotnet_bin = shutil.which("dotnet") or r"C:\Program Files\dotnet\dotnet.exe"
        if not dotnet_bin or not os.path.exists(dotnet_bin):
            return False
        try:
            out = subprocess.check_output(
                [dotnet_bin, "--list-sdks"],
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            return any(line.strip().startswith("8.") for line in out.splitlines())
        except Exception:
            return False

    def _detect_vulkan_sdk_dir(self):
        env_sdk = read_user_env_var("VULKAN_SDK")
        if env_sdk and os.path.isdir(env_sdk):
            return env_sdk
        base_vk = r"C:\VulkanSDK"
        if os.path.isdir(base_vk):
            versions = sorted(
                [os.path.join(base_vk, d) for d in os.listdir(base_vk) if os.path.isdir(os.path.join(base_vk, d))],
                reverse=True,
            )
            for vdir in versions:
                if os.path.exists(os.path.join(vdir, "Bin", "spirv-as.exe")):
                    return vdir
        return ""

    def _has_vulkan_sdk(self):
        if self._detect_vulkan_sdk_dir():
            return True
        return shutil.which("spirv-as") is not None and shutil.which("spirv-val") is not None

    def _detect_llvm_mc_cmd(self):
        llvm_mc_env = read_user_env_var("LLVM_MC")
        if llvm_mc_env:
            first_tok = llvm_mc_env.strip('"').split()[0]
            if os.path.exists(first_tok) or shutil.which(first_tok):
                return llvm_mc_env
        for repo_key, repo_info in self.repos.items():
            if repo_info.get("cli_mode") != "leonida":
                continue
            repo_dir = repo_info["folder"]
            if os.path.isdir(repo_dir):
                for root, _, files in os.walk(repo_dir):
                    for f in files:
                        if f.lower() == "llvm-mc.exe":
                            return os.path.join(root, f)
        return ""

    def _has_llvm_mc(self):
        if self._detect_llvm_mc_cmd():
            return True
        sys_llvm = shutil.which("llvm-mc")
        if sys_llvm:
            try:
                out = subprocess.check_output(
                    [sys_llvm, "--version"],
                    text=True,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                if "amdgpu" in out.lower():
                    return True
            except Exception:
                pass
        return False

    def _build_runtime_env(self):
        env = os.environ.copy()
        cargo_bin_dir = os.path.expanduser(r"~\.cargo\bin")
        path_parts = [env.get("PATH", "")]
        if os.path.isdir(cargo_bin_dir) and cargo_bin_dir not in env.get("PATH", ""):
            path_parts.insert(0, cargo_bin_dir)

        sdk_x64 = self._detect_win_sdk_x64_bin()
        if sdk_x64 and sdk_x64 not in env.get("PATH", ""):
            path_parts.insert(0, sdk_x64)

        vk_dir = self._detect_vulkan_sdk_dir()
        if vk_dir:
            env["VULKAN_SDK"] = vk_dir
            vk_bin = os.path.join(vk_dir, "Bin")
            if os.path.isdir(vk_bin) and vk_bin not in env.get("PATH", ""):
                path_parts.insert(0, vk_bin)

        llvm_mc = self._detect_llvm_mc_cmd()
        if llvm_mc:
            env["LLVM_MC"] = llvm_mc
            if os.path.isfile(llvm_mc):
                llvm_bin = os.path.dirname(llvm_mc)
                if llvm_bin not in env.get("PATH", ""):
                    path_parts.insert(0, llvm_bin)

        env["PATH"] = ";".join([p for p in path_parts if p])
        return env

    def check_tool_installed(self, tool_key):
        if tool_key == "git":
            return shutil.which("git") is not None
        if tool_key == "rust":
            return shutil.which("cargo") is not None or os.path.exists(os.path.expanduser(r"~\.cargo\bin\cargo.exe"))
        if tool_key == "msvc":
            vswhere = r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe"
            if os.path.exists(vswhere):
                try:
                    out = subprocess.check_output(
                        [vswhere, "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Workload.VCTools", "-property", "installationPath"],
                        text=True,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    ).strip()
                    if out:
                        return True
                except Exception:
                    pass
            return shutil.which("cl") is not None
        if tool_key == "dxc":
            return self._has_dxc_dxil()
        if tool_key == "dotnet8":
            return self._has_dotnet8_sdk()
        if tool_key == "vulkan_sdk":
            return self._has_vulkan_sdk()
        if tool_key == "llvm_mc":
            return self._has_llvm_mc()
        if tool_key in self.repos:
            return self.find_exe(tool_key) is not None
        if tool_key == "game_dir":
            g = self.config_data.get("game_dir", "")
            return bool(g) and os.path.exists(g)
        return False

    def refresh_all_statuses(self):
        all_keys = ("git", "rust", "msvc", "dxc", *self.ordered_keys, "game_dir")
        statuses = {k: self.check_tool_installed(k) for k in all_keys}

        if hasattr(self, "emu_widgets"):
            for k, widgets in self.emu_widgets.items():
                if k not in self.repos:
                    continue
                ver_lbl = widgets.get("ver_lbl")
                if not ver_lbl or not ver_lbl.winfo_exists():
                    continue
                meta = self.versions_meta.get(k, {})
                default_ok = "Repo / Port listo" if self.repos[k].get("cli_mode") == "leonida" else "Compilado listo"
                lbl = meta.get("label") or (default_ok if statuses[k] else "Sin instalar")
                cur_args = self.config_data.get(k, {}).get("args", "").strip()
                if cur_args:
                    lbl = f"{lbl} · args: {cur_args}"
                ver_lbl.configure(text=lbl)

        if hasattr(self, "game_status_lbl") and self.game_status_lbl.winfo_exists():
            if statuses["game_dir"]:
                self.game_status_lbl.configure(text="● Juego encontrado", text_color="#22c55e")
            else:
                self.game_status_lbl.configure(text="● Carpeta no seleccionada", text_color="#f59e0b")

        if hasattr(self, "install_rows"):
            for k, widgets in self.install_rows.items():
                badge = widgets.get("badge")
                btn = widgets.get("btn")
                sub = widgets.get("sub")
                if not badge or not badge.winfo_exists() or not btn or not btn.winfo_exists():
                    continue
                ok = statuses.get(k, False)
                if ok:
                    badge.configure(text="✓", fg_color="#14532d", text_color="#4ade80")
                    if k in ("git", "rust", "msvc", "dxc"):
                        btn.configure(text="Listo", fg_color=COLORS["card_bg"], text_color=COLORS["text_secondary"])
                    elif k in self.ordered_keys:
                        btn.configure(text="Actualizar", fg_color=COLORS["btn_secondary"], text_color="#e2e8f0")
                    elif k == "game_dir":
                        btn.configure(text="Cambiar", fg_color=COLORS["btn_secondary"], text_color="#e2e8f0")
                        if sub and sub.winfo_exists():
                            sub.configure(text=self.config_data.get("game_dir", ""))
                else:
                    badge.configure(text="!", fg_color="#3b1d14", text_color="#fb923c")
                    btn.configure(
                        text="Compilar" if k == "llvm_mc" else ("Cambiar" if k == "game_dir" else "Instalar"),
                        fg_color=COLORS["accent"],
                        hover_color=COLORS["accent_hover"],
                        text_color="#ffffff",
                    )

            if hasattr(self, "all_installed_btn") and self.all_installed_btn.winfo_exists():
                if all(statuses.values()):
                    self.all_installed_btn.configure(text="✓ Todo instalado", text_color="#22c55e", border_color="#1f3b2b")
                else:
                    missing = sum(1 for v in statuses.values() if not v)
                    self.all_installed_btn.configure(
                        text=f"Faltan {missing} elemento(s) · pulsa para volver a verificar",
                        text_color="#fbbf24", border_color="#523b16",
                    )

        self.update_stats_strip(statuses)

    def run_shell_stream(self, channel, cmd, cwd=None, extra_env=None):
        self.set_task_delta(1)
        env = self._build_runtime_env()
        if extra_env:
            env.update(extra_env)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if proc.stdout:
                for line in proc.stdout:
                    clean = line.rstrip()
                    if clean:
                        self.write_log(channel, clean)
            proc.wait()
            return proc.returncode
        finally:
            self.set_task_delta(-1)

    def install_git(self):
        def _task():
            self.write_log("system", "Verificando/instalando Git...")
            if shutil.which("winget"):
                self.run_shell_stream(
                    "system",
                    ["winget", "install", "--id", "Git.Git", "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements"],
                )
            else:
                self.write_log("system", "Descarga Git desde https://git-scm.com/download/win")
            self.run_on_ui(self.refresh_all_statuses)
        threading.Thread(target=_task, daemon=True).start()

    def install_rust(self):
        def _task():
            self.write_log("system", "Descargando e instalando Rust...")
            try:
                tmp_exe = os.path.join(tempfile.gettempdir(), "rustup-init.exe")
                r = requests.get("https://win.rustup.rs/x86_64", timeout=30)
                r.raise_for_status()
                with open(tmp_exe, "wb") as f:
                    f.write(r.content)
                self.run_shell_stream("system", [tmp_exe, "-y"])
            except Exception as e:
                self.write_log("system", f"Error instalando Rust: {e}")
            self.run_on_ui(self.refresh_all_statuses)
        threading.Thread(target=_task, daemon=True).start()

    def install_vs_build_tools(self):
        def _task():
            self.write_log("system", "Instalando Visual Studio Build Tools 2022...")
            if shutil.which("winget"):
                self.run_shell_stream(
                    "system",
                    [
                        "winget", "install", "--id", "Microsoft.VisualStudio.2022.BuildTools",
                        "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements",
                        "--override", "--wait --passive --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended",
                    ],
                )
            else:
                self.write_log("system", "Instala Visual Studio 2022 Build Tools con C++ y Windows SDK.")
            self.run_on_ui(self.refresh_all_statuses)
        threading.Thread(target=_task, daemon=True).start()

    def install_dxc(self):
        def _task():
            self.write_log("system", "Instalando DirectX Shader Compiler (DXC / DXIL)...")
            if shutil.which("winget"):
                rc = self.run_shell_stream(
                    "system",
                    [
                        "winget", "install", "--id", "Microsoft.DirectX.DXC",
                        "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements",
                    ],
                )
                if rc != 0:
                    self.write_log("system", "DXC también viene incluido al instalar el Windows SDK en Visual Studio Build Tools.")
            else:
                self.write_log("system", "Descarga DirectX Shader Compiler desde https://github.com/microsoft/DirectXShaderCompiler/releases")
            self.run_on_ui(self.refresh_all_statuses)
        threading.Thread(target=_task, daemon=True).start()

    def install_dotnet8(self):
        def _task():
            self.write_log("system", "Instalando .NET 8 SDK...")
            if shutil.which("winget"):
                self.run_shell_stream(
                    "system",
                    [
                        "winget", "install", "--id", "Microsoft.DotNet.SDK.8",
                        "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements",
                    ],
                )
            else:
                self.write_log("system", "Descarga .NET 8 SDK desde https://dotnet.microsoft.com/download/dotnet/8.0")
            self.run_on_ui(self.refresh_all_statuses)
        threading.Thread(target=_task, daemon=True).start()

    def install_vulkan_sdk(self):
        def _task():
            self.write_log("system", "Instalando Vulkan SDK...")
            if shutil.which("winget"):
                rc = self.run_shell_stream(
                    "system",
                    [
                        "winget", "install", "--id", "KhronosGroup.VulkanSDK",
                        "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements",
                    ],
                )
                if rc != 0:
                    self.write_log("system", "Descárgalo manualmente en https://vulkan.lunarg.com/ y reinicia el lanzador.")
            else:
                self.write_log("system", "Descarga Vulkan SDK desde https://vulkan.lunarg.com/ y reinicia el lanzador.")
            self.run_on_ui(self.refresh_all_statuses)
        threading.Thread(target=_task, daemon=True).start()

    def format_commit_label(self, commit_date_iso):
        if not commit_date_iso:
            return "Actualizado"
        try:
            dt = datetime.fromisoformat(commit_date_iso.replace("Z", "+00:00")).astimezone()
            now = datetime.now().astimezone()
            hora = dt.strftime("%H:%M")
            if dt.date() == now.date():
                return f"Versión de hoy, {hora}"
            delta = (now.date() - dt.date()).days
            if delta == 1:
                return f"Versión de ayer, {hora}"
            return f"Versión {dt.strftime('%d/%m')}, {hora}"
        except Exception:
            return commit_date_iso[:16]

    def fetch_latest_commit(self, key):
        info = self.repos.get(key, {})
        api_url = info.get("api_commits", "")
        if not api_url:
            return None, None
        try:
            r = requests.get(api_url, params={"per_page": 1}, timeout=10, headers={"User-Agent": "XboxPCLauncher"})
            if r.status_code == 200:
                items = r.json()
                if isinstance(items, list) and items:
                    latest = items[0]
                    sha = latest.get("sha", "")
                    date_str = latest.get("commit", {}).get("committer", {}).get("date", "")
                    return sha, self.format_commit_label(date_str)
        except Exception as e:
            self.write_log(key, f"No se pudo consultar API de commits: {e}")
        return None, None

    def auto_check_and_update_all(self):
        for key in self.ordered_keys:
            if key in self.repos:
                self.check_and_update_one(key, force_build_if_missing=True)

    def ensure_git_repo(self, key, folder, url):
        git_dir = os.path.join(folder, ".git")
        if os.path.exists(git_dir):
            return True

        if os.path.exists(folder):
            self.write_log(key, f"La carpeta '{folder}' no es un repositorio Git válido. Limpiando para clonar...")
            self._force_remove_dir(folder)

        os.makedirs(os.path.dirname(folder), exist_ok=True)
        self.write_log(key, f"Clonando {url} en {folder}...")
        rc = self.run_shell_stream(key, ["git", "clone", "--recursive", url, folder])
        if rc != 0:
            self.write_log(key, "Error al clonar el repositorio.")
            return False
        return True

    def _auto_configure_custom_repo(self, key, folder):
        info = self.repos.get(key, {})
        if info.get("builtin"):
            return

        if os.path.exists(os.path.join(folder, "make_game.py")) or os.path.exists(os.path.join(folder, "Build.bat")):
            info["cli_mode"] = "leonida"
            info["has_safe_mode"] = False
            self.config_data[key] = {"subcommand": "--run", "args": ""}
        elif os.path.exists(os.path.join(folder, "Setup.cmd")):
            info["cli_mode"] = "dexnom_play"
            info["setup_script"] = "Setup.cmd"
            self.config_data[key] = {"subcommand": "", "args": ""}
        else:
            info["cli_mode"] = "victory_run"
            info["has_safe_mode"] = True
            self.config_data[key] = {"subcommand": "run", "args": "--execute"}

        custom_map = self.config_data.get("custom_repos")
        if isinstance(custom_map, dict) and key in custom_map:
            custom_map[key]["cli_mode"] = info["cli_mode"]
            custom_map[key]["has_safe_mode"] = info["has_safe_mode"]
            if "setup_script" in info:
                custom_map[key]["setup_script"] = info["setup_script"]
        self.save_config()

    def check_and_update_one(self, key, force_build_if_missing=False):
        if key not in self.repos:
            return
        info = self.repos[key]
        folder = info["folder"]

        self.write_log(key, f"Buscando actualizaciones para {info['title']}...")
        remote_sha, label = self.fetch_latest_commit(key)
        local_meta = self.versions_meta.get(key, {})
        has_git = os.path.exists(os.path.join(folder, ".git"))
        exe_exists = self.find_exe(key) is not None

        needs_update = (
            not has_git
            or (remote_sha and remote_sha != local_meta.get("sha"))
            or (not remote_sha and force_build_if_missing and not exe_exists)
            or (force_build_if_missing and not exe_exists)
        )

        if not needs_update:
            self.write_log(key, f"{info['title']} ya está al día.")
            self.run_on_ui(self.refresh_all_statuses)
            return

        if shutil.which("git") is None:
            self.write_log(key, "Git no está instalado. Ve a la pestaña 'Instalar'.")
            return

        if not self.ensure_git_repo(key, folder, info["url"]):
            return

        if os.path.exists(os.path.join(folder, ".git")):
            self.write_log(key, "Descargando últimos cambios (git pull)...")
            if self.run_shell_stream(key, ["git", "pull", "--recurse-submodules"], cwd=folder) != 0:
                self.write_log(key, "Error al actualizar con git pull.")
                return

        self._auto_configure_custom_repo(key, folder)
        info = self.repos.get(key, info)

        if info.get("cli_mode") == "leonida":
            make_script = os.path.join(folder, "make_game.py")
            build_bat = os.path.join(folder, "Build.bat")
            if os.path.exists(make_script) or os.path.exists(build_bat) or self.find_exe(key):
                self.versions_meta[key] = {
                    "sha": remote_sha or local_meta.get("sha", ""),
                    "label": label or f"Versión de hoy, {datetime.now().strftime('%H:%M')}",
                }
                self.save_versions_meta()
                self.write_log(key, f"{info['title']} clonado/actualizado y listo.")
            else:
                self.write_log(key, f"Repositorio {info['title']} descargado.")
            self.run_on_ui(self.refresh_all_statuses)
            gc.collect()
            return

        setup_script = info.get("setup_script", "")
        if setup_script:
            setup_path = os.path.join(folder, setup_script)
            if os.path.exists(setup_path):
                self.write_log(key, f"Ejecutando script de preparación {setup_script}...")
                setup_rc = self.run_shell_stream(key, ["cmd", "/c", setup_path], cwd=folder)
                if setup_rc != 0:
                    self.write_log(key, f"{setup_script} terminó con código {setup_rc}, continuando con cargo build...")

        cargo_bin = shutil.which("cargo") or os.path.expanduser(r"~\.cargo\bin\cargo.exe")
        if not os.path.exists(cargo_bin):
            self.write_log(key, "Rust (cargo) no encontrado. Ve a la pestaña 'Instalar'.")
            return

        if self.find_exe(key) is None or os.path.exists(os.path.join(folder, "Cargo.toml")):
            self.write_log(key, "Compilando en modo release optimizado (target-cpu=native)...")
            rc = self.run_shell_stream(
                key,
                [cargo_bin, "build", "--release"],
                cwd=folder,
                extra_env={"RUSTFLAGS": "-C target-cpu=native"},
            )
        else:
            rc = 0 if self.find_exe(key) else 1

        if rc == 0 and self.find_exe(key):
            self.versions_meta[key] = {
                "sha": remote_sha or local_meta.get("sha", ""),
                "label": label or f"Versión de hoy, {datetime.now().strftime('%H:%M')}",
            }
            self.save_versions_meta()
            self.write_log(key, f"{info['title']} actualizado y compilado con éxito.")
        else:
            self.write_log(key, f"Error al compilar {info['title']}.")

        self.run_on_ui(self.refresh_all_statuses)
        gc.collect()

    def find_exe(self, key):
        info = self.repos.get(key)
        if not info:
            return None
        folder = info["folder"]
        if not os.path.exists(folder):
            return None

        if info.get("cli_mode") == "leonida":
            built_rt = os.path.join(RUNTIME_DATA_DIR, key, "out", "gta6rt.exe")
            built_shaders = os.path.join(RUNTIME_DATA_DIR, key, "out", "shader_path.txt")
            if os.path.exists(built_rt) and os.path.exists(built_shaders):
                return built_rt
            make_py = os.path.join(folder, "make_game.py")
            if os.path.exists(make_py):
                return make_py
            build_bat = os.path.join(folder, "Build.bat")
            if os.path.exists(build_bat):
                return build_bat
            return None

        hints = info["exe_hints"]
        candidates = []

        for root, _, files in os.walk(folder):
            parts = root.split(os.sep)
            if "target" in parts and "release" in parts:
                for f in files:
                    if f.lower().endswith(".exe"):
                        candidates.append(os.path.join(root, f))

        if not candidates:
            for f in os.listdir(folder):
                if f.lower().endswith(".exe") and "setup" not in f.lower():
                    candidates.append(os.path.join(folder, f))

        for h in hints:
            for c in candidates:
                if h in os.path.basename(c).lower():
                    return c
        return candidates[0] if candidates else None

    def stage_runtime_binaries(self, key, exe_path):
        info = self.repos.get(key, {})
        if info.get("cli_mode") not in ("dexnom_play", "victory_run", "dir"):
            return exe_path, os.path.dirname(exe_path)

        src_dir = os.path.dirname(exe_path)
        stage_dir = os.path.join(RUNTIME_DATA_DIR, key, "bin")
        os.makedirs(stage_dir, exist_ok=True)

        copied_any = False
        for fname in os.listdir(src_dir):
            if fname.lower().endswith((".exe", ".dll")):
                src_file = os.path.join(src_dir, fname)
                dst_file = os.path.join(stage_dir, fname)
                if os.path.isfile(src_file):
                    need_copy = (
                        not os.path.exists(dst_file)
                        or os.path.getsize(src_file) != os.path.getsize(dst_file)
                        or int(os.path.getmtime(src_file)) > int(os.path.getmtime(dst_file))
                    )
                    if need_copy:
                        shutil.copy2(src_file, dst_file)
                        copied_any = True

        staged_exe = os.path.join(stage_dir, os.path.basename(exe_path))
        if copied_any:
            self.write_log(key, f"Binarios sincronizados fuera del repositorio en: {stage_dir}")
        return staged_exe, stage_dir

    def resolve_game_target(self, game_dir, prefer_exe=True):
        if not game_dir or not os.path.exists(game_dir):
            return ""
        norm_dir = os.path.normpath(game_dir)
        if not prefer_exe or os.path.isfile(norm_dir):
            return norm_dir

        preferred_name = os.path.join(norm_dir, "game_scarlett_master.exe")
        if os.path.exists(preferred_name):
            return preferred_name

        for f in os.listdir(norm_dir):
            if f.lower().endswith(".exe"):
                return os.path.join(norm_dir, f)
        return norm_dir

    def enter_idle_suspend(self):
        if self.config_data.get("hide_on_play", True):
            self.is_minimized_to_idle = True
            self.withdraw()
            gc.collect()

    def exit_idle_suspend(self):
        if self.is_minimized_to_idle:
            self.is_minimized_to_idle = False
            self.deiconify()
            self.lift()

    def _get_dexnom_run_logs(self, exe_path):
        search_dirs = [
            os.path.join(RUNTIME_DATA_DIR, "dexnom", "bin", "logs"),
            os.path.join(RUNTIME_DATA_DIR, "dexnom", "logs"),
            os.path.join(os.path.dirname(exe_path), "logs"),
        ]
        files = []
        for d in search_dirs:
            if os.path.isdir(d):
                files.extend(glob.glob(os.path.join(d, "run-*.log")))
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return files

    def _tail_run_log_to_console(self, key, log_path, max_lines=35):
        if not log_path or not os.path.exists(log_path):
            return
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                lines = [ln.rstrip() for ln in f.readlines() if ln.strip()]
            self.write_log(key, f"=== Contenido de {os.path.basename(log_path)} ===")
            for ln in lines[-max_lines:]:
                self.write_log(key, f"[LOG] {ln}")
        except Exception as e:
            self.write_log(key, f"No se pudo leer {log_path}: {e}")

    def open_latest_dexnom_run_log(self):
        exe_path = self.find_exe("dexnom")
        if not exe_path:
            messagebox.showinfo("DexNom", "Aún no existe el directorio de compilación de DexNom.")
            return
        logs = self._get_dexnom_run_logs(exe_path)
        if not logs:
            messagebox.showinfo("DexNom", "No se encontraron archivos run-*.log todavía.")
            return
        if os.name == "nt":
            os.startfile(logs[0])

    def dump_cli_help(self, key, exe_path):
        if exe_path.lower().endswith((".bat", ".cmd")):
            return
        try:
            run_exe, run_cwd = self.stage_runtime_binaries(key, exe_path)
            if run_exe.lower().endswith(".py"):
                py_bin = shutil.which("python") or sys.executable
                help_cmd = [py_bin, run_exe, "--help"]
            else:
                help_cmd = [run_exe, "--help"]

            res = subprocess.run(
                help_cmd,
                cwd=run_cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if res.stdout:
                self.write_log(key, "=== Ayuda CLI (--help) ===")
                for line in res.stdout.splitlines():
                    if line.strip():
                        self.write_log(key, f"[HELP] {line.rstrip()}")
        except Exception as e:
            self.write_log(key, f"No se pudo leer --help: {e}")

    def _describe_exit_code(self, code):
        if code == 3221225477:
            return f"{code} (0xC0000005 · Access Violation / fallo de memoria)"
        return str(code)

    def run_single_launch_attempt(self, key, cmd, cwd, env, hide_window):
        self.write_log(key, f"Iniciando: {' '.join(cmd)}")
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
        )
        if hide_window:
            self.run_on_ui(self.enter_idle_suspend)
        try:
            if proc.stdout:
                for line in proc.stdout:
                    clean = line.rstrip()
                    if clean:
                        self.write_log(key, f"[PROC] {clean}")
            return proc.wait()
        finally:
            if hide_window:
                self.run_on_ui(self.exit_idle_suspend)

    def _free_gb_for_path(self, target_path):
        try:
            anchor = os.path.abspath(target_path)
            while not os.path.exists(anchor) and os.path.dirname(anchor) != anchor:
                anchor = os.path.dirname(anchor)
            usage = shutil.disk_usage(anchor)
            return usage.free / (1024 ** 3)
        except Exception:
            return None

    def _run_launch_workflow(self, key, exe_path, game_dir, env):
        self.set_task_delta(1)
        info = self.repos.get(key, {})
        is_exe = exe_path.lower().endswith(".exe")

        try:
            if info.get("cli_mode") == "leonida" and exe_path.lower().endswith(".py"):
                py_bin = shutil.which("python") or sys.executable
                out_dir = os.path.join(RUNTIME_DATA_DIR, key, "out")
                work_dir = os.path.join(RUNTIME_DATA_DIR, key, "work")
                os.makedirs(out_dir, exist_ok=True)
                os.makedirs(work_dir, exist_ok=True)

                cfg_entry = self.config_data.get(key, {})
                runtime_only_flags = {"--run", "--dry-run", "--init", "--first-run-ui"}
                extra = [
                    a for a in (cfg_entry.get("args") or "").strip().split()
                    if a != "--execute" and a not in runtime_only_flags
                ]
                free_gb = self._free_gb_for_path(work_dir)
                if free_gb is not None and free_gb < 400 and "--stages" not in extra:
                    self.write_log(
                        key,
                        f"Espacio libre en disco ({free_gb:.0f} GB) menor a 400 GB: usando --stages check,shaders,runtime.",
                    )
                    extra.extend(["--stages", "check,shaders,runtime"])

                norm_game = os.path.normpath(game_dir)
                cmd = [py_bin, exe_path, "--game", norm_game, "--out", out_dir, "--work", work_dir, *extra]
                code = self.run_single_launch_attempt(key, cmd, os.path.dirname(exe_path), env, hide_window=False)
                self.write_log(key, f"Proceso terminado con código de salida: {self._describe_exit_code(code)}")

                if code == 0:
                    self.run_on_ui(self.refresh_all_statuses)
                    built_rt = os.path.join(out_dir, "gta6rt.exe")
                    if os.path.exists(built_rt):
                        self.write_log(key, "Port compilado listo en runtime_data. Iniciando gta6rt.exe...")
                        rt_cmd = self.build_launch_command(key, built_rt, game_dir)
                        rt_code = self.run_single_launch_attempt(key, rt_cmd, out_dir, env, hide_window=True)
                        self.write_log(key, f"Runtime terminado con código de salida: {self._describe_exit_code(rt_code)}")
                else:
                    missing = []
                    if not self._has_llvm_mc():
                        missing.append("llvm-mc (LLVM 21+ AMDGPU / LLVM_MC)")
                    if not self._has_vulkan_sdk():
                        missing.append("Vulkan SDK (spirv-as, spirv-val, VULKAN_SDK)")
                    if not self._has_dotnet8_sdk():
                        missing.append(".NET 8 SDK (dotnet --list-sdks)")

                    if missing:
                        resumen = "Faltan requisitos para compilar Leonida:\n• " + "\n• ".join(missing)
                        self.write_log(key, resumen.replace("\n", " "))
                        self.after(
                            0,
                            lambda m=resumen: messagebox.showwarning(
                                "Requisitos faltantes en Leonida",
                                f"{m}\n\nVe a la pestaña 'Instalar' para instalarlos/compilarlos.",
                            ),
                        )
                    elif code == 2:
                        self.dump_cli_help(key, exe_path)
                return

            run_exe, run_cwd = self.stage_runtime_binaries(key, exe_path)
            prev_logs = set(self._get_dexnom_run_logs(run_exe)) if info.get("cli_mode") == "dexnom_play" else set()
            cmd = self.build_launch_command(key, run_exe, game_dir)
            code = self.run_single_launch_attempt(key, cmd, run_cwd, env, hide_window=is_exe)
            self.write_log(key, f"Proceso terminado con código de salida: {self._describe_exit_code(code)}")

            if info.get("cli_mode") == "dexnom_play" and code != 0:
                curr_logs = self._get_dexnom_run_logs(run_exe)
                new_logs = [p for p in curr_logs if p not in prev_logs]
                target_log = new_logs[0] if new_logs else (curr_logs[0] if curr_logs else "")
                if target_log:
                    self._tail_run_log_to_console(key, target_log, max_lines=35)

            if code in (1, 2):
                self.write_log(
                    key,
                    f"Código {code} = revisa las líneas [LOG] / [PROC] arriba o ajusta 'Args' en la tarjeta.",
                )
        except Exception as e:
            self.write_log(key, f"Error ejecutando proceso: {e}")
        finally:
            self.set_task_delta(-1)
            gc.collect()

    def build_launch_command(self, key, exe_path, game_dir):
        info = self.repos.get(key, {})
        cli_mode = info.get("cli_mode", "dir")
        cfg_entry = self.config_data.get(key, {})
        subcmd = (cfg_entry.get("subcommand") or "").strip()
        extra = (cfg_entry.get("args") or "").strip()

        if cli_mode == "dexnom_play":
            cmd = [exe_path]
            if self.config_data.get(self.safe_key_for(key), False) and "--warp" not in extra:
                cmd.append("--warp")
            if extra:
                for arg in extra.split():
                    if arg not in ("run", "--execute") and arg not in cmd:
                        cmd.append(arg)
            target_exe = self.resolve_game_target(game_dir, prefer_exe=True)
            if target_exe:
                cmd.append(target_exe)
            return cmd

        if cli_mode == "leonida":
            if exe_path.lower().endswith(".exe"):
                cmd = [exe_path]
                extra_tokens = [a for a in extra.split() if a != "--execute"]

                if any(t in ("--help", "-h") for t in extra_tokens):
                    cmd.append("--help")
                    return cmd

                explicit_modes = [t for t in extra_tokens if t in ("--run", "--dry-run", "--init", "--first-run-ui")]
                mode_flag = explicit_modes[0] if explicit_modes else (
                    subcmd if subcmd in ("--run", "--dry-run", "--init", "--first-run-ui") else "--run"
                )
                cmd.append(mode_flag)

                target_exe = self.resolve_game_target(game_dir, prefer_exe=True)
                if target_exe:
                    cmd.append(target_exe)

                overlay_dir = os.path.join(RUNTIME_DATA_DIR, key, "out", "overlay")
                os.makedirs(overlay_dir, exist_ok=True)
                if "--overlay" not in extra_tokens:
                    cmd.extend(["--overlay", overlay_dir])

                for arg in extra_tokens:
                    if arg not in cmd and arg != "--game-dir":
                        cmd.append(arg)
                return cmd

            if exe_path.lower().endswith(".py"):
                py_bin = shutil.which("python") or sys.executable
                out_dir = os.path.join(RUNTIME_DATA_DIR, key, "out")
                work_dir = os.path.join(RUNTIME_DATA_DIR, key, "work")
                cmd = [
                    py_bin, exe_path,
                    "--game", os.path.normpath(game_dir),
                    "--out", out_dir,
                    "--work", work_dir,
                ]
                if extra:
                    for arg in extra.split():
                        if arg != "--execute":
                            cmd.append(arg)
                return cmd

            return ["cmd", "/c", exe_path]

        subcmd = subcmd or "run"
        cmd = [exe_path, subcmd]

        target = self.resolve_game_target(game_dir, prefer_exe=(cli_mode == "victory_run"))
        if target:
            cmd.append(target)

        if info.get("has_safe_mode") and self.config_data.get(self.safe_key_for(key), False):
            cmd.append("--safe-mode")

        if extra:
            for arg in extra.split():
                if arg not in cmd:
                    cmd.append(arg)

        return cmd

    def launch_emulator(self, key):
        if key not in self.repos:
            return
        exe_path = self.find_exe(key)
        if not exe_path:
            messagebox.showwarning(
                "No compilado",
                f"Aún no se encuentra el ejecutable/script de {self.repos[key]['title']}.\n"
                "Usa 'Buscar actualización' o ve a la pestaña 'Instalar'.",
            )
            return

        game_dir = self.config_data.get("game_dir", "").strip()
        if not game_dir or not os.path.exists(game_dir):
            messagebox.showwarning(
                "Carpeta no seleccionada",
                "Selecciona primero la carpeta del juego antes de iniciar.",
            )
            return

        env = self._build_runtime_env()

        threading.Thread(
            target=self._run_launch_workflow,
            args=(key, exe_path, game_dir, env),
            daemon=True,
        ).start()

    def select_game_folder(self):
        folder = filedialog.askdirectory(title="Seleccionar carpeta del juego de Xbox Series")
        if folder:
            self.config_data["game_dir"] = os.path.normpath(folder)
            self.save_config()
            self.write_log("system", f"Carpeta del juego configurada: {self.config_data['game_dir']}")
            self.refresh_all_statuses()

    def open_game_folder(self):
        game_dir = self.config_data.get("game_dir", "")
        if game_dir and os.path.exists(game_dir):
            self.open_folder(game_dir)
        else:
            messagebox.showinfo("Carpeta del juego", "Primero selecciona una carpeta de juego válida.")

    def open_log_file(self, channel):
        path = os.path.join(BASE_DIR, f"logs_{channel}.txt")
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"=== Registros de {channel} ===\n")
        if os.name == "nt":
            os.startfile(path)

    def open_folder(self, path):
        os.makedirs(path, exist_ok=True)
        if os.name == "nt":
            os.startfile(path)


if __name__ == "__main__":
    app = XboxPCLauncher()
    app.mainloop()