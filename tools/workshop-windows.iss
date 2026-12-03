#ifndef BundleDir
  #error BundleDir is required.
#endif
#ifndef OutputDir
  #error OutputDir is required.
#endif
#ifndef AppVersion
  #error AppVersion is required.
#endif
#ifndef MaxRelativePath
  #error MaxRelativePath is required.
#endif
#ifndef VCRuntimeMinimum
  #error VCRuntimeMinimum is required.
#endif
#define VCRedistVersion "14.52.37029.0"
#define VCRedistURL "https://download.visualstudio.microsoft.com/download/pr/78d061c5-9ef3-42ab-98ed-3309d1095dc4/9C02C9ED120F671B900E6B9471D890E3B2414117A7E53F4AE2E855466FA2B7C9/VC_redist.x64.exe"
#define VCRedistSHA256 "9c02c9ed120f671b900e6b9471d890e3b2414117a7e53f4ae2e855466fa2b7c9"

[Setup]
AppId={{B49E414F-85BD-44CF-9E6A-430B2470966A}
AppName=Crabit Workshop Preview
AppVersion={#AppVersion}
AppPublisherURL=https://github.com/cusrul/Crabit
DefaultDirName={localappdata}\Programs\Crabit Workshop Preview
DefaultGroupName=Crabit Workshop Preview
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=Crabit-Workshop-Setup-{#AppVersion}-x64
SetupIconFile=..\apps\mobile\windows\runner\resources\app_icon.ico
UninstallDisplayIcon={app}\crabit_watch_app.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Excludes: "workshop-prereqs\VC_redist.x64.exe"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifdef Offline
Source: "{#BundleDir}\workshop-prereqs\VC_redist.x64.exe"; Flags: dontcopy
#endif

[Icons]
Name: "{group}\Crabit Workshop Preview"; Filename: "{app}\crabit_watch_app.exe"

[Run]
Filename: "{app}\crabit_watch_app.exe"; Description: "{cm:LaunchProgram,Crabit Workshop Preview}"; Flags: nowait postinstall skipifsilent

[Code]
function InstallPathError(const Directory: String): String;
begin
  Result := '';
  if Length(AddBackslash(Directory)) + {#MaxRelativePath} > 248 then
    Result := 'Choose a shorter installation folder. The Windows SDK payload contains long paths.';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Error: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    Error := InstallPathError(WizardDirValue);
    if Error <> '' then
    begin
      Result := False;
      if not WizardSilent then
        SuppressibleMsgBox(Error, mbError, MB_OK, IDOK);
    end;
  end;
end;

function HasWebView2(Root: Integer): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(Root, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version)
    and (Version <> '') and (Version <> '0.0.0.0');
end;

function RuntimeDllMeetsMinimum(const Filename: String): Boolean;
var
  Version, Minimum: Int64;
begin
  Result := StrToVersion('{#VCRuntimeMinimum}', Minimum) and
    GetPackedVersion(ExpandConstant('{sys}\' + Filename), Version) and
    (ComparePackedVersion(Version, Minimum) >= 0);
end;

function HasSupportedVCRuntime: Boolean;
var
  Installed: Cardinal;
begin
  Result := RegQueryDWordValue(HKLM64, 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64', 'Installed', Installed)
    and (Installed = 1)
    and RuntimeDllMeetsMinimum('msvcp140.dll')
    and RuntimeDllMeetsMinimum('vcruntime140.dll')
    and RuntimeDllMeetsMinimum('vcruntime140_1.dll');
end;

function AcquireVCRedist(var RedistPath: String): String;
begin
  Result := '';
#ifdef Offline
  try
    ExtractTemporaryFile('VC_redist.x64.exe');
  except
    Log('Bundled VC++ redistributable could not be extracted: ' + GetExceptionMessage);
    Result := 'The offline installer is missing its Microsoft Visual C++ x64 Runtime package. Download Crabit setup again.';
    Exit;
  end;
  RedistPath := ExpandConstant('{tmp}\VC_redist.x64.exe');
  if not FileExists(RedistPath) then
  begin
    Result := 'The offline installer is missing its Microsoft Visual C++ x64 Runtime package. Download Crabit setup again.';
    Exit;
  end;
  if GetSHA256OfFile(RedistPath) <> '{#VCRedistSHA256}' then
  begin
    Log('Bundled VC++ redistributable does not match the pinned SHA-256.');
    Result := 'The offline installer''s Microsoft Visual C++ x64 Runtime package is damaged. Download Crabit setup again.';
    Exit;
  end;
#else
  try
    DownloadTemporaryFile('{#VCRedistURL}', 'crabit-vc-redist-x64.exe', '{#VCRedistSHA256}', nil);
  except
    Log('VC++ download or SHA-256 verification failed: ' + GetExceptionMessage);
    Result := 'Could not download or verify the Microsoft Visual C++ x64 Runtime. Check your internet connection and run setup again.';
    Exit;
  end;
  RedistPath := ExpandConstant('{tmp}\crabit-vc-redist-x64.exe');
#endif
end;

function ProvisionVCRuntime(var NeedsRestart: Boolean): String;
var
  ExitCode: Integer;
  RedistPath: String;
begin
  Result := '';
  if HasSupportedVCRuntime then
    Exit;
  if WizardSilent then
  begin
    Result := 'Crabit needs the Microsoft Visual C++ x64 Runtime. Run setup interactively to allow its installation.';
    Exit;
  end;
#ifdef Offline
  if MsgBox('Crabit needs to install the Microsoft Visual C++ x64 Runtime included with this offline installer. Administrator approval is required. Continue?', mbConfirmation, MB_YESNO) <> IDYES then
#else
  if MsgBox('Crabit needs to download and install the Microsoft Visual C++ x64 Runtime. Internet access and administrator approval are required. Continue?', mbConfirmation, MB_YESNO) <> IDYES then
#endif
  begin
    Result := 'The required Microsoft Visual C++ x64 Runtime was not installed. Run setup again when you are ready.';
    Exit;
  end;
  Result := AcquireVCRedist(RedistPath);
  if Result <> '' then
    Exit;
  if not ShellExec('runas', RedistPath, '/install /passive /norestart', '', SW_SHOWNORMAL, ewWaitUntilTerminated, ExitCode) then
  begin
    Log('Could not start VC++ installer, Windows error: ' + IntToStr(ExitCode));
    Result := 'The Microsoft runtime installer could not start or administrator approval was cancelled. Run setup again and allow the request.';
    Exit;
  end;
  Log('VC++ installer exit code: ' + IntToStr(ExitCode));
  if (ExitCode = 3010) or (ExitCode = 1641) then
  begin
    NeedsRestart := True;
    Result := 'Windows needs to restart to finish installing the Microsoft runtime. Restart your computer, then run Crabit setup again.';
    Exit;
  end;
  if ExitCode <> 0 then
  begin
    Result := 'The Microsoft runtime installation did not finish (code ' + IntToStr(ExitCode) + '). Run Crabit setup again.';
    Exit;
  end;
  if not HasSupportedVCRuntime then
    Result := 'The Microsoft runtime is not ready after installation. Restart your computer and run Crabit setup again.';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ErrorCode: Integer;
begin
  Result := InstallPathError(WizardDirValue);
  if Result <> '' then
    Exit;
  if not (HasWebView2(HKLM32) or HasWebView2(HKLM64) or HasWebView2(HKCU)) then
  begin
#ifdef Offline
    Result := 'Crabit requires Microsoft Edge WebView2, which this offline installer cannot install. Install the Microsoft Edge WebView2 Runtime while connected, then run Crabit setup again.';
    Exit;
#else
    if MsgBox('Crabit requires Microsoft Edge WebView2. Open the official download page?', mbConfirmation, MB_YESNO) = IDYES then
      ShellExec('open', 'https://developer.microsoft.com/microsoft-edge/webview2/', '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
    Result := 'Install Microsoft Edge WebView2, then try again.';
    Exit;
#endif
  end;
  Result := ProvisionVCRuntime(NeedsRestart);
end;
