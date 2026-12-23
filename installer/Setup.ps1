<#
  Freefall Asistan — kurulum betiği (KVKK onaylı, WinForms arayüzlü).
  Kullanım:  powershell -ExecutionPolicy Bypass -File Setup.ps1
#>
param(
  [string]$RepoUrl = "https://github.com/Wyzuee/freefall-asistan",
  [string]$InstallDir = "$env:LOCALAPPDATA\FreefallAsistan",
  [switch]$Silent,
  [switch]$AcceptKvkk
)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$kvkkPath = Join-Path $scriptDir "KVKK.txt"
if (-not (Test-Path $kvkkPath)) { $kvkkPath = Join-Path $scriptDir "..\KVKK.md" }
$kvkkText = if (Test-Path $kvkkPath) { Get-Content $kvkkPath -Raw -Encoding UTF8 } else { "KVKK metni bulunamadı." }

function Show-KvkkDialog {
  $form = New-Object System.Windows.Forms.Form
  $form.Text = "Freefall Asistan - Kurulum ve KVKK Onayı"
  $form.Size = New-Object System.Drawing.Size(760, 620)
  $form.StartPosition = "CenterScreen"
  $form.FormBorderStyle = "FixedDialog"
  $form.MaximizeBox = $false
  $form.Font = New-Object System.Drawing.Font("Segoe UI", 10)
  $form.BackColor = [System.Drawing.Color]::FromArgb(11, 16, 26)

  $title = New-Object System.Windows.Forms.Label
  $title.Text = "FREEFALL ASİSTAN — KVKK AYDINLATMA METNİ"
  $title.ForeColor = [System.Drawing.Color]::FromArgb(53, 224, 200)
  $title.Font = New-Object System.Drawing.Font("Segoe UI", 14, [System.Drawing.FontStyle]::Bold)
  $title.Location = New-Object System.Drawing.Point(24, 18)
  $title.AutoSize = $true
  $form.Controls.Add($title)

  $sub = New-Object System.Windows.Forms.Label
  $sub.Text = "Kuruluma devam etmek için aydınlatma metnini okuyup kabul etmeniz gerekir."
  $sub.ForeColor = [System.Drawing.Color]::FromArgb(123, 138, 165)
  $sub.Location = New-Object System.Drawing.Point(24, 52)
  $sub.AutoSize = $true
  $form.Controls.Add($sub)

  $txt = New-Object System.Windows.Forms.RichTextBox
  $txt.Text = $kvkkText
  $txt.Location = New-Object System.Drawing.Point(24, 84)
  $txt.Size = New-Object System.Drawing.Size(700, 380)
  $txt.ReadOnly = $true
  $txt.BorderStyle = "FixedSingle"
  $txt.BackColor = [System.Drawing.Color]::FromArgb(16, 22, 36)
  $txt.ForeColor = [System.Drawing.Color]::FromArgb(233, 239, 252)
  $txt.Font = New-Object System.Drawing.Font("Segoe UI", 9)
  $form.Controls.Add($txt)

  $chk = New-Object System.Windows.Forms.CheckBox
  $chk.Text = "KVKK aydınlatma metnini okudum, kişisel verilerimin işlenmesine açık rıza veriyorum."
  $chk.ForeColor = [System.Drawing.Color]::FromArgb(233, 239, 252)
  $chk.Location = New-Object System.Drawing.Point(24, 478)
  $chk.Size = New-Object System.Drawing.Size(700, 28)
  $form.Controls.Add($chk)

  $ok = New-Object System.Windows.Forms.Button
  $ok.Text = "Kabul Ediyorum ve Kur"
  $ok.Location = New-Object System.Drawing.Point(520, 520)
  $ok.Size = New-Object System.Drawing.Size(204, 40)
  $ok.BackColor = [System.Drawing.Color]::FromArgb(53, 224, 200)
  $ok.ForeColor = [System.Drawing.Color]::FromArgb(4, 33, 29)
  $ok.FlatStyle = "Flat"
  $ok.Font = New-Object System.Drawing.Font("Segoe UI", 10, [System.Drawing.FontStyle]::Bold)
  $ok.Enabled = $false
  $form.Controls.Add($ok)

  $cancel = New-Object System.Windows.Forms.Button
  $cancel.Text = "Reddet / İptal"
  $cancel.Location = New-Object System.Drawing.Point(400, 520)
  $cancel.Size = New-Object System.Drawing.Size(112, 40)
  $cancel.BackColor = [System.Drawing.Color]::FromArgb(22, 30, 48)
  $cancel.ForeColor = [System.Drawing.Color]::FromArgb(233, 239, 252)
  $cancel.FlatStyle = "Flat"
  $form.Controls.Add($cancel)

  $chk.Add_CheckedChanged({ $ok.Enabled = $chk.Checked })
  $ok.Add_Click({ $form.DialogResult = [System.Windows.Forms.DialogResult]::OK; $form.Close() })
  $cancel.Add_Click({ $form.DialogResult = [System.Windows.Forms.DialogResult]::Cancel; $form.Close() })
  $form.AcceptButton = $ok
  $form.CancelButton = $cancel
  $form.TopMost = $true
  $res = $form.ShowDialog()
  return ($res -eq [System.Windows.Forms.DialogResult]::OK)
}

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }

