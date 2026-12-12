// NBSS67 native helper: hardware probe + Windows Job Object process supervision.
// Build (MinGW-w64):
//   g++ -O2 -std=c++17 -static -s -municode nbss_helper.cpp -o nbss-helper.exe -ladvapi32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <tlhelp32.h>

#include <cstdio>
#include <string>
#include <vector>
#include <iostream>
#include <sstream>

namespace {

std::string WideToUtf8(const std::wstring& value) {
    if (value.empty()) return {};
    int size = WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()),
                                   nullptr, 0, nullptr, nullptr);
    if (size <= 0) return {};
    std::string out(static_cast<size_t>(size), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()),
                        out.data(), size, nullptr, nullptr);
    return out;
}

std::wstring Utf8ToWide(const std::string& value) {
    if (value.empty()) return {};
    int size = MultiByteToWideChar(CP_UTF8, 0, value.data(), static_cast<int>(value.size()), nullptr, 0);
    if (size <= 0) return {};
    std::wstring out(static_cast<size_t>(size), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, value.data(), static_cast<int>(value.size()), out.data(), size);
    return out;
}

std::string JsonEscape(const std::string& value) {
    std::string out;
    out.reserve(value.size() + 16);
    for (unsigned char ch : value) {
        switch (ch) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (ch < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", ch);
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(ch));
                }
        }
    }
    return out;
}

std::wstring QuoteCommandLineArg(const std::wstring& arg) {
    if (arg.empty()) return L"\"\"";
    if (arg.find_first_of(L" \t\n\v\"") == std::wstring::npos) return arg;
    std::wstring out = L"\"";
    size_t backslashes = 0;
    for (wchar_t ch : arg) {
        if (ch == L'\\') {
            ++backslashes;
        } else if (ch == L'"') {
            out.append(backslashes * 2 + 1, L'\\');
            out.push_back(L'"');
            backslashes = 0;
        } else {
            out.append(backslashes, L'\\');
            backslashes = 0;
            out.push_back(ch);
        }
    }
    out.append(backslashes * 2, L'\\');
    out.push_back(L'"');
    return out;
}

std::wstring BuildCommandLine(const std::vector<std::wstring>& args) {
    std::wstring cmd;
    for (size_t i = 0; i < args.size(); ++i) {
        if (i) cmd.push_back(L' ');
        cmd += QuoteCommandLineArg(args[i]);
    }
    return cmd;
}

std::string ReadRegistryString(HKEY root, const wchar_t* subkey, const wchar_t* name) {
    wchar_t buffer[1024] = {};
    DWORD size = sizeof(buffer);
    DWORD type = 0;
    LONG rc = RegGetValueW(root, subkey, name, RRF_RT_REG_SZ, &type, buffer, &size);
    if (rc != ERROR_SUCCESS) return {};
    return WideToUtf8(buffer);
}

std::string OsDescription() {
    std::wstring product = Utf8ToWide(ReadRegistryString(
        HKEY_LOCAL_MACHINE, L"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", L"ProductName"));
    std::string display = ReadRegistryString(
        HKEY_LOCAL_MACHINE, L"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", L"DisplayVersion");
    std::string build = ReadRegistryString(
        HKEY_LOCAL_MACHINE, L"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion", L"CurrentBuildNumber");
    std::string result = WideToUtf8(product);
    if (!display.empty()) result += " " + display;
    if (!build.empty()) result += " (build " + build + ")";
    if (result.empty()) result = "Windows";
    return result;
}

std::string ArchName() {
    SYSTEM_INFO info{};
    GetNativeSystemInfo(&info);
    switch (info.wProcessorArchitecture) {
        case PROCESSOR_ARCHITECTURE_AMD64: return "x64";
        case PROCESSOR_ARCHITECTURE_ARM64: return "arm64";
        case PROCESSOR_ARCHITECTURE_INTEL: return "x86";
        case PROCESSOR_ARCHITECTURE_ARM: return "arm";
        default: return "unknown";
    }
}

int Probe(const std::wstring& path) {
    std::string cpu = ReadRegistryString(HKEY_LOCAL_MACHINE,
                                         L"HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0",
                                         L"ProcessorNameString");
    if (cpu.empty()) cpu = "Unknown CPU";

    MEMORYSTATUSEX mem{};
    mem.dwLength = sizeof(mem);
    GlobalMemoryStatusEx(&mem);

    ULARGE_INTEGER freeBytes{};
    ULARGE_INTEGER totalBytes{};
    std::wstring diskPath = path.empty() ? L"C:\\" : path;
    GetDiskFreeSpaceExW(diskPath.c_str(), &freeBytes, &totalBytes, nullptr);

    SYSTEM_INFO sys{};
    GetNativeSystemInfo(&sys);

    std::ostringstream json;
    json << "{"
         << "\"ok\":true,"
         << "\"os\":\"" << JsonEscape(OsDescription()) << "\","
         << "\"arch\":\"" << ArchName() << "\","
         << "\"cpu\":\"" << JsonEscape(cpu) << "\","
         << "\"cores\":" << sys.dwNumberOfProcessors << ","
         << "\"memoryTotalMB\":" << (mem.ullTotalPhys / (1024ULL * 1024ULL)) << ","
         << "\"memoryAvailMB\":" << (mem.ullAvailPhys / (1024ULL * 1024ULL)) << ","
         << "\"diskFreeBytes\":" << freeBytes.QuadPart << ","
         << "\"diskTotalBytes\":" << totalBytes.QuadPart
         << "}";
    std::string text = json.str();
    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD written = 0;
    WriteFile(out, text.data(), static_cast<DWORD>(text.size()), &written, nullptr);
    return 0;
}

