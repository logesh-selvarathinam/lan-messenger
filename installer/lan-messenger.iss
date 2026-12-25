; LAN Messenger - Windows installer (Inno Setup 6)
; Built by .github/workflows/build-windows.yml:  iscc /DAppBuild=N installer\lan-messenger.iss

#ifndef AppBuild
  #define AppBuild "0"
#endif

[Setup]
AppId={{8F3C2A51-6D4E-4B8A-9C17-2E5B7A1D9F40}
AppName=LAN Messenger
AppVersion=2.0.{#AppBuild}
AppVerName=LAN Messenger (build {#AppBuild})
AppPublisher=Nandhini
AppPublisherURL=https://github.com/logesh-selvarathinam/lan-messenger
DefaultDirName={autopf}\LAN Messenger
DefaultGroupName=LAN Messenger
DisableProgramGroupPage=yes
DisableDirPage=auto
OutputDir=..\dist
OutputBaseFilename=LanMessenger-Setup-build-{#AppBuild}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; an update closes the running app first, then replaces it
CloseApplications=force
RestartApplications=no
UninstallDisplayIcon={app}\lan-messenger.exe
UninstallDisplayName=LAN Messenger

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\build\windows\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; remove files of the previous version before copying the new ones
Type: filesandordirs; Name: "{app}\site-packages"
Type: filesandordirs; Name: "{app}\data"

[Icons]
Name: "{group}\LAN Messenger"; Filename: "{app}\lan-messenger.exe"
Name: "{group}\Uninstall LAN Messenger"; Filename: "{uninstallexe}"
Name: "{autodesktop}\LAN Messenger"; Filename: "{app}\lan-messenger.exe"; Tasks: desktopicon

[Run]
; let other devices on the Wi-Fi reach the app (messages are still accepted only from verified devices)
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LAN Messenger"""; Flags: runhidden; StatusMsg: "Setting up Windows Firewall..."
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""LAN Messenger"" dir=in action=allow program=""{app}\lan-messenger.exe"" enable=yes profile=private,domain,public"; Flags: runhidden
Filename: "{app}\lan-messenger.exe"; Description: "Open LAN Messenger"; Flags: nowait postinstall

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""LAN Messenger"""; Flags: runhidden; RunOnceId: "RemoveFirewallRule"
