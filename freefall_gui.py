"""Freefall Asistan — yüksek kaliteli masaüstü uygulaması (CustomTkinter + PIL).

Tasarım: koyu lacivert zemin, anti-aliased PIL çizimleri (logo, sekmeli ses
ölçer, yuvarlatılmış overlay), net tipografi.

Özellikler
  - Arka planda çalışır (sistem tepsisi), pencere kapatınca tepsiye küçülür
  - Global kısayollar: Ctrl+Alt+Space (göster/gizle), Ctrl+Alt+A (asistan modu),
    Ctrl+Alt+S (ekran çubuğu), Ctrl+Alt+Shift+M (sustur), Ctrl+Alt+D (durdur)
  - Mikrofon seçimi, ses eşiği, canlı ses seviyesi + "konuşma algılandı"
  - Yapay zeka seçimi: Otomatik (en hızlı görsel) / OpenCode aktif / sabit model
  - Görev başarısız olursa: aynı model 2 kez tekrarlanır, sonra yedek modellere geçer
  - Ekranın ortasında yarı saydam dynamic-island çubuğu: yaz ya da 🎙 ile konuş
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import math
import os
import queue
import sys
import threading
import time
import traceback
from ctypes import wintypes
from pathlib import Path

os.environ.setdefault("FREEFALL_LOCAL_LIVE", "1")
os.environ.setdefault("FREEFALL_CONFIRMATIONS", "false")

APP_NAME = "Freefall Asistan"
APP_DIR = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "FreefallAsistan"
CONFIG_PATH = APP_DIR / "config.json"
LOG_PATH = APP_DIR / "app.log"

DB_FLOOR = -60.0
DB_CEIL = -12.0

WAKE_WORDS = ("freefall", "free fall", "free-fall", "asistan")
STOP_WORDS = {"dur", "durdur", "iptal", "kes", "sus", "stop"}

# ---------------------------------------------------------------- renkler
BG = "#0A0F1A"
BG_RGB = (10, 15, 26)
CARD = "#111927"
CARD2 = "#172131"
BORDER = "#1F2C42"
ACCENT = "#3EE6CF"
ACCENT_DIM = "#0F3B39"
ACCENT2 = "#8B7BFF"
VIOLET_DIM = "#241F4A"
TEXT = "#EAF1FF"
MUTED = "#8293AE"
WARN = "#FFB454"
DANGER = "#FF5D73"
GOOD = "#5EE08A"

FONT = "Segoe UI"
FONT_DISPLAY = "Segoe UI Variable Display"
MONO = "Cascadia Mono"

DEFAULTS = {
    "device": "Realtek",
    "threshold_db": -45.0,
    "wake_required": False,
    "overlay": True,
    "muted": False,
    "model_choice": "auto",
}

MODELLER = [
    ("Otomatik · En hızlı görsel (Gemini Flash Lite)", "auto"),
    ("OpenCode'daki aktif model", "active"),
]


def load_app_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: data[k] for k in DEFAULTS if k in data})
    except Exception:
        pass
    return cfg


def save_app_config(cfg: dict) -> None:
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def file_log(msg: str) -> None:
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


# ---------------------------------------------------------------- metin
def is_wake(text: str) -> bool:
    low = text.lower()
    return any(w in low for w in WAKE_WORDS)


def strip_wake(text: str) -> str:
    low = text.lower()
    for w in WAKE_WORDS:
        pos = low.find(w)
        if pos != -1:
            return text[pos + len(w) :].lstrip(" ,.!?:;-—\t")
    return text


def clean_stop_text(text: str) -> str:
    low = " ".join(text.lower().replace("!", " ").replace(",", " ").replace(".", " ").split())
    return " ".join(w for w in low.split() if w not in WAKE_WORDS)


def is_stop(text: str) -> bool:
    return clean_stop_text(text) in STOP_WORDS


def db_to_frac(db: float) -> float:
    return max(0.0, min(1.0, (db - DB_FLOOR) / (DB_CEIL - DB_FLOOR)))


def lerp_rgb(c1, c2, t: float):
    return tuple(int(round(c1[i] + (c2[i] - c1[i]) * t)) for i in range(3))


# ---------------------------------------------------------------- PIL çizimleri
def make_background(w: int, h: int):
    from PIL import Image

    w, h = max(1, w), max(1, h)
    col = Image.new("RGB", (1, h))
    top, bot = (13, 21, 37), (6, 9, 17)
    for y in range(h):
        t = y / max(1, h - 1)
        col.putpixel((0, y), lerp_rgb(top, bot, t))
    bg = col.resize((w, h)).convert("RGBA")

    def glow(size: int, rgb, strength: float):
        s = max(8, size // 4)
        im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        px = im.load()
        c = (s - 1) / 2.0
        for yy in range(s):
            dy = (yy - c) / c
            for xx in range(s):
                dx = (xx - c) / c
                r2 = dx * dx + dy * dy
                if r2 >= 1.0:
                    continue
                px[xx, yy] = (rgb[0], rgb[1], rgb[2], int(255 * strength * (1.0 - r2) ** 2))
        return im.resize((size, size), Image.BICUBIC)

    g1 = glow(int(w * 0.62), (30, 150, 135), 0.20)
    bg.paste(g1, (-int(w * 0.16), -int(h * 0.30)), g1)
    g2 = glow(int(w * 0.60), (105, 90, 210), 0.16)
    bg.paste(g2, (w - int(w * 0.42), h - int(h * 0.55)), g2)
    noise = Image.effect_noise((w, h), 6).convert("RGB")
    bg = Image.blend(bg.convert("RGB"), noise, 0.02).convert("RGBA")
    return bg


def _ss(img, size, factor=4):
    from PIL import Image

    w, h = size
    return img.resize((w, h), Image.LANCZOS)


def make_logo(size: int = 60):
    """Fare imleci (yönetim) logosu — gradyan yuvarlak kare üzerinde, 4x süpersample."""
    from PIL import Image, ImageDraw

    S = 4
    n = size * S
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    grad = Image.new("RGBA", (n, n))
    px = grad.load()
    for y in range(n):
        t = y / max(1, n - 1)
        rgb = lerp_rgb((62, 230, 207), (139, 123, 255), t)
        for x in range(n):
            px[x, y] = (rgb[0], rgb[1], rgb[2], 255)
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, n - 1, n - 1], radius=int(n * 0.28), fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    k = n / 100.0
    arrow = [(34, 16), (34, 78), (50, 63), (60, 86), (72, 80), (62, 57), (82, 57)]
    pts = [(x * k, y * k) for x, y in arrow]
    d.polygon(pts, fill=(8, 13, 22, 255))
    d.line(pts + [pts[0]], fill=(238, 255, 251, 255), width=int(3.2 * k), joint="curve")
    return _ss(img, (size, size), S)


def make_tray_image():
    from PIL import Image, ImageDraw

    S = 4
    n = 64 * S
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    grad = Image.new("RGBA", (n, n))
    px = grad.load()
    for y in range(n):
        t = y / (n - 1)
        rgb = lerp_rgb((62, 230, 207), (139, 123, 255), t)
        for x in range(n):
            px[x, y] = (rgb[0], rgb[1], rgb[2], 255)
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, n - 1, n - 1], radius=int(n * 0.28), fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    k = n / 100.0
    arrow = [(34, 16), (34, 78), (50, 63), (60, 86), (72, 80), (62, 57), (82, 57)]
    pts = [(x * k, y * k) for x, y in arrow]
    d.polygon(pts, fill=(8, 13, 22, 255))
    d.line(pts + [pts[0]], fill=(238, 255, 251, 255), width=int(3.5 * k), joint="curve")
    return img.resize((64, 64), Image.LANCZOS)


def make_symbol(kind: str, size: int, color=(234, 241, 255, 255), bg=None):
    """Keskin, anti-aliased vektör ikonlar: 'mic', 'stop', 'send'."""
    from PIL import Image, ImageDraw

    S = 4
    n = size * S
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if bg is not None:
        d.ellipse([0, 0, n - 1, n - 1], fill=bg)
    W = n
    if kind == "mic":
        d.rounded_rectangle([W * 0.38, W * 0.16, W * 0.62, W * 0.56], radius=W * 0.13, fill=color)
        d.arc([W * 0.26, W * 0.30, W * 0.74, W * 0.70], start=0, end=180, fill=color, width=max(2, int(W * 0.06)))
        d.line([W * 0.5, W * 0.68, W * 0.5, W * 0.80], fill=color, width=max(2, int(W * 0.06)))
        d.line([W * 0.37, W * 0.80, W * 0.63, W * 0.80], fill=color, width=max(2, int(W * 0.06)))
    elif kind == "stop":
        d.rounded_rectangle([W * 0.32, W * 0.32, W * 0.68, W * 0.68], radius=W * 0.07, fill=color)
    elif kind == "send":
        poly = [(W * 0.22, W * 0.50), (W * 0.80, W * 0.24), (W * 0.64, W * 0.78), (W * 0.48, W * 0.56)]
        d.polygon(poly, fill=color)
        d.line([(W * 0.48, W * 0.56), (W * 0.80, W * 0.24)], fill=color, width=max(2, int(W * 0.035)))
    return img.resize((size, size), Image.LANCZOS)


def render_meter(w: int, h: int, level: float, thr: float, voice: bool, muted: bool, peak: float):
    from PIL import Image, ImageDraw

    S = 2
    W, H = max(8, w) * S, max(8, h) * S
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    n = 40
    gap = 5 * S
    pad = 3 * S
    bw = max(2.0, (W - pad * 2 - gap * (n - 1)) / n)
    cy = H / 2
    maxh = H - 10 * S
    for i in range(n):
        frac = (i + 0.5) / n
        x0 = pad + i * (bw + gap)
        x1 = x0 + bw
        active = frac <= level and not muted
        if muted:
            col = (25, 35, 55, 255)
        elif active:
            t = i / (n - 1)
            col = lerp_rgb((62, 230, 207), (139, 123, 255), t) + (255,)
            if voice:
                col = (214, 255, 248, 255)
        else:
            col = (24, 35, 57, 255)
        if active:
            hh = maxh * (0.42 + 0.58 * (0.5 + 0.5 * math.sin(i * 0.85 + 0.6)))
        else:
            hh = 6 * S
        d.rounded_rectangle([x0, cy - hh / 2, x1, cy + hh / 2], radius=min(bw / 2, 4 * S), fill=col)
    # tepe noktası çizgisi
    if peak > 0.01 and not muted:
        px = pad + min(1.0, peak) * (W - pad * 2)
        d.rounded_rectangle([px - 1.2 * S, H * 0.10, px + 1.2 * S, H * 0.90], radius=1.2 * S, fill=(255, 255, 255, 90))
    # eşik işareti
    tx = pad + thr * (W - pad * 2)
    d.line([tx, 3 * S, tx, H - 3 * S], fill=(255, 180, 84, 235), width=2 * S)
    d.polygon([(tx - 6 * S, 2 * S), (tx + 6 * S, 2 * S), (tx, 10 * S)], fill=(255, 180, 84, 255))
    return img.resize((max(8, w), max(8, h)), Image.LANCZOS)


def make_pill(w: int, h: int, fill, outline, radius: int):
    from PIL import Image, ImageDraw

    S = 3
    W, H = w * S, h * S
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, W - 1, H - 1], radius=radius * S, fill=fill, outline=outline, width=2 * S)
    return img.resize((w, h), Image.LANCZOS)


# ---------------------------------------------------------------- ses motoru
class Mic:
    def __init__(self, device: int | None, rate: int = 16000, chunk_ms: int = 30):
        self.device = device
        self.rate = rate
        self.chunk_ms = chunk_ms
        self.stream = None
        self.q: asyncio.Queue | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.level_db = DB_FLOOR
        self.muted = False

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        import sounddevice as sd

        self.loop = loop
        self.q = asyncio.Queue()
        q = self.q
        blocksize = self.rate * self.chunk_ms // 1000

        def cb(indata, frames, t, status):  # pragma: no cover - hardware
            data = bytes(indata)
            try:
                mv = memoryview(data).cast("h")
                n = len(mv)
                if n:
                    step = max(1, n // 160)
                    acc = 0
                    count = 0
                    for i in range(0, n, step):
                        v = mv[i]
                        acc += v * v
                        count += 1
                    rms = math.sqrt(acc / count)
                    self.level_db = 20.0 * math.log10(max(rms, 1.0) / 32768.0)
            except Exception:
                pass
            if self.muted:
                return
            try:
                if self.loop is not None:
                    self.loop.call_soon_threadsafe(q.put_nowait, data)
            except RuntimeError:
                pass

        self.stream = sd.RawInputStream(
            samplerate=self.rate,
            channels=1,
            dtype="int16",
            device=self.device,
            blocksize=blocksize,
            callback=cb,
        )
        self.stream.start()

    def stop(self) -> None:
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self.level_db = DB_FLOOR
        q, self.q = self.q, None
        if q is not None and self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(q.put_nowait, None)
            except RuntimeError:
                pass

    async def chunks(self):
        q = self.q
        if q is None:
            return
        while True:
            item = await q.get()
            if item is None:
                return
            yield item, self.rate


def input_devices() -> list[tuple[int, str, str]]:
    import sounddevice as sd

    out = []
    try:
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                try:
                    host = sd.query_hostapis(d["hostapi"])["name"]
                except Exception:
                    host = ""
                out.append((i, str(d["name"]), str(host)))
    except Exception:
        pass
    return out


def resolve_device(spec: str) -> int | None:
    s = str(spec or "").strip()
    if not s or s.lower() == "next":
        return None
    devices = input_devices()
    if s.isdigit():
        idx = int(s)
        if any(i == idx for i, _, _ in devices):
            return idx
        raise ValueError(f"girdi cihazı yok: {idx}")
    low = s.lower()
    for i, name, _ in devices:
        if low in name.lower():
            return i
    raise ValueError(f"bu adla mikrofon bulunamadı: {spec!r}")


def device_label(device: int | None) -> str:
    import sounddevice as sd

    try:
        d = sd.query_devices(device if device is not None else sd.default.device[0])
        return str(d["name"])
    except Exception:
        return "sistem varsayılanı"


class Engine:
    """Freefall oturumu + mikrofon + STT + görev kuyruğu (ayrı iş parçacığında)."""

    def __init__(self, app_cfg: dict, emit) -> None:
        self.app_cfg = app_cfg
        self.emit = emit
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread = threading.Thread(target=self._thread_main, name="engine", daemon=True)
        self.ready = threading.Event()

        self.mic: Mic | None = None
        self.device_spec = app_cfg.get("device", "Realtek")
        self.mic_label = "—"
        self.threshold_db = float(app_cfg.get("threshold_db", -45.0))
        self.wake_required = bool(app_cfg.get("wake_required", True))
        self.muted = bool(app_cfg.get("muted", False))
        self.busy = False
        self.voice_active = False
        self.voice_hold = 0.0
        self.last_heard = ""
        self.last_reply = ""
        self.peak = 0.0
        self._peak_t = 0.0

        self._q: asyncio.Queue | None = None
        self._stop_flag = False
        self._stop_event: asyncio.Event | None = None
        self._session = None
        self._cfg = None
        self._oc_res = None
        self.model_override = app_cfg.get("model_choice") or "auto"
        self._last_model_spec = ""
        self.model_name = ""

    # ---------------- GUI'den çağrılanlar (thread-safe)
    def start(self) -> None:
        self.thread.start()

    def shutdown(self) -> None:
        loop = self.loop
        if loop is not None and self._stop_event is not None:
            try:
                loop.call_soon_threadsafe(self._stop_event.set)
            except RuntimeError:
                pass

    def submit(self, text: str, source: str) -> None:
        loop, q = self.loop, self._q
        if loop is not None and q is not None:
            try:
                loop.call_soon_threadsafe(q.put_nowait, (text, source))
            except RuntimeError:
                pass

    def stop_task(self) -> None:
        self._stop_flag = True

    def set_threshold(self, db: float) -> None:
        self.threshold_db = float(db)

    def set_wake(self, required: bool) -> None:
        self.wake_required = bool(required)

    def set_muted(self, muted: bool) -> None:
        self.muted = bool(muted)
        if self.mic is not None:
            self.mic.muted = self.muted

    def set_model_choice(self, choice: str) -> None:
        self.model_override = (choice or "auto").strip()
        self._last_model_spec = ""

    def switch_mic(self, spec: str) -> None:
        loop = self.loop
        if loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._switch_mic(spec), loop)
            except RuntimeError:
                pass

    # ---------------- motor
    def _thread_main(self) -> None:
        try:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(self._main())
        except Exception:
            file_log("ENGINE CRASH\n" + traceback.format_exc())
            self.emit(("log", "err", "Motor hatası: " + traceback.format_exc(limit=2)))

    def _ensure_keys(self) -> None:
        for env, fname in (("EVREN_API_KEY", "evren-api-key.txt"), ("NVIDIA_API_KEY", "nvidia-api-key.txt")):
            if not os.environ.get(env):
                try:
                    key = (Path.home() / ".config" / "opencode" / "secrets" / fname).read_text(encoding="utf-8").strip()
                    if key:
                        os.environ[env] = key
                except Exception:
                    pass

    async def _main(self) -> None:
        self._ensure_keys()
        from freefall.audio.stt import make_stt
        from freefall.config import load_config
        from freefall.decide import get_decider
        from freefall.server.session import Session
        from freefall_opencode_model import resolve as _resolve_model

        self._oc_res = _resolve_model(require_image=True)
        cfg = load_config()
        self._cfg = cfg
        self._apply_model_choice(cfg, initial=True)
        self.model_name = self._initial_label()
        stt = make_stt(cfg.stt, cfg)
        decider = get_decider(cfg.decider, cfg)
        self.stt_name = stt.name
        self.decider_name = getattr(decider, "name", cfg.decider)
        session = Session(cfg)
        self._session = session
        await session.call("set_mode", mode="drive")
        self._stop_event = asyncio.Event()
        self._q = asyncio.Queue()
        self.emit(("info", f"Model: {self.model_name}  •  Konuşma: {stt.name}  •  Karar: {self.decider_name}"))

        try:
            idx = resolve_device(self.device_spec)
        except ValueError:
            idx = None
        self.mic = Mic(idx)
        self.mic.muted = self.muted
        self.mic_label = device_label(idx)
        try:
            self.mic.start(self.loop)  # type: ignore[arg-type]
            self.emit(("log", "info", f"Mikrofon: {self.mic_label}"))
        except Exception as exc:
            self.emit(("log", "err", f"Mikrofon açılamadı: {exc!r} — ayarlardan başka cihaz seçin"))

        tasks = [
            asyncio.create_task(self._reader(stt, decider)),
            asyncio.create_task(self._task_loop()),
            asyncio.create_task(self._heartbeat()),
            asyncio.create_task(self._model_watch(cfg)),
        ]
        self.ready.set()
        self.emit(("ready", None))
        try:
            await self._stop_event.wait()
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                if self.mic is not None:
                    self.mic.stop()
            except Exception:
                pass
            try:
                await session.close()
            except Exception:
                pass

    # ---------------- model seçimi
    def _chain(self) -> list[dict]:
        from freefall_fallback import candidates

        chain = candidates(self._oc_res)
        choice = self.model_override or "auto"
        if choice == "active":
            active = next((c for c in chain if self._oc_res and c["spec"] == self._oc_res.get("spec")), None)
            if active is not None:
                chain = [active] + [c for c in chain if c["spec"] != active["spec"]]
        elif choice not in ("auto", "otomatik", ""):
            chosen = next((c for c in chain if c["spec"] == choice or c["label"] == choice), None)
            if chosen is None:
                chosen = {"label": choice, "spec": choice, "base_url": "", "key": "", "vendor": choice.split(":", 1)[0]}
            chain = [chosen] + [c for c in chain if c["spec"] != chosen["spec"]]
        return chain

    def _apply_model_choice(self, cfg, initial: bool = False) -> None:
        from freefall_fallback import apply_candidate

        chain = self._chain()
        if not chain:
            return
        cand = chain[0]
        apply_candidate(cfg, cand)
        self.model_name = cand["label"]
        self._last_model_spec = cand["spec"]

    def _initial_label(self) -> str:
        chain = self._chain()
        return chain[0]["label"] if chain else "—"

    def _attempt_plan(self) -> list[dict]:
        chain = self._chain()
        if not chain:
            return []
        plan: list[dict] = []
        for i, cand in enumerate(chain):
            plan.extend([cand] * (3 if i == 0 else 1))
        return plan

    def _switch_model(self, cand: dict) -> None:
        if self._cfg is None:
            return
        try:
            from freefall_fallback import apply_candidate

            apply_candidate(self._cfg, cand)
            self.model_name = cand["label"]
            self.emit(("model_changed", {"label": cand["label"]}))
        except Exception as exc:
            self.emit(("log", "err", f"Model değiştirilemedi: {exc!r}"))

    async def _model_watch(self, cfg) -> None:
        """OpenCode'da aktif model değişirse seçime göre uyum sağla."""
        from freefall_opencode_model import resolve as _resolve_model

        def key(r: dict) -> tuple:
            return (r.get("active"), r.get("spec"), r.get("base_url"), r.get("key"), r.get("label"))

        current = key(self._oc_res or {})
        while True:
            await asyncio.sleep(10)
            try:
                res = await asyncio.to_thread(_resolve_model, True)
            except Exception:
                continue
            if key(res) == current:
                continue
            prev_label = (self._oc_res or {}).get("label", "")
            self._oc_res = res
            current = key(res)
            self.emit(("info", f"🔄 OpenCode aktif modeli değişti: {prev_label} → {res['label']}"))
            choice = self.model_override or "auto"
            if choice in ("auto", "active"):
                chain = self._chain()
                if chain:
                    self._switch_model(chain[0])
                    self._last_model_spec = ""
            elif res.get("note"):
                self.emit(("log", "err", res["note"]))

    async def _switch_mic(self, spec: str) -> None:
        try:
            idx = resolve_device(spec)
        except ValueError as exc:
            self.emit(("log", "err", f"[mic] {exc}"))
            return
        self.device_spec = spec
        if self.mic is not None:
            self.mic.stop()
        self.mic = Mic(idx)
        self.mic.muted = self.muted
        self.mic_label = device_label(idx)
        try:
            self.mic.start(self.loop)  # type: ignore[arg-type]
            self.emit(("log", "info", f"[mic] {self.mic_label} seçildi"))
        except Exception as exc:
            self.emit(("log", "err", f"[mic] {self.mic_label} açılamadı: {exc!r}"))
        self.emit(("mic_changed", self.mic_label))

    # ---------------- ses
    async def _reader(self, stt, decider) -> None:
        from freefall.audio.voice import VoicePipeline

        def on_final(text: str) -> None:
            text = " ".join((text or "").split())
            if not text:
                return
            self.last_heard = text
            if is_stop(text):
                self._stop_flag = True
                self.emit(("log", "heard", f"🛑 Durdurma: {text}"))
                return
            if self.wake_required and not is_wake(text):
                self.emit(("log", "ignored", f"… {text}"))
                return
            command = (strip_wake(text) if self.wake_required else text).strip(" ,.!?:;-—\t")
            if not command:
                return
            self.emit(("log", "heard", f"🎙 {text}"))
            self.emit(("log", "cmd", f"➤ {command}"))
            self._q.put_nowait((command, "sesli"))

        while True:
            try:
                pipe = VoicePipeline(stt, decider, partial_every_s=1e9, on_final=on_final)
                mic = self.mic
                if mic is None:
                    await asyncio.sleep(0.2)
                    continue
                await pipe.run(mic.chunks())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.emit(("log", "err", f"Ses işleme hatası: {exc!r}"))
            await asyncio.sleep(0.15)

    # ---------------- görev
    async def _run_once(self, session, text: str, source: str, cand: dict) -> dict:
        r = None
        for _ in range(60):
            try:
                r = await session.call("run_task", text=text, mode="drive")
                break
            except Exception as exc:
                if "busy" in str(exc).lower():
                    await asyncio.sleep(0.25)
                    continue
                raise
        if r is None:
            raise RuntimeError("oturum meşgul kaldı")
        tid = r["task_id"]
        title = r.get("title", text)
        self.emit(("log", "task", f"▶ Görev #{tid} ({source}) [{cand.get('label', '')}]: {title}"))
        self.emit(("task_started", {"id": tid, "title": title, "source": source}))
        seen = 0
        notes_all: list[str] = []
        user_stopped = False
        while True:
            await asyncio.sleep(0.3)
            if self._stop_flag:
                self._stop_flag = False
                user_stopped = True
                await session.call("stop")
                self.emit(("log", "info", "⏹ Durdurma gönderildi"))
            t = await session.call("task_status", id=tid)
            notes = t.get("notes") or []
            for n in notes[seen:]:
                self.last_reply = str(n)
                notes_all.append(str(n))
                self.emit(("log", "note", f"💬 {n}"))
            seen = len(notes)
            outcome = str(t.get("outcome") or "")
            if outcome:
                return {"outcome": outcome, "notes": notes_all, "title": title, "id": tid, "user_stopped": user_stopped}

    async def _task_loop(self) -> None:
        from freefall_fallback import is_retryable

        session = self._session
        while True:
            text, source = await self._q.get()
            if is_stop(text):
                self._stop_flag = True
                continue
            try:
                self._stop_flag = False
                self.busy = True
                self.emit(("busy", True))
                plan = self._attempt_plan()
                if not plan:
                    self.emit(("log", "err", "Kullanılabilir model bulunamadı"))
                    self.busy = False
                    self.emit(("busy", False))
                    continue
                first_spec = plan[0]["spec"]
                for idx, cand in enumerate(plan):
                    if cand["spec"] != self._last_model_spec:
                        self._switch_model(cand)
                        self._last_model_spec = cand["spec"]
                    is_retry = idx > 0 and cand["spec"] == first_spec
                    if idx > 0 and cand["spec"] != first_spec:
                        self.emit(("log", "info", f"🔁 Yedek model deneniyor: {cand['label']}"))
                    elif is_retry:
                        self.emit(("log", "info", f"🔁 Tekrar deneniyor ({idx}/2): {cand['label']}"))
                    try:
                        final = await self._run_once(session, text, source, cand)
                    except Exception as exc:
                        final = {"outcome": "stopped", "notes": [str(exc)], "title": text, "id": 0, "user_stopped": False}
                    outcome = final["outcome"]
                    if outcome in ("completed", "needs_input") or final["user_stopped"]:
                        color = "done" if outcome == "completed" else "info" if outcome == "needs_input" else "err"
                        label = {"completed": "✔ Tamamlandı", "needs_input": "💬 Yanıt", "stopped": "⏹ Durduruldu"}.get(
                            outcome, outcome
                        )
                        self.emit(("log", color, f"{label}: {final['title']}"))
                        self.emit(("task_done", {"id": final["id"], "title": final["title"], "outcome": outcome}))
                        break
                    failure = " | ".join(final["notes"]) or "bilinmeyen hata"
                    # Yeniden denenemeyecek bir hata (ör. güvenlik reddi) ise
                    # başka modeli de boşuna denemeyiz.
                    if not is_retryable(failure):
                        self.emit(("log", "err", f"✖ {final['title']}: {failure[:160]}"))
                        self.emit(("task_done", {"id": final["id"], "title": final["title"], "outcome": outcome}))
                        break
                    if idx + 1 < len(plan):
                        self.emit(("log", "err", f"⚠ {cand['label']} başarısız ({failure[:100]})"))
                    else:
                        self.emit(("log", "err", f"✖ Tüm modeller denendi; son hata: {failure[:160]}"))
                        self.emit(("task_done", {"id": final["id"], "title": final["title"], "outcome": outcome}))
                        break
                self.busy = False
                self.emit(("busy", False))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.busy = False
                self.emit(("busy", False))
                self.emit(("log", "err", f"✖ {exc}"))

    async def _heartbeat(self) -> None:
        while True:
            mic = self.mic
            db = mic.level_db if mic is not None else DB_FLOOR
            now = time.monotonic()
            frac = db_to_frac(db)
            if frac >= self.peak or now - self._peak_t > 0.9:
                self.peak = frac
                self._peak_t = now
            if self.muted:
                self.voice_active = False
                self.voice_hold = 0.0
            elif db >= self.threshold_db:
                self.voice_active = True
                self.voice_hold = 0.45
            else:
                self.voice_hold -= 0.05
                if self.voice_hold <= 0:
                    self.voice_active = False
            await asyncio.sleep(0.05)

    def snapshot(self) -> dict:
        mic = self.mic
        db = mic.level_db if mic is not None else DB_FLOOR
        return {
            "db": db,
            "level": db_to_frac(db),
            "peak": self.peak,
            "voice": self.voice_active and not self.muted,
            "muted": self.muted,
            "busy": self.busy,
            "wake_required": self.wake_required,
            "mic_label": self.mic_label,
            "last_heard": self.last_heard,
            "last_reply": self.last_reply,
            "threshold": self.threshold_db,
            "ready": self.ready.is_set(),
            "voice_mode": not self.wake_required,
        }


