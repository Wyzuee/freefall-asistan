"""Freefall Asistan — masaüstü uygulaması (CustomTkinter + sistem tepsisi).

Özellikler
  - Arka planda çalışır (sistem tepsisi simgesi), pencere kapatınca tepsiye küçülür
  - Global kısayollar (Win32 RegisterHotKey):
      Ctrl+Alt+Space  pencereyi aç/gizle
      Ctrl+Alt+A      Asistan modu (uyandırma kelimesiz sürekli dinleme) aç/kapat
      Ctrl+Alt+S      Ekranda yazılı asistan (overlay) aç/kapat
      Ctrl+Alt+M      Mikrofonu sustur / aç
      Ctrl+Alt+D      Çalışan görevi durdur
  - Mikrofon seçimi, ses eşiği (dB) ayarı, canlı ses seviyesi çubuğu
  - "Konuşma algılandı" göstergesi (eşik üstü ses algılanınca parlar)
  - Yazılı komut kutusu + etkinlik günlüğü
  - Ekranda yazılı asistan: sürüklenebilir, her zaman üstte küçük panel
    (durum, ses çubuğu, son duyulan/yanıt, yazılı komut girişi)

Çalıştırma:  pythonw freefall_gui.py [--tray]   (--tray: gizli başlar)
"""

from __future__ import annotations

import argparse
import array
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
LOCK_PATH = APP_DIR / "instance.lock"

DB_FLOOR = -60.0
DB_CEIL = -12.0
BAR_COUNT = 34

WAKE_WORDS = ("freefall", "free fall", "free-fall", "asistan")
STOP_WORDS = {"dur", "durdur", "iptal", "kes", "sus", "stop"}

# ---------------------------------------------------------------- görsel tema
BG = "#080b12"
CARD = "#101624"
CARD2 = "#161e30"
BORDER = "#1f2c44"
ACCENT = "#35e0c8"
ACCENT_DIM = "#123c3a"
ACCENT2 = "#8b7bff"
VIOLET_DIM = "#241f4a"
TEXT = "#e9effc"
MUTED = "#7b8aa5"
WARN = "#ffb454"
DANGER = "#ff5d73"
GOOD = "#5ee08a"
FONT = "Segoe UI"

DEFAULTS = {
    "device": "Realtek",
    "threshold_db": -45.0,
    "wake_required": True,
    "overlay": True,
    "muted": False,
}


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


# ------------------------------------------------------------------- yardımcılar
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


