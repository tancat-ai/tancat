; TanCat for Windows - Inno Setup 6 script.
;
; The shape is Ollama's: a wizard with a progress bar, a per-user install under
; %LOCALAPPDATA%\Programs, the user PATH, a Start-menu shortcut, an Add/Remove Programs
; entry, the running app stopped before an upgrade and started again afterwards.
;
; What this installer does NOT do: it does not bundle Python, it does not touch the
; licence, and it never deletes generated tests, evidence or model files. The install
; itself is done by bootstrap.ps1, which runs `uv tool install tancat` the same way a
; person would, so the update path stays uv's.
;
; Build with scripts/installer/build.ps1 (it passes AppVersion and the output path).

#define AppName "TanCat"
#define AppPublisher "Cat Tan Operations Ltd"
#define AppUrl "https://tancat.dev/"
#define BootstrapName "bootstrap.ps1"
#define LauncherName "TanCat.cmd"

#ifndef AppVersion
  #define AppVersion "0.1.2"
#endif

[Setup]
AppId={{9C2B7E10-4B7E-4C1E-9C3E-1A5C7D2F6B41}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}trust.html
AppUpdatesURL={#AppUrl}install.html
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
; One user, one install: no elevation, no machine-wide PATH edit.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ChangesEnvironment=yes
; The app is a background process, so let the wizard close it rather than fail.
CloseApplications=yes
RestartApplications=no
OutputDir=dist
OutputBaseFilename=TanCat-Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#LauncherName}
; Per-user data lives outside {app}; the uninstaller asks before removing the licence and
; never removes a workspace. See [Code].
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "{#BootstrapName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#LauncherName}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#LauncherName}"; WorkingDir: "{app}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#LauncherName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
; ONE launch path (d-0209). The wizard's postinstall entry is it: it shows the "Start
; TanCat" checkbox, it is skipped in a silent install, and it runs after the upgrade has
; replaced the files. A second start from [Code] raced this one over the same
; `uv tool install`, so the code-side starter was removed and this is the only one.
Filename: "{app}\{#LauncherName}"; Description: "Start TanCat"; Flags: postinstall nowait skipifsilent

[Registry]
; The user PATH, added once and removed on uninstall. The app's launcher is always
; addressable by name after this, which is what "open a terminal and type tancat" needs.
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; \
    ValueData: "{olddata};{app}"; Check: NeedsAddPath(ExpandConstant('{app}'))

[UninstallDelete]
; Only what the installer itself created. Workspaces and the licence are handled in [Code].
Type: files; Name: "{app}\{#BootstrapName}"
Type: files; Name: "{app}\{#LauncherName}"

[Code]
const
  LicenceDirName = '.ai-test-gen';
  AppDataDirName = 'TanCat';

function NeedsAddPath(Param: string): boolean;
var
  OrigPath: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
  begin
    Result := True;
    exit;
  end;
  { Look for the path with leading and trailing semicolon, so a substring does not match. }
  Result := Pos(';' + Uppercase(Param) + ';', ';' + Uppercase(OrigPath) + ';') = 0;
end;

function AppPidFile(): string;
begin
  Result := ExpandConstant('{localappdata}\TanCat\app.pid');
end;

function ReadAppPid(): Integer;
var
  Raw: AnsiString;
  Text: string;
begin
  Result := 0;
  if not FileExists(AppPidFile()) then
    exit;
  if LoadStringFromFile(AppPidFile(), Raw) then
  begin
    Text := Trim(String(Raw));
    Result := StrToIntDef(Text, 0);
  end;
end;

function StopRunningApp(): Boolean;
var
  Pid: Integer;
  ResultCode: Integer;
begin
  Result := False;
  Pid := ReadAppPid();
  if Pid <= 0 then
    exit;
  { Only OUR process, by the id bootstrap wrote. Never "all python.exe". }
  if Exec(ExpandConstant('{sys}\taskkill.exe'), '/PID ' + IntToStr(Pid) + ' /T /F',
          '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  { The upgrade case: a running app holds the tool directory open. Stop ours, then let
    the wizard replace the files; [Run] starts it again at the end. }
  StopRunningApp();
  Result := '';
end;

function InitializeUninstall(): Boolean;
var
  Answer: Integer;
  LicenceDir: string;
begin
  Result := True;

  { Stop the app, but only the one bootstrap started. }
  StopRunningApp();

  { Ask before touching anything the buyer made. Default is Keep.
    The question names the whole folder and what is in it, because deleting "the licence"
    used to delete the settings, the local key and the run history with it (d-0210). }
  Answer := MsgBox(
    'TanCat will be removed from this user account.' + #13#10 + #13#10 +
    'Your generated tests, evidence and workspace folder are NOT touched - they stay where they are.' + #13#10 + #13#10 +
    'TanCat also keeps a folder on this machine with your licence key, your settings, your local config key, the last-run record and the doctor log:' + #13#10 +
    '  ' + ExpandConstant('{userprofile}\.ai-test-gen') + #13#10 + #13#10 +
    'Delete that whole folder as well? Choose No to keep all of it.',
    mbConfirmation, MB_YESNO or MB_DEFBUTTON2);

  if Answer = IDYES then
  begin
    LicenceDir := ExpandConstant('{userprofile}\' + LicenceDirName);
    if DirExists(LicenceDir) then
      DelTree(LicenceDir, True, True, True);
  end;
end;

function StripPathEntry(const PathValue, Entry: string): string;
var
  Remaining, Current: string;
  P: Integer;
begin
  { Rebuild the value without the entry we added, compared case-insensitively and as a
    whole segment. Nothing else in the user's PATH is touched. }
  Remaining := PathValue;
  Result := '';
  while Remaining <> '' do
  begin
    P := Pos(';', Remaining);
    if P = 0 then
    begin
      Current := Remaining;
      Remaining := '';
    end
    else
    begin
      Current := Copy(Remaining, 1, P - 1);
      Remaining := Copy(Remaining, P + 1, Length(Remaining) - P);
    end;
    if (Current <> '') and (CompareText(Current, Entry) <> 0) then
    begin
      if Result <> '' then
        Result := Result + ';';
      Result := Result + Current;
    end;
  end;
end;

procedure RemoveFromUserPath();
var
  OrigPath, NewPath: string;
begin
  { d-0211: the HKCU Path entry was added and never removed. This removes exactly the
    one segment the installer added, and leaves every other entry as it was. }
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', OrigPath) then
    exit;
  NewPath := StripPathEntry(OrigPath, ExpandConstant('{app}'));
  if NewPath <> OrigPath then
    RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', NewPath);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Answer: Integer;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    RemoveFromUserPath();

    { The workspace is the buyer's folder, so the last word is theirs. Ask, and only open
      it when they say yes: the uninstaller never deletes it. }
    Answer := MsgBox(
      'TanCat is removed. Your workspace (generated tests and evidence) is still on this machine.' + #13#10 + #13#10 +
      'Open its folder now so you can keep or delete it yourself?',
      mbInformation, MB_YESNO or MB_DEFBUTTON1);
    if Answer = IDYES then
      ShellExec('open', ExpandConstant('{userprofile}'), '', '', SW_SHOWNORMAL, ewNoWait, Answer);
  end;
end;