# ---------------------------------------------------------------- kısayollar
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

VK_SPACE = 0x20
VK_A = 0x41
VK_S = 0x53
VK_M = 0x4D
VK_D = 0x44

HOTKEYS = [
    (1, "show", "Ctrl+Alt+Space", "Pencereyi aç / gizle", MOD_CONTROL | MOD_ALT, VK_SPACE),
    (2, "assistant", "Ctrl+Alt+A", "Asistan modu aç / kapat", MOD_CONTROL | MOD_ALT, VK_A),
    (3, "overlay", "Ctrl+Alt+S", "Ekran çubuğunu aç / kapat", MOD_CONTROL | MOD_ALT, VK_S),
    (4, "mute", "Ctrl+Alt+Shift+M", "Mikrofonu sustur / aç", MOD_CONTROL | MOD_ALT | MOD_SHIFT, VK_M),
    (5, "stop", "Ctrl+Alt+D", "Çalışan görevi durdur", MOD_CONTROL | MOD_ALT, VK_D),
]


class HotkeyThread(threading.Thread):
    def __init__(self, on_hotkey, on_error) -> None:
        super().__init__(name="hotkeys", daemon=True)
        self.on_hotkey = on_hotkey
        self.on_error = on_error
        self.tid = 0

    def run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.tid = kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        for hid, name, label, _desc, mods, vk in HOTKEYS:
            if not user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
                err = ctypes.get_last_error()
                self.on_error(f"Kısayol kaydedilemedi: {label} (hata {err}) — başka bir uygulama kullanıyor olabilir")
        while True:
            r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r <= 0:
                break
            if msg.message == WM_HOTKEY:
                hid = int(msg.wParam)
                for h, name, *_ in HOTKEYS:
                    if h == hid:
                        self.on_hotkey(name)
                        break
        for hid, *_ in HOTKEYS:
            user32.UnregisterHotKey(None, hid)

    def stop(self) -> None:
        if self.tid:
            try:
                ctypes.WinDLL("user32").PostThreadMessageW(self.tid, WM_QUIT, 0, 0)
            except Exception:
                pass


