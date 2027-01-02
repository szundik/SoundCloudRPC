#define AppName "SoundCloud RPC"
#define AppVersion "0.2.1"

[Setup]
AppId={{AA66461B-3C56-47CF-80F9-D4D9CB4D660A}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\SoundCloudRPC
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
WizardStyle=modern
DisableWelcomePage=no
OutputDir=output
OutputBaseFilename=SoundCloudRPC-Windows-Setup
SetupIconFile=..\soundcloud-rpc.ico
UninstallDisplayIcon={app}\Lyrics\Lyrics.exe
Compression=lzma2
SolidCompression=yes
UninstallDisplayName={#AppName}
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "hungarian"; MessagesFile: "compiler:Languages\Hungarian.isl"

[CustomMessages]
english.UpdateWelcome=An existing SoundCloud RPC installation was found (version %1) in:%n%2%n%nContinue to update or reinstall it. Your personal settings are kept.
hungarian.UpdateWelcome=Már telepítve van a SoundCloud RPC (%1 verzió):%n%2%n%nA folytatással frissítheted vagy újratelepítheted. A személyes beállításaid megmaradnak.
english.UpdateButton=Update
hungarian.UpdateButton=Frissítés

[Tasks]
Name: "startup"; Description: "Indítás bejelentkezéskor / Start at sign-in"; Flags: unchecked
Name: "desktopicon"; Description: "Asztali parancsikon / Desktop shortcut"; Flags: unchecked

[Files]
Source: "..\installer-build\AppSoundCloud\*"; DestDir: "{app}\AppSoundCloud"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\installer-build\Lyrics\*"; DestDir: "{app}\Lyrics"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\firefox-extension\soundcloud-rpc-bridge-1.0.9-signed.xpi"; DestDir: "{app}\firefox-extension"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\SoundCloud RPC"; Filename: "{app}\AppSoundCloud\AppSoundCloud.exe"; WorkingDir: "{app}\AppSoundCloud"
Name: "{group}\SoundCloud Lyrics"; Filename: "{app}\Lyrics\Lyrics.exe"; WorkingDir: "{app}\Lyrics"; IconFilename: "{app}\Lyrics\Lyrics.exe"; AppUserModelID: "Szundik.SoundCloudRPC.Lyrics.Desktop"
Name: "{group}\Firefox extension folder"; Filename: "{app}\firefox-extension"
Name: "{autodesktop}\SoundCloud Lyrics"; Filename: "{app}\Lyrics\Lyrics.exe"; WorkingDir: "{app}\Lyrics"; Tasks: desktopicon; IconFilename: "{app}\Lyrics\Lyrics.exe"; AppUserModelID: "Szundik.SoundCloudRPC.Lyrics.Desktop"
Name: "{userstartup}\SoundCloudRPC"; Filename: "{app}\AppSoundCloud\AppSoundCloud.exe"; WorkingDir: "{app}\AppSoundCloud"; Tasks: startup
Name: "{userstartup}\SoundCloudLyrics"; Filename: "{app}\Lyrics\Lyrics.exe"; WorkingDir: "{app}\Lyrics"; Tasks: startup; IconFilename: "{app}\Lyrics\Lyrics.exe"; AppUserModelID: "Szundik.SoundCloudRPC.Lyrics.Desktop"

[Run]
Filename: "{app}\AppSoundCloud\AppSoundCloud.exe"; Description: "SoundCloud RPC indítása / Start SoundCloud RPC"; Flags: nowait postinstall skipifsilent
Filename: "{app}\Lyrics\Lyrics.exe"; Description: "SoundCloud Lyrics indítása / Start SoundCloud Lyrics"; Flags: nowait postinstall skipifsilent

[Code]
var
  PreviousInstall: Boolean;
  PreviousVersion, PreviousLocation: String;

procedure InitializeWizard;
var
  Key: String;
begin
  Key := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{AA66461B-3C56-47CF-80F9-D4D9CB4D660A}_is1';
  PreviousInstall := RegQueryStringValue(HKCU, Key, 'InstallLocation', PreviousLocation) and
    FileExists(AddBackslash(PreviousLocation) + 'Lyrics\Lyrics.exe');
  if PreviousInstall then begin
    if not RegQueryStringValue(HKCU, Key, 'DisplayVersion', PreviousVersion) then
      PreviousVersion := '?';
    Log('SoundCloud RPC existing installation detected: ' + PreviousVersion);
    WizardForm.WelcomeLabel2.Caption := FmtMessage(CustomMessage('UpdateWelcome'), [PreviousVersion, PreviousLocation]);
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if PreviousInstall and (CurPageID = wpReady) then
    WizardForm.NextButton.Caption := CustomMessage('UpdateButton');
end;
