#define AppName "SoundCloud RPC"
#define AppVersion "0.2.0"

[Setup]
AppId={{AA66461B-3C56-47CF-80F9-D4D9CB4D660A}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\SoundCloudRPC
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
WizardStyle=modern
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
Name: "{group}\SoundCloud Lyrics"; Filename: "{app}\Lyrics\Lyrics.exe"; WorkingDir: "{app}\Lyrics"
Name: "{group}\Firefox extension folder"; Filename: "{app}\firefox-extension"
Name: "{autodesktop}\SoundCloud Lyrics"; Filename: "{app}\Lyrics\Lyrics.exe"; WorkingDir: "{app}\Lyrics"; Tasks: desktopicon
Name: "{userstartup}\SoundCloudRPC"; Filename: "{app}\AppSoundCloud\AppSoundCloud.exe"; WorkingDir: "{app}\AppSoundCloud"; Tasks: startup
Name: "{userstartup}\SoundCloudLyrics"; Filename: "{app}\Lyrics\Lyrics.exe"; WorkingDir: "{app}\Lyrics"; Tasks: startup

[Run]
Filename: "{app}\AppSoundCloud\AppSoundCloud.exe"; Description: "SoundCloud RPC indítása / Start SoundCloud RPC"; Flags: nowait postinstall skipifsilent
Filename: "{app}\Lyrics\Lyrics.exe"; Description: "SoundCloud Lyrics indítása / Start SoundCloud Lyrics"; Flags: nowait postinstall skipifsilent
