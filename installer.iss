; Slitra Inno Setup script (Inno Setup 6.3+ / 7).
; NEVER change MyAppId: it is what lets upgrades replace the previous version while keeping data.

#define MyAppName "Slitra"
#define MyAppVersion "4.2.1"
#define MyAppPublisher "Abdalhamed H. Ahmed (ZAT AL-EMAD FACTORY)"
#define MyAppURL "https://github.com/abdalhamedhahmed/Siltra"
#define MyAppExeName "Slitra.exe"
#define MyAppId "{{8F4C2E9A-7B31-4D5F-A6C0-1E9D4B8A7301}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
VersionInfoVersion={#MyAppVersion}.0
VersionInfoDescription={#MyAppName} Coil Slitting Optimizer Setup
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
DefaultDirName={autopf}\Slitra
DefaultGroupName=Slitra
DisableProgramGroupPage=yes
DisableDirPage=auto
UsePreviousAppDir=yes
UsePreviousGroup=yes
LicenseFile=LICENSE
OutputDir=installer_output
OutputBaseFilename=SlitraSetup-{#MyAppVersion}
SetupIconFile=slitra.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
; The application is installed under Program Files. User data lives in %PROGRAMDATA%\Slitra\data,
; and database files are explicitly excluded from the payload.
Source: "dist\Slitra\*"; DestDir: "{app}"; Excludes: "*.db,*.db-wal,*.db-shm,*.sqlite"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Slitra"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\Slitra"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; Manual install: the Finished page offers "Launch Slitra" (not in silent mode).
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,Slitra}"; Flags: nowait postinstall skipifsilent runasoriginaluser
; In-app update: launched with /SILENT /CLOSEAPPLICATIONS /RELAUNCH=1. After installing,
; start the new Slitra.exe again as the original (non-elevated) user.
Filename: "{app}\{#MyAppExeName}"; Flags: nowait postinstall runasoriginaluser; Check: IsSilentRelaunch

[Code]
function IsSilentRelaunch: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

function GetTimestamp: String;
begin
  Result := GetDateTimeString('yyyymmdd_hhnnss', #0, #0);
end;

function IsUpgrade: Boolean;
var
  DataDir, InstallDir: String;
begin
  DataDir := ExpandConstant('{commonappdata}\Slitra\data');
  InstallDir := ExpandConstant('{app}');

  { A live database or an existing install directory is an upgrade even if the uninstall
    registry entry is missing or recorded under the wrong view. Never detect upgrades by
    the absence of a registry key. }
  Result :=
    FileExists(AddBackslash(DataDir) + 'slitra.db') or
    DirExists(DataDir) or
    DirExists(InstallDir) or
    RegKeyExists(HKLM64, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#MyAppId}_is1');
end;

function BackupDatabase(const DataDir, BackupDir, Stamp: String): Boolean;
var
  Src, Dst: String;
begin
  Result := True;
  Src := AddBackslash(DataDir) + 'slitra.db';
  if not FileExists(Src) then
    Exit;

  if not ForceDirectories(BackupDir) then
  begin
    Log('Backup failed: could not create ' + BackupDir);
    Result := False;
    Exit;
  end;

  Dst := AddBackslash(BackupDir) + 'slitra_' + Stamp + '.db';
  if not CopyFile(Src, Dst, False) then
  begin
    Log('Backup failed: could not copy ' + Src + ' to ' + Dst);
    Result := False;
    Exit;
  end;
  if FileExists(Src + '-wal') then
    if not CopyFile(Src + '-wal', Dst + '-wal', False) then
    begin
      Log('Backup failed: could not copy ' + Src + '-wal');
      Result := False;
      Exit;
    end;
  if FileExists(Src + '-shm') then
    if not CopyFile(Src + '-shm', Dst + '-shm', False) then
    begin
      Log('Backup failed: could not copy ' + Src + '-shm');
      Result := False;
      Exit;
    end;
  Log('Existing Slitra database backed up to ' + Dst);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  DataRoot, DataDir, BackupDir, Stamp: String;
begin
  if CurStep <> ssInstall then
    Exit;

  DataRoot := ExpandConstant('{commonappdata}\Slitra');
  DataDir := AddBackslash(DataRoot) + 'data';
  Stamp := GetTimestamp;

  { Always back up a live database before replacing application files. Data folders are never
    renamed, moved or recreated by the installer. The application performs schema migrations
    against the same slitra.db at its permanent location. }
  if FileExists(AddBackslash(DataDir) + 'slitra.db') then
  begin
    BackupDir := AddBackslash(DataDir) + 'backups';
    if not BackupDatabase(DataDir, BackupDir, Stamp) then
      RaiseException('Setup could not back up the existing Slitra database. Installation stopped to protect your data.');
  end
  else if IsUpgrade then
  begin
    { Previous install with no recognized live database: keep it that way. Do not rename the
      data folder or create an empty replacement database; simply install the application. }
    Log('Slitra install upgrade detected, but no live slitra.db was present at ' + DataDir);
  end;
end;
