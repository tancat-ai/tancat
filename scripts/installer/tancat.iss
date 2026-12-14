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
; j-0411: ONE DECISION, and it is the form in [Code]. Inno's own confirmation is switched off by
; leaving this empty - otherwise the buyer meets two dialogs before anything happens.
ConfirmUninstall=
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

function AskRemove(): Boolean;
{ ONE DECISION. Inno's uninstaller has no custom forms through CreateCustomForm (it does not
  exist there), but a TSetupForm can be created directly, so this builds the one screen the
  owner asked for: what will happen, the licence checkbox (unchecked), Remove and Cancel.
  Cancel is the default, and it is the Cancel button, so Escape works too. Returns True only
  when the buyer chose Remove. }
var
  Form: TSetupForm;
  Head, Line1, Line2, Where: TNewStaticText;
  Check: TNewCheckBox;
  Remove, CancelBtn: TNewButton;
begin
  Result := False;
  DeleteLicenceWanted := False;

  Form := TSetupForm.Create(nil);
  try
    Form.Caption := 'Remove TanCat';
    Form.BorderStyle := bsDialog;
    Form.Position := poScreenCenter;
    Form.ClientWidth := ScaleX(430);
    Form.ClientHeight := ScaleY(230);

    Head := TNewStaticText.Create(Form);
    Head.Parent := Form;
    Head.Left := ScaleX(16); Head.Top := ScaleY(16); Head.Width := ScaleX(398);
    Head.Caption := 'TanCat will be removed from this user account.';

    Line1 := TNewStaticText.Create(Form);
    Line1.Parent := Form;
    Line1.Left := ScaleX(16); Line1.Top := ScaleY(48); Line1.Width := ScaleX(398);
    Line1.Caption := 'Your tests and evidence stay where they are.';

    Line2 := TNewStaticText.Create(Form);
    Line2.Parent := Form;
    Line2.Left := ScaleX(16); Line2.Top := ScaleY(72); Line2.Width := ScaleX(398);
    Line2.Caption := 'Your licence and your saved settings are kept unless you tick the box.';

    Check := TNewCheckBox.Create(Form);
    Check.Parent := Form;
    Check.Left := ScaleX(16); Check.Top := ScaleY(110); Check.Width := ScaleX(398);
    Check.Caption := 'Also delete my licence and my saved settings.';
    Check.Checked := False;

    Where := TNewStaticText.Create(Form);
    Where.Parent := Form;
    Where.Left := ScaleX(16); Where.Top := ScaleY(140); Where.Width := ScaleX(398);
    Where.Caption := LicenceFolder();

    Remove := TNewButton.Create(Form);
    Remove.Parent := Form;
    Remove.Caption := 'Remove';
    Remove.ModalResult := mrOk;
    Remove.Left := Form.ClientWidth - ScaleX(196); Remove.Top := Form.ClientHeight - ScaleY(44);
    Remove.Width := ScaleX(86);

    CancelBtn := TNewButton.Create(Form);
    CancelBtn.Parent := Form;
    CancelBtn.Caption := 'Cancel';
    CancelBtn.ModalResult := mrCancel;
    CancelBtn.Cancel := True;
    CancelBtn.Default := True;
    CancelBtn.Left := Form.ClientWidth - ScaleX(102); CancelBtn.Top := Remove.Top;
    CancelBtn.Width := ScaleX(86);

    if Form.ShowModal() = mrOk then
    begin
      Result := True;
      DeleteLicenceWanted := Check.Checked;
    end;
  finally
    Form.Free;
  end;
end;


procedure ShowDone();
{ ONE ENDING. States the fact, names the folder if it was kept, and offers Open folder or Done -
  no second question, no final OK. }
var
  Form: TSetupForm;
  Answer: Integer;
  Head, Kept, Where: TNewStaticText;
  OpenBtn, DoneBtn: TNewButton;
begin
  Form := TSetupForm.Create(nil);
  try
    Form.Caption := 'TanCat removed';
    Form.BorderStyle := bsDialog;
    Form.Position := poScreenCenter;
    Form.ClientWidth := ScaleX(430);
    Form.ClientHeight := ScaleY(180);

    Head := TNewStaticText.Create(Form);
    Head.Parent := Form;
    Head.Left := ScaleX(16); Head.Top := ScaleY(16); Head.Width := ScaleX(398);
    Head.Caption := 'TanCat was removed.';

    if not DeleteLicenceWanted then
    begin
      Kept := TNewStaticText.Create(Form);
      Kept.Parent := Form;
      Kept.Left := ScaleX(16); Kept.Top := ScaleY(48); Kept.Width := ScaleX(398);
      Kept.Caption := 'Your licence and your saved settings are still here:';

      Where := TNewStaticText.Create(Form);
      Where.Parent := Form;
      Where.Left := ScaleX(16); Where.Top := ScaleY(72); Where.Width := ScaleX(398);
      Where.Caption := LicenceFolder();
    end;

    OpenBtn := TNewButton.Create(Form);
    OpenBtn.Parent := Form;
    OpenBtn.Caption := 'Open folder';
    OpenBtn.ModalResult := mrYes;
    OpenBtn.Left := Form.ClientWidth - ScaleX(196); OpenBtn.Top := Form.ClientHeight - ScaleY(44);
    OpenBtn.Width := ScaleX(86);

    DoneBtn := TNewButton.Create(Form);
    DoneBtn.Parent := Form;
    DoneBtn.Caption := 'Done';
    DoneBtn.ModalResult := mrOk;
    DoneBtn.Default := True;
    DoneBtn.Cancel := True;
    DoneBtn.Left := Form.ClientWidth - ScaleX(102); DoneBtn.Top := OpenBtn.Top;
    DoneBtn.Width := ScaleX(86);

    if Form.ShowModal() = mrYes then
      ShellExec('open', LicenceFolder(), '', '', SW_SHOWNORMAL, ewNoWait, Answer);
  finally
    Form.Free;
  end;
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

  { ONE DECISION, here, because it is the only place an uninstall can still be stopped. Inno's
    own confirmation is empty in [Messages], so this is the only screen before the removal. }
  Result := AskRemove();
  if Result and DeleteLicenceWanted then
  begin
    if DirExists(LicenceFolder()) then
      DelTree(LicenceFolder(), True, True, True);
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
begin
  if CurUninstallStep = usPostUninstall then
  begin
    RemoveFromUserPath();
    ShowDone();
  end;
end;
