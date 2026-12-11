; Установщик JanAna CRM (Inno Setup 6).
; Сборка: сначала  pyinstaller janana.spec,  затем
;   ISCC packaging\janana.iss /DAppVersion=0.2.1
; Результат: dist\installer\JanAnaCRM-Setup-<версия>.exe
;
; Ставит программу без прав администратора (в профиль пользователя), создаёт ярлыки
; на рабочем столе и в «Пуске», удаляется через «Параметры → Приложения».
; Данные клиники (%LOCALAPPDATA%\JanAnaCRM — база, бэкапы, ключ) установщик НЕ трогает:
; ни при обновлении, ни при удалении.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "JanAna CRM"
#define AppExe "JanAnaCRM.exe"

[Setup]
AppId={{6B7C2E4A-3F1D-4E8B-9A2C-5D7E1F0A9B31}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=JanAna clinic
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\JanAnaCRM
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\installer
OutputBaseFilename=JanAnaCRM-Setup-{#AppVersion}
SetupIconFile=..\clinic\static\clinic\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Ярлык на рабочем столе"; GroupDescription: "Ярлыки:"
Name: "autostart"; Description: "Запускать при входе в Windows"; GroupDescription: "Ярлыки:"; Flags: unchecked

[InstallDelete]
; Обновление: убираем файлы прошлой версии, чтобы не осталось старых модулей.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\JanAnaCRM\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: autostart

[Run]
Filename: "{app}\{#AppExe}"; Description: "Запустить {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
{ Окно программы работает на Microsoft Edge WebView2. В Windows 11 он есть всегда,
  в Windows 10 — почти всегда. Если нет — программа откроется в браузере, предупредим. }
function HasWebView2(): Boolean;
var
  Ver: String;
  Key: String;
begin
  Key := 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  Result :=
    (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0'))
    or (RegQueryStringValue(HKLM, Key, 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0'))
    or (RegQueryStringValue(HKCU, Key, 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and (not WizardSilent()) and (not HasWebView2()) then
    MsgBox('На компьютере не найден Microsoft Edge WebView2 Runtime.' + #13#10 +
           'Программа будет работать, но откроется в браузере, а не в отдельном окне.' + #13#10 + #13#10 +
           'Чтобы было окно, установите «WebView2 Runtime» с сайта Microsoft (бесплатно).',
           mbInformation, MB_OK);
end;
