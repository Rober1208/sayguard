; SayGuard installer (Inno Setup 6), C5 (#50).  installer\build.ps1 stages everything and runs ISCC:
;   ISCC /DAppVersion=0.1.0 /DStageDir=<installer\build\stage> installer\sayguard.iss
; The program goes to %ProgramFiles%\SayGuard (read-only while it runs); what changes goes to %ProgramData%\SayGuard,
; which prepare_data.ps1 locks down first (docs/INTERFACES.md section 1).  The UGen300 driver and HailoRT are not
; in this installer: the owner downloads the official ASUS package, picks it on the driver page, and the setup runs
; installer\driver\install_driver.ps1 on it (C7, #51; C1 wrote the script, docs\INSTALL.md).

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef StageDir
  #define StageDir "build\stage"
#endif

#define MyAppName "SayGuard"
#define MyAppPublisher "SayGuard Team"
#define MyAppURL "https://github.com/Rober1208/sayguard"

[Setup]
AppId={{5E4B3D3B-A708-41F6-B61E-2B49F7D0D2E1}
AppName={#MyAppName}
AppVersion={#AppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
DisableProgramGroupPage=yes
OutputBaseFilename=SayGuard_Setup_{#AppVersion}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
; Windows 11 (build 22000) on 64-bit only: ASUS publishes the UGen300 driver for Windows 11 only
MinVersion=10.0.22000
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#MyAppName}
CloseApplications=no
; the AGPL-3.0 text is the first page; the stage also carries it, and THIRD_PARTY_NOTICES.txt, into the program folder
LicenseFile=..\LICENSE
; the OLLAMA_HOST value below goes into the machine's environment
ChangesEnvironment=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; the driver script is also needed before anything is copied (the check and the pages), so it is unpacked to {tmp} on demand
Source: "{#StageDir}\install_driver.ps1"; Flags: dontcopy
; the pre-install check runs from the setup's own temp folder, before anything is copied (C8, #55)
Source: "{#StageDir}\precheck.ps1"; Flags: dontcopy

[Registry]
; hailo-ollama is not started by anything of ours (llm.backend hailo runs inside SayGuard). If someone starts it anyway it
; must not listen on every network, and not on 8000 (the SayGuard dashboard): see docs\INSTALL.md. A value the owner set stays.
Root: HKLM; Subkey: "SYSTEM\CurrentControlSet\Control\Session Manager\Environment"; ValueType: string; ValueName: "OLLAMA_HOST"; ValueData: "127.0.0.1:11434"; Flags: uninsdeletevalue; Check: NoOllamaHost

[Icons]
Name: "{group}\SayGuard Dashboard"; Filename: "http://127.0.0.1:8000"
Name: "{group}\SayGuard service"; Filename: "{app}\scripts\service.cmd"
Name: "{group}\Reset SayGuard PIN"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\reset_pin.ps1"""
Name: "{group}\Uninstall SayGuard"; Filename: "{uninstallexe}"
Name: "{autodesktop}\SayGuard Dashboard"; Filename: "http://127.0.0.1:8000"

[UninstallDelete]
; Python writes __pycache__ files while SayGuard runs; Inno does not know them. The program folder is ours alone.
Type: filesandordirs; Name: "{app}"

[Code]
const
  SW_HIDE_ = 0;

const
  { SHA-256 of what ASUS publishes (UGen300_USB_5.3.2_driver_Windows_amd64.zip and the MSI in it); the same values as in
    install_driver.ps1, a test keeps them equal }
  AsusZipSha256 = '19A7DF7F74307F97D07DABA54F71D1C84AFC7C0B4DE5AB77B1357F666C80A64B';
  AsusMsiSha256 = '88D503616C70497E0B72F58483D7199F84F82E661B721F7979C74024E1D9D43F';
  AsusDownloadPage = 'https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download?model2Name=UGen300-USB-8G';

var
  DriverPage, TrustPage: TWizardPage;
  PickEdit: TEdit;
  DriverPagesMade, DriverChecked, AcceptOtherPackage: Boolean;
  DriverMode: Integer;       { 0 = already installed, 1 = has to be installed, 2 = another HailoRT version or silent: skip }
  DriverNote: String;        { added to the last page }

function NoOllamaHost: Boolean;
begin
  Result := not RegValueExists(HKLM, 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment', 'OLLAMA_HOST');
end;

function PowerShellExe: String;
begin
  Result := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
end;

{ Run one of the installer's PowerShell scripts (from the program folder); the exit code comes back in Code. }
function RunScript(const Script, Args: String; var Code: Integer): Boolean;
begin
  Result := Exec(PowerShellExe,
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\') + Script + '" ' + Args,
    ExpandConstant('{app}'), SW_HIDE_, ewWaitUntilTerminated, Code);
end;

function RunService(const Action: String; var Code: Integer): Boolean;
begin
  Result := Exec(ExpandConstant('{app}\scripts\service.cmd'), Action, ExpandConstant('{app}'),
    SW_HIDE_, ewWaitUntilTerminated, Code);
end;

procedure Require(const What: String; Ok: Boolean; Code: Integer);
begin
  if (not Ok) or (Code <> 0) then
    RaiseException(What + ' failed (exit code ' + IntToStr(Code) + '). SayGuard is not fully installed; run this setup again, or see docs\INSTALL.md.');
end;

{ ---- the UGen300 driver (C7, #51) ---- }

function DriverLogDir: String;
begin
  Result := ExpandConstant('{commonappdata}\SayGuard\logs\driver');
end;

function RunDriverScript(const Args: String; var Code: Integer): Boolean;
begin
  ExtractTemporaryFile('install_driver.ps1');
  Result := Exec(PowerShellExe,
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\install_driver.ps1') + '" ' + Args,
    ExpandConstant('{tmp}'), SW_HIDE_, ewWaitUntilTerminated, Code);
end;

{ install_driver.ps1 turns what pnputil and msiexec return into its own exit codes: pnputil 0xE0000243 (Don't install) and
  0xE0000242 (nobody could answer) become 3, pnputil 259 (no more items) counts as success, msiexec 1603 and the other msiexec
  failures become 5. This says in plain words what each one means and what to do. }
function DriverProblem(Code: Integer): String;
begin
  case Code of
    2: Result := 'The file you chose is not the driver package SayGuard checked, or it is not signed by Hailo. Download the driver for Windows 11 from the ASUS page again and choose it again.';
    3: Result := 'Windows did not trust Hailo, so the AI chip driver was not installed. This happens when "Don''t install" was pressed, when the question was not answered, or when "Always trust" was not ticked. Press Retry, and when Windows asks, leave "Always trust software from Hailo Technologies LTD" ticked and press Install.';
    4: Result := 'Windows could not add the AI chip driver. Close other installers, then press Retry.';
    5: Result := 'The HailoRT installer stopped (Windows Installer error 1603 or another error), for example because "Don''t install" was pressed or another installation was running. Close other installers, then press Retry.';
    6, 7: Result := 'The AI chip driver install did not finish correctly. Press Retry; if it happens again, send the log to the SayGuard team.';
    8: Result := 'Another version of HailoRT is installed. Remove it in Windows Settings > Apps, then run this setup again.';
    1: Result := 'The driver step could not start. Run this setup again as an administrator, on the screen of the computer.';
  else
    Result := 'The AI chip driver install failed (code ' + IntToStr(Code) + ').';
  end;
end;

function NeedDriverInstall: Boolean;
var
  Code: Integer;
begin
  if not DriverChecked then
  begin
    DriverChecked := True;
    DriverMode := 1;
    if WizardSilent then
      DriverMode := 2     { no one to pick a file or answer Windows: the driver step is left out }
    else if RunDriverScript('-CheckOnly -LogDir "' + ExpandConstant('{tmp}\drvcheck') + '"', Code) then
    begin
      if Code = 0 then DriverMode := 0
      else if Code = 8 then
      begin
        DriverMode := 2;
        DriverNote := 'Another version of HailoRT is installed, so the AI chip driver was left alone. To use the chip, remove HailoRT in Windows Settings > Apps and run this setup again.';
      end;
    end;
  end;
  Result := DriverMode = 1;
end;

procedure OpenAsusPage(Sender: TObject);
var
  Code: Integer;
begin
  ShellExec('open', AsusDownloadPage, '', '', SW_SHOWNORMAL, ewNoWait, Code);
end;

procedure BrowseDriverFile(Sender: TObject);
var
  F: String;
begin
  F := PickEdit.Text;
  if GetOpenFileName('Choose the driver you downloaded from ASUS', F, '', 'Driver package (*.zip;*.msi)|*.zip;*.msi', 'zip') then
    PickEdit.Text := F;
end;

function Label_(Page: TWizardPage; const Text: String; Top, Height: Integer): TNewStaticText;
begin
  Result := TNewStaticText.Create(Page);
  Result.Parent := Page.Surface;
  Result.WordWrap := True;
  Result.Left := 0;
  Result.Top := Top;
  Result.Width := Page.SurfaceWidth;
  Result.Height := Height;
  Result.Caption := Text;
end;

var
  PrecheckFatal, PrecheckInfo: String;
  PrecheckShown: Boolean;

{ C8 (#55): installer\precheck.ps1 writes one line per finding: F| fatal, W| warning, N| reminder. }
procedure RunPrecheck;
var
  Lines: TArrayOfString;
  I, Code: Integer;
  OutFile, Kind, Text: String;
begin
  PrecheckFatal := '';
  PrecheckInfo := '';
  try
    ExtractTemporaryFile('precheck.ps1');
    OutFile := ExpandConstant('{tmp}\precheck.txt');
    if Exec(PowerShellExe,
         '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\precheck.ps1') + '" -Out "' + OutFile +
         '" -AppDir "' + ExpandConstant('{autopf}') + '"',
         ExpandConstant('{tmp}'), SW_HIDE_, ewWaitUntilTerminated, Code) and LoadStringsFromFile(OutFile, Lines) then
    begin
      for I := 0 to GetArrayLength(Lines) - 1 do
        if Length(Lines[I]) > 2 then
        begin
          Kind := Copy(Lines[I], 1, 1);
          Text := Copy(Lines[I], 3, Length(Lines[I]));
          if Kind = 'F' then
            PrecheckFatal := PrecheckFatal + #13#10#13#10 + Text
          else
            PrecheckInfo := PrecheckInfo + #13#10#13#10 + Text;
        end;
    end;
  except
    { a check that cannot run must not stop the installation }
    PrecheckFatal := '';
    PrecheckInfo := '';
  end;
  if PrecheckFatal <> '' then
    Log('Pre-install check, fatal:' + PrecheckFatal);
end;

procedure InitializeWizard;
var
  B: TNewButton;
  Browse: TNewButton;
begin
  RunPrecheck;      { C8 (#55): before anything else }
  if PrecheckFatal <> '' then
  begin
    { say it once, then end the setup (exit code 1); a silent install cannot show the box, the reason is in the /LOG.
      Not in NextButtonClick: Inno clicks Next by itself on the hidden welcome page, so a box there came back for ever. }
    if not WizardSilent then
      MsgBox('SayGuard cannot be installed on this PC:' + PrecheckFatal + #13#10#13#10 + 'Nothing has been changed. Fix the above and run the setup again.',
        mbCriticalError, MB_OK);
    Abort;
  end;
  { page 1: get the driver from ASUS }
  DriverPage := CreateCustomPage(wpSelectDir, 'AI chip driver',
    'SayGuard needs the driver of the ASUS UGen300 AI chip. ASUS publishes it; you download it yourself.');
  Label_(DriverPage, '1. Press the button to open the ASUS download page.' + #13#10 +
    '2. Under Driver, download the one for Windows 11. It is a .zip file.' + #13#10 +
    '3. Come back here and choose the file you downloaded. You do not have to unpack it.', 0, 64);
  B := TNewButton.Create(DriverPage);
  B.Parent := DriverPage.Surface;
  B.Left := 0; B.Top := 72; B.Width := ScaleX(220); B.Height := ScaleY(26);
  B.Caption := 'Open the ASUS download page';
  B.OnClick := @OpenAsusPage;
  Label_(DriverPage, 'The driver you downloaded:', 112, 16);
  PickEdit := TEdit.Create(DriverPage);
  PickEdit.Parent := DriverPage.Surface;
  PickEdit.Left := 0; PickEdit.Top := 132; PickEdit.Width := DriverPage.SurfaceWidth - ScaleX(90);
  Browse := TNewButton.Create(DriverPage);
  Browse.Parent := DriverPage.Surface;
  Browse.Left := DriverPage.SurfaceWidth - ScaleX(80); Browse.Top := 130; Browse.Width := ScaleX(80); Browse.Height := ScaleY(26);
  Browse.Caption := 'Browse...';
  Browse.OnClick := @BrowseDriverFile;

  { page 2: what Windows will ask }
  TrustPage := CreateCustomPage(DriverPage.ID, 'Windows will ask you something',
    'Please read this before you press Next.');
  Label_(TrustPage, 'In a moment Windows will ask whether you trust Hailo (the maker of the AI chip) and want to install its device software.' + #13#10#13#10 +
    'Please tick "Always trust software from Hailo Technologies LTD" and press Install.' + #13#10#13#10 +
    'The question can open behind this window: look for it on the taskbar. The setup waits for your answer. ' +
    'If you press "Don''t install", the chip will not work, but you can run this setup again later.', 0, 150);
  DriverPagesMade := True;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if DriverPagesMade and ((PageID = DriverPage.ID) or (PageID = TrustPage.ID)) then
    Result := not NeedDriverInstall;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  F, H: String;
begin
  Result := True;
  if DriverPagesMade and (CurPageID = DriverPage.ID) then
  begin
    F := Trim(PickEdit.Text);
    if (not FileExists(F)) or ((CompareText(ExtractFileExt(F), '.zip') <> 0) and (CompareText(ExtractFileExt(F), '.msi') <> 0)) then
    begin
      MsgBox('Please choose the .zip file you downloaded from ASUS (or the .msi in it).', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    PickEdit.Text := F;
    H := GetSHA256OfFile(F);
    AcceptOtherPackage := False;
    if (CompareText(H, AsusZipSha256) <> 0) and (CompareText(H, AsusMsiSha256) <> 0) then
    begin
      { warned once; going on is the owner's choice and the script writes it in the log }
      Result := MsgBox('This is not the driver package SayGuard was tested with (version 5.3.2). It may not work with SayGuard.' + #13#10#13#10 +
        'Use it anyway?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
      AcceptOtherPackage := Result;
    end;
  end;
end;

procedure InstallDriver;
var
  Code: Integer;
  Args: String;
  Again, Done: Boolean;
begin
  if DriverMode <> 1 then Exit;
  Args := '-Path "' + PickEdit.Text + '" -LogDir "' + DriverLogDir + '"';
  if AcceptOtherPackage then Args := Args + ' -AcceptDifferentPackage';
  Done := False;
  repeat
    Again := False;
    WizardForm.StatusLabel.Caption := 'Installing the AI chip driver. Windows will ask you a question; answer it to go on...';
    WizardForm.ProgressGauge.Style := npbstMarquee;
    if not RunDriverScript(Args, Code) then Code := 1;
    WizardForm.ProgressGauge.Style := npbstNormal;
    if (Code = 0) or (Code = 3010) then
    begin
      Done := True;
      if Code = 3010 then DriverNote := 'Windows asks for a restart to finish the AI chip driver. Please restart the computer. ';
    end
    else
      Again := MsgBox(DriverProblem(Code) + #13#10#13#10 + 'Log: ' + DriverLogDir, mbError, MB_RETRYCANCEL) = IDRETRY;
  until not Again;
  if not Done then
    DriverNote := 'The AI chip driver was not installed, so the chip will not work yet. SayGuard itself is installed. Run this setup again to retry; the log is in ' + DriverLogDir + '.'
  else
    DriverNote := DriverNote + 'Last step for the chip: open "Hailo USB FW Update" from the Start menu and press Start. If it says the firmware is not up to date, update it and restart the computer.';
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (not PrecheckShown) and (not WizardSilent) then      { the first page the owner sees: the licence page, or the folder page }
  begin
    PrecheckShown := True;
    if PrecheckInfo <> '' then
      MsgBox('Before you install:' + PrecheckInfo, mbInformation, MB_OK);
  end;
  if (CurPageID = wpFinished) and (DriverNote <> '') then
  begin
    WizardForm.FinishedLabel.Caption := WizardForm.FinishedLabel.Caption + #13#10#13#10 + DriverNote;
    WizardForm.FinishedLabel.AdjustHeight;     { the label is only as tall as the text it had }
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
  Ok: Boolean;
begin
  if CurStep = ssInstall then
  begin
    { An upgrade or a reinstall: the old service must go before its files are replaced. }
    { (the program folder is known here, so its old service.cmd can be asked) }
    if FileExists(ExpandConstant('{app}\scripts\service.cmd')) then
      RunService('uninstall', Code);
  end;

  if CurStep = ssPostInstall then
  begin
    { 1. the data folder: locked down, then our models copied in }
    Ok := RunScript('prepare_data.ps1', '-Seed "' + ExpandConstant('{app}\models-seed') + '"', Code);
    Require('Preparing the data folder', Ok, Code);

    { Driver step (C7, #51): the ASUS package the owner picked is installed here (after the data folder exists, so the log
      goes into it); then HailoRT exists. A failure does not stop SayGuard's own install: the owner is told and can retry. }
    InstallDriver;
    if DriverChecked and (DriverMode = 0) then
      DriverNote := 'The AI chip driver was already installed. If the chip does not work, open "Hailo USB FW Update" from the Start menu and check the firmware.';

    { 2. HailoRT's Python wheel into the bundled Python, when HailoRT is installed (nothing to do otherwise) }
    RunScript('install_hailort_wheel.ps1', '-Python "' + ExpandConstant('{app}\python') + '"', Code);

    { 3. the service, its firewall rule, and start it }
    Ok := RunService('install', Code);
    Require('Registering the SayGuard service', Ok, Code);
    RunScript('firewall.ps1', 'add', Code);
    Ok := RunService('start', Code);
    Require('Starting the SayGuard service', Ok, Code);

    { 4. wait until it answers, then open the dashboard (the first-run wizard opens by itself) }
    Ok := RunScript('wait_ready.ps1', '', Code);
    Require('SayGuard answering on http://127.0.0.1:8000 within 150 s', Ok, Code);
    ShellExec('open', 'http://127.0.0.1:8000', '', '', SW_SHOWNORMAL, ewNoWait, Code);
  end;
end;

function KeepDataSwitch: Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/KEEPDATA') = 0 then
      Result := True;
end;

{ C9 (#56): the owner decides about the data; the default is to delete it.  Alerts, snapshots (they show people) and the
  camera settings (they hold encrypted sign-in details) are in it.  The ASUS driver and HailoRT stay: other software may use
  them, so the box says how to remove them. }
function AskDeleteData(const Data: String): Boolean;
begin
  if KeepDataSwitch then
    Result := False
  else if UninstallSilent then
    Result := True
  else
    Result := MsgBox('Also delete SayGuard''s data?' + #13#10#13#10 +
      Data + #13#10#13#10 +
      'It holds the alerts, the saved pictures (they show people) and the camera settings (with their sign-in details, stored encrypted). ' +
      'Yes deletes it, No keeps it for a later reinstall.' + #13#10#13#10 +
      'The ASUS UGen300 driver and HailoRT stay installed, because other software may use them. To remove them too: ' +
      'Settings > Apps > HailoRT > Uninstall, then in an administrator prompt run "pnputil /enum-drivers", find the one from Hailo ' +
      'and run "pnputil /delete-driver <oemNN.inf> /uninstall".', mbConfirmation, MB_YESNO or MB_DEFBUTTON1) = IDYES;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Code: Integer;
  Data: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    RunService('uninstall', Code);
    RunScript('firewall.ps1', 'remove', Code);
  end;
  if CurUninstallStep = usPostUninstall then
  begin
    Data := ExpandConstant('{commonappdata}\SayGuard');
    if DirExists(Data) and AskDeleteData(Data) then
      if not DelTree(Data, True, True, True) then
        Log('Could not delete ' + Data + ' completely; delete it by hand.');
  end;
end;
