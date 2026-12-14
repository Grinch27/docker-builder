// R7-B candidate: Win7 x64 / MSVC v142 /MT; native CNG only.
// Pending: real Windows compile, CNG interoperability, Win7 console and cleanup tests.
// Risks: offline guessing, clock rollback, launcher patching, authorized plaintext recovery.
// Standard CreateProcessW only. No memory loader, persistence, network or credential cache.
// Start-only expiry, UTF-8 password bytes, 1..8 slots, payload <= 256 MiB.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define _WIN32_WINNT 0x0601
#include <windows.h>
#include <bcrypt.h>
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <cwchar>
#include <cstdio>
#include <string>
#include <vector>
#include <stdexcept>
#pragma comment(lib, "bcrypt.lib")

using Byte = unsigned char;
using Bytes = std::vector<Byte>;
constexpr size_t H = 52, S = 76, F = 16;
constexpr uint64_t MAX_PAYLOAD = 256ULL * 1024 * 1024;
constexpr uint64_t EPOCH = 116444736000000000ULL;
struct Secret {
    Bytes v;
    explicit Secret(size_t n = 0) : v(n) {}
    ~Secret() { if (!v.empty()) SecureZeroMemory(v.data(), v.size()); }
    Secret(const Secret&) = delete;
    Secret& operator=(const Secret&) = delete;
};
struct File {
    HANDLE h;
    explicit File(HANDLE h_) : h(h_) { if (!h || h == INVALID_HANDLE_VALUE) throw std::runtime_error("file"); }
    ~File() { CloseHandle(h); }
    File(const File&) = delete;
};
struct Algorithm {
    BCRYPT_ALG_HANDLE h = nullptr;
    Algorithm(LPCWSTR name, ULONG flags = 0) {
        if (BCryptOpenAlgorithmProvider(&h, name, nullptr, flags) < 0) throw std::runtime_error("provider");
    }
    ~Algorithm() { BCryptCloseAlgorithmProvider(h, 0); }
};
struct Key {
    BCRYPT_KEY_HANDLE h = nullptr;
    ~Key() { if (h) BCryptDestroyKey(h); }
};
uint64_t le(const Byte* p, size_t n) {
    uint64_t value = 0;
    for (size_t i = 0; i < n; ++i) value |= uint64_t(p[i]) << (8*i);
    return value;
}
uint64_t now_utc() {
    FILETIME ft{}; GetSystemTimeAsFileTime(&ft);
    uint64_t t = (uint64_t(ft.dwHighDateTime) << 32) | ft.dwLowDateTime;
    if (t < EPOCH) throw std::runtime_error("clock");
    return (t - EPOCH) / 10000000ULL;
}
void time_check(uint64_t start, uint64_t end) {
    auto t = now_utc();
    if (t < start || t >= end) throw std::runtime_error("expired");
}
void seek(HANDLE f, uint64_t offset) {
    LARGE_INTEGER p{}; p.QuadPart = static_cast<LONGLONG>(offset);
    if (!SetFilePointerEx(f, p, nullptr, FILE_BEGIN)) throw std::runtime_error("seek");
}
void read_all(HANDLE f, Byte* p, size_t n) {
    while (n) {
        DWORD k = static_cast<DWORD>((std::min)(n, size_t(1 << 20))), got = 0;
        if (!ReadFile(f, p, k, &got, nullptr) || got != k) throw std::runtime_error("read");
        p += got; n -= got;
    }
}
void write_all(HANDLE f, const Byte* p, size_t n) {
    while (n) {
        DWORD k = static_cast<DWORD>((std::min)(n, size_t(1 << 20))), got = 0;
        if (!WriteFile(f, p, k, &got, nullptr) || got != k) throw std::runtime_error("write");
        p += got; n -= got;
    }
}
Bytes aad(const char* domain, const Byte* header) {
    Bytes a(domain, domain + 4); a.insert(a.end(), header, header + H); return a;
}
bool decrypt(const Secret& key, const Byte* nonce, Bytes& a, const Byte* ciphertext,
             size_t n, const Byte* tag, Secret& out) {
    Algorithm alg(BCRYPT_AES_ALGORITHM);
    if (BCryptSetProperty(alg.h, BCRYPT_CHAINING_MODE,
            reinterpret_cast<PUCHAR>(const_cast<wchar_t*>(BCRYPT_CHAIN_MODE_GCM)),
            sizeof(BCRYPT_CHAIN_MODE_GCM), 0) < 0) throw std::runtime_error("GCM");
    DWORD object_size = 0, got = 0;
    if (BCryptGetProperty(alg.h, BCRYPT_OBJECT_LENGTH, reinterpret_cast<PUCHAR>(&object_size),
            sizeof(object_size), &got, 0) < 0 || got != sizeof(object_size)) throw std::runtime_error("key size");
    Secret object(object_size);
    Key k;
    if (BCryptGenerateSymmetricKey(alg.h, &k.h, object.v.data(), object_size,
            const_cast<PUCHAR>(key.v.data()), 32, 0) < 0) throw std::runtime_error("key");
    BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO info;
    BCRYPT_INIT_AUTH_MODE_INFO(info);
    info.pbNonce = const_cast<PUCHAR>(nonce); info.cbNonce = 12;
    info.pbAuthData = a.data(); info.cbAuthData = static_cast<ULONG>(a.size());
    info.pbTag = const_cast<PUCHAR>(tag); info.cbTag = 16;
    ULONG written = 0;
    NTSTATUS status = BCryptDecrypt(k.h, const_cast<PUCHAR>(ciphertext), static_cast<ULONG>(n),
        &info, nullptr, 0, out.v.data(), static_cast<ULONG>(out.v.size()), &written, 0);
    if (status < 0 || written != n) {
        SecureZeroMemory(out.v.data(), out.v.size()); return false;
    }
    return true;
}
void read_password(Secret& out) {
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    DWORD mode = 0;
    if (!GetConsoleMode(input, &mode) || !SetConsoleMode(input, (mode | ENABLE_LINE_INPUT) & ~ENABLE_ECHO_INPUT))
        throw std::runtime_error("console required");
    wchar_t buf[258]{}; DWORD count = 0;
    std::fputs("Password: ", stderr); std::fflush(stderr);
    BOOL ok = ReadConsoleW(input, buf, 258, &count, nullptr);
    BOOL restored = SetConsoleMode(input, mode);
    std::fputs("\n", stderr);
    bool complete = count && buf[count-1] == L'\n';
    while (count && (buf[count-1] == L'\n' || buf[count-1] == L'\r')) --count;
    bool valid = ok && restored && complete && count > 0;
    for (DWORD i=0; i<count; ++i) if (buf[i] < 32 || buf[i] == 127) valid = false;
    if (valid) {
        int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, buf, count, nullptr, 0, nullptr, nullptr);
        if (n > 0 && n <= 256) {
            out.v.resize(n);
            valid = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, buf, count,
                    reinterpret_cast<char*>(out.v.data()), n, nullptr, nullptr) == n;
        } else valid = false;
    }
    SecureZeroMemory(buf, sizeof(buf));
    if (!valid) throw std::runtime_error("password input");
}
std::wstring quote_arg(const std::wstring& s) {
    std::wstring out = L"\""; size_t slashes = 0;
    for (wchar_t c : s) {
        if (c == L'\\') { ++slashes; continue; }
        if (c == L'\"') out.append(2*slashes+1, L'\\');
        else out.append(slashes, L'\\');
        slashes = 0; out += c;
    }
    out.append(2*slashes, L'\\'); out += L'\"'; return out;
}
struct TempProduct {
    std::wstring dir, path;
    bool owns_file = false;
    explicit TempProduct(const std::wstring& filename) {
        wchar_t temp[MAX_PATH+1]{};
        DWORD n = GetTempPathW(MAX_PATH+1, temp);
        if (!n || n > MAX_PATH) throw std::runtime_error("temp");
        Byte rnd[16]{};
        if (BCryptGenRandom(nullptr, rnd, sizeof(rnd), BCRYPT_USE_SYSTEM_PREFERRED_RNG) < 0)
            throw std::runtime_error("random");
        const wchar_t* hex = L"0123456789abcdef";
        dir = std::wstring(temp) + L"r7-";
        for (auto b : rnd) { dir += hex[b >> 4]; dir += hex[b & 15]; }
        path = dir + L"\\" + filename;
        if (!CreateDirectoryW(dir.c_str(), nullptr)) throw std::runtime_error("temp directory");
    }
    ~TempProduct() {
        if (owns_file && !DeleteFileW(path.c_str()) && GetLastError() != ERROR_FILE_NOT_FOUND)
            std::fputs("Temporary executable cleanup incomplete.\n", stderr);
        if (!RemoveDirectoryW(dir.c_str())) std::fputs("Temporary directory cleanup incomplete.\n", stderr);
    }
};
int wmain(int argc, wchar_t** argv) {
    try {
        std::vector<wchar_t> self(32768);
        DWORD path_length = GetModuleFileNameW(nullptr, self.data(), static_cast<DWORD>(self.size()));
        if (!path_length || path_length >= self.size()) throw std::runtime_error("self");
        File f(CreateFileW(self.data(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr));
        LARGE_INTEGER sz{};
        if (!GetFileSizeEx(f.h, &sz) || sz.QuadPart < static_cast<LONGLONG>(H+S+17+F)) throw std::runtime_error("length");
        auto total = static_cast<uint64_t>(sz.QuadPart);
        Byte footer[F]{};
        seek(f.h, total-F); read_all(f.h, footer, F);
        uint64_t size = le(footer+8, 8);
        if (memcmp(footer, "R7END001", 8) || size > total-F || size < H+S+17 || size > H+8*S+MAX_PAYLOAD+16)
            throw std::runtime_error("footer");
        Bytes body(static_cast<size_t>(size)); seek(f.h, total-F-size); read_all(f.h, body.data(), body.size());
        const Byte* h = body.data();
        uint64_t start = le(h+12,8), end = le(h+20,8), payload = le(h+28,8), count = le(h+36,4);
        if (memcmp(h,"R7PKG001",8) || le(h+8,4)!=1 || !start || end<=start ||
            (end-start!=365ULL*86400 && end-start!=366ULL*86400) || count<1 || count>8 ||
            payload<1 || payload>MAX_PAYLOAD || size!=H+count*S+payload+16) throw std::runtime_error("header");
        time_check(start,end);
        Secret dek(32);
        {
            Secret pw; read_password(pw); Algorithm sha(BCRYPT_SHA256_ALGORITHM, BCRYPT_ALG_HANDLE_HMAC_FLAG);
            bool found = false;
            for (ULONG i=0; i<count; ++i) {
                const Byte* s = h+H+i*S; Secret kek(32);
                if (BCryptDeriveKeyPBKDF2(sha.h, pw.v.data(), static_cast<ULONG>(pw.v.size()),
                    const_cast<PUCHAR>(s), 16, 600000, kek.v.data(), 32, 0)<0) throw std::runtime_error("KDF");
                auto a = aad("R7S1",h);
                for (size_t j=0;j<4;++j) a.push_back(static_cast<Byte>(i>>(8*j)));
                a.insert(a.end(),s,s+16);
                if (decrypt(kek,s+16,a,s+28,32,s+60,dek)) { found=true; break; }
            }
            if (!found) throw std::runtime_error("denied");
        }
        Secret plain(static_cast<size_t>(payload));
        auto a = aad("R7P1",h); const Byte* c = h+H+count*S;
        if (!decrypt(dek,h+40,a,c,static_cast<size_t>(payload),c+payload,plain)) throw std::runtime_error("auth");
        SecureZeroMemory(dek.v.data(),dek.v.size());
        time_check(start,end);
        if (payload<64 || plain.v[0]!='M' || plain.v[1]!='Z') throw std::runtime_error("PE");
        std::wstring self_path(self.data(), path_length);
        auto slash = self_path.find_last_of(L"\\/");
        std::wstring filename = self_path.substr(slash == std::wstring::npos ? 0 : slash + 1);
        if (filename.empty() || filename == L"." || filename == L"..") throw std::runtime_error("filename");
        TempProduct tmp(filename);
        {
            File out(CreateFileW(tmp.path.c_str(),GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr));
            tmp.owns_file = true;
            write_all(out.h,plain.v.data(),plain.v.size());
        }
        SecureZeroMemory(plain.v.data(),plain.v.size());
        time_check(start,end);
        std::wstring cmd = quote_arg(tmp.path);
        for (int i=1;i<argc;++i) { cmd += L' '; cmd += quote_arg(argv[i]); }
        std::vector<wchar_t> command(cmd.begin(),cmd.end()); command.push_back(0);
        STARTUPINFOW si{}; si.cb=sizeof(si); PROCESS_INFORMATION pi{};
        if (!CreateProcessW(tmp.path.c_str(),command.data(),nullptr,nullptr,FALSE,0,nullptr,nullptr,&si,&pi))
            throw std::runtime_error("launch");
        File process(pi.hProcess); File thread(pi.hThread);
        if (WaitForSingleObject(process.h,INFINITE)!=WAIT_OBJECT_0) throw std::runtime_error("wait");
        DWORD code=1;
        if (!GetExitCodeProcess(process.h,&code)) throw std::runtime_error("exit");
        return static_cast<int>(code);
    } catch (...) {
        std::fputs("Access denied or launch failed.\n",stderr); return 1;
    }
}
