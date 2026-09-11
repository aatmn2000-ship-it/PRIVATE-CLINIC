/* -------------------------------------------------------------------------
 * Shifa Clinic Suite - offline installer stub
 *
 * A tiny Win32 GUI program with the application payload (a ZIP archive)
 * appended after it, followed by a 16-byte trailer:
 *
 *     [stub exe][zip payload][u64 payload length][magic "SHIFASTB"]
 *
 * On launch it:
 *   1. asks the user to confirm the install (bilingual EN/UR prompt),
 *   2. copies the payload to a temp .zip,
 *   3. extracts it with Windows' built-in bsdtar (tar.exe, Windows 10
 *      1803+), falling back to PowerShell Expand-Archive,
 *   4. runs the payload's _setup\install.cmd (shortcuts, uninstaller...),
 *   5. reports success and optionally launches the application.
 *
 * Target laptops need nothing installed: no Python, no internet, no admin
 * rights (default destination is %LOCALAPPDATA%\Programs).
 *
 * Build (from Linux, cross-compiling with zig):
 *   zig cc -target x86_64-windows-gnu -O2 -municode \
 *       -Wl,--subsystem,windows -o ShifaSetup.exe sfx_stub.c \
 *       -lshell32 -lole32 -DSETUP_VERSION=L"1.0.0"
 * ---------------------------------------------------------------------- */

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN

#include <windows.h>
#include <shlobj.h>

#include <stdio.h>

#ifndef SETUP_VERSION
#define SETUP_VERSION L"1.0.0"
#endif

static const unsigned long long PAYLOAD_MAGIC = 0x4254534146494853ULL;
/* bytes 53 48 49 46 41 53 54 42 == "SHIFASTB" (read as little-endian u64) */


#define TRAILER_SIZE 16
#define COPY_CHUNK   (1024 * 1024)

static void ShowError(const wchar_t *title, const wchar_t *what, DWORD err)
{
    wchar_t msg[1024];
    _snwprintf(msg, 1023,
               L"%s\n\nError code: %lu", what, (unsigned long)err);
    msg[1023] = 0;
    MessageBoxW(NULL, msg, title, MB_OK | MB_ICONERROR | MB_SETFOREGROUND);
}

/* Copy [payloadStart, payloadStart+length) of hSelf into a new temp zip. */
static BOOL DumpPayloadToFile(HANDLE hSelf, unsigned long long payloadStart,
                              unsigned long long length, wchar_t *outZip,
                              DWORD outZipCch)
{
    wchar_t tempDir[MAX_PATH];
    DWORD n = GetTempPathW(MAX_PATH, tempDir);
    if (n == 0 || n >= MAX_PATH)
        return FALSE;
    _snwprintf(outZip, outZipCch - 1, L"%sShifaSetup-%lu.zip", tempDir,
               (unsigned long)GetCurrentProcessId());
    outZip[outZipCch - 1] = 0;

    HANDLE hOut = CreateFileW(outZip, GENERIC_WRITE, 0, NULL,
                              CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (hOut == INVALID_HANDLE_VALUE)
        return FALSE;

    LARGE_INTEGER li;
    li.QuadPart = (LONGLONG)payloadStart;
    if (!SetFilePointerEx(hSelf, li, NULL, FILE_BEGIN))
        goto fail;

    static char buf[COPY_CHUNK];
    unsigned long long remaining = length;
    while (remaining > 0) {
        DWORD chunk = remaining > COPY_CHUNK ? COPY_CHUNK : (DWORD)remaining;
        DWORD got = 0, written = 0;
        if (!ReadFile(hSelf, buf, chunk, &got, NULL) || got == 0)
            goto fail;
        if (!WriteFile(hOut, buf, got, &written, NULL) || written != got)
            goto fail;
        remaining -= got;
    }
    CloseHandle(hOut);
    return TRUE;

fail:
    CloseHandle(hOut);
    return FALSE;
}

/* Run a command fully hidden and wait; returns its exit code (or -1). */
static int RunHidden(const wchar_t *application, const wchar_t *cmdline)
{
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESHOWWINDOW;
    si.wShowWindow = SW_HIDE;
    ZeroMemory(&pi, sizeof(pi));

    wchar_t cmd[2048];
    _snwprintf(cmd, 2047, L"%s", cmdline);
    cmd[2047] = 0;

    if (!CreateProcessW(application, cmd, NULL, NULL, FALSE,
                        CREATE_NO_WINDOW, NULL, NULL, &si, &pi))
        return -1;

    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD code = (DWORD)-1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int)code;
}

static BOOL DirExists(const wchar_t *path)
{
    DWORD a = GetFileAttributesW(path);
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY);
}

