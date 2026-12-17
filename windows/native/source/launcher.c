#define UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <bcrypt.h>
#include "checks.h"

/* Link without a CRT. Both paths are rooted at the executable, never the
   caller's working directory. No shell, elevated permissions or PATH search. */
static WCHAR root[32768], python[32768], command[32768];
/* The Zig/MinGW linker expects this symbol for a CRT-free executable. */
DWORD _tls_index;
static STARTUPINFOW startup;
static PROCESS_INFORMATION child;

static void error(const WCHAR *text) {
    WCHAR mode[2];
    if (GetEnvironmentVariableW(L"WORKBENCH_START_IN_TRAY", mode, 2) == 1 && mode[0] == L'1')
        ExitProcess(1);
    MessageBoxW(NULL, text, L"BD Email Workbench 6.0.5", MB_OK | MB_ICONERROR);
    ExitProcess(1);
}

/* Windows 10/11 CNG allocates its own hash state. Read the raw bytes, including
   line endings, to match the two files in the release directory exactly. */
static BOOL matches(BCRYPT_ALG_HANDLE algorithm, const WCHAR *name, const BYTE *expected) {
    static WCHAR filename[32768];
    static BYTE block[65536];
    BYTE actual[32];
    BCRYPT_HASH_HANDLE hash = NULL;
    BOOL ok = FALSE;
    lstrcpyW(filename, root);
    lstrcatW(filename, name);
    HANDLE file = CreateFileW(filename, GENERIC_READ, FILE_SHARE_READ, NULL,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return FALSE;
    if (BCryptCreateHash(algorithm, &hash, NULL, 0, NULL, 0, 0) != 0) goto done;
    for (;;) {
        DWORD n = 0;
        if (!ReadFile(file, block, sizeof(block), &n, NULL)) goto done;
        if (!n) break;
        if (BCryptHashData(hash, block, n, 0) != 0) goto done;
    }
    if (BCryptFinishHash(hash, actual, sizeof(actual), 0) != 0) goto done;
    for (unsigned i = 0; i < sizeof(actual); ++i)
        if (actual[i] != expected[i]) goto done;
    ok = TRUE;
done:
    if (hash) BCryptDestroyHash(hash);
    CloseHandle(file);
    return ok;
}

void WINAPI wWinMainCRTStartup(void) {
    DWORD count = GetModuleFileNameW(NULL, root, 32768);
    if (!count || count >= 16300)
        error(L"无法读取程序路径。请将整个文件夹解压到较短路径后重试。");
    while (count && root[count-1] != L'\\') --count;
    if (!count) error(L"找不到 Workbench 文件夹。");
    root[count] = L'\0';

    BCRYPT_ALG_HANDLE algorithm = NULL;
    if (BCryptOpenAlgorithmProvider(&algorithm, BCRYPT_SHA256_ALGORITHM, NULL, 0) != 0)
        error(L"无法使用 Windows SHA-256 校验服务。请检查系统后重试。");
    BOOL valid = matches(algorithm, L"app.sha256", manifest_hash) &&
                 matches(algorithm, L"desktop.py", entry_hash);
    BCryptCloseAlgorithmProvider(algorithm, 0);
    if (!valid)
        error(L"Workbench 的入口文件或校验清单缺失、无法读取或与此版本不一致。请用原安装包重新安装，保留业务数据目录。");

    lstrcpyW(python, root);
    lstrcatW(python, L"runtime\\pythonw.exe");
    lstrcpyW(command, L"\"");
    lstrcatW(command, python);
    lstrcatW(command, L"\" -I -B -X utf8 \"");
    lstrcatW(command, root);
    lstrcatW(command, L"desktop.py\"");

    startup.cb = sizeof(startup);
    if (!CreateProcessW(python, command, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL,
                        root, &startup, &child))
        error(L"无法启动内置运行环境。请将安装包完整解压到本地文件夹后重试。");
    CloseHandle(child.hThread);
    DWORD status = 1;
    WaitForSingleObject(child.hProcess, INFINITE);
    GetExitCodeProcess(child.hProcess, &status);
    CloseHandle(child.hProcess);
    if (status == 12) ExitProcess(status);
    if (status)
        error(L"Workbench 未能正常运行。请确认已完整解压，并检查系统 WebView2 和 .NET Framework。\n启动日志位于 %LOCALAPPDATA%\\Workbench\\desktop.log。");
    ExitProcess(0);
}
