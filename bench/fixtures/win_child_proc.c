/* SPDX-License-Identifier: Apache-2.0 */
#include <stdint.h>
#include <stdio.h>
#include <wchar.h>
#include <windows.h>

static int read_exact(HANDLE h, unsigned char *p, DWORD n) {
    while (n) {
        DWORD got;
        if (!ReadFile(h, p, n, &got, NULL) || !got) return 0;
        p += got;
        n -= got;
    }
    return 1;
}

static int exchange(int argc, wchar_t **argv) {
    wchar_t cwd[32768];
    DWORD len = GetCurrentDirectoryW(32768, cwd);
    if (!len || len >= 32768) return 60;
    wchar_t *dir = wcsrchr(cwd, L'\\');
    if (!dir || wcscmp(dir + 1, L"cwd \u03bb")) return 60;
    if ((argc != 6 && argc != 33) || wcscmp(argv[0], L"alias \u96ea") || *argv[2] ||
        wcscmp(argv[3], L"\u00e9 \\\" \u4e2d \\") || wcscmp(argv[4], L"literal % ^ &")) return 61;
    for (int i = 6; i < argc; ++i)
        if (wcscmp(argv[i], L"heap")) return 62;
    SetEvent((HANDLE)(uintptr_t)_wcstoui64(argv[5], NULL, 10));
    HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    HANDLE err = GetStdHandle(STD_ERROR_HANDLE);
    for (unsigned char round = 0; round < 2; ++round) {
        unsigned char got[5];
        unsigned char a[5] = {13, 10, 0, 255, round};
        unsigned char b[4] = {26, 0, 128, round};
        DWORD n;
        if (!read_exact(in, got, sizeof(got)) || got[0] != round ||
            got[1] != 13 || got[2] != 10 || got[3] != 0 || got[4] != 255) return 63;
        if (!WriteFile(out, a, sizeof(a), &n, NULL) || n != sizeof(a)) return 64;
        if (!WriteFile(err, b, sizeof(b), &n, NULL) || n != sizeof(b)) return 65;
    }
    unsigned char extra;
    DWORD n;
    if (ReadFile(in, &extra, 1, &n, NULL) ? n != 0 : GetLastError() != ERROR_BROKEN_PIPE) return 66;
    ExitProcess(argc == 6 ? 259 : 0xf0000013);
}

static int launch_parent(wchar_t *file) {
    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    HANDLE event = CreateEventW(&sa, TRUE, FALSE, NULL);
    if (!event) return 70;
    wchar_t cmd[1024];
    int n = swprintf(cmd, 1024, L"\"%ls\" %llu", file, (unsigned long long)(uintptr_t)event);
    if (n < 0 || n >= 1024) return 71;
    STARTUPINFOW si = {.cb = sizeof(si)};
    PROCESS_INFORMATION pi;
    if (!CreateProcessW(file, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi)) return 72;
    CloseHandle(pi.hThread);
    DWORD rc = 0;
    if (WaitForSingleObject(pi.hProcess, 20000) != WAIT_OBJECT_0) {
        TerminateProcess(pi.hProcess, 73);
        rc = 73;
    } else if (!GetExitCodeProcess(pi.hProcess, &rc)) rc = 74;
    CloseHandle(pi.hProcess);
    if (WaitForSingleObject(event, 0) != WAIT_TIMEOUT) rc = 75;
    CloseHandle(event);
    return (int)rc;
}

int wmain(int argc, wchar_t **argv) {
    if (argc >= 2 && !wcscmp(argv[1], L"exchange")) return exchange(argc, argv);
    if (argc == 2 && !wcscmp(argv[1], L"wait")) {
        Sleep(10000);
        return 67;
    }
    return argc == 2 ? launch_parent(argv[1]) : 68;
}
