; Freefall Asistan — Inno Setup 6 betiği
; Derlemek için: iscc installer\FreefallAsistan.iss  (önce installer\build-payload.ps1 çalıştırın)
; LicenseFile sayesinde kurulum sihirbazı KVKK metnini gösterir ve
; "Kabul ediyorum" işaretlenmeden İleri düğmesi etkinleşmez.

#define AppName "Freefall Asistan"
#define AppVersion "1.0.0"
#define AppPublisher "Wyzuee"
#define AppURL "https://github.com/Wyzuee/freefall-asistan"

[Setup]
AppId={{8F3B2B6A-6D1E-4C2F-9F44-FREEFALLASISTAN}}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}/issues
DefaultDirName={localappdata}\FreefallAsistan
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=FreefallAsistan-Setup
SetupIconFile=..\freefall.ico
UninstallDisplayIcon={app}\freefall.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
LicenseFile=KVKK.txt
; KVKK kabul edilmeden kurulum başlamaz (Inno lisans sayfası zorunludur)

[Languages]
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "Masaüstü kısayolu oluştur"; GroupDescription: "Kısayollar:"
Name: "startupicon"; Description: "Windows açılışında başlat"; GroupDescription: "Kısayollar:"

[Files]
Source: "payload\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\freefall_gui.py"""; WorkingDir: "{app}"; IconFilename: "{app}\freefall.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\freefall_gui.py"""; WorkingDir: "{app}"; IconFilename: "{app}\freefall.ico"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\freefall_gui.py"""; WorkingDir: "{app}"; IconFilename: "{app}\freefall.ico"; Tasks: startupicon

[Run]
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: """{app}\freefall_gui.py"""; Description: "Freefall Asistan'ı başlat"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