def lerp_color(c1: str, c2: str, t: float) -> str:
    a = [int(c1[i : i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i : i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


# ------------------------------------------------------------------- ses motoru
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
        self.emit = emit  # queue.put benzeri: (kind, payload)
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
        self.state = "Başlatılıyor…"

        self._q: asyncio.Queue | None = None
        self._stop_flag = False
        self._stop_event: asyncio.Event | None = None
        self._session = None
        self._cfg = None
        self._oc_res = None
        # "auto" = OpenCode'daki aktif modeli izle; başka bir değer: seçili model spec'i
        self.model_override = app_cfg.get("model_choice") or "auto"
        self._last_model_spec = ""
        self._last_attempt_failed = False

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

    def switch_mic(self, spec: str) -> None:
        loop = self.loop
        if loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._switch_mic(spec), loop)
            except RuntimeError:
                pass

    def set_model_choice(self, choice: str) -> None:
        """GUI'den model seçimi: "auto" (OpenCode aktif) ya da bir model spec'i."""
        self.model_override = (choice or "auto").strip()
        self.emit(("model_choice_changed", self.model_override))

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
        if not os.environ.get("EVREN_API_KEY"):
            key_file = Path.home() / ".config" / "opencode" / "secrets" / "evren-api-key.txt"
            try:
                key = key_file.read_text(encoding="utf-8").strip()
                if key:
                    os.environ["EVREN_API_KEY"] = key
            except Exception:
                pass

    async def _main(self) -> None:
        self._ensure_keys()
        from freefall.audio.stt import make_stt
        from freefall.config import load_config
        from freefall.decide import get_decider
        from freefall.server.session import Session

        # OpenCode'da aktif olan modeli kullan (ekran için görüntü desteği şartıyla).
        from freefall_opencode_model import apply_env as _apply_model_env
        from freefall_opencode_model import resolve as _resolve_model

        self._oc_res = _resolve_model(require_image=True)
        _apply_model_env(self._oc_res)
        cfg = load_config()
        self._cfg = cfg
        cfg.provider = self._oc_res["spec"]
        if self._oc_res.get("base_url"):
            cfg.base_urls["openai-compatible"] = self._oc_res["base_url"]
        self.model_name = self._oc_res["label"]
        stt = make_stt(cfg.stt, cfg)
        decider = get_decider(cfg.decider, cfg)
        self.stt_name = stt.name
        self.decider_name = getattr(decider, "name", cfg.decider)
        session = Session(cfg)
        self._session = session
        await session.call("set_mode", mode="drive")
        self._stop_event = asyncio.Event()
        self._q = asyncio.Queue()
        self.emit(("info", f"Model: {self._oc_res['label']} (OpenCode aktif modeli)  •  Konuşma: {stt.name}  •  Karar: {self.decider_name}"))
        if self._oc_res.get("note"):
            self.emit(("log", "err", self._oc_res["note"]))

        # mikrofon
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

    async def _model_watch(self, cfg) -> None:
        """OpenCode'da aktif model değişirse Freefall'u yeni modele geçir."""
        from freefall_opencode_model import apply_env as _apply_model_env
        from freefall_opencode_model import resolve as _resolve_model

        def key(r: dict) -> tuple:
            return (r.get("active"), r.get("spec"), r.get("base_url"), r.get("key"), r.get("label"))

        current = key(self._oc_res)
        while True:
            await asyncio.sleep(8)
            try:
                res = await asyncio.to_thread(_resolve_model, True)
            except Exception:
                continue
            if key(res) == current:
                continue
            prev_label = self._oc_res.get("label", "")
            self._oc_res = res
            current = key(res)
            if (self.model_override or "auto") not in ("auto", "otomatik", ""):
                self.emit(("info", f"🔄 OpenCode aktif modeli değişti: {prev_label} → {res['label']} (seçili model korunuyor)"))
                continue
            _apply_model_env(res)
            cfg.provider = res["spec"]
            if res.get("base_url"):
                cfg.base_urls["openai-compatible"] = res["base_url"]
            self.model_name = res["label"]
            self._last_model_spec = ""
            self.emit(("model_changed", {"label": res["label"], "prev": prev_label, "note": res.get("note", "")}))
            self.emit(("info", f"🔄 OpenCode aktif modeli değişti: {prev_label} → {res['label']}"))
            if res.get("note"):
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

    # -------- model seçimi + yedekleme
    def _attempt_plan(self) -> list[dict]:
        """Deneme sırası: ilk model 3 kez (ilk + 2 tekrar), sonra diğer modeller birer kez."""
        from freefall_fallback import candidates

        chain = candidates(self._oc_res)
        choice = self.model_override or "auto"
        if choice not in ("auto", "otomatik", ""):
            chosen = next((c for c in chain if c["spec"] == choice or c["label"] == choice), None)
            if chosen is None:
                chosen = {"label": choice, "spec": choice, "base_url": "", "key": "", "vendor": choice.split(":", 1)[0]}
            chain = [chosen] + [c for c in chain if c["spec"] != chosen["spec"]]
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
            self.emit(("model_changed", {"label": cand["label"], "prev": "", "note": ""}))
        except Exception as exc:
            self.emit(("log", "err", f"Model değiştirilemedi: {exc!r}"))

    async def _run_once(self, session, text: str, source: str, cand: dict) -> dict:
        """Tek bir modelle görevi çalıştır; sonucu döndür."""
        r = await session.call("run_task", text=text, mode="drive")
        tid = r["task_id"]
        title = r.get("title", text)
        self.emit(("log", "task", f"▶ Görev #{tid} başladı ({source}) [{cand.get('label', '')}]: {title}"))
        self.emit(("task_started", {"id": tid, "title": title, "source": source}))
        seen = 0
        notes_all: list[str] = []
        user_stopped = False
        while True:
            await asyncio.sleep(0.35)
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
                    continue
                final = None
                first_spec = plan[0]["spec"]
                for idx, cand in enumerate(plan):
                    if idx == 0 or cand["spec"] != self._last_model_spec:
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
                    color = "done" if outcome == "completed" else "info" if outcome == "needs_input" else "err"
                    label = {"completed": "✔ Tamamlandı", "needs_input": "💬 Yanıt", "stopped": "⏹ Durduruldu"}.get(
                        outcome, outcome
                    )
                    if outcome in ("completed", "needs_input") or final["user_stopped"]:
                        self.emit(("log", color, f"{label}: {final['title']}"))
                        self.emit(("task_done", {"id": final["id"], "title": final["title"], "outcome": outcome}))
                        break
                    # Başarısız: tekrar denenecek mi?
                    failure = " | ".join(final["notes"]) or "bilinmeyen hata"
                    more = plan[idx + 1]["spec"] == cand["spec"] if idx + 1 < len(plan) else False
                    if not is_retryable(failure) and idx == len(plan) - 1:
                        self.emit(("log", "err", f"✖ {final['title']}: {failure[:160]}"))
                        self.emit(("task_done", {"id": final["id"], "title": final["title"], "outcome": outcome}))
                        break
                    if more:
                        self.emit(("log", "err", f"⚠ {cand['label']} başarısız ({failure[:100]})"))
                    elif idx + 1 < len(plan):
                        self.emit(("log", "err", f"⚠ {cand['label']} başarısız ({failure[:100]})"))
                        # Sonraki model farklı; döngü başında bilgi verilir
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

    # ---------------- GUI'nin okuduğu anlık değerler
    def snapshot(self) -> dict:
        mic = self.mic
        db = mic.level_db if mic is not None else DB_FLOOR
        return {
            "db": db,
            "level": db_to_frac(db),
            "voice": self.voice_active and not self.muted,
            "muted": self.muted,
            "busy": self.busy,
            "wake_required": self.wake_required,
            "mic_label": self.mic_label,
            "last_heard": self.last_heard,
            "last_reply": self.last_reply,
            "threshold": self.threshold_db,
            "ready": self.ready.is_set(),
        }


# ------------------------------------------------------------------- kısayollar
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
    (3, "overlay", "Ctrl+Alt+S", "Ekran asistanı aç / kapat", MOD_CONTROL | MOD_ALT, VK_S),
    # Ctrl+Alt+M bazi sistemlerde baska bir uygulamada kayitli olabiliyor (hata 1409):
    # Shift ekli kombinasyon daha guvenli.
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
        # mesaj kuyruğu oluştur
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


# ------------------------------------------------------------------ sistem tepsisi
def make_tray_image():
    from PIL import Image, ImageDraw

    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    for y in range(size):
        t = y / (size - 1)
        r = int(53 + (139 - 53) * t)
        g = int(224 + (123 - 224) * t)
        b = int(200 + (255 - 200) * t)
        for x in range(size):
            px[x, y] = (r, g, b, 255)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([2, 2, size - 3, size - 3], radius=16, fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    dark = (8, 14, 22, 255)
    # fare imleci (yönetim) logosu
    arrow = [(17, 10), (17, 50), (26, 41), (32, 55), (39, 52), (33, 38), (46, 38)]
    d.polygon(arrow, fill=dark)
    d.line(arrow + [arrow[0]], fill=(230, 255, 250, 255), width=2)
    return img


class Tray:
    def __init__(self, app) -> None:
        self.app = app
        self.icon = None
        self.thread = None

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
                pystray.MenuItem("Ekran Asistanı", on_overlay, checked=lambda i: bool(self.app.overlay_visible)),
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


# -------------------------------------------------------------------- ana uygulama
def run_gui(start_hidden: bool = False) -> int:
    import customtkinter as ctk
    import sounddevice as sd
    import tkinter as tk
    from PIL import Image, ImageDraw, ImageTk

    ctk.set_appearance_mode("dark")

    class Overlay(tk.Toplevel):
        """Dynamic-island / arama çubuğu tarzı minik asistan: ekranın ortasında,
        yarı saydam, sadece metin. Yazıp Enter'a basılır ya da 🎙 ile konuşma
        moduna geçilir (uyandırma kelimesi gerekmez)."""

        W_PILL = 560
        H_PILL = 52
        H_LINE = 26
        TRANSPARENT = "#010203"

        def __init__(self, app: "App") -> None:
            super().__init__()
            self.app = app
            self.overrideredirect(True)
            self.attributes("-topmost", True)
            try:
                self.attributes("-alpha", 0.88)
            except Exception:
                pass
            try:
                self.wm_attributes("-transparentcolor", self.TRANSPARENT)
            except Exception:
                pass
            self.configure(bg=self.TRANSPARENT)
            self._ow = self.W_PILL
            self._oh = self.H_PILL
            self._expanded = False
            sw = self.winfo_screenwidth()
            sh = self.winfo_screenheight()
            self._x = (sw - self._ow) // 2
            self._y = int(sh * 0.66)
            self._drag = None
            self._voice_mode = False
            self._level = 0.0
            self._voice = False
            self._muted_flag = False
            self._busy = False
            self._state = ""
            self._last_reply = ""
            self._last_heard = ""

            self.canvas = tk.Canvas(self, width=self._ow, height=self._oh, bg=self.TRANSPARENT,
                                    highlightthickness=0, bd=0)
            self.canvas.pack(fill="both", expand=True)
            self._bg = self.canvas.create_polygon(0, 0, 0, 0, 0, 0, smooth=True, splinesteps=24,
                                                  fill="#0c1422", outline="#1f2c44", width=1)
            self._glow = self.canvas.create_polygon(0, 0, 0, 0, 0, 0, smooth=True, splinesteps=24,
                                                    fill="", outline=ACCENT, width=2)

            # sol durum noktası
            self._dot_id = self.canvas.create_oval(18, 20, 30, 32, fill=ACCENT, outline="")
            self.canvas.bind("<Button-1>", self._start_drag)
            self.canvas.bind("<B1-Motion>", self._on_drag)

            # metin girişi
            self.entry = tk.Entry(
                self, bg="#0c1422", fg=TEXT, insertbackground=ACCENT, relief="flat", bd=0,
                font=(FONT, 12), highlightthickness=0, selectbackground="#1a3340", selectforeground=TEXT,
            )
            self._placeholder = "Freefall'a yaz ya da konuşmak için 🎙"
            self._show_placeholder = True
            self.entry.insert(0, self._placeholder)
            self.entry.configure(fg=MUTED)
            self.entry.bind("<FocusIn>", self._on_focus_in)
            self.entry.bind("<FocusOut>", self._on_focus_out)
            self.entry.bind("<Return>", self._send)
            self.entry.bind("<Escape>", lambda e: self.app.hide_overlay())

            # mikrofon (konuşma modu) düğmesi
            self.voice_btn = tk.Canvas(self, width=34, height=34, bg="#0c1422", highlightthickness=0,
                                       cursor="hand2")
            self._vb_circle = self.voice_btn.create_oval(2, 2, 32, 32, fill="#16233a", outline="")
            self._vb_icon = self.voice_btn.create_text(17, 17, text="🎙", fill=TEXT, font=(FONT, 12))
            self.voice_btn.bind("<Button-1>", lambda e: self._toggle_voice_mode())
            self.voice_btn.bind("<Enter>", self._start_drag)
            self.voice_btn.bind("<B1-Motion>", self._on_drag)

            # gönder düğmesi
            self.send_btn = tk.Canvas(self, width=34, height=34, bg="#0c1422", highlightthickness=0,
                                      cursor="hand2")
            self._sb_circle = self.send_btn.create_oval(2, 2, 32, 32, fill=ACCENT, outline="")
            self.send_btn.create_text(17, 17, text="➤", fill="#04211d", font=(FONT, 11, "bold"))
            self.send_btn.bind("<Button-1>", self._send)

            # cevap / duyulan metin satırı (sadece daraltılmışken gizli)
            self.line_lbl = tk.Label(self, text="", bg="#0c1422", fg=MUTED, font=(FONT, 9),
                                     anchor="w", justify="left")

            self._place_widgets()
            self._apply_geometry()
            self.after(120, self._focus_if_needed)

        # ---------------- geometri
        def _place_widgets(self) -> None:
            h = self._oh
            self._py = (self.H_PILL - 34) // 2 + (0 if not self._expanded else 0)
            if self._expanded:
                self._py = (self.H_PILL - 34) // 2
            self.canvas.coords(self._dot_id, 18, self._py + 8, 30, self._py + 20)
            self.entry.place(x=42, y=self._py - 3, width=self.W_PILL - 42 - 88, height=38)
            self.voice_btn.place(x=self.W_PILL - 78, y=self._py, width=34, height=34)
            self.send_btn.place(x=self.W_PILL - 40, y=self._py, width=34, height=34)
            if self._expanded:
                self.line_lbl.place(x=42, y=self.H_PILL - 2, width=self.W_PILL - 56, height=20)
            else:
                self.line_lbl.place_forget()

        def _apply_geometry(self) -> None:
            w, h = self._ow, self._oh
            self.geometry(f"{w}x{h}+{self._x}+{self._y}")
            self.canvas.configure(width=w, height=h)
            r = 24
            pts = [r, 1, w - r, 1, w - 1, r, w - 1, h - r, w - r, h - 1, r, h - 1, 1, h - r, 1, r]
            self.canvas.coords(self._bg, *pts)
            self._place_widgets()

        def _expand(self, on: bool) -> None:
            if on == self._expanded:
                return
            self._expanded = on
            self._oh = self.H_PILL + (self.H_LINE if on else 0)
            self._apply_geometry()

        def _start_drag(self, e) -> None:
            self._drag = (e.x_root - self.winfo_x(), e.y_root - self.winfo_y())

        def _on_drag(self, e) -> None:
            if self._drag:
                self._x = e.x_root - self._drag[0]
                self._y = e.y_root - self._drag[1]
                self.geometry(f"+{self._x}+{self._y}")
                self.canvas.bind("<Button-1>", self._start_drag)

        def _focus_if_needed(self) -> None:
            try:
                if self.winfo_viewable() and not self._voice_mode:
                    pass
            except Exception:
                pass

        def focus_entry(self) -> None:
            try:
                self.deiconify()
                self.lift()
                self.entry.focus_force()
            except Exception:
                pass

        # ---------------- giriş / yer tutucu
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
            self.app.set_voice_mode(self._voice_mode)
            self._refresh_voice_ui()

        def _refresh_voice_ui(self) -> None:
            if self._voice_mode:
                self.voice_btn.itemconfigure(self._vb_circle, fill=ACCENT)
                self.voice_btn.itemconfigure(self._vb_icon, text="⏹")
                self._placeholder = "Dinliyorum… konuş (durmak için ⏹)"
            else:
                self.voice_btn.itemconfigure(self._vb_circle, fill="#16233a")
                self.voice_btn.itemconfigure(self._vb_icon, text="🎙")
                self._placeholder = "Freefall'a yaz ya da konuşmak için 🎙"
            if self._show_placeholder:
                self.entry.delete(0, "end")
                self.entry.insert(0, self._placeholder)

        # ---------------- canlı güncelleme
        def _draw_bars(self, level: float, voice: bool, busy: bool, muted: bool) -> None:
            # sağ üstte minik seviye çizgileri (nokta yerine): nokta + renk yeterli
            if muted:
                col = MUTED
            elif busy:
                col = WARN
            elif voice:
                col = "#d6fff8"
            elif self._voice_mode:
                col = ACCENT
            else:
                col = ACCENT2
            self.canvas.itemconfigure(self._dot_id, fill=col)

        def _set_line(self, text: str, color: str = MUTED) -> None:
            text = " ".join((text or "").split())
            if len(text) > 110:
                text = text[:107] + "…"
            self.line_lbl.configure(text=text, fg=color)
            self._expand(bool(text))

        def update_state(self, snap: dict) -> None:
            self._level = snap["level"]
            self._voice = snap["voice"]
            self._muted_flag = snap["muted"]
            self._busy = snap["busy"]
            self._draw_bars(self._level, self._voice, self._busy, self._muted_flag)
            # cevap / duyulan metin
            reply = snap.get("last_reply") or ""
            heard = snap.get("last_heard") or ""
            if self._busy:
                self._set_line("… çalışıyor", WARN)
            elif reply and reply != self._last_reply:
                self._last_reply = reply
                self._set_line("Asistan: " + reply, TEXT)
                self._last_heard = heard
                self._schedule_collapse()
            elif heard and heard != self._last_heard and not self._busy:
                self._last_heard = heard
                self._set_line("Sen: " + heard, ACCENT)
                self._schedule_collapse()
            elif not self._busy and not self._expanded and self._state != ("Dinliyor" if not self._voice_mode else "Konuşma"):
                self._state = "Dinliyor" if not self._voice_mode else "Konuşma"
                self._set_line("")

        def _schedule_collapse(self) -> None:
            try:
                if getattr(self, "_collapse_job", None):
                    self.after_cancel(self._collapse_job)
            except Exception:
                pass
            self._collapse_job = self.after(9000, self._collapse_line)

        def _collapse_line(self) -> None:
            if not self._busy:
                self._set_line("")

        def hide_soft(self) -> None:
            self.withdraw()

    class App(ctk.CTk):
        def __init__(self) -> None:
            super().__init__(fg_color=BG)
            self.title(APP_NAME)
            self.geometry("1130x730")
            self.minsize(1000, 660)
            self.app_cfg = load_app_config()
            self.events: queue.Queue = queue.Queue()
            self.engine = Engine(self.app_cfg, self.events.put)
            self.overlay: Overlay | None = None
            self.overlay_visible = bool(self.app_cfg.get("overlay", True))
            self._log_lines: list[tuple[str, str]] = []
            self._closing = False
            self._tray_hint_shown = False
            self._devices = input_devices()
            self._dev_label_to_idx: dict[str, int] = {}
            self._last_mic_label = ""
            self._build_model_map()

            self._build_background()
            self._build_ui()

            self.protocol("WM_DELETE_WINDOW", self.hide_window)
            self.bind("<Escape>", lambda e: self.hide_window())

            self.engine.start()
            self.tray = Tray(self)
            self.tray.start()

            self.hotkeys = HotkeyThread(self._on_hotkey, lambda msg: self.events.put(("log", "err", msg)))
            self.hotkeys.start()

            # overlay
            self.overlay = Overlay(self)
            if not self.overlay_visible:
                self.overlay.withdraw()
            else:
                self.overlay.deiconify()
            if start_hidden:
                self.withdraw()
                self._tray_hint_shown = True
            # overlay'i ilk çizimden sonra güvenle göster (bazı sistemlerde ilk
            # deiconify overrideredirect penceresini haritalamaz)
            self.after(350, lambda: self.set_overlay(self.overlay_visible))
            self.after(60, self._tick)

        # ---------------- arka plan dokusu
        def _build_background(self) -> None:
            self.bg_canvas = tk.Canvas(self, highlightthickness=0, bg=BG)
            self.bg_canvas.place(x=0, y=0, relwidth=1, relheight=1)

            def redraw(_e=None) -> None:
                c = self.bg_canvas
                w, h = c.winfo_width(), c.winfo_height()
                if w < 10 or h < 10:
                    return
                c.delete("bg")
                bands = 48
                for i in range(bands):
                    t = i / (bands - 1)
                    col = lerp_color("#0b1322", "#070a10", t)
                    y0 = int(i * h / bands)
                    y1 = int((i + 1) * h / bands) + 1
                    c.create_rectangle(0, y0, w, y1, fill=col, outline="", tags="bg")
                # köşe ışıkları (noktaların altında yumuşak doku)
                c.create_oval(-180, -180, 420, 420, fill="#0d1c2e", outline="", tags="bg")
                c.create_oval(w - 340, h - 420, w + 220, h + 140, fill="#12152b", outline="", tags="bg")
                # nokta dokusu
                step = 24
                for y in range(12, h, step):
                    for x in range(12, w, step):
                        c.create_oval(x, y, x + 1.6, y + 1.6, fill="#182740", outline="", tags="bg")
                c.create_line(0, 0, w, 0, fill="#1b2a42", tags="bg")

            self.bg_canvas.bind("<Configure>", redraw)

        # ---------------- arayüz
        def _build_ui(self) -> None:
            self.grid_columnconfigure(0, weight=0, minsize=420)
            self.grid_columnconfigure(1, weight=1)
            self.grid_rowconfigure(1, weight=1)

            # ---- başlık
            header = ctk.CTkFrame(self, fg_color="transparent")
            header.grid(row=0, column=0, columnspan=2, sticky="ew", padx=22, pady=(18, 8))

            logo = tk.Canvas(header, width=58, height=58, bg="#0b1322", highlightthickness=0)
            logo.pack(side="left")
            img = Image.new("RGBA", (116, 116), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            for y in range(116):
                t = y / 115
                r = int(53 + (139 - 53) * t)
                g = int(224 + (123 - 224) * t)
                b = int(200 + (255 - 200) * t)
                d.line([(0, y), (116, y)], fill=(r, g, b, 255))
            mask = Image.new("L", (116, 116), 0)
            ImageDraw.Draw(mask).rounded_rectangle([2, 2, 113, 113], radius=30, fill=255)
            base = Image.new("RGBA", (116, 116), (0, 0, 0, 0))
            base.paste(img, (0, 0), mask)
            dd = ImageDraw.Draw(base)
            dark = (6, 12, 20, 255)
            # fare imleci (yönetim) logosu
            arrow = [(30, 16), (30, 84), (46, 68), (56, 92), (68, 86), (58, 62), (78, 62)]
            dd.polygon(arrow, fill=dark)
            dd.line(arrow + [arrow[0]], fill=(230, 255, 250, 255), width=4)
            self._logo_img = ImageTk.PhotoImage(base.resize((58, 58)))
            logo.create_image(29, 29, image=self._logo_img)

            title_box = ctk.CTkFrame(header, fg_color="transparent")
            title_box.pack(side="left", padx=(14, 0))
            ctk.CTkLabel(
                title_box, text="FREEFALL", font=ctk.CTkFont(family=FONT, size=30, weight="bold"), text_color=TEXT,
            ).pack(anchor="w")
            ctk.CTkLabel(
                title_box, text="Sesli & Yazılı Masaüstü Asistanı", font=ctk.CTkFont(family=FONT, size=13),
                text_color=MUTED, fg_color="transparent",
            ).pack(anchor="w")

            self.status_pill = ctk.CTkLabel(
                header, text="● Başlatılıyor…", font=ctk.CTkFont(family=FONT, size=13, weight="bold"),
                text_color=ACCENT, fg_color=ACCENT_DIM, corner_radius=18, padx=18, pady=9,
            )
            self.status_pill.pack(side="right", padx=(0, 6))

            # ---- sol sütun
            left = ctk.CTkFrame(self, fg_color="transparent")
            left.grid(row=1, column=0, sticky="nsew", padx=(22, 10), pady=(4, 18))
            left.grid_columnconfigure(0, weight=1)

            # Mikrofon kartı
            mic_card = ctk.CTkFrame(left, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER)
            mic_card.grid(row=0, column=0, sticky="ew")
            mic_card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                mic_card, text="MİKROFON", font=ctk.CTkFont(family=FONT, size=11, weight="bold"), text_color=MUTED,
            ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 4))
            self.mic_switch = ctk.CTkSwitch(
                mic_card, text="Sustur", width=86, progress_color=DANGER, button_color=TEXT, fg_color=BORDER,
                font=ctk.CTkFont(family=FONT, size=12), text_color=TEXT, command=self._on_mute_switch,
            )
            self.mic_switch.grid(row=0, column=1, sticky="e", padx=(0, 16), pady=(14, 4))

            self.device_menu = ctk.CTkOptionMenu(
                mic_card, values=["Mikrofon aranıyor…"], fg_color=CARD2, button_color=CARD2,
                button_hover_color=BORDER, dropdown_fg_color=CARD2, dropdown_hover_color=BORDER,
                text_color=TEXT, dropdown_text_color=TEXT, font=ctk.CTkFont(family=FONT, size=12),
                corner_radius=10, height=34, command=self._on_device_pick, dynamic_resizing=False,
            )
            self.device_menu.grid(row=1, column=0, columnspan=2, sticky="ew", padx=16, pady=(2, 10))
            self._fill_devices()

            self.meter = tk.Canvas(mic_card, height=64, bg=CARD, highlightthickness=0)
            self.meter.grid(row=2, column=0, columnspan=2, sticky="ew", padx=16)

            row = ctk.CTkFrame(mic_card, fg_color="transparent")
            row.grid(row=3, column=0, columnspan=2, sticky="ew", padx=16, pady=(4, 0))
            self.db_label = ctk.CTkLabel(row, text="-60.0 dB", font=ctk.CTkFont(family="Consolas", size=15, weight="bold"), text_color=TEXT)
            self.db_label.pack(side="left")
            self.voice_badge = ctk.CTkLabel(
                row, text="● Sessiz", font=ctk.CTkFont(family=FONT, size=12, weight="bold"),
                text_color=MUTED, fg_color=CARD2, corner_radius=12, padx=12, pady=5,
            )
            self.voice_badge.pack(side="right")

            thr_row = ctk.CTkFrame(mic_card, fg_color="transparent")
            thr_row.grid(row=4, column=0, columnspan=2, sticky="ew", padx=16, pady=(10, 0))
            ctk.CTkLabel(
                thr_row, text="Ses eşiği", font=ctk.CTkFont(family=FONT, size=12), text_color=MUTED,
            ).pack(side="left")
            self.thr_label = ctk.CTkLabel(
                thr_row, text=f"{self.engine.threshold_db:.0f} dB", font=ctk.CTkFont(family=FONT, size=12, weight="bold"),
                text_color=ACCENT,
            )
            self.thr_label.pack(side="right")
            self.thr_slider = ctk.CTkSlider(
                mic_card, from_=DB_FLOOR, to=-15.0, number_of_steps=45, height=16,
                progress_color=ACCENT, button_color=ACCENT, button_hover_color="#7af2e1", fg_color=BORDER,
                command=self._on_threshold,
            )
            self.thr_slider.set(self.engine.threshold_db)
            self.thr_slider.grid(row=5, column=0, columnspan=2, sticky="ew", padx=16, pady=(4, 14))

            # Modlar kartı
            modes_card = ctk.CTkFrame(left, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER)
            modes_card.grid(row=1, column=0, sticky="ew", pady=(12, 0))
            modes_card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                modes_card, text="MODLAR", font=ctk.CTkFont(family=FONT, size=11, weight="bold"), text_color=MUTED,
            ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 6))

            self.assist_switch = ctk.CTkSwitch(
                modes_card, text="Asistan Modu", font=ctk.CTkFont(family=FONT, size=13, weight="bold"),
                text_color=TEXT, progress_color=ACCENT, button_color=TEXT, fg_color=BORDER, command=self._on_assist_switch,
            )
            self.assist_switch.grid(row=1, column=0, sticky="w", padx=18, pady=(2, 0))
            self.assist_switch.select() if not self.engine.wake_required else self.assist_switch.deselect()
            ctk.CTkLabel(
                modes_card, text="Açık: doğrudan konuş, uyandırma kelimesi gerekmez.\nKapalı: önce “Freefall” veya “Asistan” de.",
                font=ctk.CTkFont(family=FONT, size=11), text_color=MUTED, justify="left",
            ).grid(row=2, column=0, sticky="w", padx=18, pady=(0, 8))

            self.overlay_switch = ctk.CTkSwitch(
                modes_card, text="Ekranda Yazılı Asistan", font=ctk.CTkFont(family=FONT, size=13, weight="bold"),
                text_color=TEXT, progress_color=ACCENT2, button_color=TEXT, fg_color=BORDER, command=self._on_overlay_switch,
            )
            self.overlay_switch.grid(row=3, column=0, sticky="w", padx=18, pady=(2, 0))
            self.overlay_switch.select() if self.app_cfg.get("overlay", True) else self.overlay_switch.deselect()
            ctk.CTkLabel(
                modes_card, text="Ekranın ortasında yarı saydam küçük çubuk: yaz ya da 🎙 ile konuş.",
                font=ctk.CTkFont(family=FONT, size=11), text_color=MUTED, justify="left",
            ).grid(row=4, column=0, sticky="w", padx=18, pady=(0, 10))

            ctk.CTkLabel(
                modes_card, text="YAPAY ZEKA", font=ctk.CTkFont(family=FONT, size=11, weight="bold"), text_color=MUTED,
            ).grid(row=5, column=0, sticky="w", padx=18, pady=(0, 2))
            self.model_menu = ctk.CTkOptionMenu(
                modes_card, values=self._model_labels(), fg_color=CARD2, button_color=CARD2,
                button_hover_color=BORDER, dropdown_fg_color=CARD2, dropdown_hover_color=BORDER,
                text_color=TEXT, dropdown_text_color=TEXT, font=ctk.CTkFont(family=FONT, size=12),
                corner_radius=10, height=34, command=self._on_model_pick, dynamic_resizing=False,
            )
            self.model_menu.grid(row=6, column=0, sticky="ew", padx=16, pady=(0, 4))
            try:
                self.model_menu.set(self._model_label_for(self.app_cfg.get("model_choice") or "auto"))
            except Exception:
                pass
            ctk.CTkLabel(
                modes_card, text="Kota/zaman aşımı olursa aynı model 2 kez tekrarlanır, sonra yedek modeller denenir.",
                font=ctk.CTkFont(family=FONT, size=11), text_color=MUTED, justify="left",
            ).grid(row=7, column=0, sticky="w", padx=18, pady=(0, 10))

            keys_text = "\n".join(f"  {label:<16} {desc}" for _i, _n, label, desc, *_ in HOTKEYS)
            ctk.CTkLabel(
                modes_card, text="KISAYOLLAR\n" + keys_text, font=ctk.CTkFont(family="Consolas", size=11),
                text_color="#9fb0cb", justify="left", fg_color=CARD2, corner_radius=12, padx=12, pady=10,
            ).grid(row=8, column=0, sticky="ew", padx=16, pady=(0, 14))

            # ---- sağ sütun
            right = ctk.CTkFrame(self, fg_color="transparent")
            right.grid(row=1, column=1, sticky="nsew", padx=(10, 22), pady=(4, 18))
            right.grid_columnconfigure(0, weight=1)
            right.grid_rowconfigure(1, weight=1)

            cmd_card = ctk.CTkFrame(right, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER)
            cmd_card.grid(row=0, column=0, sticky="ew")
            cmd_card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                cmd_card, text="KOMUT YAZ", font=ctk.CTkFont(family=FONT, size=11, weight="bold"), text_color=MUTED,
            ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 6))
            entry_row = ctk.CTkFrame(cmd_card, fg_color="transparent")
            entry_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))
            entry_row.grid_columnconfigure(0, weight=1)
            self.entry = ctk.CTkEntry(
                entry_row, placeholder_text="Örn. Notepad'i aç ve içine merhaba yaz", height=42,
                fg_color=CARD2, border_color=BORDER, border_width=1, corner_radius=12, text_color=TEXT,
                placeholder_text_color=MUTED, font=ctk.CTkFont(family=FONT, size=13),
            )
            self.entry.grid(row=0, column=0, sticky="ew")
            self.entry.bind("<Return>", lambda e: self.send_text(self.entry.get(), "yazılı"))
            self.send_btn = ctk.CTkButton(
                entry_row, text="Gönder  ➤", width=118, height=42, corner_radius=12, fg_color=ACCENT,
                hover_color="#28c2ae", text_color="#04211d", font=ctk.CTkFont(family=FONT, size=13, weight="bold"),
                command=lambda: self.send_text(self.entry.get(), "yazılı"),
            )
            self.send_btn.grid(row=0, column=1, padx=(8, 0))

            log_card = ctk.CTkFrame(right, fg_color=CARD, corner_radius=18, border_width=1, border_color=BORDER)
            log_card.grid(row=1, column=0, sticky="nsew", pady=(12, 0))
            log_card.grid_columnconfigure(0, weight=1)
            log_card.grid_rowconfigure(1, weight=1)
            lh = ctk.CTkFrame(log_card, fg_color="transparent")
            lh.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 4))
            ctk.CTkLabel(
                lh, text="ETKİNLİK", font=ctk.CTkFont(family=FONT, size=11, weight="bold"), text_color=MUTED,
            ).pack(side="left")
            ctk.CTkButton(
                lh, text="Temizle", width=70, height=26, corner_radius=8, fg_color=CARD2, hover_color=BORDER,
                text_color=MUTED, font=ctk.CTkFont(family=FONT, size=11), command=self._clear_log,
            ).pack(side="right")
            self.logbox = ctk.CTkTextbox(
                log_card, fg_color="#0c1220", border_width=1, border_color=BORDER, corner_radius=12,
                text_color=TEXT, font=ctk.CTkFont(family="Consolas", size=12), wrap="word",
                activate_scrollbars=True, scrollbar_button_color=BORDER, scrollbar_button_hover_color="#2b3b57",
            )
            self.logbox.grid(row=1, column=0, sticky="nsew", padx=14, pady=(4, 14))
            self.logbox._textbox.configure(spacing1=2, spacing3=2)
            self._log_tags = {
                "heard": ACCENT, "cmd": ACCENT2, "task": TEXT, "note": WARN, "done": GOOD, "err": DANGER,
                "info": MUTED, "ignored": "#51607a", "user": "#9fb0cb",
            }
            for tag, col in self._log_tags.items():
                self.logbox.tag_config(tag, foreground=col)

            self.footer = ctk.CTkLabel(
                self, text=self._footer_text(),
                font=ctk.CTkFont(family=FONT, size=11), text_color="#4e5c75",
            )
            self.footer.grid(row=2, column=0, columnspan=2, pady=(0, 10))

            self._meter_draw(0.0, 0.0, False, False)

        # ---------------- model seçimi
        def _build_model_map(self) -> None:
            self._model_map: dict[str, str] = {"Otomatik · OpenCode aktif model": "auto"}
            try:
                from freefall_fallback import candidates

                for c in candidates(None):
                    self._model_map[f"{c['label']}  (yedek)" if False else c["label"]] = c["spec"]
            except Exception:
                pass

        def _model_labels(self) -> list[str]:
            if not hasattr(self, "_model_map"):
                self._build_model_map()
            return list(self._model_map.keys())

        def _model_label_for(self, choice: str) -> str:
            if not hasattr(self, "_model_map"):
                self._build_model_map()
            if not choice or choice in ("auto", "otomatik"):
                return "Otomatik · OpenCode aktif model"
            for label, spec in self._model_map.items():
                if spec == choice or label == choice:
                    return label
            return "Otomatik · OpenCode aktif model"

        def _on_model_pick(self, label: str) -> None:
            spec = self._model_map.get(label, "auto") if hasattr(self, "_model_map") else "auto"
            self.app_cfg["model_choice"] = spec
            save_app_config(self.app_cfg)
            self.engine.set_model_choice(spec)
            self._append_log("info", f"Model seçimi: {label}")

        def _footer_text(self) -> str:
            model = "OpenCode aktif modeli aranıyor…"
            try:
                model = self.engine._oc_res.get("label") or model
            except Exception:
                pass
            return f"OpenCode · {model}  •  Gemini STT (tr)  •  Freefall 0.3.0"

        # ---------------- cihaz listesi
        def _fill_devices(self) -> None:
            self._devices = input_devices()
            self._dev_label_to_idx = {}
            labels = []
            cur_idx = None
            try:
                cur_idx = resolve_device(self.engine.device_spec)
            except ValueError:
                cur_idx = None
            default_idx = None
            try:
                default_idx = sd.default.device[0]
            except Exception:
                pass
            for i, name, host in self._devices:
                label = f"{i} · {name[:34]} [{host}]"
                self._dev_label_to_idx[label] = i
                labels.append(label)
            if not labels:
                labels = ["Girdi cihazı bulunamadı"]
            try:
                self.device_menu.configure(values=labels)
            except Exception:
                pass
            chosen = None
            target = cur_idx if cur_idx is not None else default_idx
            for label, i in self._dev_label_to_idx.items():
                if i == target:
                    chosen = label
                    break
            if chosen:
                try:
                    self.device_menu.set(chosen)
                except Exception:
                    pass

        def _on_device_pick(self, choice: str) -> None:
            idx = self._dev_label_to_idx.get(choice)
            if idx is None:
                return
            self.app_cfg["device"] = idx
            save_app_config(self.app_cfg)
            self.engine.switch_mic(str(idx))
            self._append_log("info", f"Mikrofon seçildi: {choice}")

        # ---------------- olay/kontrol işleyicileri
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
            self._append_log("info", "Asistan modu AÇIK — doğrudan konuşabilirsin" if on else "Asistan modu kapalı — 'Freefall' veya 'Asistan' ile başla")
            self.tray.refresh()

        def toggle_assistant(self) -> None:
            self.set_assistant(self.engine.wake_required)

        def set_voice_mode(self, on: bool) -> None:
            """Overlay'deki 🎙 düğmesi: konuşma modu = uyandırma kelimesiz dinleme."""
            self.set_assistant(bool(on))
            self._append_log("info", "Overlay: konuşma modu AÇIK" if on else "Overlay: konuşma modu kapalı")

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
                        self.overlay.deiconify()
                        self.overlay.lift()
                        self.overlay.attributes("-topmost", True)
                        self.overlay.update_idletasks()
                    else:
                        self.overlay.withdraw()
                except Exception as exc:
                    file_log(f"set_overlay error: {exc!r}")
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
            if hasattr(self, "entry") and self.entry.get().strip():
                self.entry.delete(0, "end")
            self.submit_text(text, source)

        def _clear_log(self) -> None:
            self._log_lines.clear()
            self.logbox.delete("1.0", "end")

        def _append_log(self, kind: str, text: str) -> None:
            kind = kind if kind in self._log_tags else "info"
            stamp = time.strftime("%H:%M:%S")
            line = f"[{stamp}] {text}"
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
                self.after(150, lambda: self.attributes("-topmost", False))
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
            try:
                self.hotkeys.stop()
            except Exception:
                pass
            try:
                self.engine.shutdown()
            except Exception:
                pass
            try:
                self.tray.stop()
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

        # ---------------- canlı değerler
        def _meter_draw(self, level: float, thr: float, voice: bool, muted: bool) -> None:
            c = self.meter
            w = max(120, c.winfo_width())
            h = max(30, c.winfo_height())
            c.delete("all")
            pad = 6
            n = BAR_COUNT
            gap = 3
            bw = max(2.0, (w - pad * 2 - gap * (n - 1)) / n)
            for i in range(n):
                x0 = pad + i * (bw + gap)
                x1 = x0 + bw
                frac = (i + 0.5) / n
                on = frac <= level
                if muted:
                    col = "#1a2233"
                elif on:
                    col = lerp_color(ACCENT, ACCENT2, i / (n - 1))
                    if voice:
                        col = "#d9fff8"
                else:
                    col = "#172238"
                mid = h / 2
                amp = (h - 12) / 2
                bh = max(4.0, amp * (0.35 + 0.65 * ((i % 6) + 1) / 6)) if on else 4.0
                c.create_rectangle(x0, mid - bh, x1, mid + bh, fill=col, outline="")
            tx = pad + thr * (w - pad * 2)
            c.create_line(tx, 4, tx, h - 4, fill=WARN, width=2)
            c.create_polygon(tx - 5, 4, tx + 5, 4, tx, 11, fill=WARN, outline="")
            if voice:
                c.create_text(w - 8, 10, text="SES ALGILANDI", anchor="e", fill=ACCENT, font=(FONT, 8, "bold"))

        def _tick(self) -> None:
            if self._closing:
                return
            # olaylar
            while True:
                try:
                    ev = self.events.get_nowait()
                except queue.Empty:
                    break
                self._handle_event(ev)
            snap = self.engine.snapshot()
            self._update_live(snap)
            self.after(60, self._tick)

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
            elif kind == "task_started":
                pass

        def _update_live(self, snap: dict) -> None:
            db = snap["db"]
            level = snap["level"]
            voice = snap["voice"]
            muted = snap["muted"]
            busy = snap["busy"]
            wake = snap["wake_required"]

            self._meter_draw(level, db_to_frac(snap["threshold"]), voice, muted)
            self.db_label.configure(text=f"{db:6.1f} dB", text_color=DANGER if muted else (ACCENT if voice else TEXT))
            if muted:
                badge, col, bg = "● Susturuldu", MUTED, CARD2
            elif voice:
                badge, col, bg = "● KONUŞMA ALGILANDI", "#04211d", ACCENT
            else:
                badge, col, bg = "● Sessiz", MUTED, CARD2
            self.voice_badge.configure(text=badge, text_color=col, fg_color=bg)
            if muted:
                pill, pcol, pbg = "● Susturuldu", MUTED, CARD2
            elif not snap["ready"]:
                pill, pcol, pbg = "● Başlatılıyor…", WARN, CARD2
            elif busy:
                pill, pcol, pbg = "● Çalışıyor…", WARN, "#3a2c14"
            elif wake:
                pill, pcol, pbg = "● Uyandırma bekleniyor", ACCENT2, VIOLET_DIM
            else:
                pill, pcol, pbg = "● Asistan modu · dinliyor", ACCENT, ACCENT_DIM
            self.status_pill.configure(text=pill, text_color=pcol, fg_color=pbg)

            # mikrofon etiketi değişimi (motor kaynaklı)
            label = snap["mic_label"]
            if label and label != self._last_mic_label:
                self._last_mic_label = label

            if self.overlay is not None:
                try:
                    self.overlay.update_state(snap)
                except Exception:
                    pass

    app = App()
    app.mainloop()
    return 0


def _single_instance_guard():
    """Aynı anda iki GUI açılmasın: isimli Windows mutex'i. İkinci kopya None döner."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, "Local\\FreefallAsistanGUI")
        if not handle:
            return True  # mutex kurulamadı: engelleme
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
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
