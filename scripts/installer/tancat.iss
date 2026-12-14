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
; j-0422: two wizard pages asked nothing. The tasks page had one checkbox and a repeated
; sentence, and goes away with it - [Tasks] is empty, which is what removes the page (Inno 6.7.3
; has no DisableTasks directive: the compiler answers "Unrecognized [Setup] section directive").
; The ready page only added a click; DisableReadyPage is Inno's own switch for it.
DisableReadyPage=yes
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
; Per-user data lives outside {app}, and the uninstaller never deletes it. j-0411: Inno's own
; confirmation is re-worded to state that consequence ([Messages] below), so there is one
; decision before the removal and nothing else to ask.
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#BootstrapName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#LauncherName}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; j-0422: the desktop shortcut is always created - no checkbox asks a question whose
; two answers the buyer cannot judge beforehand.
Name: "{group}\{#AppName}"; Filename: "{app}\{#LauncherName}"; WorkingDir: "{app}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#LauncherName}"; WorkingDir: "{app}"

[Run]
; ONE launch path (d-0209). The wizard's postinstall entry is it: it shows the "Start
; TanCat" checkbox, it is skipped in a silent install, and it runs after the upgrade has
; replaced the files. A second start from [Code] raced this one over the same
; `uv tool install`, so the code-side starter was removed and this is the only one.
Filename: "{app}\{#LauncherName}"; Description: "Start TanCat"; Flags: postinstall nowait skipifsilent; \
    Check: HasDesktopShortcut

[Registry]
; The user PATH, added once and removed on uninstall. The app's launcher is always
; addressable by name after this, which is what "open a terminal and type tancat" needs.
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; \
    ValueData: "{olddata};{app}"; Check: NeedsAddPath(ExpandConstant('{app}'))

[UninstallDelete]
; Only what the installer itself created. Workspaces and the licence are handled in [Code].
Type: files; Name: "{app}\{#BootstrapName}"
Type: files; Name: "{app}\{#LauncherName}"

[Messages]
; j-0424: BOX 1 is Inno's own uninstall confirmation, carrying OUR words. Blanking it does not
; remove the box - it empties it (d-0287: an empty "TanCat Uninstall" box was seen on screen) - so
; the sentence is here, and the folder uses the same {%LOCALAPPDATA} constant LicenceFolder()
; renders, never a typed path.
ConfirmUninstall=TanCat will be removed from this user account.%n%nYour licence and your saved settings will be KEPT on this machine, in this folder:%n%n{%LOCALAPPDATA}\TanCat%n%nChoose Yes to remove TanCat and keep them, or No to cancel.
; j-0422: the stock completion page disagreed with itself - "Completing the ... Wizard" over
; "has finished installing", "the installed shortcuts" when there is one, and a launch offer
; pointing at a desktop shortcut the buyer had not ticked. Our words, one tense, and the
; shortcut named as the one thing it is.
FinishedHeadingLabel=TanCat is installed
FinishedLabel=TanCat is installed on this computer. Start it from the TanCat shortcut on your desktop or in the Start menu.

[Code]
const
  AppDataDirName = 'TanCat';

function HasDesktopShortcut(): Boolean;
begin
  { j-0422: the launch offer on the last page exists only if the shortcut it names does. }
  Result := FileExists(ExpandConstant('{userdesktop}\{#AppName}.lnk'));
end;

function LicenceFolder(): string;
begin
  { j-0411: the product's own folder, beside the installer's logs. One answer, so the words and
    the delete cannot name different places. }
  Result := ExpandConstant('{%LOCALAPPDATA}\TanCat');
end;

var
  DeleteLicenceWanted: Boolean;

function AskDeleteLicence(): Boolean;
{ BOX 2, asked from InitializeUninstall - which Inno runs only after its own confirmation (BOX 1)
  was answered Yes. One question, No is the default: Yes deletes the folder that holds the
  licence and settings, No keeps it. }
var
  Answer: Integer;
begin
  Answer := MsgBox(
    'Do you also want to delete your licence and your saved settings?' + #13#10 +
    'They are kept in ' + LicenceFolder() + '.',
    mbConfirmation, MB_YESNO or MB_DEFBUTTON2);
  Result := Answer = IDYES;
end;


procedure ShowDone();
{ BOX 3 - the end. No question: the fact, where they are if kept, and how to delete them. }
begin
  if DeleteLicenceWanted then
    MsgBox('TanCat was removed.', mbInformation, MB_OK)
  else
    MsgBox(
      'TanCat was removed.' + #13#10 + #13#10 +
      'Your licence and your saved settings are still on this machine, in this folder:' + #13#10 +
      LicenceFolder() + #13#10 + #13#10 +
      'Deleting that folder removes them.',
      mbInformation, MB_OK);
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
  { Stop the app, but only the one bootstrap started. }
  StopRunningApp();

  { Inno has already shown BOX 1 (ConfirmUninstall) and this runs only after a Yes. BOX 2 is the
    only question here; the delete is gated by its answer alone. }
  DeleteLicenceWanted := AskDeleteLicence();
  Result := True;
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
begin
  if CurUninstallStep = usUninstall then
  begin
    { The delete happens only on the explicit Yes in BOX 2, and after the removal has begun. }
    if DeleteLicenceWanted then
      if DirExists(LicenceFolder()) then
        DelTree(LicenceFolder(), True, True, True);
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    RemoveFromUserPath();
    ShowDone();
  end;
end;
