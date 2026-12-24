; ============================================================================
; OrangeCircuit 在线更新安装包（Inno Setup 6）
;
; 编译（在仓库根目录执行）：
;   iscc installer\OrangeCircuit.iss
;
; 产物：
;   release\OrangeCircuit-<版本号>-安装程序.exe
;
; 正常发版请运行 installer\build_release.ps1：脚本会自动读取
; app\__init__.py 的 APP_VERSION，并通过 /DMyAppVersion 传入本文件。
; ============================================================================

#define MyAppName "橘子电气"
#ifndef MyAppVersion
  #include "..\build\release_assets\version.iss"
#endif
#ifndef MyGallery
  #define MyGallery "..\图库"
#endif
#define MyAppPublisher "老橘"
#define MyAppURL "https://orangecircuit.cloud"
#define MyAppExeName "OrangeCircuit.exe"

; 程序本体：优先用 release 下的单文件 exe，也兼容 PyInstaller 默认 dist 目录。
; 如需指定其它位置，可在命令行用 /DMyAppExe="..\path\OrangeCircuit.exe" 覆盖。
#ifndef MyAppExe
  #if FileExists("..\build\release_assets\OrangeCircuit.exe")
    #define MyAppExe "..\build\release_assets\OrangeCircuit.exe"
  #elif FileExists("..\release\OrangeCircuit.exe")
    #define MyAppExe "..\release\OrangeCircuit.exe"
  #elif FileExists("..\dist\OrangeCircuit.exe")
    #define MyAppExe "..\dist\OrangeCircuit.exe"
  #elif FileExists("..\build\dist\OrangeCircuit.exe")
    #define MyAppExe "..\build\dist\OrangeCircuit.exe"
  #else
    #define MyAppExe "..\release\OrangeCircuit.exe"
  #endif
#endif

[Setup]
; 固定 AppId：升级时识别为同一软件，不会另装一份
AppId={{7C2E4B1A-3F5D-4A9B-9C61-2E8D7A5F4C10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}.0
VersionInfoProductVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
VersionInfoDescription={#MyAppName} Setup
VersionInfoProductName={#MyAppName}

; 默认装到当前用户的 LocalAppData，普通用户可直接写入图库和设备库。
; 不装 Program Files，避免升级后拖文件进图库失败。
DefaultDirName={localappdata}\OrangeCircuit
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
PrivilegesRequired=lowest
CloseApplications=yes
RestartApplications=no
ChangesAssociations=yes

; 在线更新时由更新器以 /SILENT 调用，不需要用户重复点“下一步”
AllowNoIcons=yes
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
OutputDir=..\release
OutputBaseFilename=OrangeCircuit-{#MyAppVersion}-安装程序
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} {#MyAppVersion}

#if FileExists("..\build\release_assets\OrangeCircuit.ico")
SetupIconFile=..\build\release_assets\OrangeCircuit.ico
#endif

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

; ----------------------------------------------------------------------------
; 1. 程序本体：exe / 依赖 / 图标，全部允许覆盖更新
; ----------------------------------------------------------------------------
[Files]
Source: "{#MyAppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\app\assets\fixterm.stp"; DestDir: "{app}\app\assets"; Flags: ignoreversion
Source: "..\app\assets\libredwg\*"; DestDir: "{app}\app\assets\libredwg"; Flags: ignoreversion; Excludes: "*.tmp"
Source: "..\release\安装说明.txt"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "..\build\release_assets\默认设置.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\设备库网页\logo.png"; DestDir: "{app}\设备库网页"; Flags: ignoreversion
; 官方模板随安装包更新，即使现有副本较新或是只读文件也覆盖。
Source: "..\release\模板项目.ocdb"; DestDir: "{app}\模板项目"; Flags: ignoreversion overwritereadonly

; ----------------------------------------------------------------------------
; 2. 用户数据：升级时只在文件不存在时放入种子副本；卸载时随程序删除
;    - 发行版设备库随软件更新，首次启动时应用会合并到通用设备库
;    - 图库：排除各类型的自动导入目录和本地索引
; ----------------------------------------------------------------------------
Source: "..\build\release_assets\library\通用设备库-发行版.ocdb"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyGallery}\*"; DestDir: "{app}\图库"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs skipifsourcedoesntexist; Excludes: ".gitkeep,图库信息.json,软件导入,软件导入\*"

; SQLite 的旧日志只属于前一个官方模板，不能与新模板一起打开。
[InstallDelete]
Type: files; Name: "{app}\模板项目\模板项目.ocdb-wal"
Type: files; Name: "{app}\模板项目\模板项目.ocdb-shm"
Type: files; Name: "{app}\模板项目\模板项目.ocdb-journal"

; ----------------------------------------------------------------------------
; 3. 数据目录：首装自动创建，升级保留原内容，卸载不删除
;    - 图库的四个类型子目录随包附带（即使为空也创建）
;    - 配置目录预留给便携配置；实际设置存放在 HKCU 注册表，安装/卸载都不会碰
; ----------------------------------------------------------------------------
[Dirs]
Name: "{app}\图库"
Name: "{app}\图库\图片"
Name: "{app}\图库\DXF"
Name: "{app}\图库\STP"
Name: "{app}\图库\其他"
Name: "{app}\模板项目"
Name: "{app}\配置"; Flags: uninsneveruninstall

; 卸载时连同用户后来放入图库的文件一起删除，避免残留占用磁盘。
[UninstallDelete]
Type: filesandordirs; Name: "{app}\图库"
Type: filesandordirs; Name: "{app}\模板项目"
Type: files; Name: "{app}\通用设备库.ocdb"

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

; 关联 .ocdb 工程文件到橘子电气（当前用户 HKCU，无需管理员权限）
[Registry]
Root: HKCU; Subkey: "Software\Classes\.ocdb"; ValueType: string; ValueName: ""; ValueData: "OrangeCircuit.Project"; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\OrangeCircuit.Project"; ValueType: string; ValueName: ""; ValueData: "橘子电气工程文件"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\OrangeCircuit.Project\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"",0"
Root: HKCU; Subkey: "Software\Classes\OrangeCircuit.Project\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""
Root: HKCU; Subkey: "Software\Classes\Applications\{#MyAppExeName}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey

; 静默更新（/SILENT）时不自动拉起程序，避免刚装完又占住文件
[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