if (-not $AcceptKvkk) {
  if ($Silent) { Write-Error "Sessiz kurulumda -AcceptKvkk gerekli (KVKK onayı)."; exit 2 }
  if (-not (Show-KvkkDialog)) { Write-Host "KVKK onayı verilmedi; kurulum iptal edildi."; exit 1 }
}

Write-Step "Kurulum klasörü: $InstallDir"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

# 1) Kaynak kod: git varsa depodan klonla, yoksa bu klasörün kopyasını kullan
$srcDir = Join-Path $InstallDir "app"
if (Get-Command git -ErrorAction SilentlyContinue) {
  if (Test-Path (Join-Path $srcDir ".git")) {
    Write-Step "Depo güncelleniyor..."
    git -C $srcDir pull --ff-only 2>&1 | Out-Host
  } else {
    Write-Step "Depo indiriliyor: $RepoUrl"
    git clone --depth 1 $RepoUrl $srcDir 2>&1 | Out-Host
  }
} else {
  Write-Step "git bulunamadı; bu setup klasöründeki dosyalar kopyalanıyor"
  New-Item -ItemType Directory -Force -Path $srcDir | Out-Null
  Copy-Item (Join-Path $scriptDir "*") $srcDir -Recurse -Force
}

# 2) Python bul
$py = $null
foreach ($cand in @("py -3.13", "py -3.12", "py -3", "python")) {
  $parts = $cand.Split(" ")
  try {
    $v = & $parts[0] @($parts[1..($parts.Length - 1)] + @("--version")) 2>$null
    if ($LASTEXITCODE -eq 0) { $py = $cand; break }
  } catch {}
}
if (-not $py) {
  [System.Windows.Forms.MessageBox]::Show("Python 3.11+ bulunamadı. https://www.python.org/downloads/ adresinden kurun (PATH'e ekleyin).", "Freefall Asistan") | Out-Null
  exit 3
}
Write-Step "Python: $py"

# 3) Sanal ortam + bağımlılıklar
$venv = Join-Path $srcDir ".venv"
if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) {
  Write-Step "Sanal ortam oluşturuluyor..."
  & cmd /c "$py -m venv `"$venv`"" 2>&1 | Out-Host
}
$vpy = Join-Path $venv "Scripts\python.exe"
Write-Step "Bağımlılıklar kuruluyor (Freefall + GUI)..."
& $vpy -m pip install --quiet --upgrade pip 2>&1 | Out-Host
& $vpy -m pip install --quiet -e "$srcDir" 2>&1 | Out-Host
& $vpy -m pip install --quiet "sounddevice==0.5.6" "pystray==0.19.5" "customtkinter==5.2.2" 2>&1 | Out-Host
Write-Step "Bağımlılıklar hazır"

# 4) Kısayollar
$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath("Desktop")
$startup = [Environment]::GetFolderPath("Startup")
$icon = Join-Path $srcDir "freefall.ico"
foreach ($dir in @($desktop, $startup)) {
  $lnk = $ws.CreateShortcut((Join-Path $dir "Freefall Asistan.lnk"))
  $lnk.TargetPath = $vpy.Replace("python.exe", "pythonw.exe")
  $lnk.Arguments = '"' + (Join-Path $srcDir "freefall_gui.py") + '"'
  $lnk.WorkingDirectory = $srcDir
  $lnk.WindowStyle = 1
  if (Test-Path $icon) { $lnk.IconLocation = "$icon,0" }
  $lnk.Description = "Freefall Asistan - sesli & yazili masaustu asistani"
  $lnk.Save()
}

# 5) Kaldırma betiği
$uninstall = Join-Path $InstallDir "Kaldir.cmd"
@"
@echo off
chcp 65001 >nul
echo Freefall Asistan kaldiriliyor...
taskkill /IM pythonw.exe /F >nul 2>&1
del "%USERPROFILE%\Desktop\Freefall Asistan.lnk" >nul 2>&1
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Freefall Asistan.lnk" >nul 2>&1
rmdir /S /Q "%~dp0"
echo Kaldirildi.
pause
"@ | Set-Content -Path $uninstall -Encoding UTF8

[System.Windows.Forms.MessageBox]::Show("Kurulum tamamlandı.`n`nMasasüstündeki 'Freefall Asistan' kısayolundan açabilirsiniz.`nKaldırmak için: $uninstall", "Freefall Asistan") | Out-Null
exit 0
