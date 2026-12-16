; ROTORLINK Companion: the Windows installer (Inno Setup 6.3 or newer).
;
; It wraps the PyInstaller build (dist\ROTORLINK: ROTORLINK.exe, rotorlink-cli.exe and
; _internal\) into one file, ROTORLINK-Setup-windows-x64.exe, that:
;
;   - installs for the current user, without asking for administrator rights,
;     in %LOCALAPPDATA%\Programs\ROTORLINK (setup /ALLUSERS installs for everyone);
;   - adds ROTORLINK Companion to the Start menu and, unless unticked, the desktop;
;   - appears in Settings > Apps, whose Uninstall removes the program. Your
;     settings, logs and plugins in %LOCALAPPDATA%\ROTORLINK are kept;
;   - stops the adb server it started before it replaces or removes files.
;
; Built by .github/workflows/build.yml. By hand, after PyInstaller:
;   iscc /DAppVersion=0.1.0 packaging\windows\rotorlink.iss
; Optional: /DAppVersionNumeric=0.1.0.0  /DAppSourceDir=...\dist\ROTORLINK  /DOutputDir=...

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric AppVersion
#endif
#ifndef AppSourceDir
  #define AppSourceDir "..\..\dist\ROTORLINK"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\installer"
#endif

#define AppName "ROTORLINK Companion"
#define AppExe "ROTORLINK.exe"
#define AdbExe "_internal\tools\adb\adb.exe"

[Setup]
; Never change AppId: Windows uses it to find the installed copy to upgrade.
AppId={{092A9CB4-6960-4821-B797-2AD2232597CD}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Hammerdinnii
AppPublisherURL=https://github.com/hammerdinnii/rotorlink
AppSupportURL=https://github.com/hammerdinnii/rotorlink/issues
AppUpdatesURL=https://github.com/hammerdinnii/rotorlink/releases
AppCopyright=Free software, AGPL-3.0-or-later
VersionInfoVersion={#AppVersionNumeric}
VersionInfoDescription={#AppName} setup

DefaultDirName={autopf}\ROTORLINK
DisableProgramGroupPage=yes
DisableDirPage=auto
DisableReadyPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

OutputDir={#OutputDir}
OutputBaseFilename=ROTORLINK-Setup-windows-x64
SetupIconFile=rotorlink.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#AppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Mods for DJI Goggles 3 and N3"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; adb keeps a server running from the install folder; stop it so its files can go.
Filename: "{app}\{#AdbExe}"; Parameters: "kill-server"; Flags: runhidden skipifdoesntexist; RunOnceId: "StopAdb"

[Code]
// Before an upgrade replaces files, stop the adb server the installed copy started.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Adb: String;
  ResultCode: Integer;
begin
  Adb := ExpandConstant('{app}\{#AdbExe}');
  if FileExists(Adb) then
    Exec(Adb, 'kill-server', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;
