#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <stddef.h>

#define MAX_WINDOWS_COMMAND_LINE 32767U /* includes the terminating NUL */

static int is_absolute_windows_path(const wchar_t *path) {
    if (!path || !path[0]) return 0;
    if (path[0] == L'\\' && path[1] == L'\\') return 1;
    return ((path[0] >= L'A' && path[0] <= L'Z') ||
            (path[0] >= L'a' && path[0] <= L'z')) &&
           path[1] == L':' && (path[2] == L'\\' || path[2] == L'/');
}

static int add_size(size_t *total, size_t value) {
    if (value > SIZE_MAX - *total) return 0;
    *total += value;
    return 1;
}

/* Length of one argument after Microsoft command-line quoting, excluding NUL. */
static int quoted_length(const wchar_t *arg, size_t *length) {
    size_t n = 2;  /* the opening and closing quotes */
    const wchar_t *p = arg;
    while (*p) {
        if (*p != L'\\') {
            if (!add_size(&n, *p == L'"' ? 2 : 1)) return 0;
            ++p;
            continue;
        }
        size_t slashes = 0;
        while (p[slashes] == L'\\') ++slashes;
        if (p[slashes] == L'"' || p[slashes] == L'\0') {
            if (slashes > (SIZE_MAX - n) / 2) return 0;
            n += slashes * 2;
        } else if (!add_size(&n, slashes)) {
            return 0;
        }
        if (p[slashes] == L'"') {
            if (!add_size(&n, 2)) return 0;  /* escaped quote */
            p += slashes + 1;
        } else {
            p += slashes;
        }
    }
    *length = n;
    return 1;
}

static wchar_t *append_quoted(wchar_t *out, const wchar_t *arg) {
    *out++ = L'"';
    const wchar_t *p = arg;
    while (*p) {
        if (*p != L'\\') {
            if (*p == L'"') *out++ = L'\\';
            *out++ = *p++;
            continue;
        }
        size_t slashes = 0;
        while (p[slashes] == L'\\') ++slashes;
        if (p[slashes] == L'"' || p[slashes] == L'\0') {
            for (size_t i = 0; i < slashes * 2; ++i) *out++ = L'\\';
        } else {
            for (size_t i = 0; i < slashes; ++i) *out++ = L'\\';
        }
        if (p[slashes] == L'"') {
            *out++ = L'\\';
            *out++ = L'"';
            p += slashes + 1;
        } else {
            p += slashes;
        }
    }
    *out++ = L'"';
    return out;
}

static wchar_t *module_path(void) {
    DWORD capacity = MAX_PATH;
    for (;;) {
        wchar_t *path = (wchar_t *)malloc((size_t)capacity * sizeof(*path));
        if (!path) return NULL;
        DWORD length = GetModuleFileNameW(NULL, path, capacity);
        if (!length) {
            free(path);
            return NULL;
        }
        if (length < capacity - 1) return path;
        free(path);
        if (capacity > 32768U) return NULL;
        capacity *= 2;
    }
}

static void append_argument(wchar_t **cursor, const wchar_t *arg, int *first) {
    if (!*first) *(*cursor)++ = L' ';
    *cursor = append_quoted(*cursor, arg);
    *first = 0;
}

int wmain(int argc, wchar_t **argv) {
    const wchar_t *python = _wgetenv(L"SKYDIVE_PYTHON");
    if (!is_absolute_windows_path(python)) {
        fwprintf(stderr, L"SKYDIVE_PYTHON must be an absolute path\n");
        return 2;
    }

    wchar_t *self = module_path();
    if (!self) {
        fwprintf(stderr, L"could not determine launcher path\n");
        return 2;
    }
    wchar_t *slash = wcsrchr(self, L'\\');
    if (!slash) slash = wcsrchr(self, L'/');
    if (!slash) {
        free(self);
        fwprintf(stderr, L"could not determine launcher directory\n");
        return 2;
    }
    *slash = L'\0';

    static const wchar_t suffix[] = L"\\codex_stub.py";
    size_t script_length = wcslen(self) + wcslen(suffix);
    wchar_t *script = (wchar_t *)malloc((script_length + 1) * sizeof(*script));
    if (!script) {
        free(self);
        fwprintf(stderr, L"out of memory\n");
        return 2;
    }
    wcscpy(script, self);
    wcscat(script, suffix);
    free(self);

    size_t command_length = 0, quoted;
    const wchar_t *fixed[] = {python, script};
    for (size_t i = 0; i < sizeof(fixed) / sizeof(fixed[0]); ++i) {
        if (!quoted_length(fixed[i], &quoted) || !add_size(&command_length, quoted)) {
            free(script);
            fwprintf(stderr, L"command line is too large\n");
            return 2;
        }
    }
    for (int i = 1; i < argc; ++i) {
        if (!quoted_length(argv[i], &quoted) || !add_size(&command_length, quoted)) {
            free(script);
            fwprintf(stderr, L"command line is too large\n");
            return 2;
        }
    }
    /* There are at least 2 child arguments (python, script), so at least 1 separating space. */
    size_t spaces = argc > 1 ? (size_t)argc : 1;
    if (!add_size(&command_length, spaces) ||
        command_length >= MAX_WINDOWS_COMMAND_LINE) {
        free(script);
        fwprintf(stderr, L"command line exceeds the Windows limit\n");
        return 2;
    }

    wchar_t *command = (wchar_t *)malloc((command_length + 1) * sizeof(*command));
    if (!command) {
        free(script);
        fwprintf(stderr, L"out of memory\n");
        return 2;
    }
    wchar_t *cursor = command;
    int first = 1;
    append_argument(&cursor, python, &first);
    append_argument(&cursor, script, &first);
    for (int i = 1; i < argc; ++i) append_argument(&cursor, argv[i], &first);
    *cursor = L'\0';
    free(script);

    STARTUPINFOW startup;
    PROCESS_INFORMATION process;
    ZeroMemory(&startup, sizeof(startup));
    ZeroMemory(&process, sizeof(process));
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (startup.hStdInput == INVALID_HANDLE_VALUE) startup.hStdInput = NULL;
    if (startup.hStdOutput == INVALID_HANDLE_VALUE) startup.hStdOutput = NULL;
    if (startup.hStdError == INVALID_HANDLE_VALUE) startup.hStdError = NULL;

    BOOL created = CreateProcessW(python, command, NULL, NULL, TRUE, 0, NULL, NULL,
                                  &startup, &process);
    DWORD create_error = created ? ERROR_SUCCESS : GetLastError();
    free(command);
    if (!created) {
        fwprintf(stderr, L"could not start SKYDIVE_PYTHON (error %lu)\n", create_error);
        return 2;
    }

    DWORD wait_result = WaitForSingleObject(process.hProcess, INFINITE);
    DWORD exit_code = 2;
    BOOL got_exit_code = (wait_result == WAIT_OBJECT_0) &&
                         GetExitCodeProcess(process.hProcess, &exit_code);
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return got_exit_code ? (int)exit_code : 2;
}
