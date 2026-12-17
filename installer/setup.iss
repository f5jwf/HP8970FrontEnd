#ifndef AppVersion
  #error AppVersion must be passed by build.ps1
#endif

[Setup]
AppId={{CD61B9F6-B5B6-4783-AD20-8D7E8DE9458F}
AppName=HP8970 Frontend
AppVersion={#AppVersion}
AppPublisher=F5JWF
AppPublisherURL=https://github.com/f5jwf/HP8970FrontEnd
AppSupportURL=https://github.com/f5jwf/HP8970FrontEnd/issues
DefaultDirName={localappdata}\Programs\HP8970 Frontend
DefaultGroupName=HP8970 Frontend
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist\installer
OutputBaseFilename=HP8970Frontend-Setup
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\HP8970Frontend.exe
VersionInfoVersion={#AppVersion}
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "..\dist\HP8970Frontend\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\doc\HP8970FrontEnd_User_Guide_V{#AppVersion}.docx"; DestDir: "{app}\doc"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "THIRD_PARTY_NOTICES.md"; DestDir: "{app}\licenses"; Flags: ignoreversion
Source: "..\build\notices\*.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion

[Icons]
Name: "{group}\HP8970 Frontend"; Filename: "{app}\HP8970Frontend.exe"; WorkingDir: "{app}"
Name: "{group}\User Guide"; Filename: "{app}\doc\HP8970FrontEnd_User_Guide_V{#AppVersion}.docx"
Name: "{userdesktop}\HP8970 Frontend"; Filename: "{app}\HP8970Frontend.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\HP8970Frontend.exe"; Description: "{cm:LaunchProgram,HP8970 Frontend}"; Flags: nowait postinstall skipifsilent