int APIENTRY wWinMain(HINSTANCE hInst, HINSTANCE hPrev, PWSTR lpCmdLine,
                      int nShowCmd)
{
    (void)hInst; (void)hPrev; (void)lpCmdLine; (void)nShowCmd;

    const wchar_t *title = L"Shifa Clinic Suite " SETUP_VERSION L" - Setup";

    /* ---- locate ourselves and the appended payload ------------------- */
    wchar_t self[MAX_PATH];
    if (GetModuleFileNameW(NULL, self, MAX_PATH) == 0) {
        ShowError(title, L"Could not locate the setup program.", GetLastError());
        return 1;
    }
    HANDLE hSelf = CreateFileW(self, GENERIC_READ, FILE_SHARE_READ, NULL,
                               OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (hSelf == INVALID_HANDLE_VALUE) {
        ShowError(title, L"Could not open the setup program.", GetLastError());
        return 1;
    }
    LARGE_INTEGER fsize;
    if (!GetFileSizeEx(hSelf, &fsize) || fsize.QuadPart < TRAILER_SIZE + 64) {
        CloseHandle(hSelf);
        ShowError(title, L"This setup file is corrupted (too small).", 0);
        return 1;
    }
    LARGE_INTEGER tail;
    tail.QuadPart = fsize.QuadPart - TRAILER_SIZE;
    if (!SetFilePointerEx(hSelf, tail, NULL, FILE_BEGIN)) {
        CloseHandle(hSelf);
        ShowError(title, L"Could not read the setup file.", GetLastError());
        return 1;
    }
    unsigned char raw[TRAILER_SIZE];
    DWORD got = 0;
    if (!ReadFile(hSelf, raw, TRAILER_SIZE, &got, NULL) ||
        got != TRAILER_SIZE) {
        CloseHandle(hSelf);
        ShowError(title, L"Could not read the setup file.", GetLastError());
        return 1;
    }
    unsigned long long length = 0, magic = 0;
    int i;
    for (i = 0; i < 8; i++) {
        length |= (unsigned long long)raw[i] << (8 * i);
        magic  |= (unsigned long long)raw[8 + i] << (8 * i);
    }
    if (magic != PAYLOAD_MAGIC ||
        length == 0 ||
        (unsigned long long)fsize.QuadPart < length + TRAILER_SIZE) {
        CloseHandle(hSelf);
        MessageBoxW(NULL, L"This setup file is corrupted or incomplete. "
                          L"Please copy it again from the original USB drive.",
                    title, MB_OK | MB_ICONERROR);
        return 1;
    }
    unsigned long long payloadStart =
        (unsigned long long)fsize.QuadPart - TRAILER_SIZE - length;

    /* ---- confirmation prompt (English + Urdu) ------------------------- */
    int rc = MessageBoxW(
        NULL,
        L"Install Shifa Clinic Suite " SETUP_VERSION L" on this computer?\n\n"
        L"\u0634\u0641\u0627 \u06A9\u0644\u06CC\u0646\u06A9 \u0633\u0648"
        L"\u06CC\u0679 \u0627\u0650\u0633 \u06A9\u0645\u067E\u06CC\u0648"
        L"\u0679\u0631 \u067E\u0631 \u0627\u0650\u0646\u0633\u0679\u0627"
        L"\u0644 \u06A9\u0631\u06CC\u06BA\u061F\n\n"
        L"Everything is included - no internet or Python needed.\n"
        L"\u0627\u0650\u0646\u0679\u0631\u0646\u06CC\u0679 \u06A9\u06CC "
        L"\u0636\u0631\u0648\u0631\u062A \u0646\u06C1\u06CC\u06BA\u1744",
        title, MB_OKCANCEL | MB_ICONQUESTION | MB_SETFOREGROUND);
    if (rc != IDOK) {
        CloseHandle(hSelf);
        return 0;
    }

    /* ---- destination: %LOCALAPPDATA%\Programs\Shifa Clinic Suite ------ */
    PWSTR localAppData = NULL;
    if (FAILED(SHGetKnownFolderPath(&FOLDERID_LocalAppData, 0, NULL,
                                    &localAppData))) {
        CloseHandle(hSelf);
        ShowError(title, L"Could not determine your Applications folder.", 0);
        return 1;
    }
    wchar_t dest[MAX_PATH];
    _snwprintf(dest, MAX_PATH - 1, L"%s\\Programs\\Shifa Clinic Suite",
               localAppData);
    dest[MAX_PATH - 1] = 0;
    CoTaskMemFree(localAppData);

    if (DirExists(dest)) {
        rc = MessageBoxW(NULL,
                         L"Shifa Clinic Suite is already installed on this "
                         L"computer.\n\nRepair / upgrade the installation? "
                         L"\u0645\u0648\u062C\u0648\u062F\u06C1 \u0627\u0650"
                         L"\u0646\u0633\u0679\u0627\u0644 \u067E\u0631 "
                         L"\u062F\u0648\u0628\u0627\u0631\u06C1 \u0627\u0650"
                         L"\u0646\u0633\u0679\u0627\u0644\u061F",
                         title, MB_YESNO | MB_ICONQUESTION);
        if (rc != IDYES) {
            CloseHandle(hSelf);
            return 0;
        }
    }

    /* ---- make sure the destination exists ----------------------------- */
    wchar_t programsDir[MAX_PATH];
    _snwprintf(programsDir, MAX_PATH - 1, L"%s\\Programs", dest);
    /* note: Programs path above was built from dest; rebuild properly. */
    {
        /* dest already contains "\Programs\Shifa Clinic Suite"; create the
         * two parent levels individually. */
        wchar_t base[MAX_PATH];
        PWSTR lad = NULL;
        if (SUCCEEDED(SHGetKnownFolderPath(&FOLDERID_LocalAppData, 0, NULL,
                                           &lad))) {
            _snwprintf(base, MAX_PATH - 1, L"%s\\Programs", lad);
            base[MAX_PATH - 1] = 0;
            CreateDirectoryW(base, NULL);      /* ok if it already exists */
            CoTaskMemFree(lad);
        }
        CreateDirectoryW(dest, NULL);          /* ok if it already exists */
    }
    (void)programsDir;

    /* ---- dump payload to a temp zip ----------------------------------- */
    wchar_t zipPath[MAX_PATH * 2];
    if (!DumpPayloadToFile(hSelf, payloadStart, length, zipPath,
                           MAX_PATH * 2)) {
        CloseHandle(hSelf);
        ShowError(title, L"Could not prepare the installation files.",
                  GetLastError());
        return 1;
    }
    CloseHandle(hSelf);

    /* ---- extract with built-in tar.exe (Windows 10 1803+) ------------- */
    wchar_t sysDir[MAX_PATH];
    UINT sysLen = GetSystemDirectoryW(sysDir, MAX_PATH);
    wchar_t tarExe[MAX_PATH + 16];
    wchar_t tarCmd[1200];
    int extracted = 0;
    if (sysLen > 0) {
        _snwprintf(tarExe, MAX_PATH + 15, L"%s\\tar.exe", sysDir);
        tarExe[MAX_PATH + 15] = 0;
        _snwprintf(tarCmd, 1199,
                   L"\"%s\" -xf \"%s\" -C \"%s\"", tarExe, zipPath, dest);
        tarCmd[1199] = 0;
        if (RunHidden(tarExe, tarCmd) == 0)
            extracted = 1;
    }
    if (!extracted) {
        /* Fallback: PowerShell Expand-Archive (Windows 10/11 built-in). */
        wchar_t psCmd[1400];
        _snwprintf(psCmd, 1399,
                   L"-NoProfile -ExecutionPolicy Bypass -Command "
                   L"\"Expand-Archive -LiteralPath '%s' -DestinationPath "
                   L"'%s' -Force\"", zipPath, dest);
        psCmd[1399] = 0;
        wchar_t psExe[MAX_PATH + 24];
        _snwprintf(psExe, MAX_PATH + 23, L"%s\\WindowsPowerShell\\v1.0\\powershell.exe", sysDir);
        psExe[MAX_PATH + 23] = 0;
        if (sysLen > 0 && RunHidden(psExe, psCmd) == 0)
            extracted = 1;
    }
    DeleteFileW(zipPath);
    if (!extracted) {
        MessageBoxW(NULL,
                    L"Extraction failed. Please make sure you are using "
                    L"Windows 10 (version 1803) or newer and try again.",
                    title, MB_OK | MB_ICONERROR);
        return 1;
    }

    /* ---- run the post-extract setup (shortcuts, uninstall entry) ------ */
    wchar_t setupCmd[1200];
    _snwprintf(setupCmd, 1199,
               L"/c \"\"%s\\_setup\\install.cmd\" \"%s\"\"", dest, dest);
    setupCmd[1199] = 0;
    wchar_t cmdExe[MAX_PATH + 12];
    _snwprintf(cmdExe, MAX_PATH + 11, L"%s\\cmd.exe", sysDir);
    cmdExe[MAX_PATH + 11] = 0;
    int setupExit = RunHidden(cmdExe, setupCmd);
    if (setupExit != 0) {
        wchar_t msg[900];
        _snwprintf(msg, 899,
                   L"The installation finished with a problem (code %d).\n\n"
                   L"A log was saved to:\n%%TEMP%%\\ShifaInstall.log",
                   setupExit);
        msg[899] = 0;
        MessageBoxW(NULL, msg, title, MB_OK | MB_ICONWARNING);
        return 1;
    }
    return 0;
}
