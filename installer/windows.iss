; Inno Setup script for the MCLI Launcher Windows installer.

#define MyAppName "MCLI Launcher"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "MCLI"
#define MyAppExeName "mcli.exe"

[Setup]
AppId=mcli-launcher
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#MyOutputDir}
OutputBaseFilename=mcli-windows-installer
Compression=lzma
SolidCompression=yes
WizardStyle=modern
ChangesEnvironment=yes
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#MySourceDir}\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion

[Code]
const
  EnvironmentKey = 'Environment';

function PathEntryPresent(const PathValue: string; const Entry: string): Boolean;
var
  Haystack: string;
  Needle: string;
  NeedleWithSlash: string;
begin
  Haystack := ';' + Lowercase(PathValue) + ';';
  Needle := ';' + Lowercase(Entry) + ';';
  NeedleWithSlash := ';' + Lowercase(Entry) + '\;';
  Result := (Pos(Needle, Haystack) > 0) or (Pos(NeedleWithSlash, Haystack) > 0);
end;

procedure AddToUserPath(const Entry: string);
var
  Current: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, EnvironmentKey, 'Path', Current) then
    Current := '';
  if PathEntryPresent(Current, Entry) then
    Exit;

  if Current = '' then
    Current := Entry
  else if Copy(Current, Length(Current), 1) = ';' then
    Current := Current + Entry
  else
    Current := Current + ';' + Entry;

  RegWriteExpandStringValue(HKEY_CURRENT_USER, EnvironmentKey, 'Path', Current);
end;

procedure RemoveFromUserPath(const Entry: string);
var
  Current: string;
  Remaining: string;
  Part: string;
  Rebuilt: string;
  SeparatorPos: Integer;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, EnvironmentKey, 'Path', Current) then
    Exit;

  Remaining := Current;
  Rebuilt := '';
  while Remaining <> '' do
  begin
    SeparatorPos := Pos(';', Remaining);
    if SeparatorPos = 0 then
    begin
      Part := Remaining;
      Remaining := '';
    end
    else
    begin
      Part := Copy(Remaining, 1, SeparatorPos - 1);
      Delete(Remaining, 1, SeparatorPos);
    end;

    if (Part <> '') and
       (CompareText(Part, Entry) <> 0) and
       (CompareText(Part, Entry + '\') <> 0) then
    begin
      if Rebuilt = '' then
        Rebuilt := Part
      else
        Rebuilt := Rebuilt + ';' + Part;
    end;
  end;

  if Rebuilt <> Current then
    RegWriteExpandStringValue(HKEY_CURRENT_USER, EnvironmentKey, 'Path', Rebuilt);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    AddToUserPath(ExpandConstant('{app}'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    RemoveFromUserPath(ExpandConstant('{app}'));
end;
