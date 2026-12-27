/* SPDX-License-Identifier: Apache-2.0 */
#include <fcntl.h>
#include <io.h>
#include <stdio.h>
#include <stdlib.h>
#include <windows.h>

struct probe {
    const char *label;
    const wchar_t *name;
};
#include "win_env_cases.h"

static int show(struct probe q) {
    if (!q.name) {
        printf("%s=missing\n", q.label);
        return 0;
    }
    SetLastError(ERROR_SUCCESS);
    DWORD units = GetEnvironmentVariableW(q.name, NULL, 0);
    if (!units) {
        if (GetLastError() != ERROR_ENVVAR_NOT_FOUND) return 1;
        printf("%s=missing\n", q.label);
        return 0;
    }
    wchar_t *value = calloc(units, sizeof(*value));
    if (!value) return 1;
    SetLastError(ERROR_SUCCESS);
    DWORD used = GetEnvironmentVariableW(q.name, value, units);
    int bytes = used < units && (used || GetLastError() == ERROR_SUCCESS)
        ? WideCharToMultiByte(CP_ACP, 0, value, -1, NULL, 0, NULL, NULL) : 0;
    char *out = bytes ? malloc((size_t)bytes) : NULL;
    int ok = out && WideCharToMultiByte(CP_ACP, 0, value, -1, out, bytes, NULL, NULL) == bytes;
    if (ok) printf("%s=present:%s\n", q.label, out);
    free(out);
    free(value);
    return !ok;
}

static int launch(const wchar_t *program, const wchar_t *result) {
    SECURITY_ATTRIBUTES inheritable = {sizeof(inheritable), NULL, TRUE};
    HANDLE out = CreateFileW(result, GENERIC_WRITE, FILE_SHARE_READ, &inheritable, CREATE_ALWAYS, 0, NULL);
    if (out == INVALID_HANDLE_VALUE) return 2;
    HANDLE in = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ, &inheritable, OPEN_EXISTING, 0, NULL);
    if (in == INVALID_HANDLE_VALUE) { CloseHandle(out); return 3; }
    STARTUPINFOW startup = {0};
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = in;
    startup.hStdOutput = out;
    startup.hStdError = out;
    PROCESS_INFORMATION child = {0};
    wchar_t command[] = L"probe.exe";
    BOOL started = CreateProcessW(program, command, NULL, NULL, TRUE, CREATE_UNICODE_ENVIRONMENT,
                                  (void *)probe_env, NULL, &startup, &child);
    CloseHandle(in);
    CloseHandle(out);
    if (!started) { fprintf(stderr, "CreateProcessW failed %lu\n", GetLastError()); return 4; }
    CloseHandle(child.hThread);
    DWORD status = 5;
    if (WaitForSingleObject(child.hProcess, 10000) == WAIT_OBJECT_0)
        GetExitCodeProcess(child.hProcess, &status);
    else TerminateProcess(child.hProcess, 5);
    CloseHandle(child.hProcess);
    return (int)status;
}

int wmain(int argc, wchar_t **argv) {
    if (GetACP() != PROBE_CP) return 6;
    if (argc == 3) return launch(argv[1], argv[2]);
    if (argc != 1 || _setmode(_fileno(stdout), _O_BINARY) < 0) return 7;
    for (size_t i = 0; i < sizeof(probes) / sizeof(probes[0]); ++i)
        if (show(probes[i])) return 8;
    return show((struct probe){"borrowed-repeat", L"QQ_ENV_PLAIN"});
}