int RunSupervised(const std::vector<std::wstring>& args, const std::wstring& cwd) {
    if (args.empty()) {
        std::cerr << "nbss-helper: run requires a command" << std::endl;
        return 2;
    }

    HANDLE job = CreateJobObjectW(nullptr, nullptr);
    if (!job) {
        std::cerr << "nbss-helper: CreateJobObject failed: " << GetLastError() << std::endl;
        return 3;
    }
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        std::cerr << "nbss-helper: SetInformationJobObject failed: " << GetLastError() << std::endl;
        CloseHandle(job);
        return 4;
    }

    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE readPipe = nullptr;
    HANDLE writePipe = nullptr;
    if (!CreatePipe(&readPipe, &writePipe, &sa, 0)) {
        std::cerr << "nbss-helper: CreatePipe failed: " << GetLastError() << std::endl;
        CloseHandle(job);
        return 5;
    }
    SetHandleInformation(readPipe, HANDLE_FLAG_INHERIT, 0);

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW;
    si.wShowWindow = SW_HIDE;
    si.hStdInput = nullptr;
    si.hStdOutput = writePipe;
    si.hStdError = writePipe;

    PROCESS_INFORMATION pi{};
    std::wstring cmdline = BuildCommandLine(args);
    std::vector<wchar_t> mutableCmd(cmdline.begin(), cmdline.end());
    mutableCmd.push_back(L'\0');
    const wchar_t* cwdPtr = cwd.empty() ? nullptr : cwd.c_str();
    BOOL created = CreateProcessW(
        nullptr,
        mutableCmd.data(),
        nullptr,
        nullptr,
        TRUE,
        CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
        nullptr,
        cwdPtr,
        &si,
        &pi);
    if (!created) {
        DWORD err = GetLastError();
        std::cerr << "nbss-helper: CreateProcess failed: " << err << std::endl;
        CloseHandle(readPipe);
        CloseHandle(writePipe);
        CloseHandle(job);
        return 6;
    }
    CloseHandle(writePipe);

    if (!AssignProcessToJobObject(job, pi.hProcess)) {
        std::cerr << "nbss-helper: AssignProcessToJobObject failed: " << GetLastError() << std::endl;
        TerminateProcess(pi.hProcess, 7);
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        CloseHandle(readPipe);
        CloseHandle(job);
        return 7;
    }

    ResumeThread(pi.hThread);
    CloseHandle(pi.hThread);

    HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    char buffer[8192];
    DWORD bytesRead = 0;
    while (ReadFile(readPipe, buffer, sizeof(buffer), &bytesRead, nullptr) && bytesRead > 0) {
        DWORD written = 0;
        if (!WriteFile(out, buffer, bytesRead, &written, nullptr)) break;
    }

    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD exitCode = 0;
    GetExitCodeProcess(pi.hProcess, &exitCode);
    CloseHandle(pi.hProcess);
    CloseHandle(readPipe);
    CloseHandle(job);
    return static_cast<int>(exitCode);
}

void PrintUsage() {
    std::cout << "nbss-helper probe [--path DIR]\n"
              << "nbss-helper run [--cwd DIR] [--log FILE] -- COMMAND [ARGS...]\n";
}

}  // namespace

int wmain(int argc, wchar_t** argv) {
    if (argc < 2) {
        PrintUsage();
        return 2;
    }
    std::wstring mode = argv[1];
    if (mode == L"probe") {
        std::wstring path;
        for (int i = 2; i < argc; ++i) {
            std::wstring arg = argv[i];
            if (arg == L"--path" && i + 1 < argc) {
                path = argv[++i];
            }
        }
        return Probe(path);
    }
    if (mode == L"run") {
        std::wstring cwd;
        std::wstring logPath;
        size_t start = 2;
        for (size_t i = 2; i < static_cast<size_t>(argc); ++i) {
            std::wstring arg = argv[i];
            if (arg == L"--") {
                start = i + 1;
                break;
            }
            if (arg == L"--cwd" && i + 1 < static_cast<size_t>(argc)) {
                cwd = argv[++i];
            } else if (arg == L"--log" && i + 1 < static_cast<size_t>(argc)) {
                logPath = argv[++i];
            } else {
                start = i;
                break;
            }
        }
        if (start >= static_cast<size_t>(argc)) {
            PrintUsage();
            return 2;
        }
        std::vector<std::wstring> command;
        for (int i = static_cast<int>(start); i < argc; ++i) {
            command.emplace_back(argv[i]);
        }
        return RunSupervised(command, cwd);
    }
    PrintUsage();
    return 2;
}
