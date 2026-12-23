"""Freefall sesli + yazılı asistan (OpenCode evren modeli üzerinden).

Tek pencerede:
  - Mikrofondan dinler: "Freefall, ..." / "Asistan, ..." (uyandırma kelimesi)
  - Alt satıra yazıp Enter'a basarak da komut verebilirsiniz (uyandırma gerekmez)
  - Alt durum çubuğunda mikrofon seviyesi (ses göstergesi) ve yazdığınız metin görünür
  - /mic ile mikrofon listelenir, /mic <numara|ad> ile değiştirilir
  - "dur" / "durdur" / "iptal" (sesli ya da yazılı) aktif görevi durdurur

Komutlar (yazılı):  /mic  /mic 3  /mic Realtek  /mic next  /wake on|off  /help  /quit

Performans notu: Konsol yazımı ayrı bir iş parçacığında (tek yazıcı) yapılır,
klavye girişi engelleyen msvcrt.getwch() ile ayrı bir iş parçacığında okunur;
olay döngüsü hiçbir konsol G/Ç işiyle bloke olmaz.
"""

from __future__ import annotations

import array
import asyncio
import math
import os
import queue
import shutil
import sys
import threading
import time

os.environ.setdefault("FREEFALL_LOCAL_LIVE", "1")
os.environ.setdefault("FREEFALL_CONFIRMATIONS", "false")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

if os.name == "nt":
    import msvcrt
else:  # pragma: no cover
    msvcrt = None

import sounddevice as sd  # noqa: E402

from freefall.audio.stt import make_stt  # noqa: E402
from freefall.audio.voice import VoicePipeline  # noqa: E402
from freefall.config import load_config  # noqa: E402
from freefall.decide import get_decider  # noqa: E402
from freefall.server.session import Session  # noqa: E402

WAKE_WORDS = ("freefall", "free fall", "free-fall", "asistan")
STOP_WORDS = {"dur", "durdur", "iptal", "kes", "sus", "stop"}
MAX_LINE = 500
LEVEL_MIN_DB = -60.0
LEVEL_SPAN_DB = 50.0  # -60 dB .. -10 dB -> 0..1


# ----------------------------------------------------------------- konsol çıktısı
class Console:
    """Tek yazıcı iş parçacığı: günlük satırları + tek satırlık canlı durum.

    Olay döngüsü yalnızca basit nitelikler yazar (G/Ç yok); yazma işini
    arka plandaki _run yapar. Böylece terminal yavaşken yazma donmaz.
    """

    def __init__(self) -> None:
        self.device = ""
        self.level = 0.0
        self.busy = False
        self.buf = ""
        self._logs: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._wake = threading.Event()
        self._stop = False
        width = 100
        try:
            width = max(40, shutil.get_terminal_size((100, 30)).columns - 1)
        except Exception:
            pass
        self._width = width
        self._last_draw: tuple | None = None
        self._status_len = 0
        self._thread = threading.Thread(target=self._run, name="console", daemon=True)
        self._thread.start()

    def log(self, msg: str) -> None:
        self._logs.put(msg)
        self._wake.set()

    def changed(self) -> None:
        self._wake.set()

    def close(self) -> None:
        self._stop = True
        self._wake.set()
        self._thread.join(timeout=1.0)

    def _clear_status(self) -> None:
        if self._status_len:
            sys.stdout.write("\r" + " " * self._status_len + "\r")
            self._status_len = 0

    def _status_line(self) -> str:
        bar_len = 16
        filled = int(round(self.level * bar_len))
        bar = "#" * filled + "." * (bar_len - filled)
        pct = int(round(self.level * 100))
        busy = "[CALISIYOR] " if self.busy else ""
        line = f"MIC {self.device[:26]} [{bar}] {pct:3d}%  {busy}Yaz> {self.buf}_"
        w = self._width
        return line if len(line) <= w else line[-w:]

    def _run(self) -> None:
        while not self._stop:
            self._wake.wait(0.12)
            self._wake.clear()
            # Biriken günlük satırlarını yaz
            wrote_log = False
            while True:
                try:
                    msg = self._logs.get_nowait()
                except queue.Empty:
                    break
                self._clear_status()
                sys.stdout.write(msg + "\n")
                wrote_log = True
            snap = (self.device, round(self.level, 2), self.busy, self.buf)
            changed = snap != self._last_draw
            if wrote_log or changed:
                line = self._status_line()
                self._clear_status()
                sys.stdout.write("\r" + line)
                self._status_len = len(line)
                self._last_draw = snap
                sys.stdout.flush()
        self._clear_status()
        try:
            sys.stdout.flush()
        except Exception:
            pass


