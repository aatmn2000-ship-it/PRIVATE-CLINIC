/* -------------------------------------------------------------------------
 * Shifa Clinic Suite - application launcher
 *
 * A tiny GUI-subsystem executable that starts the bundled Python runtime:
 *
 *     <install root>\runtime\pythonw.exe -X utf8 -m shifa
 *
 * Launching pythonw.exe directly would work too, but this launcher keeps
 * the install folder tidy and lets Start Menu shortcuts point at a stable,
 * clinic-branded executable.
 *
 * Build (from Linux, cross-compiling with zig):
 *   zig cc -target x86_64-windows-gnu -O2 -municode \
 *       -Wl,--subsystem,windows -o ShifaClinicSuite.exe launcher.c \
 *       -luser32 -lkernel32
 * ---------------------------------------------------------------------- */

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN

#include <windows.h>
#include <stdio.h>

static BOOL FileExists(const wchar_t *path)
{
    DWORD a = GetFileAttributesW(path);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

int APIENTRY wWinMain(HINSTANCE hInst, HINSTANCE hPrev, PWSTR lpCmdLine,
                      int nShowCmd)
{
    (void)hInst; (void)hPrev; (void)lpCmdLine; (void)nShowCmd;

    wchar_t exe[MAX_PATH];
    if (GetModuleFileNameW(NULL, exe, MAX_PATH) == 0)
        return 1;

    /* exe -> install root (drop the file name itself) */
    wchar_t *slash = NULL, *p = exe;
    while (*p) {
        if (*p == L'\\' || *p == L'/')
            slash = p;
        p++;
    }
    if (slash == NULL)
        return 1;
    *slash = 0;

    wchar_t pythonw[MAX_PATH * 2];
    _snwprintf(pythonw, MAX_PATH * 2 - 1,
               L"%s\\runtime\\pythonw.exe", exe);
    pythonw[MAX_PATH * 2 - 1] = 0;

    if (!FileExists(pythonw)) {
        MessageBoxW(NULL,
                    L"The application runtime could not be found.\n"
                    L"\u0631\u0646\u0679\u0627\u0626\u0645 \u0646\u06C1"
                    L"\u06CC\u06BA \u0645\u0644\u0627\u06D4\n\n"
                    L"Please reinstall Shifa Clinic Suite.",
                    L"Shifa Clinic Suite", MB_OK | MB_ICONERROR);
        return 1;
    }

    /* pythonw.exe -X utf8 -m shifa */
    wchar_t cmd[MAX_PATH * 2 + 32];
    _snwprintf(cmd, MAX_PATH * 2 + 31, L"\"%s\" -X utf8 -m shifa", pythonw);
    cmd[MAX_PATH * 2 + 31] = 0;

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));

    if (!CreateProcessW(pythonw, cmd, NULL, NULL, FALSE, 0, NULL, exe,
                        &si, &pi)) {
        wchar_t msg[600];
        _snwprintf(msg, 599,
                   L"Could not start the application (error %lu).\n\n"
                   L"If this keeps happening, reinstall Shifa Clinic Suite.",
                   (unsigned long)GetLastError());
        msg[599] = 0;
        MessageBoxW(NULL, msg, L"Shifa Clinic Suite",
                    MB_OK | MB_ICONERROR);
        return 1;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
