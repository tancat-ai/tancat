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
  AppDataDirName = 'TanCat';

function LicenceFolder(): string;
begin
  { j-0411: the product's own folder, beside the installer's logs. One answer, so the words and
    the delete cannot name different places. }
  Result := ExpandConstant('{%LOCALAPPDATA}\TanCat');
end;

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
begin
  Result := True;

  { Stop the app, but only the one bootstrap started. }
  StopRunningApp();

  { The licence-folder question is NOT asked here. Inno asks "are you sure you want to
    completely remove TanCat?" AFTER InitializeUninstall, and asking ours first put two
    No-default questions in a row: Enter twice aborted the uninstall (j-0411). Ours is asked
    from CurUninstallStepChanged(usUninstall), below. }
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
  Folder: string;
begin
  Folder := LicenceFolder();

  if CurUninstallStep = usUninstall then
  begin
    { After Inno's own "are you sure you want to completely remove TanCat?" - so Enter twice
      continues the uninstall, and this question only decides whether the buyer's own files go
      with it. Default is No: keeping a licence costs nothing, deleting it cannot be undone. }
    Answer := MsgBox(
      'TanCat keeps your licence and your saved settings on this machine.' + #13#10 + #13#10 +
      'They are in this folder:' + #13#10 +
      Folder + #13#10 + #13#10 +
      'Delete that folder too?' + #13#10 +
      'Choose No to keep your licence and your saved settings.',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2);
    if (Answer = IDYES) and DirExists(Folder) then
      DelTree(Folder, True, True, True);
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    RemoveFromUserPath();

    { TanCat does not record where the buyer ran it, so it cannot open their tests and evidence.
      Say that plainly, and offer the one folder it can open: its own. }
    Answer := MsgBox(
      'TanCat is removed.' + #13#10 + #13#10 +
      'Your tests and evidence are in the folder you ran TanCat in. TanCat does not record where that is, so it cannot open it for you.' + #13#10 + #13#10 +
      'Open TanCat''s own folder instead? It holds your licence and settings if you kept them.',
      mbInformation, MB_YESNO or MB_DEFBUTTON2);
    if Answer = IDYES then
      if DirExists(Folder) then
        ShellExec('open', Folder, '', '', SW_SHOWNORMAL, ewNoWait, Answer)
      else
        MsgBox('That folder has been deleted, so there is nothing to open.', mbInformation, MB_OK);
  end;
end;
