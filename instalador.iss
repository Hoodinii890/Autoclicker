; ============================================================================
;  Instalador de AutoClicker (Inno Setup 6)
;
;  - Actualizar = volver a ejecutar este instalador: SIEMPRE sobrescribe la
;    versión instalada, sin comparar versiones.
;  - Tus perfiles y ajustes NO están en la carpeta del programa, sino en
;    %APPDATA%\AutoClicker. Instalar, actualizar o reinstalar no los toca.
;  - Se instala solo para tu usuario (no pide permisos de administrador).
; ============================================================================

#define AppName "AutoClicker"
#define AppExe  "AutoClicker.exe"

[Setup]
; Este identificador es lo que permite que una instalación nueva reconozca la anterior y la reemplace.
AppId={{B7E0C6D2-5A41-4C0E-9C57-2F6D8A1E4B93}
AppName={#AppName}
AppVersion=1.0
AppPublisher={#AppName}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
UsePreviousAppDir=yes
UsePreviousGroup=yes
UsePreviousTasks=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Si AutoClicker está abierto al actualizar, el instalador lo cierra antes de reemplazarlo.
CloseApplications=yes
CloseApplicationsFilter={#AppExe}
RestartApplications=no
OutputDir=salida
OutputBaseFilename=AutoClicker-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"; Flags: unchecked
Name: "runasadmin"; Description: "Ejecutar siempre como administrador (hace falta para controlar programas abiertos como administrador)"; GroupDescription: "Opciones:"; Flags: unchecked

[Files]
; ignoreversion = reemplazar siempre el archivo, aunque el que ya está instalado parezca más nuevo.
Source: "dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; Solo si marcas la opción «Ejecutar siempre como administrador».
Root: HKCU; Subkey: "Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"; ValueType: string; ValueName: "{app}\{#AppExe}"; ValueData: "~ RUNASADMIN"; Flags: uninsdeletevalue; Tasks: runasadmin

[Run]
Filename: "{app}\{#AppExe}"; Description: "Abrir {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
const
  LayersKey = 'Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers';

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { Si en una actualización desmarcas «como administrador», se quita el ajuste que dejó la instalación anterior. }
  if CurStep = ssPostInstall then
    if not WizardIsTaskSelected('runasadmin') then
      RegDeleteValue(HKEY_CURRENT_USER, LayersKey, ExpandConstant('{app}\{#AppExe}'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  { Al desinstalar, tus perfiles y ajustes se CONSERVAN salvo que digas que sí. }
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{userappdata}\{#AppName}');
    if (not UninstallSilent) and DirExists(DataDir) then
      if MsgBox('¿Quieres borrar también tus perfiles y ajustes de AutoClicker?' + #13#10 + #13#10 +
                DataDir + #13#10 + #13#10 +
                'Si eliges "No" se conservan, por si vuelves a instalar el programa.',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