# ---------------------------------------------------------------- tepsi
class Tray:
    def __init__(self, app) -> None:
        self.app = app
        self.icon = None

    def start(self) -> None:
        try:
            import pystray

            image = make_tray_image()

            def on_open(icon, item):
                self.app.after(0, self.app.show_window)

            def on_assistant(icon, item):
                self.app.after(0, self.app.toggle_assistant)

            def on_overlay(icon, item):
                self.app.after(0, self.app.toggle_overlay)

            def on_mute(icon, item):
                self.app.after(0, self.app.toggle_mute)

            def on_stop(icon, item):
                self.app.after(0, self.app.stop_task)

            def on_quit(icon, item):
                self.app.after(0, self.app.quit_app)

            menu = pystray.Menu(
                pystray.MenuItem("Pencereyi Aç", on_open, default=True),
                pystray.MenuItem("Asistan Modu", on_assistant, checked=lambda i: not self.app.engine.wake_required),
                pystray.MenuItem("Ekran Çubuğu", on_overlay, checked=lambda i: bool(self.app.overlay_visible)),
                pystray.MenuItem("Mikrofonu Sustur", on_mute, checked=lambda i: self.app.engine.muted),
                pystray.MenuItem("Görevi Durdur", on_stop),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Çıkış", on_quit),
            )
            self.icon = pystray.Icon("freefall", image, APP_NAME, menu)
            self.icon.run_detached()
        except Exception as exc:
            file_log("tray error: " + repr(exc))

    def notify(self, title: str, message: str) -> None:
        try:
            if self.icon is not None:
                self.icon.notify(message, title)
        except Exception:
            pass

    def stop(self) -> None:
        try:
            if self.icon is not None:
                self.icon.stop()
        except Exception:
            pass

    def refresh(self) -> None:
        try:
            if self.icon is not None:
                self.icon.update_menu()
        except Exception:
            pass


