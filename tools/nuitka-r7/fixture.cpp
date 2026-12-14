// R7-C public synthetic fixture only. Pending: MSVC v142 and actual Windows execution.
// Validates exact argv, current working directory via marker, and distinctive exit code.
#include <windows.h>
#include <cwchar>
#include <cstdio>

int wmain(int argc, wchar_t** argv) {
    const wchar_t* expected[] = {L"two words", L"quote\"inside", L"trail\\", L"", L"\u4e2d\u6587"};
    if (argc != 6) return 41;
    for (int i = 0; i < 5; ++i) {
        if (std::wcscmp(argv[i + 1], expected[i]) != 0) return 42;
    }
    HANDLE f = CreateFileW(L"fixture-result.txt", GENERIC_WRITE, 0, nullptr,
                          CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (f == INVALID_HANDLE_VALUE) return 43;
    const char marker[] = "ARGS_CWD_OK\n";
    DWORD written = 0;
    BOOL ok = WriteFile(f, marker, sizeof(marker) - 1, &written, nullptr);
    CloseHandle(f);
    if (!ok || written != sizeof(marker) - 1) return 44;
    std::puts("42");
    return 37;
}
