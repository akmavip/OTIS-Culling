; OTIS CULLING Windows installer (Inno Setup 6).
; Build: ISCC.exe /DAppVersion=1.0.0 /DSourceDir=<folder with OTIS_CULLING.exe and models\> /DOutputDir=<out> installer\OTIS_CULLING.iss
; Per-user install: no admin prompt. The EXE finds models\ next to itself.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef SourceDir
  #error SourceDir must point to the folder holding OTIS_CULLING.exe and models\
#endif
#ifndef OutputDir
  #define OutputDir "."
#endif

[Setup]
AppId={{4A6409A3-CDFF-4458-B6E9-6AD66E5EEEDE}
AppName=OTIS CULLING
AppVersion={#AppVersion}
AppVerName=OTIS CULLING {#AppVersion}
AppPublisher=OTIS
DefaultDirName={localappdata}\Programs\OTIS_CULLING
DefaultGroupName=OTIS CULLING
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=OTIS_CULLING_Setup_v{#AppVersion}
SetupIconFile=..\src\otis_culling\desktop\assets\otis.ico
UninstallDisplayIcon={app}\OTIS_CULLING.exe
Compression=lzma2/max
SolidCompression=yes
DiskSpanning=no
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "vi"; MessagesFile: "compiler:Languages\Vietnamese.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceDir}\OTIS_CULLING.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\models\*"; DestDir: "{app}\models"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\OTIS CULLING"; Filename: "{app}\OTIS_CULLING.exe"
Name: "{autodesktop}\OTIS CULLING"; Filename: "{app}\OTIS_CULLING.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OTIS_CULLING.exe"; Description: "{cm:LaunchProgram,OTIS CULLING}"; Flags: nowait postinstall skipifsilent
