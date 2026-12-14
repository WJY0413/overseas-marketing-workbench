; Windows x64 单用户安装器。以 makensis 编译，Python 3 仅用于构建时生成卸载清单。
Target amd64-unicode
RequestExecutionLevel user
ManifestDPIAware true
SetCompressor zlib
CRCCheck force
!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "Sections.nsh"

!ifndef PAYLOAD
  !define PAYLOAD "../payload"
!endif
!ifndef SETUP_OUT
  !define SETUP_OUT "Workbench-6.0.1-Windows-Setup.exe"
!endif
!define PRODUCT "Workbench 6.0"
!define ROOT "$LOCALAPPDATA\Programs\Workbench-6.0"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\BD-Workbench-6.0-x64"
!define MARKER ".workbench-6.0.ini"
Name "${PRODUCT} (Windows x64)"
OutFile "${SETUP_OUT}"
InstallDir "${ROOT}"
BrandingText "BD Email Workbench 6.0.1   ·   Windows x64"
VIProductVersion "6.0.1.0"
VIAddVersionKey /LANG=2052 "ProductName" "BD Email Workbench"
VIAddVersionKey /LANG=2052 "FileDescription" "Workbench 6.0.1 简体中文安装向导 (Windows x64)"
VIAddVersionKey /LANG=2052 "FileVersion" "6.0.1.0"
VIAddVersionKey /LANG=2052 "LegalCopyright" "BD Email Workbench"

!define MUI_ICON "../native/source/workbench.ico"
!define MUI_UNICON "../native/source/workbench.ico"
!define MUI_WELCOMEPAGE_TITLE "安装 Workbench 6.0.1$\r$\nWindows 64 位 (x64)"
!define MUI_WELCOMEPAGE_TEXT "仅为当前用户安装，无需管理员权限。请先退出正在运行的 Workbench。$\r$\n$\r$\n程序将安装到$\r$\n$INSTDIR$\r$\n$\r$\n再次安装可修复程序，原安装目录会改名保留。不会修改旧版目录或 %LOCALAPPDATA%\Workbench 中的数据，也不会自动迁移旧数据。"
!define MUI_WELCOMEPAGE_BUTTON "下一步"
!insertmacro MUI_PAGE_WELCOME
!define MUI_COMPONENTSPAGE_TEXT_TOP "程序为必选项。Skills 会先备份同名目录。只读 MCP 仅查询本机发送及队列统计，默认关闭。"
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "Workbench 6.0.1 已安装"
!define MUI_FINISHPAGE_TEXT "双击桌面上的 Workbench 6.0 打开应用。也可以从开始菜单打开。$\r$\n$\r$\n安装过程不会启动应用或发送邮件。旧版数据未自动迁移。更新配套工具后请重启 Codex。"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
UninstallText "请先退出 Workbench。卸载仅移除本次安装的程序和快捷方式，保留 %LOCALAPPDATA%\Workbench 中的数据、备份和旧版目录。"

Var Stage
Var Previous

; 启动器随主进程保持运行。程序占用期间不替换文件，也不强制终止任务。
!macro RequireClosed
  IfFileExists "$INSTDIR\Workbench.exe" 0 closed
  System::Call 'kernel32::CreateFileW(w "$INSTDIR\Workbench.exe", i 0x40000000, i 0, p 0, i 3, i 0, p 0)p.r0'
  StrCmp $0 -1 0 +2
    Abort "请先退出 Workbench 6.0，再重试。"
  System::Call 'kernel32::CloseHandle(p r0)'
  closed:
!macroend

; 不覆盖已有的快捷方式。卸载时只移除本安装器创建且未改写的链接。
!macro AddLink folder value
  IfFileExists "${folder}\${PRODUCT}.lnk" +5
  CreateShortcut "${folder}\${PRODUCT}.lnk" "$INSTDIR\Workbench.exe"
  IfErrors +3
  GetFileTime "${folder}\${PRODUCT}.lnk" $0 $1
  WriteRegStr HKCU "${KEY}" "${value}" "$0:$1"
!macroend

!macro RemoveLink folder value
  ReadRegStr $2 HKCU "${KEY}" "${value}"
  StrCmp $2 "" +4
  GetFileTime "${folder}\${PRODUCT}.lnk" $0 $1
  StrCmp $2 "$0:$1" 0 +2
    Delete "${folder}\${PRODUCT}.lnk"
!macroend

