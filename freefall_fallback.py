"""Yedek model zinciri: kota, zaman aşımı ya da hata durumunda sırayla denenecek modeller.

Her aday şu alanları taşır:
  label      gösterim adı
  spec       Freefall provider spec'i (ör. "gemini:gemini-3.5-flash-lite")
  base_url   openai-compatible sağlayıcı adresi (gerekiyorsa)
  key        API anahtarı (ortam değişkeninden / secrets dosyasından)
  vendor     "openai-compatible" | "gemini" | "openrouter"

Ekran görüntüsü gönderildiği için tüm adaylar görüntü (image) desteklidir.
Varsayılan sıralama: en hızlı ve ekran okumada en isabetli olan Gemini 3.5
Flash Lite başta; ardından OpenCode'da aktif model, evren, NVIDIA, OpenRouter.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

SECRETS = Path.home() / ".config" / "opencode" / "secrets"
GEMINI_LABEL = "gemini/gemini-3.5-flash-lite"
GEMINI_SPEC = "gemini:gemini-3.5-flash-lite"


def _secret(name: str, env: str) -> str:
    val = os.environ.get(env, "").strip()
    if val:
        return val
    try:
        return (SECRETS / name).read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _env_key(env: str) -> str:
    """Süreç ortamı ya da kullanıcı ortamından (Windows) oku."""
    val = os.environ.get(env, "").strip()
    if val:
        return val
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                v, _t = winreg.QueryValueEx(k, env)
                return str(v).strip()
        except Exception:
            pass
    return ""


def _from_active(active: dict | None) -> dict | None:
    if not active or not active.get("spec"):
        return None
    spec = active["spec"]
    return {
        "label": active.get("label") or spec,
        "spec": spec,
        "base_url": active.get("base_url", ""),
        "key": active.get("key", ""),
        "vendor": "openai-compatible" if spec.startswith("openai-compatible:") else spec.split(":", 1)[0],
    }


def candidates(active: dict | None = None) -> list[dict]:
    """Öncelik sırasına göre yedek model adayları (görüntü destekli). Tekrarlar ayıklanır."""
    out: list[dict] = []

    def add(c: dict | None) -> None:
        if not c or not c.get("spec"):
            return
        if any(x["spec"] == c["spec"] for x in out):
            return
        out.append(c)

    # 1) Gemini Flash Lite: en hızlı ilk token + ekran okumada yüksek isabet
    gemini_key = _env_key("GEMINI_API_KEY")
    if gemini_key:
        add(
            {
                "label": GEMINI_LABEL,
                "spec": GEMINI_SPEC,
                "base_url": "",
                "key": gemini_key,
                "vendor": "gemini",
            }
        )

    # 2) OpenCode'da aktif model (görüntü destekliyse)
    add(_from_active(active))

    # 3) evren DeepSeek V4.1 Flash (görüntü destekli)
    evren_key = _secret("evren-api-key.txt", "EVREN_API_KEY")
    if evren_key:
        add(
            {
                "label": "evren/deepseek-v4.1-flash",
                "spec": "openai-compatible:deepseek-v4.1-flash",
                "base_url": "https://evren-llmapi.ssyz.org.tr/v1",
                "key": evren_key,
                "vendor": "openai-compatible",
            }
        )

    # 4) NVIDIA Nemotron (görüntü destekli)
    nvidia_key = _secret("nvidia-api-key.txt", "NVIDIA_API_KEY") or _env_key("NVIDIA_API_KEY")
    if nvidia_key:
        add(
            {
                "label": "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "spec": "openai-compatible:nvidia/nemotron-3.5-super-vl-120b-a12b",
                "base_url": "https://integrate.api.nvidia.com/v1",
                "key": nvidia_key,
                "vendor": "openai-compatible",
            }
        )

    # 5) OpenRouter (görüntü destekli)
    openrouter_key = _env_key("OPENROUTER_API_KEY")
    if openrouter_key:
        add(
            {
                "label": "openrouter/anthropic/claude-haiku-5.5",
                "spec": "openrouter:anthropic/claude-haiku-5.5",
                "base_url": "",
                "key": openrouter_key,
                "vendor": "openrouter",
            }
        )
    return out


def apply_candidate(cfg, cand: dict) -> None:
    """Freefall Config + ortam değişkenlerini adaya göre ayarla."""
    spec = cand["spec"]
    cfg.provider = spec
    vendor = cand.get("vendor") or spec.split(":", 1)[0]
    if vendor == "openai-compatible":
        if cand.get("base_url"):
            cfg.base_urls["openai-compatible"] = cand["base_url"].rstrip("/")
        if cand.get("key"):
            os.environ["FREEFALL_ACTIVE_KEY"] = cand["key"]
    elif vendor == "gemini":
        if cand.get("key"):
            os.environ["GEMINI_API_KEY"] = cand["key"]
    elif vendor == "openrouter":
        if cand.get("key"):
            os.environ["OPENROUTER_API_KEY"] = cand["key"]


_RETRYABLE = re.compile(
    r"(42\d|5\d\d|rate|limit|quota|kota|timeout|time limit|timed out|overload|"
    r"temporar|unavailable|no text|empty|error|failed|failure|connection|network|"
    r"unauthorized|401|403|429|sunucu|hata|bitti: stopped)",
    re.I,
)


def is_retryable(message: str) -> bool:
    """Hata mesajı yeniden denenebilir mi (kota, zaman aşımı, geçici sunucu hatası, boş yanıt...)."""
    if not message:
        return True
    return bool(_RETRYABLE.search(message))