# ---------------------------------------------------------------- GUI
def run_gui(start_hidden: bool = False) -> int:
    import customtkinter as ctk
    import tkinter as tk
    from PIL import ImageTk

    ctk.set_appearance_mode("dark")

    def font(size=13, weight="normal", family=FONT):
        return ctk.CTkFont(family=family, size=size, weight=weight)

    # ============================================================ OVERLAY
    class Overlay(tk.Toplevel):
        """Ekranın ortasında yarı saydam 'dynamic island' çubuğu: yaz ya da konuş."""

        TRANSPARENT = "#010203"
        W = 600
        H_PILL = 58
        H_LINE = 30

        def __init__(self, app: "App") -> None:
            super().__init__()
            self.app = app
            self.overrideredirect(True)
            self.attributes("-topmost", True)
            try:
                self.attributes("-alpha", 0.93)
            except Exception:
                pass
            try:
                self.wm_attributes("-transparentcolor", self.TRANSPARENT)
            except Exception:
                pass
            self.configure(bg=self.TRANSPARENT)
            self._ow, self._oh = self.W, self.H_PILL
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            self._x = (sw - self._ow) // 2
            self._y = int(sh * 0.58)
            self._drag = None
            self._expanded = False
            self._voice_mode = False
            self._state_col = ACCENT
            self._state = ""

            self.canvas = tk.Canvas(self, width=self._ow, height=self._oh, bg=self.TRANSPARENT,
                                    highlightthickness=0, bd=0)
            self.canvas.pack(fill="both", expand=True)
            self._bg_img = None
            self._bg_item = self.canvas.create_image(0, 0, anchor="nw")
            self._dot_id = self.canvas.create_oval(0, 0, 0, 0, fill=ACCENT, outline="")
            self.canvas.bind("<Button-1>", self._start_drag)
            self.canvas.bind("<B1-Motion>", self._on_drag)

            self._placeholder = "Freefall'a yaz ya da konuşmak için 🎙"
            self._show_placeholder = True
            self.entry = tk.Entry(
                self, bg="#0D1524", fg=MUTED, insertbackground=ACCENT, relief="flat", bd=0,
                font=(FONT, 12), highlightthickness=0, selectbackground="#1B3540", selectforeground=TEXT,
            )
            self.entry.insert(0, self._placeholder)
            self.entry.bind("<FocusIn>", self._on_focus_in)
            self.entry.bind("<FocusOut>", self._on_focus_out)
            self.entry.bind("<Return>", self._send)
            self.entry.bind("<Escape>", lambda e: self.app.hide_overlay())

            self._icon_mic = ImageTk.PhotoImage(make_symbol("mic", 19, (234, 241, 255, 255)))
            self._icon_stop = ImageTk.PhotoImage(make_symbol("stop", 19, (8, 24, 22, 255)))
            self._icon_send = ImageTk.PhotoImage(make_symbol("send", 18, (8, 28, 25, 255)))

            self.voice_btn = tk.Canvas(self, width=38, height=38, bg=TRANSPARENT_BG, highlightthickness=0,
                                       cursor="hand2")
            self._vb_bg = self.voice_btn.create_oval(0, 0, 0, 0, fill="#182338", outline="")
            self._vb_img = self.voice_btn.create_image(19, 19, image=self._icon_mic)
            self.voice_btn.bind("<Button-1>", lambda e: self._toggle_voice_mode())

            self.send_btn = tk.Canvas(self, width=38, height=38, bg=TRANSPARENT_BG, highlightthickness=0,
                                      cursor="hand2")
            self._sb_bg = self.send_btn.create_oval(0, 0, 0, 0, fill=ACCENT, outline="")
            self.send_btn.create_image(19, 19, image=self._icon_send)
            self.send_btn.bind("<Button-1>", self._send)

            self.line_lbl = tk.Label(self, text="", bg="#0D1524", fg=MUTED, font=(FONT, 10),
                                     anchor="w", justify="left")
            self._collapse_job = None
            self._last_reply = ""
            self._last_heard = ""
            self._render()

        # ---------------- çizim
        def _render(self) -> None:
            w, h = self._ow, self._oh
            pill = make_pill(w, h, (13, 21, 36, 242), (52, 74, 104, 255), 28)
            self._bg_img = ImageTk.PhotoImage(pill)
            self.canvas.itemconfigure(self._bg_item, image=self._bg_img)
            self.canvas.configure(width=w, height=h)
            self.geometry(f"{w}x{h}+{self._x}+{self._y}")
            py = (self.H_PILL - 38) // 2
            self.canvas.coords(self._dot_id, 20, self.H_PILL // 2 - 5, 30, self.H_PILL // 2 + 5)
            self.canvas.itemconfigure(self._dot_id, fill=self._state_col)
            self.entry.place(x=44, y=py + 3, width=self.W - 44 - 96, height=32)
            self.voice_btn.place(x=self.W - 92, y=py, width=38, height=38)
            self.send_btn.place(x=self.W - 50, y=py, width=38, height=38)
            self.voice_btn.coords(self._vb_bg, 0, 0, 37, 37)
            self.voice_btn.coords(self._vb_img, 19, 19)
            self.send_btn.coords(self._sb_bg, 0, 0, 37, 37)
            if self._voice_mode:
                self.voice_btn.itemconfigure(self._vb_bg, fill=ACCENT)
                self.voice_btn.itemconfigure(self._vb_img, image=self._icon_stop)
            else:
                self.voice_btn.itemconfigure(self._vb_bg, fill="#182338")
                self.voice_btn.itemconfigure(self._vb_img, image=self._icon_mic)
            if self._expanded:
                self.line_lbl.place(x=48, y=self.H_PILL - 6, width=self.W - 70, height=22)
            else:
                self.line_lbl.place_forget()

        def _expand(self, on: bool) -> None:
            if on == self._expanded:
                return
            self._expanded = on
            self._oh = self.H_PILL + (self.H_LINE if on else 0)
            self._render()

        # ---------------- sürükleme
        def _start_drag(self, e) -> None:
            self._drag = (e.x_root - self.winfo_x(), e.y_root - self.winfo_y())

        def _on_drag(self, e) -> None:
            if self._drag:
                self._x = e.x_root - self._drag[0]
                self._y = e.y_root - self._drag[1]
                self.geometry(f"+{self._x}+{self._y}")

        # ---------------- giriş
        def _on_focus_in(self, e=None) -> None:
            if self._show_placeholder:
                self._show_placeholder = False
                self.entry.delete(0, "end")
                self.entry.configure(fg=TEXT)

        def _on_focus_out(self, e=None) -> None:
            if not self.entry.get().strip():
                self._show_placeholder = True
                self.entry.delete(0, "end")
                self.entry.insert(0, self._placeholder)
                self.entry.configure(fg=MUTED)

        def _send(self, e=None) -> None:
            if self._show_placeholder:
                return
            text = self.entry.get().strip()
            if not text:
                return
            self.entry.delete(0, "end")
            self._show_placeholder = True
            self.entry.insert(0, self._placeholder)
            self.entry.configure(fg=MUTED)
            self.app.submit_text(text, "yazılı")

        # ---------------- konuşma modu
        def _toggle_voice_mode(self) -> None:
            self._voice_mode = not self._voice_mode
            self._placeholder = (
                "Dinliyorum… konuş (durdurmak için ⏹)" if self._voice_mode else "Freefall'a yaz ya da konuşmak için 🎙"
            )
            if self._show_placeholder:
                self.entry.delete(0, "end")
                self.entry.insert(0, self._placeholder)
            self._render()
            self.app.set_voice_mode(self._voice_mode)

        def set_voice_mode(self, on: bool) -> None:
            if on != self._voice_mode:
                self._toggle_voice_mode()

        # ---------------- durum
        def _set_line(self, text: str, color: str = MUTED) -> None:
            text = " ".join((text or "").split())
            if len(text) > 100:
                text = text[:97] + "…"
            self.line_lbl.configure(text=text, fg=color)
            self._expand(bool(text))

        def _schedule_collapse(self) -> None:
            try:
                if self._collapse_job:
                    self.after_cancel(self._collapse_job)
            except Exception:
                pass
            self._collapse_job = self.after(10000, self._collapse_line)

        def _collapse_line(self) -> None:
            if not self.app.engine.busy:
                self._set_line("")

        def update_state(self, snap: dict) -> None:
            if snap["muted"]:
                col = MUTED
            elif snap["busy"]:
                col = WARN
            elif snap["voice"]:
                col = (214, 255, 248)
            elif snap["voice_mode"]:
                col = ACCENT
            else:
                col = ACCENT2
            if col != self._state_col:
                self._state_col = col
                self.canvas.itemconfigure(self._dot_id, fill=col)
            reply = snap.get("last_reply") or ""
            heard = snap.get("last_heard") or ""
            if snap["busy"]:
                if self._state != "busy":
                    self._state = "busy"
                    self._set_line("çalışıyor…", WARN)
            elif reply and reply != self._last_reply:
                self._last_reply = reply
                self._last_heard = heard
                self._state = "reply"
                self._set_line("Asistan: " + reply, TEXT)
                self._schedule_collapse()
            elif heard and heard != self._last_heard and snap["voice"]:
                self._last_heard = heard
                self._state = "heard"
                self._set_line("Sen: " + heard, ACCENT)
                self._schedule_collapse()
            elif not snap["busy"] and self._state == "busy":
                self._state = ""
                self._set_line("")

        def show_soft(self) -> None:
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self.after(200, self.lift)  # ikinci lift: bazi pencereler ilk açılışta arkada kalır

    TRANSPARENT_BG = "#010203"

    # ============================================================ APP
    class App(ctk.CTk):
        def __init__(self) -> None:
            super().__init__(fg_color=BG)
            self.title(APP_NAME)
            self.geometry("1200x880+20+10")
            self.minsize(1080, 820)
            self.app_cfg = load_app_config()
            self.events: queue.Queue = queue.Queue()
            self.engine = Engine(self.app_cfg, self.events.put)
            self.overlay: Overlay | None = None
            self.overlay_visible = bool(self.app_cfg.get("overlay", True))
            self._log_lines: list[tuple[str, str]] = []
            self._closing = False
            self._tray_hint_shown = False
            self._dev_label_to_idx: dict[str, int] = {}
            self._model_map: dict[str, str] = {}
            self._last_mic_label = ""
            self._meter_img = None
            self._meter_last = None
            self._meter_size = (0, 0)

            self._build_ui()

            self.protocol("WM_DELETE_WINDOW", self.hide_window)
            self.bind("<Escape>", lambda e: self.hide_window())

            self.engine.start()
            self.tray = Tray(self)
            self.tray.start()

            self.hotkeys = HotkeyThread(self._on_hotkey, lambda msg: self.events.put(("log", "err", msg)))
            self.hotkeys.start()

            self.overlay = Overlay(self)
            self.after(300, lambda: self.set_overlay(self.overlay_visible))
            if start_hidden:
                self.withdraw()
                self._tray_hint_shown = True
            self.after(50, self._tick)

        # ---------------- arayüz
        def _build_ui(self) -> None:
            self.grid_columnconfigure(0, weight=0, minsize=432)
            self.grid_columnconfigure(1, weight=1)
            self.grid_rowconfigure(1, weight=1)

            # ---- başlık
            header = ctk.CTkFrame(self, fg_color="transparent")
            header.grid(row=0, column=0, columnspan=2, sticky="ew", padx=28, pady=(20, 10))

            logo_img = ImageTk.PhotoImage(make_logo(62))
            logo = tk.Label(header, image=logo_img, bg=BG, bd=0, highlightthickness=0)
            logo.image = logo_img
            logo.pack(side="left")

            title_box = ctk.CTkFrame(header, fg_color="transparent")
            title_box.pack(side="left", padx=(16, 0))
            ctk.CTkLabel(
                title_box, text="FREEFALL", font=font(30, "bold", FONT_DISPLAY), text_color=TEXT, height=32,
            ).pack(anchor="w")
            ctk.CTkLabel(
                title_box, text="Sesli & Yazılı Masaüstü Asistanı", font=font(13), text_color=MUTED,
            ).pack(anchor="w")

            self.status_pill = ctk.CTkLabel(
                header, text="● Başlatılıyor…", font=font(13, "bold"), text_color=WARN,
                fg_color=CARD2, corner_radius=18, padx=18, pady=9,
            )
            self.status_pill.pack(side="right", padx=(0, 4))

            # ---- sol sütun
            left = ctk.CTkFrame(self, fg_color="transparent")
            left.grid(row=1, column=0, sticky="nsew", padx=(28, 10), pady=(4, 22))
            left.grid_columnconfigure(0, weight=1)

            # Mikrofon kartı
            mic_card = ctk.CTkFrame(left, fg_color=CARD, corner_radius=20, border_width=1, border_color=BORDER)
            mic_card.grid(row=0, column=0, sticky="ew")
            mic_card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                mic_card, text="M İ K R O F O N", font=font(11, "bold"), text_color=MUTED,
            ).grid(row=0, column=0, sticky="w", padx=20, pady=(16, 2))
            self.mic_switch = ctk.CTkSwitch(
                mic_card, text="Sustur", width=92, progress_color=DANGER, button_color=TEXT,
                button_hover_color=TEXT, fg_color="#2A3A55", font=font(12), text_color=TEXT,
                command=self._on_mute_switch,
            )
            self.mic_switch.grid(row=0, column=1, sticky="e", padx=(0, 16), pady=(16, 2))

            self.device_menu = ctk.CTkOptionMenu(
                mic_card, values=["Mikrofon aranıyor…"], fg_color=CARD2, button_color=CARD2,
                button_hover_color="#26364F", dropdown_fg_color=CARD2, dropdown_hover_color="#26364F",
                text_color=TEXT, dropdown_text_color=TEXT, font=font(12),
                corner_radius=12, height=36, command=self._on_device_pick, dynamic_resizing=False,
            )
            self.device_menu.grid(row=1, column=0, columnspan=2, sticky="ew", padx=18, pady=(4, 10))
            self._fill_devices()

            self.meter_lbl = tk.Label(mic_card, bg=CARD, bd=0, highlightthickness=0)
            self.meter_lbl.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 0))
            self.meter_lbl.bind("<Configure>", lambda e: self._meter_redraw(force=True))

            row = ctk.CTkFrame(mic_card, fg_color="transparent")
            row.grid(row=3, column=0, columnspan=2, sticky="ew", padx=18, pady=(2, 0))
            self.db_label = ctk.CTkLabel(row, text="-60.0 dB", font=font(15, "bold", MONO), text_color=TEXT)
            self.db_label.pack(side="left")
            self.voice_badge = ctk.CTkLabel(
                row, text="● Sessiz", font=font(12, "bold"), text_color=MUTED, fg_color=CARD2,
                corner_radius=13, padx=14, pady=6,
            )
            self.voice_badge.pack(side="right")

            thr_row = ctk.CTkFrame(mic_card, fg_color="transparent")
            thr_row.grid(row=4, column=0, columnspan=2, sticky="ew", padx=20, pady=(12, 0))
            ctk.CTkLabel(thr_row, text="Ses eşiği", font=font(12), text_color=MUTED).pack(side="left")
            self.thr_label = ctk.CTkLabel(
                thr_row, text=f"{self.engine.threshold_db:.0f} dB", font=font(12, "bold"), text_color=ACCENT,
            )
            self.thr_label.pack(side="right")
            self.thr_slider = ctk.CTkSlider(
                mic_card, from_=DB_FLOOR, to=-15.0, number_of_steps=45, height=18,
                progress_color=ACCENT, button_color=ACCENT, button_hover_color="#7AF2E1", fg_color="#243550",
                command=self._on_threshold,
            )
            self.thr_slider.set(self.engine.threshold_db)
            self.thr_slider.grid(row=5, column=0, columnspan=2, sticky="ew", padx=18, pady=(6, 12))

            # Modlar kartı
            modes_card = ctk.CTkFrame(left, fg_color=CARD, corner_radius=20, border_width=1, border_color=BORDER)
            modes_card.grid(row=1, column=0, sticky="ew", pady=(14, 0))
            modes_card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                modes_card, text="M O D L A R", font=font(11, "bold"), text_color=MUTED,
            ).grid(row=0, column=0, sticky="w", padx=20, pady=(16, 8))

            self.assist_switch = ctk.CTkSwitch(
                modes_card, text="Asistan Modu", font=font(13, "bold"), text_color=TEXT, progress_color=ACCENT,
                button_color=TEXT, fg_color="#2A3A55", command=self._on_assist_switch,
            )
            self.assist_switch.grid(row=1, column=0, sticky="w", padx=20, pady=(2, 0))
            self.assist_switch.select() if not self.engine.wake_required else self.assist_switch.deselect()
            ctk.CTkLabel(
                modes_card, text="Açık: doğrudan konuş, uyandırma gerekmez.\nKapalı: önce “Freefall” veya “Asistan” de.",
                font=font(11), text_color=MUTED, justify="left",
            ).grid(row=2, column=0, sticky="w", padx=20, pady=(2, 8))

            self.overlay_switch = ctk.CTkSwitch(
                modes_card, text="Ekran Çubuğu", font=font(13, "bold"), text_color=TEXT, progress_color=ACCENT2,
                button_color=TEXT, fg_color="#2A3A55", command=self._on_overlay_switch,
            )
            self.overlay_switch.grid(row=3, column=0, sticky="w", padx=20, pady=(2, 0))
            self.overlay_switch.select() if self.app_cfg.get("overlay", True) else self.overlay_switch.deselect()
            ctk.CTkLabel(
                modes_card, text="Ekranın ortasında yarı saydam çubuk: yaz ya da 🎙 ile konuş.",
                font=font(11), text_color=MUTED, justify="left",
            ).grid(row=4, column=0, sticky="w", padx=20, pady=(2, 10))

            ctk.CTkLabel(
                modes_card, text="Y A P A Y   Z E K A", font=font(11, "bold"), text_color=MUTED,
            ).grid(row=5, column=0, sticky="w", padx=20, pady=(4, 4))
            self._build_model_map()
            self.model_menu = ctk.CTkOptionMenu(
                modes_card, values=list(self._model_map.keys()), fg_color=CARD2, button_color=CARD2,
                button_hover_color="#26364F", dropdown_fg_color=CARD2, dropdown_hover_color="#26364F",
                text_color=TEXT, dropdown_text_color=TEXT, font=font(12),
                corner_radius=12, height=36, command=self._on_model_pick, dynamic_resizing=False,
            )
            self.model_menu.grid(row=6, column=0, sticky="ew", padx=18, pady=(0, 6))
            self.model_menu.set(self._model_label_for(self.app_cfg.get("model_choice") or "auto"))
            ctk.CTkLabel(
                modes_card, text="Kota/zaman aşımında aynı model 2 kez tekrarlanır, sonra yedek modeller denenir.",
                font=font(11), text_color=MUTED, justify="left", wraplength=380,
            ).grid(row=7, column=0, sticky="w", padx=20, pady=(0, 12))

            keys_text = "\n".join(f"  {label:<18} {desc}" for _i, _n, label, desc, *_ in HOTKEYS)
            ctk.CTkLabel(
                modes_card, text="K I S A Y O L L A R\n" + keys_text, font=font(10, "normal", MONO),
                text_color="#9DB0CD", justify="left", fg_color=CARD2, corner_radius=14, padx=14, pady=10,
            ).grid(row=8, column=0, sticky="ew", padx=18, pady=(0, 12))

            # ---- sağ sütun
            right = ctk.CTkFrame(self, fg_color="transparent")
            right.grid(row=1, column=1, sticky="nsew", padx=(10, 28), pady=(4, 22))
            right.grid_columnconfigure(0, weight=1)
            right.grid_rowconfigure(1, weight=1)

            cmd_card = ctk.CTkFrame(right, fg_color=CARD, corner_radius=20, border_width=1, border_color=BORDER)
            cmd_card.grid(row=0, column=0, sticky="ew")
            cmd_card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                cmd_card, text="K O M U T   Y A Z", font=font(11, "bold"), text_color=MUTED,
            ).grid(row=0, column=0, sticky="w", padx=20, pady=(16, 8))
            entry_row = ctk.CTkFrame(cmd_card, fg_color="transparent")
            entry_row.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 16))
            entry_row.grid_columnconfigure(0, weight=1)
            self.entry = ctk.CTkEntry(
                entry_row, placeholder_text="Örn. Notepad'i aç ve içine merhaba yaz", height=46,
                fg_color=CARD2, border_color="#2A3B56", border_width=1, corner_radius=14, text_color=TEXT,
                placeholder_text_color=MUTED, font=font(13),
            )
            self.entry.grid(row=0, column=0, sticky="ew")
            self.entry.bind("<Return>", lambda e: self.send_text(self.entry.get(), "yazılı"))
            self.send_btn = ctk.CTkButton(
                entry_row, text="Gönder  ➤", width=126, height=46, corner_radius=14, fg_color=ACCENT,
                hover_color="#2CC9B5", text_color="#04211D", font=font(13, "bold"),
                command=lambda: self.send_text(self.entry.get(), "yazılı"),
            )
            self.send_btn.grid(row=0, column=1, padx=(10, 0))

            log_card = ctk.CTkFrame(right, fg_color=CARD, corner_radius=20, border_width=1, border_color=BORDER)
            log_card.grid(row=1, column=0, sticky="nsew", pady=(14, 0))
            log_card.grid_columnconfigure(0, weight=1)
            log_card.grid_rowconfigure(1, weight=1)
            lh = ctk.CTkFrame(log_card, fg_color="transparent")
            lh.grid(row=0, column=0, sticky="ew", padx=20, pady=(14, 6))
            ctk.CTkLabel(lh, text="E T K İ N L İ K", font=font(11, "bold"), text_color=MUTED).pack(side="left")
            ctk.CTkButton(
                lh, text="Temizle", width=76, height=28, corner_radius=10, fg_color=CARD2, hover_color="#26364F",
                text_color=MUTED, font=font(11), command=self._clear_log,
            ).pack(side="right")
            self.logbox = ctk.CTkTextbox(
                log_card, fg_color="#0C1321", border_width=1, border_color="#1A2740", corner_radius=14,
                text_color=TEXT, font=font(12, "normal", MONO), wrap="word", activate_scrollbars=True,
                scrollbar_button_color="#243550", scrollbar_button_hover_color="#35506E",
            )
            self.logbox.grid(row=1, column=0, sticky="nsew", padx=16, pady=(2, 16))
            self.logbox._textbox.configure(spacing1=2, spacing3=2)
            self._log_tags = {
                "heard": ACCENT, "cmd": ACCENT2, "task": TEXT, "note": WARN, "done": GOOD, "err": DANGER,
                "info": MUTED, "ignored": "#5B6C86", "user": "#A8B8D2",
            }
            for tag, col in self._log_tags.items():
                self.logbox.tag_config(tag, foreground=col)

            self.footer = ctk.CTkLabel(
                self, text=self._footer_text(), font=font(11), text_color="#5C6E8C",
            )
            self.footer.grid(row=2, column=0, columnspan=2, pady=(0, 12))

        # ---------------- model seçimi
        def _build_model_map(self) -> None:
            self._model_map = {label: key for label, key in MODELLER}
            try:
                from freefall_fallback import candidates

                extra = {
                    "gemini/gemini-3.5-flash-lite": "gemini:gemini-3.5-flash-lite",
                    "evren/deepseek-v4.1-flash": "openai-compatible:deepseek-v4.1-flash",
                    "nvidia/nemotron-3.5-super-vl-120b-a12b": "openai-compatible:nvidia/nemotron-3.5-super-vl-120b-a12b",
                    "openrouter/anthropic/claude-haiku-5.5": "openrouter:anthropic/claude-haiku-5.5",
                }
                specs = {c["label"]: c["spec"] for c in candidates(None)}
                for label, spec in extra.items():
                    if label in specs:
                        self._model_map[label] = spec
            except Exception:
                pass

        def _model_label_for(self, choice: str) -> str:
            if not choice or choice in ("auto", "otomatik"):
                return MODELLER[0][0]
            if choice == "active":
                return MODELLER[1][0]
            for label, spec in self._model_map.items():
                if spec == choice:
                    return label
            return MODELLER[0][0]

        def _on_model_pick(self, label: str) -> None:
            spec = self._model_map.get(label, "auto")
            self.app_cfg["model_choice"] = spec
            save_app_config(self.app_cfg)
            self.engine.set_model_choice(spec)
            self._append_log("info", f"Model seçimi: {label}")

        def _footer_text(self) -> str:
            model = "OpenCode aktif modeli aranıyor…"
            try:
                model = self.engine.model_name or model
            except Exception:
                pass
            return f"Freefall Asistan 1.0  •  Model: {model}  •  Gemini STT (tr)"

        # ---------------- cihazlar
        def _fill_devices(self) -> None:
            import sounddevice as sd

            devices = input_devices()
            self._dev_label_to_idx = {}
            labels = []
            cur_idx = None
            try:
                cur_idx = resolve_device(self.engine.device_spec)
            except ValueError:
                cur_idx = None
            try:
                default_idx = sd.default.device[0]
            except Exception:
                default_idx = None
            for i, name, host in devices:
                label = f"{i} · {name[:36]}  [{host}]"
                self._dev_label_to_idx[label] = i
                labels.append(label)
            if not labels:
                labels = ["Girdi cihazı bulunamadı"]
            try:
                self.device_menu.configure(values=labels)
            except Exception:
                pass
            target = cur_idx if cur_idx is not None else default_idx
            for label, i in self._dev_label_to_idx.items():
                if i == target:
                    try:
                        self.device_menu.set(label)
                    except Exception:
                        pass
                    break

        def _on_device_pick(self, choice: str) -> None:
            idx = self._dev_label_to_idx.get(choice)
            if idx is None:
                return
            self.app_cfg["device"] = idx
            save_app_config(self.app_cfg)
            self.engine.switch_mic(str(idx))
            self._append_log("info", f"Mikrofon seçildi: {choice}")

        # ---------------- kontroller
        def _on_threshold(self, value: float) -> None:
            db = round(float(value) * 2) / 2
            self.thr_label.configure(text=f"{db:.0f} dB")
            self.engine.set_threshold(db)
            self.app_cfg["threshold_db"] = db

        def _on_mute_switch(self) -> None:
            self.set_muted(bool(self.mic_switch.get()))

        def _on_assist_switch(self) -> None:
            self.set_assistant(bool(self.assist_switch.get()))

        def _on_overlay_switch(self) -> None:
            self.set_overlay(bool(self.overlay_switch.get()))

        def _on_hotkey(self, name: str) -> None:
            self.events.put(("hotkey", name))

        def set_muted(self, muted: bool) -> None:
            self.engine.set_muted(muted)
            self.app_cfg["muted"] = muted
            save_app_config(self.app_cfg)
            if bool(self.mic_switch.get()) != muted:
                self.mic_switch.select() if muted else self.mic_switch.deselect()
            self._append_log("info", "Mikrofon susturuldu" if muted else "Mikrofon açıldı")
            self.tray.refresh()

        def toggle_mute(self) -> None:
            self.set_muted(not self.engine.muted)

        def set_assistant(self, on: bool) -> None:
            self.engine.set_wake(not on)
            self.app_cfg["wake_required"] = not on
            save_app_config(self.app_cfg)
            if bool(self.assist_switch.get()) != on:
                self.assist_switch.select() if on else self.assist_switch.deselect()
            self._append_log(
                "info",
                "Asistan modu AÇIK — doğrudan konuşabilirsin" if on else "Asistan modu kapalı — 'Freefall' veya 'Asistan' ile başla",
            )
            self.tray.refresh()

        def toggle_assistant(self) -> None:
            self.set_assistant(self.engine.wake_required)

        def set_voice_mode(self, on: bool) -> None:
            self.set_assistant(bool(on))
            self._append_log("info", "Ekran çubuğu: konuşma modu AÇIK" if on else "Ekran çubuğu: konuşma modu kapalı")

        def hide_overlay(self) -> None:
            self.set_overlay(False)

        def set_overlay(self, on: bool) -> None:
            self.app_cfg["overlay"] = on
            save_app_config(self.app_cfg)
            if bool(self.overlay_switch.get()) != on:
                self.overlay_switch.select() if on else self.overlay_switch.deselect()
            if self.overlay is not None:
                try:
                    if on:
                        self.overlay.show_soft()
                    else:
                        self.overlay.withdraw()
                except Exception as exc:
                    file_log("set_overlay: " + repr(exc))
            self.overlay_visible = on
            self.tray.refresh()

        def toggle_overlay(self, force=None) -> None:
            self.set_overlay((not self.overlay_visible) if force is None else bool(force))

        def stop_task(self) -> None:
            self.engine.stop_task()
            self._append_log("info", "Durdurma istendi")

        def submit_text(self, text: str, source: str) -> None:
            text = (text or "").strip()
            if not text:
                return
            if is_stop(text):
                self.stop_task()
                return
            if is_wake(text):
                text = strip_wake(text).strip(" ,.!?:;-—\t") or text
            self.engine.last_heard = text
            self._append_log("cmd", f"➤ {text}")
            self.engine.submit(text, source)

        def send_text(self, text: str, source: str) -> None:
            text = (text or "").strip()
            if not text:
                return
            if getattr(self, "entry", None) is not None and self.entry.get().strip():
                self.entry.delete(0, "end")
            self.submit_text(text, source)

        def _clear_log(self) -> None:
            self._log_lines.clear()
            self.logbox.delete("1.0", "end")

        def _append_log(self, kind: str, text: str) -> None:
            kind = kind if kind in self._log_tags else "info"
            line = f"[{time.strftime('%H:%M:%S')}] {text}"
            self._log_lines.append((kind, line))
            if len(self._log_lines) > 600:
                self._log_lines = self._log_lines[-400:]
                self.logbox.delete("1.0", "end")
                for k, l in self._log_lines:
                    self.logbox.insert("end", l + "\n", k)
            else:
                self.logbox.insert("end", line + "\n", kind)
            self.logbox.see("end")

        # ---------------- pencere / tepsi
        def show_window(self) -> None:
            try:
                self.deiconify()
                self.lift()
                self.attributes("-topmost", True)
                self.after(160, lambda: self.attributes("-topmost", False))
                self.focus_force()
            except Exception:
                pass

        def hide_window(self) -> None:
            if self._closing:
                return
            self.withdraw()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.notify(APP_NAME, "Arka planda çalışıyorum. Açmak için Ctrl+Alt+Space.")

        def quit_app(self) -> None:
            if self._closing:
                return
            self._closing = True
            try:
                self.app_cfg["threshold_db"] = self.engine.threshold_db
                save_app_config(self.app_cfg)
            except Exception:
                pass
            for fn in (self.hotkeys.stop, self.engine.shutdown, self.tray.stop):
                try:
                    fn()
                except Exception:
                    pass
            try:
                if self.overlay is not None:
                    self.overlay.destroy()
            except Exception:
                pass
            try:
                self.destroy()
            except Exception:
                pass

        # ---------------- ölçer
        def _meter_redraw(self, snap: dict | None = None, force: bool = False) -> None:
            if snap is None:
                snap = self._last_snap if hasattr(self, "_last_snap") else None
            if snap is None:
                return
            try:
                w = max(200, self.meter_lbl.winfo_width())
                h = 58
            except Exception:
                return
            key = (
                w,
                round(snap["level"], 2),
                round(snap["peak"], 2),
                round(snap["threshold"]),
                snap["voice"],
                snap["muted"],
            )
            if not force and key == self._meter_last:
                return
            self._meter_last = key
            img = render_meter(w, h, snap["level"], db_to_frac(snap["threshold"]), snap["voice"], snap["muted"], snap["peak"])
            self._meter_img = ImageTk.PhotoImage(img)
            self.meter_lbl.configure(image=self._meter_img)

        # ---------------- olay döngüsü
        def _tick(self) -> None:
            if self._closing:
                return
            while True:
                try:
                    ev = self.events.get_nowait()
                except queue.Empty:
                    break
                self._handle_event(ev)
            snap = self.engine.snapshot()
            self._last_snap = snap
            self._update_live(snap)
            self.after(55, self._tick)

        def _handle_event(self, ev) -> None:
            kind = ev[0]
            if kind == "log":
                self._append_log(ev[1], ev[2])
            elif kind == "info":
                self._append_log("info", ev[1])
            elif kind == "mic_changed":
                self._append_log("info", f"Mikrofon: {ev[1]}")
                self._fill_devices()
            elif kind == "hotkey":
                name = ev[1]
                if name == "show":
                    if self.winfo_viewable():
                        self.hide_window()
                    else:
                        self.show_window()
                elif name == "assistant":
                    self.toggle_assistant()
                elif name == "overlay":
                    self.toggle_overlay()
                elif name == "mute":
                    self.toggle_mute()
                elif name == "stop":
                    self.stop_task()
            elif kind == "model_changed":
                try:
                    self.footer.configure(text=self._footer_text())
                except Exception:
                    pass
            elif kind == "ready":
                self._append_log("info", "Hazır — dinliyorum")
                try:
                    self.footer.configure(text=self._footer_text())
                except Exception:
                    pass

        def _update_live(self, snap: dict) -> None:
            muted, voice, busy = snap["muted"], snap["voice"], snap["busy"]
            self._meter_redraw(snap)
            self.db_label.configure(
                text=f"{snap['db']:6.1f} dB", text_color=DANGER if muted else (ACCENT if voice else TEXT)
            )
            if muted:
                badge, col, bg = "● Susturuldu", MUTED, CARD2
            elif voice:
                badge, col, bg = "● KONUŞMA ALGILANDI", "#04211D", ACCENT
            else:
                badge, col, bg = "● Sessiz", MUTED, CARD2
            if self.voice_badge.cget("text") != badge:
                self.voice_badge.configure(text=badge, text_color=col, fg_color=bg)

            if muted:
                pill, pcol, pbg = "● Susturuldu", MUTED, CARD2
            elif not snap["ready"]:
                pill, pcol, pbg = "● Başlatılıyor…", WARN, CARD2
            elif busy:
                pill, pcol, pbg = "● Çalışıyor…", WARN, "#3A2C14"
            elif snap["wake_required"]:
                pill, pcol, pbg = "● Uyandırma bekleniyor", ACCENT2, VIOLET_DIM
            else:
                pill, pcol, pbg = "● Asistan modu · dinliyor", ACCENT, ACCENT_DIM
            if self.status_pill.cget("text") != pill:
                self.status_pill.configure(text=pill, text_color=pcol, fg_color=pbg)

            if self.overlay is not None:
                try:
                    self.overlay.update_state(snap)
                except Exception:
                    pass

    app = App()
    app.mainloop()
    return 0


# ---------------------------------------------------------------- başlatma
def _single_instance_guard():
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, "Local\\FreefallAsistanGUI")
        if not handle:
            return True
        if ctypes.get_last_error() == 183:
            return None
        return handle
    except Exception:
        return True


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--tray", action="store_true", help="gizli (tepsi) başla")
    args, _ = parser.parse_known_args()
    guard = _single_instance_guard()
    if guard is None:
        file_log("already running: second instance exits")
        return 0
    try:
        return run_gui(start_hidden=bool(args.tray))
    except Exception:
        file_log("GUI CRASH\n" + traceback.format_exc())
        raise


if __name__ == "__main__":
    raise SystemExit(main())