Section "Workbench 6.0.1 主程序"
  SectionIn RO
  StrCpy $INSTDIR "${ROOT}"
  IfFileExists "$INSTDIR" 0 ready
  ReadINIStr $0 "$INSTDIR\${MARKER}" "Install" "ID"
  StrCmp $0 "BD-Workbench-6.0-x64" +2
    Abort "安装位置已被其他文件或程序占用。请先确认并移开同名目录，安装器不会覆盖它。"
  !insertmacro RequireClosed
  StrCpy $1 0
  choose_backup:
    IntOp $1 $1 + 1
    StrCpy $Previous "$INSTDIR.previous-$1"
    IfFileExists "$Previous" choose_backup
  ready:
  ; 先在同盘新目录解包，成功后再切换。保留原程序，避免覆盖用户新增文件。
  CreateDirectory "$LOCALAPPDATA\Programs"
  StrCpy $Stage "$INSTDIR.installing"
  System::Call 'kernel32::CreateDirectoryW(w "$Stage", p 0)i.r0'
  StrCmp $0 1 +2
    Abort "无法创建临时目录 $Stage。请确认没有其他安装正在进行，并检查目录权限。"
  SetOutPath "$Stage"
  ClearErrors
  SetOverwrite try
  File /r "${PAYLOAD}/*"
  IfErrors extract_error
  WriteUninstaller "$Stage\Uninstall.exe"
  WriteINIStr "$Stage\${MARKER}" "Install" "ID" "BD-Workbench-6.0-x64"
  IfErrors extract_error
  SetOutPath "$LOCALAPPDATA\Programs"
  StrCmp $Previous "" activate
  Rename "$INSTDIR" "$Previous"
  IfErrors extract_error
  activate:
  Rename "$Stage" "$INSTDIR"
  IfErrors 0 installed
  StrCmp $Previous "" extract_error
  Rename "$Previous" "$INSTDIR"
  extract_error:
    SetOutPath "$LOCALAPPDATA\Programs"
    Abort "安装未完成。请检查磁盘空间和目录权限。临时文件保留在 $Stage。"
  installed:
  SetOutPath "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "DisplayName" "BD Email Workbench 6.0.1 (Windows x64)"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "6.0.1"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\Workbench.exe"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
  !insertmacro AddLink "$DESKTOP" "Desktop"
  !insertmacro AddLink "$SMPROGRAMS" "Start"
SectionEnd

!macro SetupCodex option
  ClearErrors
  ExecWait '"$INSTDIR\runtime\pythonw.exe" -I -B -X utf8 "$INSTDIR\codex_tools.py" ${option}' $0
  IfErrors +2
  StrCmp $0 0 +3
  SetErrorLevel 2
  MessageBox MB_OK|MB_ICONEXCLAMATION "主程序已安装，但配套工具 ${option} 未能配置。请检查 Codex 配置、目录权限及同名服务。已有备份在 Codex 目录的 workbench-backups 下。" /SD IDOK
!macroend

Section "安装或更新 10 个 Codex Skills" SEC_SKILLS
  !insertmacro SetupCodex "--skills"
SectionEnd

Section /o "配置本机只读 MCP（历史和队列汇总）" SEC_MCP
  !insertmacro SetupCodex "--mcp"
SectionEnd

Function un.onInit
  SetShellVarContext current
  StrCmp $INSTDIR "${ROOT}" 0 wrong
  ReadINIStr $0 "$INSTDIR\${MARKER}" "Install" "ID"
  StrCmp $0 "BD-Workbench-6.0-x64" valid
  wrong:
    Abort "无法确认当前安装目录。未删除任何文件。"
  valid:
FunctionEnd

Section "Uninstall"
  !insertmacro RequireClosed
  SetOutPath "$TEMP"
  !system 'python3 -B make_uninstall.py "${PAYLOAD}"' = 0
  !include /CHARSET=UTF8 "uninstall.files.nsh"
  !delfile "uninstall.files.nsh"
  !insertmacro RemoveLink "$DESKTOP" "Desktop"
  !insertmacro RemoveLink "$SMPROGRAMS" "Start"
  DeleteRegKey HKCU "${KEY}"
  Delete "$INSTDIR\${MARKER}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd

Function .onInit
  SetShellVarContext current
  StrCpy $INSTDIR "${ROOT}"
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/MCP" $1
  ${IfNot} ${Errors}
    !insertmacro SelectSection ${SEC_MCP}
  ${EndIf}
  ClearErrors
  ${GetOptions} $0 "/NOSKILLS" $1
  ${IfNot} ${Errors}
    !insertmacro UnselectSection ${SEC_SKILLS}
  ${EndIf}
  ClearErrors
FunctionEnd
