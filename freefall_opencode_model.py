"""OpenCode'da AKTİF olan modeli Freefall sağlayıcı ayarına çevirir.

Kullanım:
  python freefall_opencode_model.py --env     # KEY=VALUE satırları (cmd için)
  python freefall_opencode_model.py --show    # insan-okur özet (anahtar yazılmaz)

OpenCode'dan model bilgisi `opencode api get /api/model/default` ile alınır;
CLI yoksa ~/.config/opencode/opencode.json içindeki "model" alanına bakılır.

Freefall ekran görüntüsü gönderdiği için görüntü (image) girdisi destekleyen
bir model gerekir. Aktif model görüntü desteklemiyorsa görüntü destekli
yedek modele (evren / deepseek-v4.1-flash) düşülür ve bu not edilir.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

OPENCODE_CONFIG = Path.home() / ".config" / "opencode" / "opencode.json"
SECRETS_DIR = Path.home() / ".config" / "opencode" / "secrets"
FREEFALL_CONFIG = Path.home() / ".config" / "freefall" / "config.toml"

FALLBACK_MODEL = "deepseek-v4.1-flash"
FALLBACK_BASE = "https://evren-llmapi.ssyz.org.tr/v1"

# OpenCode providerID -> (Freefall spec öneki, varsayılan /v1 adresi, anahtar dosyası)
PROVIDERS = {
    "evren": ("openai-compatible", "https://evren-llmapi.ssyz.org.tr/v1", "evren-api-key.txt"),
    "nvidia": ("openai-compatible", "https://integrate.api.nvidia.com/v1", "nvidia-api-key.txt"),
}


def _secret(name: str) -> str:
    try:
        return (SECRETS_DIR / name).read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _evren_base_url() -> str:
    return FALLBACK_BASE


def _opencode_default() -> dict | None:
    """OpenCode CLI üzerinden aktif varsayılan modeli döndür."""
    try:
        out = subprocess.run(
            ["opencode", "api", "get", "/api/model/default"],
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        data = json.loads(out.stdout or "{}")
        d = data.get("data") or {}
        if d.get("providerID") and d.get("modelID"):
            return d
    except Exception:
        pass
    # CLI yok ya da yanıt yok: yapılandırma dosyasındaki "model" alanı
    try:
        raw = json.loads(OPENCODE_CONFIG.read_text(encoding="utf-8"))
        model = raw.get("model")
        if isinstance(model, dict):
            pid, mid = model.get("providerID"), model.get("model")
        elif isinstance(model, str) and "/" in model:
            pid, mid = model.split("/", 1)
        else:
            return None
        if pid and mid:
            return {"providerID": pid, "modelID": mid}
    except Exception:
        return None
    return None


def _freefall_config_model() -> str:
    try:
        text = FREEFALL_CONFIG.read_text(encoding="utf-8")
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("provider") and "=" in line:
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return ""


def resolve(require_image: bool = True) -> dict:
    """Aktif OpenCode modelini freefall için çöz.

    Dönen alanlar: provider_id, model_id, label, spec, base_url, key,
    image (bool), fallback (bool), note (str)
    """
    oc = _opencode_default() or {}
    pid = str(oc.get("providerID") or "")
    mid = str(oc.get("modelID") or "")
    caps = oc.get("capabilities") or {}
    inputs = caps.get("input") or []
    has_image = "image" in inputs if inputs else False
    label = f"{pid}/{mid}" if pid and mid else "bilinmiyor"

    def fallback(note: str) -> dict:
        # Ekran işleri için en hızlı + görsel destekli: Gemini Flash Lite
        # (anahtar varsa). Yoksa evren DeepSeek V4.1 Flash.
        gkey = (os.environ.get("GEMINI_API_KEY") or "").strip()
        if not gkey and os.name == "nt":
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                    v, _t = winreg.QueryValueEx(k, "GEMINI_API_KEY")
                    gkey = str(v).strip()
            except Exception:
                pass
        if gkey:
            return {
                "provider_id": "gemini",
                "model_id": "gemini-3.5-flash-lite",
                "label": "gemini/gemini-3.5-flash-lite",
                "active": label,
                "spec": "gemini:gemini-3.5-flash-lite",
                "base_url": "",
                "key": gkey,
                "image": True,
                "fallback": True,
                "note": note,
            }
        key = _secret("evren-api-key.txt") or os.environ.get("EVREN_API_KEY", "")
        return {
            "provider_id": "evren",
            "model_id": FALLBACK_MODEL,
            "label": f"evren/{FALLBACK_MODEL}",
            "active": label,
            "spec": f"openai-compatible:{FALLBACK_MODEL}",
            "base_url": _evren_base_url(),
            "key": key,
            "image": True,
            "fallback": True,
            "note": note,
        }

    if not pid or not mid:
        return fallback("OpenCode aktif modeli okunamadı; evren kullanılıyor")

    if require_image and not has_image:
        return fallback(
            f"OpenCode aktif modeli {label} görüntü (ekran) girdisini desteklemiyor; ekran için evren kullanılıyor"
        )

    if pid in PROVIDERS:
        prefix, base, key_file = PROVIDERS[pid]
        settings = oc.get("settings") or {}
        base = str(settings.get("baseURL") or base)
        key = _secret(key_file) or (str(settings.get("apiKey") or "") if pid == "evren" else "")
        if not key:
            return fallback(f"{label} için API anahtarı bulunamadı; evren kullanılıyor")
        return {
            "provider_id": pid,
            "model_id": mid,
            "label": label,
            "active": label,
            "spec": f"{prefix}:{mid}",
            "base_url": base.rstrip("/"),
            "key": key,
            "image": has_image,
            "fallback": False,
            "note": "",
        }

    # Evren/NVIDIA dışındaki sağlayıcılar Freefall'un yerel sağlayıcı adlarıyla
    native = {"openrouter": "openrouter", "anthropic": "anthropic", "openai": "openai", "gemini": "gemini",
              "google": "gemini", "deepseek": "deepseek"}
    if pid in native:
        env_name = {"openrouter": "OPENROUTER_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
                    "gemini": "GEMINI_API_KEY", "google": "GEMINI_API_KEY", "deepseek": "DEEPSEEK_API_KEY"}[pid]
        return {
            "provider_id": pid,
            "model_id": mid,
            "label": label,
            "active": label,
            "spec": f"{native[pid]}:{mid}",
            "base_url": "",
            "key": os.environ.get(env_name, ""),
            "image": has_image,
            "fallback": False,
            "note": "",
        }

    return fallback(f"{label} Freefall tarafından desteklenmiyor; evren kullanılıyor")


def env_for(res: dict) -> dict[str, str]:
    env = {
        "FREEFALL_PROVIDER": res["spec"],
        "FREEFALL_ACTIVE_KEY": res["key"],
    }
    if res["spec"].startswith("openai-compatible:"):
        env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] = res["base_url"]
    return env


def apply_env(res: dict) -> None:
    for k, v in env_for(res).items():
        os.environ[k] = v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", action="store_true", help="KEY=VALUE satırları yaz")
    ap.add_argument("--show", action="store_true", help="özet yaz")
    ap.add_argument("--no-require-image", action="store_true", help="görüntü desteği şartı arama")
    a = ap.parse_args()
    res = resolve(require_image=not a.no_require_image)
    if a.env:
        for k, v in env_for(res).items():
            print(f"{k}={v}")
    if a.show or not a.env:
        print(f"OpenCode aktif model : {res['active']}")
        print(f"Freefall sağlayıcı   : {res['spec']}  @ {res['base_url'] or '(yerel varsayılan)'}")
        print(f"Görüntü desteği      : {'var' if res['image'] else 'yok'}")
        if res["note"]:
            print(f"Not                  : {res['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