# ------------------------------------------------------------------------- mikrofon
class Mic:
    def __init__(self, device: int | None, rate: int = 16000, chunk_ms: int = 30):
        self.device = device
        self.rate = rate
        self.chunk_ms = chunk_ms
        self.level = 0.0
        self.stream = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.q: asyncio.Queue = asyncio.Queue()

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.q = asyncio.Queue()
        blocksize = self.rate * self.chunk_ms // 1000

        def cb(indata, frames, t, status):  # pragma: no cover - hardware
            data = bytes(indata)
            try:
                mv = memoryview(data).cast("h")
                n = len(mv)
                if n:
                    step = max(1, n // 160)  # seviye için ~160 örnek yeter
                    acc = 0
                    count = 0
                    for i in range(0, n, step):
                        v = mv[i]
                        acc += v * v
                        count += 1
                    rms = math.sqrt(acc / count)
                    db = 20.0 * math.log10(max(rms, 1.0) / 32768.0)
                    lvl = (db - LEVEL_MIN_DB) / LEVEL_SPAN_DB
                    self.level = 0.0 if lvl < 0 else 1.0 if lvl > 1 else lvl
            except Exception:
                pass
            try:
                assert self.loop is not None
                self.loop.call_soon_threadsafe(self.q.put_nowait, data)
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
        self.level = 0.0
        if self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(self.q.put_nowait, None)
            except RuntimeError:
                pass

    async def chunks(self):
        q = self.q
        while True:
            item = await q.get()
            if item is None:
                return
            yield item, self.rate


def input_devices() -> list[tuple[int, str, str]]:
    out = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            try:
                host = sd.query_hostapis(d["hostapi"])["name"]
            except Exception:
                host = ""
            out.append((i, d["name"], host))
    return out


def resolve_device(spec: str) -> int | None:
    """numara, ad parçası ya da 'next' (sistem varsayılanı)."""
    s = spec.strip()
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


def pick_input_device() -> int | None:
    raw = os.environ.get("FREEFALL_MIC_DEVICE", "").strip()
    if raw:
        try:
            return resolve_device(raw)
        except ValueError:
            pass
    for i, name, _ in input_devices():
        if "realtek" in name.lower():
            return i
    return None


def device_label(device: int | None) -> str:
    try:
        d = sd.query_devices(device if device is not None else sd.default.device[0])
        return str(d["name"])
    except Exception:
        return "sistem varsayılanı"


# ------------------------------------------------------------------------- metin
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


# --------------------------------------------------------------------------- ana
async def main() -> int:
    # OpenCode'da aktif olan modeli kullan (görüntü desteği şartıyla).
    from freefall_opencode_model import apply_env, resolve

    res = resolve(require_image=True)
    apply_env(res)
    cfg = load_config()
    cfg.provider = res["spec"]
    if res.get("base_url"):
        cfg.base_urls["openai-compatible"] = res["base_url"]
    stt = make_stt(cfg.stt, cfg)
    decider = get_decider(cfg.decider, cfg)
    session = Session(cfg)
    await session.call("set_mode", mode="drive")

    wake_required = os.environ.get("FREEFALL_VOICE_WAKE", "1") != "0"
    console = Console()
    loop = asyncio.get_running_loop()
    mic = Mic(pick_input_device())
    console.device = device_label(mic.device)
    try:
        mic.start(loop)
    except Exception as exc:
        console.log(f"[mikrofon açılamadı] {exc!r} — /mic ile başka cihaz seçin; yazılı komutlar yine çalışır")
    queue_: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    state: dict = {"task": None, "stop": False, "quit": False}

    # ---------------- sesli komut -> kuyruk
    def on_voice_final(text: str) -> None:
        text = " ".join((text or "").split())
        if not text:
            return
        if is_stop(text):
            state["stop"] = True
            console.log(f"[duydum · durdurma] {text}")
            return
        if wake_required and not is_wake(text):
            console.log(f"[duydum · uyandırma yok] {text}")
            return
        command = (strip_wake(text) if wake_required else text).strip(" ,.!?:;-—\t")
        if not command:
            return
        console.log(f"[duydum] {text}")
        console.log(f"[komut] {command}")
        queue_.put_nowait((command, "sesli"))

    async def reader() -> None:
        while not state["quit"]:
            pipe = VoicePipeline(stt, decider, partial_every_s=1e9, on_final=on_voice_final)
            try:
                await pipe.run(mic.chunks())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                console.log(f"[voise hatası] {exc!r}; yeniden başlatılıyor")
                await asyncio.sleep(1.0)
            else:
                if state["quit"]:
                    return
                await asyncio.sleep(0.15)

    # ---------------- görev kuyruğu
    async def task_loop() -> None:
        while not state["quit"]:
            text, source = await queue_.get()
            if state["quit"]:
                return
            if is_stop(text):
                state["stop"] = True
                continue
            try:
                state["stop"] = False
                console.busy = True
                console.changed()
                r = await session.call("run_task", text=text, mode="drive")
                tid = r["task_id"]
                state["task"] = tid
                console.log(f"  ▶ görev #{tid} başladı ({source}): {r.get('title', text)}")
                seen = 0
                while True:
                    await asyncio.sleep(0.4)
                    t = await session.call("task_status", id=tid)
                    notes = t.get("notes") or []
                    for n in notes[seen:]:
                        console.log(f"  💬 {n}")
                    seen = len(notes)
                    if state["stop"]:
                        state["stop"] = False
                        await session.call("stop")
                        console.log("  ⏹ durdurma isteği gönderildi")
                    outcome = str(t.get("outcome") or "")
                    if outcome:
                        console.log(f"  ✔ bitti: {outcome} ({t.get('state')})")
                        break
                state["task"] = None
                console.busy = False
                console.changed()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                state["task"] = None
                console.busy = False
                console.changed()
                console.log(f"  ✖ hata: {exc}")

    # ---------------- mikrofon değiştirme + yazılı komutlar
    def show_mics() -> None:
        cur = mic.device
        console.log("  Girdi cihazları (numara  ad  [host]):")
        for i, name, host in input_devices():
            mark = "*" if (cur == i or (cur is None and i == sd.default.device[0])) else " "
            console.log(f"   {mark}{i:3d}  {name[:46]:46s}  [{host}]")
        console.log("  Değiştirmek için: /mic <numara>  ya da  /mic <ad parçası>")

    def switch_mic(spec: str) -> None:
        try:
            idx = resolve_device(spec)
        except ValueError as exc:
            console.log(f"[mic] {exc}")
            return
        mic.stop()
        mic.device = idx
        console.device = device_label(idx)
        console.changed()
        try:
            mic.start(loop)
            console.log(f"[mic] mikrofon değiştirildi: {console.device}")
        except Exception as exc:
            console.log(f"[mic] {console.device} açılamadı: {exc!r}")

    def handle_line(raw: str) -> None:
        nonlocal wake_required
        line = raw.strip()
        if not line:
            return
        low = line.lower()
        if low in ("/quit", "/exit", "/çık", "/cik", "çık", "cik", "exit", "quit"):
            state["quit"] = True
            return
        if low in ("/help", "/yardim", "/yardım", "yardım", "yardim", "?"):
            console.log("  Sesli: 'Freefall, ...' / 'Asistan, ...'  (durdurma: 'dur')")
            console.log("  Yazılı: komutu yazıp Enter.  Komutlar: /mic  /mic <numara|ad|next>  /wake on|off  /help  /quit")
            return
        if low.startswith("/wake") or low.startswith("/uyan"):
            arg = low.split(None, 1)[1].strip() if len(low.split(None, 1)) > 1 else ""
            if arg in ("on", "aç", "ac", "1"):
                wake_required = True
            elif arg in ("off", "kapat", "0"):
                wake_required = False
            console.log(f"[wake] uyandırma kelimesi {'AÇIK' if wake_required else 'KAPALI'}")
            return
        if low.startswith("/mic") or low.startswith("/mikrofon"):
            parts = low.split(None, 1)
            if len(parts) == 1:
                show_mics()
            else:
                switch_mic(parts[1])
            return
        if line.startswith("/"):
            console.log(f"[bilinmeyen komut] {line} — /help")
            return
        if is_stop(line):
            state["stop"] = True
            console.log(f"[dur] {line}")
            return
        console.log(f"[yazdın] {line}")
        queue_.put_nowait((line, "yazılı"))

    # ---------------- klavye: engelleyen getwch() ile ayrı iş parçacığı
    def on_key(ch: str) -> None:
        if state["quit"]:
            return
        if ch == "\x03":  # Ctrl+C
            state["quit"] = True
            return
        if ch == "\r":
            line, console.buf = console.buf, ""
            console.changed()
            handle_line(line)
            return
        if ch == "\b":
            console.buf = console.buf[:-1]
            console.changed()
            return
        if ch == "\t" or ord(ch) < 32:
            return
        if len(console.buf) < MAX_LINE:
            console.buf += ch
            console.changed()

    def key_reader() -> None:
        """Klavyeyi engelleyen okumayla dinler; her tuşu anında döngüye iletir."""
        while not state["quit"] and msvcrt is not None:
            try:
                ch = msvcrt.getwch()
            except Exception:
                time.sleep(0.05)
                continue
            if ch in ("\x00", "\xe0"):  # ok tuşları / işlev tuşları: ikinci kodu yut
                try:
                    msvcrt.getwch()
                except Exception:
                    pass
                continue
            try:
                loop.call_soon_threadsafe(on_key, ch)
            except RuntimeError:
                return

    # ---------------- durum çubuğu güncellemesi (düşük maliyet)
    async def ui_loop() -> None:
        while not state["quit"]:
            if abs(console.level - mic.level) >= 0.03:
                console.level = mic.level
                console.changed()
            await asyncio.sleep(0.06)

    # ---------------- açılış
    bar = "=" * 62
    for line in (
        bar,
        "  FREEFALL SESLİ + YAZILI ASİSTAN  —  dinliyorum",
        f"  model    : {cfg.provider}",
        f"  konuşma  : {stt.name} (dil: {cfg.stt_language or 'otomatik'})",
        f"  karar    : {getattr(decider, 'name', cfg.decider)}",
        f"  mikrofon : {console.device}   (/mic ile değiştir)",
        "  sesli    : 'Freefall, ...' ya da 'Asistan, ...' ile başlayın",
        "  yazılı   : aşağıya yazıp Enter (uyandırma gerekmez)",
        "  durdurma : 'dur' deyin/yazın veya Esc'ye iki kez basın",
        "  komutlar : /mic  /mic <numara|ad>  /wake on|off  /help  /quit",
        bar,
    ):
        console.log(line)

    tasks = [asyncio.create_task(reader()), asyncio.create_task(task_loop()), asyncio.create_task(ui_loop())]
    key_thread = threading.Thread(target=key_reader, name="keys", daemon=True)
    if msvcrt is not None:
        key_thread.start()
    try:
        while not state["quit"]:
            await asyncio.sleep(0.1)
    finally:
        state["quit"] = True
        mic.stop()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        console.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(0)
