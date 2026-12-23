# Inno Setup paketi için payload klasörünü hazırlar (geliştirici içindir).
# Kullanım: powershell -ExecutionPolicy Bypass -File installer\build-payload.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$payload = Join-Path $root "installer\payload"
if (Test-Path $payload) { Remove-Item $payload -Recurse -Force }
New-Item -ItemType Directory -Force -Path $payload | Out-Null
Write-Host "Kaynak dosyalar kopyalanıyor..."
$items = @(
  "src", "pyproject.toml", "README.md", "LICENSE", "KVKK.md", "freefall.ico",
  "freefall_gui.py", "freefall_fallback.py", "freefall_opencode_model.py",
  "freefall_voice_daemon.py", "freefall_mcp_launch.py",
  "freefall-mcp.cmd", "freefall-gui.cmd", "freefall-voice.cmd"
)
foreach ($i in $items) {
  $p = Join-Path $root $i
  if (Test-Path $p) {
    Copy-Item $p (Join-Path $payload $i) -Recurse -Force
  }
}
# .venv'yi taşınabilir olarak kopyala
$venv = Join-Path $root ".venv"
if (Test-Path $venv) {
  Write-Host ".venv kopyalanıyor (birkaç dakika sürebilir)..."
  robocopy $venv (Join-Path $payload ".venv") /E /NFL /NDL /NJH /NJS /NP | Out-Null
}
Copy-Item (Join-Path $root "installer\KVKK.txt") $payload -Force
Write-Host "Payload hazır: $payload"
Write-Host "Şimdi: iscc installer\FreefallAsistan.iss"
