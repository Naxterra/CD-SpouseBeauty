#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif

#include <windows.h>
#include <commctrl.h>
#include <dwmapi.h>
#include <shellapi.h>
#include <shobjidl.h>

#include <atomic>
#include <filesystem>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "pamt_patcher.h"

#pragma comment(lib, "comctl32.lib")
#pragma comment(lib, "dwmapi.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "shell32.lib")
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "gdi32.lib")
#pragma comment(lib, "advapi32.lib")

#pragma comment(linker, "/manifestdependency:\"type='win32' name='Microsoft.Windows.Common-Controls' version='6.0.0.0' processorArchitecture='*' publicKeyToken='6595b64144ccf1df' language='*'\"")

namespace fs = std::filesystem;

namespace {

constexpr const wchar_t* kAppTitle = L"Nax-SpouseBeauty v2.1.1 - Crimson Desert Installer";
constexpr const wchar_t* kWndClass = L"NaxSpouseBeautyInstallerWnd";

constexpr int IDC_EDIT_DIR = 101;
constexpr int IDC_BTN_BROWSE = 102;
constexpr int IDC_CHK_TEX = 103;
constexpr int IDC_CHK_BODY = 104;
constexpr int IDC_CHK_OUTFITS = 105;
constexpr int IDC_CHK_SKIP_CONFLICTS = 112;
constexpr int IDC_BTN_INSTALL = 106;
constexpr int IDC_BTN_UNINSTALL = 107;
constexpr int IDC_BTN_STATUS = 108;
constexpr int IDC_PROGRESS = 109;
constexpr int IDC_LOG = 110;
constexpr int IDC_STATUS_LABEL = 111;

constexpr UINT WM_APP_PROGRESS = WM_APP + 1;
constexpr UINT WM_APP_DONE = WM_APP + 2;

constexpr COLORREF kColBg = RGB(22, 24, 29);
constexpr COLORREF kColPanel = RGB(31, 35, 43);
constexpr COLORREF kColText = RGB(236, 239, 244);
constexpr COLORREF kColMuted = RGB(160, 170, 186);
constexpr COLORREF kColGold = RGB(212, 175, 55);

std::wstring utf8_to_wide(const std::string& s) {
    if (s.empty()) return L"";
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), nullptr, 0);
    std::wstring w(n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), w.data(), n);
    return w;
}

std::string wide_to_utf8(const std::wstring& w) {
    if (w.empty()) return "";
    int n = WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()), nullptr, 0, nullptr, nullptr);
    std::string s(n, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()), s.data(), n, nullptr, nullptr);
    return s;
}

void write_cli_line(const std::string& line) {
    HANDLE hOut = GetStdHandle(STD_OUTPUT_HANDLE);
    if (hOut && hOut != INVALID_HANDLE_VALUE) {
        std::string full = line + "\r\n";
        DWORD written = 0;
        WriteFile(hOut, full.data(), static_cast<DWORD>(full.size()), &written, nullptr);
    }
}

fs::path get_exe_dir() {
    wchar_t buf[MAX_PATH * 2]{};
    GetModuleFileNameW(nullptr, buf, static_cast<DWORD>(std::size(buf)));
    return fs::path(buf).parent_path();
}

fs::path find_pack_file(const fs::path& exe_dir, const wchar_t* filename) {
    std::error_code ec;
    fs::path p1 = exe_dir / L"assets" / filename;
    if (fs::is_regular_file(p1, ec)) return p1;
    fs::path p2 = exe_dir / filename;
    if (fs::is_regular_file(p2, ec)) return p2;
    return {};
}

struct PackInfo {
    fs::path path;
    uint32_t count = 0;
    bool present() const { return !path.empty() && count > 0; }
};

struct ProgressPayload {
    int percent;
    std::string message;
};

struct DonePayload {
    bool ok;
    std::string summary;
    bool refresh_status;
};

struct AppState {
    HWND hwnd = nullptr;
    HWND hEditDir = nullptr;
    HWND hBtnBrowse = nullptr;
    HWND hChkTex = nullptr;
    HWND hChkBody = nullptr;
    HWND hChkOutfits = nullptr;
    HWND hChkSkipConflicts = nullptr;
    HWND hBtnInstall = nullptr;
    HWND hBtnUninstall = nullptr;
    HWND hBtnStatus = nullptr;
    HWND hProgress = nullptr;
    HWND hLog = nullptr;
    HWND hStatusLabel = nullptr;

    HFONT hFontTitle = nullptr;
    HFONT hFontBody = nullptr;
    HFONT hFontMono = nullptr;
    HBRUSH hBrBg = nullptr;
    HBRUSH hBrPanel = nullptr;

    PackInfo packTex;
    PackInfo packBody;
    PackInfo packOutfits;

    std::atomic<bool> busy{false};
    std::thread worker;

    void append_log(const std::wstring& line) {
        if (!hLog) return;
        int len = GetWindowTextLengthW(hLog);
        SendMessageW(hLog, EM_SETSEL, len, len);
        std::wstring full = line + L"\r\n";
        SendMessageW(hLog, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>(full.c_str()));
    }

    void set_controls_enabled(bool en) {
        EnableWindow(hEditDir, en);
        EnableWindow(hBtnBrowse, en);
        EnableWindow(hChkTex, en && packTex.present());
        EnableWindow(hChkBody, en && packBody.present());
        EnableWindow(hChkOutfits, en && packOutfits.present());
        EnableWindow(hChkSkipConflicts, en);
        EnableWindow(hBtnInstall, en);
        EnableWindow(hBtnUninstall, en);
        EnableWindow(hBtnStatus, en);
    }

    std::wstring get_game_dir_text() const {
        int len = GetWindowTextLengthW(hEditDir);
        std::wstring w(len, L'\0');
        if (len > 0) GetWindowTextW(hEditDir, w.data(), len + 1);
        while (!w.empty() && (w.back() == L' ' || w.back() == L'\\' || w.back() == L'/')) w.pop_back();
        return w;
    }

    void refresh_status_now() {
        std::wstring gdir = get_game_dir_text();
        if (gdir.empty()) {
            SetWindowTextW(hStatusLabel, L"Status: Select your Crimson Desert installation folder.");
            return;
        }
        fs::path pamt = fs::path(gdir) / L"0009" / L"0.pamt";
        std::error_code ec;
        if (!fs::is_regular_file(pamt, ec)) {
            SetWindowTextW(hStatusLabel, L"Status: Invalid folder (0009\\0.pamt not found).");
            return;
        }
        try {
            auto info = nax::inspect_patch_state(fs::path(gdir) / L"0009", false);
            std::string line = "Status: ";
            if (info.status == "not_installed") {
                line += "Not Installed (Vanilla)";
            } else if (info.status == "installed") {
                line += "Installed (" + std::to_string(info.patched_count) + " assets tracked, 0.pamt untouched)";
            } else if (info.status == "stale_game_update") {
                line += "Game Updated - Click Install to re-apply cleanly";
            } else if (info.status == "reverted_vanilla") {
                line += "Reverted to Vanilla - Click Install to re-apply";
            } else {
                line += info.status + " (" + info.reason + ")";
            }
            SetWindowTextW(hStatusLabel, utf8_to_wide(line).c_str());
        } catch (const std::exception& ex) {
            SetWindowTextW(hStatusLabel, utf8_to_wide(std::string("Status: Error - ") + ex.what()).c_str());
        }
    }

    void start_worker(std::function<void()> fn) {
        if (busy.exchange(true)) return;
        if (worker.joinable()) worker.join();
        set_controls_enabled(false);
        SendMessageW(hProgress, PBM_SETPOS, 0, 0);
        worker = std::thread([fn = std::move(fn)]() {
            fn();
        });
    }
};

std::wstring browse_for_folder(HWND owner, const std::wstring& initial_dir) {
    std::wstring result;
    IFileOpenDialog* pDlg = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_ALL, IID_PPV_ARGS(&pDlg)))) {
        DWORD opts = 0;
        pDlg->GetOptions(&opts);
        pDlg->SetOptions(opts | FOS_PICKFOLDERS | FOS_PATHMUSTEXIST);
        pDlg->SetTitle(L"Select Crimson Desert Installation Folder");
        if (!initial_dir.empty()) {
            IShellItem* pInit = nullptr;
            if (SUCCEEDED(SHCreateItemFromParsingName(initial_dir.c_str(), nullptr, IID_PPV_ARGS(&pInit)))) {
                pDlg->SetFolder(pInit);
                pInit->Release();
            }
        }
        if (SUCCEEDED(pDlg->Show(owner))) {
            IShellItem* pItem = nullptr;
            if (SUCCEEDED(pDlg->GetResult(&pItem))) {
                PWSTR pszPath = nullptr;
                if (SUCCEEDED(pItem->GetDisplayName(SIGDN_FILESYSPATH, &pszPath))) {
                    result = pszPath;
                    CoTaskMemFree(pszPath);
                }
                pItem->Release();
            }
        }
        pDlg->Release();
    }
    return result;
}

int scale_dpi(int px, UINT dpi) {
    return MulDiv(px, static_cast<int>(dpi), 96);
}

inline HMENU ctrl_id(int id) { return reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)); }

LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    auto* app = reinterpret_cast<AppState*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    switch (msg) {
        case WM_NCCREATE: {
            auto* cs = reinterpret_cast<CREATESTRUCTW*>(lp);
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(cs->lpCreateParams));
            return TRUE;
        }
        case WM_CREATE: {
            app = reinterpret_cast<AppState*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
            app->hwnd = hwnd;

            BOOL dark = TRUE;
            DwmSetWindowAttribute(hwnd, 20 /* DWMWA_USE_IMMERSIVE_DARK_MODE */, &dark, sizeof(dark));

            UINT dpi = GetDpiForWindow(hwnd);
            auto S = [dpi](int v) { return scale_dpi(v, dpi); };

            app->hBrBg = CreateSolidBrush(kColBg);
            app->hBrPanel = CreateSolidBrush(kColPanel);
            app->hFontTitle = CreateFontW(S(22), 0, 0, 0, FW_SEMIBOLD, FALSE, FALSE, FALSE,
                                          DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                                          CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Segoe UI");
            app->hFontBody = CreateFontW(S(15), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
                                         DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                                         CLEARTYPE_QUALITY, DEFAULT_PITCH, L"Segoe UI");
            app->hFontMono = CreateFontW(S(14), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
                                         DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                                         CLEARTYPE_QUALITY, FIXED_PITCH, L"Consolas");

            fs::path exe_dir = get_exe_dir();
            app->packTex.path = find_pack_file(exe_dir, L"textures_pack.naxp");
            app->packTex.count = app->packTex.path.empty() ? 0 : nax::peek_naxp_count(app->packTex.path);
            app->packBody.path = find_pack_file(exe_dir, L"body_pack.naxp");
            app->packBody.count = app->packBody.path.empty() ? 0 : nax::peek_naxp_count(app->packBody.path);
            app->packOutfits.path = find_pack_file(exe_dir, L"outfits_pack.naxp");
            app->packOutfits.count = app->packOutfits.path.empty() ? 0 : nax::peek_naxp_count(app->packOutfits.path);

            int pad = S(18);
            int w = S(620);
            int y = pad;

            HWND hTitle = CreateWindowW(L"STATIC", L"Nax-SpouseBeauty v2.1.1", WS_CHILD | WS_VISIBLE,
                                        pad, y, w, S(28), hwnd, nullptr, nullptr, nullptr);
            SendMessageW(hTitle, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontTitle), TRUE);
            y += S(30);

            HWND hSub = CreateWindowW(
                L"STATIC",
                L"Photorealistic 4K Face & Body Textures, Hourglass Proportions, and Custom 3D Witch & Heroine Outfits",
                WS_CHILD | WS_VISIBLE, pad, y, w, S(20), hwnd, nullptr, nullptr, nullptr);
            SendMessageW(hSub, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            y += S(30);

            HWND hDirLbl = CreateWindowW(L"STATIC", L"Crimson Desert Game Folder:", WS_CHILD | WS_VISIBLE,
                                         pad, y, w, S(20), hwnd, nullptr, nullptr, nullptr);
            SendMessageW(hDirLbl, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            y += S(22);

            app->hEditDir = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
                                            WS_CHILD | WS_VISIBLE | ES_AUTOHSCROLL,
                                            pad, y, w - S(104), S(28), hwnd,
                                            ctrl_id(IDC_EDIT_DIR), nullptr, nullptr);
            SendMessageW(app->hEditDir, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);

            app->hBtnBrowse = CreateWindowW(L"BUTTON", L"Browse...", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON,
                                            pad + w - S(96), y, S(96), S(28), hwnd,
                                            ctrl_id(IDC_BTN_BROWSE), nullptr, nullptr);
            SendMessageW(app->hBtnBrowse, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            y += S(38);

            app->hStatusLabel = CreateWindowW(L"STATIC", L"Status: Checking...", WS_CHILD | WS_VISIBLE,
                                              pad, y, w, S(22), hwnd,
                                              ctrl_id(IDC_STATUS_LABEL), nullptr, nullptr);
            SendMessageW(app->hStatusLabel, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            y += S(30);

            HWND hCompLbl = CreateWindowW(L"STATIC", L"Select Components to Install:", WS_CHILD | WS_VISIBLE,
                                          pad, y, w, S(20), hwnd, nullptr, nullptr, nullptr);
            SendMessageW(hCompLbl, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            y += S(24);

            auto make_chk_label = [](const wchar_t* base, const PackInfo& pi) {
                if (pi.present()) {
                    return std::wstring(base) + L" (" + std::to_wstring(pi.count) + L" assets)";
                }
                return std::wstring(base) + L" [pack file not found]";
            };

            app->hChkTex = CreateWindowW(
                L"BUTTON", make_chk_label(L"4K Photorealistic Face & Body Textures", app->packTex).c_str(),
                WS_CHILD | WS_VISIBLE | BS_AUTOCHECKBOX, pad + S(8), y, w - S(16), S(24), hwnd,
                ctrl_id(IDC_CHK_TEX), nullptr, nullptr);
            SendMessageW(app->hChkTex, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            SendMessageW(app->hChkTex, BM_SETCHECK, app->packTex.present() ? BST_CHECKED : BST_UNCHECKED, 0);
            EnableWindow(app->hChkTex, app->packTex.present());
            y += S(26);

            app->hChkBody = CreateWindowW(
                L"BUTTON", make_chk_label(L"Hourglass Body Proportions (.pabc)", app->packBody).c_str(),
                WS_CHILD | WS_VISIBLE | BS_AUTOCHECKBOX, pad + S(8), y, w - S(16), S(24), hwnd,
                ctrl_id(IDC_CHK_BODY), nullptr, nullptr);
            SendMessageW(app->hChkBody, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            SendMessageW(app->hChkBody, BM_SETCHECK, app->packBody.present() ? BST_CHECKED : BST_UNCHECKED, 0);
            EnableWindow(app->hChkBody, app->packBody.present());
            y += S(26);

            app->hChkOutfits = CreateWindowW(
                L"BUTTON",
                make_chk_label(L"Custom 3D Witch & Heroine Outfits + Stiletto Boots", app->packOutfits).c_str(),
                WS_CHILD | WS_VISIBLE | BS_AUTOCHECKBOX, pad + S(8), y, w - S(16), S(24), hwnd,
                ctrl_id(IDC_CHK_OUTFITS), nullptr, nullptr);
            SendMessageW(app->hChkOutfits, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            SendMessageW(app->hChkOutfits, BM_SETCHECK, app->packOutfits.present() ? BST_CHECKED : BST_UNCHECKED, 0);
            EnableWindow(app->hChkOutfits, app->packOutfits.present());
            y += S(28);

            app->hChkSkipConflicts = CreateWindowW(
                L"BUTTON",
                L"Skip individual files modified by other mods (recommended for mod compatibility)",
                WS_CHILD | WS_VISIBLE | BS_AUTOCHECKBOX, pad + S(8), y, w - S(16), S(24), hwnd,
                ctrl_id(IDC_CHK_SKIP_CONFLICTS), nullptr, nullptr);
            SendMessageW(app->hChkSkipConflicts, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            SendMessageW(app->hChkSkipConflicts, BM_SETCHECK, BST_CHECKED, 0);
            y += S(34);

            int btnW = S(196);
            int btnGap = S(16);
            app->hBtnInstall = CreateWindowW(L"BUTTON", L"Install Selected",
                                             WS_CHILD | WS_VISIBLE | BS_DEFPUSHBUTTON,
                                             pad, y, btnW, S(36), hwnd,
                                             ctrl_id(IDC_BTN_INSTALL), nullptr, nullptr);
            SendMessageW(app->hBtnInstall, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);

            app->hBtnUninstall = CreateWindowW(L"BUTTON", L"Uninstall (Restore Vanilla)",
                                               WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON,
                                               pad + btnW + btnGap, y, btnW, S(36), hwnd,
                                               ctrl_id(IDC_BTN_UNINSTALL), nullptr, nullptr);
            SendMessageW(app->hBtnUninstall, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);

            app->hBtnStatus = CreateWindowW(L"BUTTON", L"Refresh Status",
                                            WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON,
                                            pad + (btnW + btnGap) * 2, y, w - (btnW + btnGap) * 2, S(36), hwnd,
                                            ctrl_id(IDC_BTN_STATUS), nullptr, nullptr);
            SendMessageW(app->hBtnStatus, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontBody), TRUE);
            y += S(48);

            app->hProgress = CreateWindowExW(0, PROGRESS_CLASSW, nullptr, WS_CHILD | WS_VISIBLE | PBS_SMOOTH,
                                             pad, y, w, S(20), hwnd,
                                             ctrl_id(IDC_PROGRESS), nullptr, nullptr);
            SendMessageW(app->hProgress, PBM_SETRANGE, 0, MAKELPARAM(0, 100));
            y += S(30);

            app->hLog = CreateWindowExW(
                WS_EX_CLIENTEDGE, L"EDIT", L"",
                WS_CHILD | WS_VISIBLE | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL | ES_READONLY,
                pad, y, w, S(165), hwnd, ctrl_id(IDC_LOG), nullptr, nullptr);
            SendMessageW(app->hLog, WM_SETFONT, reinterpret_cast<WPARAM>(app->hFontMono), TRUE);

            std::wstring detected = nax::detect_crimson_desert_dir();
            if (!detected.empty()) {
                SetWindowTextW(app->hEditDir, detected.c_str());
                app->append_log(L"Auto-detected Crimson Desert at: " + detected);
            } else {
                app->append_log(L"Could not auto-detect Crimson Desert. Click Browse to select your game folder.");
            }
            app->append_log(L"Close Crimson Desert completely before installing or uninstalling.");
            app->refresh_status_now();
            return 0;
        }
        case WM_CTLCOLORSTATIC:
        case WM_CTLCOLORBTN: {
            HDC hdc = reinterpret_cast<HDC>(wp);
            HWND hCtrl = reinterpret_cast<HWND>(lp);
            SetBkColor(hdc, kColBg);
            if (app && hCtrl == app->hStatusLabel) {
                SetTextColor(hdc, kColGold);
            } else {
                SetTextColor(hdc, kColText);
            }
            return reinterpret_cast<LRESULT>(app ? app->hBrBg : GetStockObject(BLACK_BRUSH));
        }
        case WM_CTLCOLOREDIT: {
            HDC hdc = reinterpret_cast<HDC>(wp);
            SetBkColor(hdc, kColPanel);
            SetTextColor(hdc, kColText);
            return reinterpret_cast<LRESULT>(app ? app->hBrPanel : GetStockObject(BLACK_BRUSH));
        }
        case WM_ERASEBKGND: {
            if (app && app->hBrBg) {
                RECT rc;
                GetClientRect(hwnd, &rc);
                FillRect(reinterpret_cast<HDC>(wp), &rc, app->hBrBg);
                return 1;
            }
            break;
        }
        case WM_COMMAND: {
            if (!app) break;
            int id = LOWORD(wp);
            if (id == IDC_BTN_BROWSE) {
                std::wstring chosen = browse_for_folder(hwnd, app->get_game_dir_text());
                if (!chosen.empty()) {
                    SetWindowTextW(app->hEditDir, chosen.c_str());
                    app->append_log(L"Selected game folder: " + chosen);
                    app->refresh_status_now();
                }
            } else if (id == IDC_BTN_STATUS) {
                app->refresh_status_now();
                app->append_log(L"Refreshed installation status.");
            } else if (id == IDC_BTN_INSTALL) {
                std::wstring gdir = app->get_game_dir_text();
                std::vector<fs::path> packs;
                if (SendMessageW(app->hChkTex, BM_GETCHECK, 0, 0) == BST_CHECKED && app->packTex.present()) {
                    packs.push_back(app->packTex.path);
                }
                if (SendMessageW(app->hChkBody, BM_GETCHECK, 0, 0) == BST_CHECKED && app->packBody.present()) {
                    packs.push_back(app->packBody.path);
                }
                if (SendMessageW(app->hChkOutfits, BM_GETCHECK, 0, 0) == BST_CHECKED && app->packOutfits.present()) {
                    packs.push_back(app->packOutfits.path);
                }
                if (gdir.empty()) {
                    MessageBoxW(hwnd, L"Please select your Crimson Desert installation folder first.", kAppTitle, MB_ICONWARNING);
                    break;
                }
                if (packs.empty()) {
                    MessageBoxW(hwnd, L"Please check at least one component to install.", kAppTitle, MB_ICONWARNING);
                    break;
                }
                bool skip_conflicts = (SendMessageW(app->hChkSkipConflicts, BM_GETCHECK, 0, 0) == BST_CHECKED);
                app->append_log(L"Starting installation...");
                app->start_worker([app, gdir, packs, skip_conflicts]() {
                    try {
                        auto res = nax::install_packs(
                            fs::path(gdir), packs,
                            [app](int pct, const std::string& m) {
                                auto* pl = new ProgressPayload{pct, m};
                                PostMessageW(app->hwnd, WM_APP_PROGRESS, 0, reinterpret_cast<LPARAM>(pl));
                            },
                            skip_conflicts);
                        std::string msg =
                            "Installation complete! " + std::to_string(res.installed) +
                            " assets installed safely (0.pamt untouched).";
                        if (res.skipped_conflicts > 0) {
                            msg += " Skipped " + std::to_string(res.skipped_conflicts) +
                                   " file(s) already modified by another mod.";
                        }
                        msg += " You can now launch Crimson Desert.";
                        auto* dl = new DonePayload{true, msg, true};
                        PostMessageW(app->hwnd, WM_APP_DONE, 0, reinterpret_cast<LPARAM>(dl));
                    } catch (const std::exception& ex) {
                        auto* dl = new DonePayload{false, std::string("Install failed: ") + ex.what(), true};
                        PostMessageW(app->hwnd, WM_APP_DONE, 0, reinterpret_cast<LPARAM>(dl));
                    }
                });
            } else if (id == IDC_BTN_UNINSTALL) {
                std::wstring gdir = app->get_game_dir_text();
                if (gdir.empty()) {
                    MessageBoxW(hwnd, L"Please select your Crimson Desert installation folder first.", kAppTitle, MB_ICONWARNING);
                    break;
                }
                app->append_log(L"Starting uninstall (restoring exact vanilla bytes)...");
                app->start_worker([app, gdir]() {
                    try {
                        bool restored = nax::uninstall_all(fs::path(gdir), [app](int pct, const std::string& m) {
                            auto* pl = new ProgressPayload{pct, m};
                            PostMessageW(app->hwnd, WM_APP_PROGRESS, 0, reinterpret_cast<LPARAM>(pl));
                        });
                        std::string msg = restored
                                              ? "Uninstall complete! Exact byte-for-byte vanilla files have been restored."
                                              : "Nothing to restore (game files are already vanilla).";
                        auto* dl = new DonePayload{true, msg, true};
                        PostMessageW(app->hwnd, WM_APP_DONE, 0, reinterpret_cast<LPARAM>(dl));
                    } catch (const std::exception& ex) {
                        auto* dl = new DonePayload{false, std::string("Uninstall failed: ") + ex.what(), true};
                        PostMessageW(app->hwnd, WM_APP_DONE, 0, reinterpret_cast<LPARAM>(dl));
                    }
                });
            }
            return 0;
        }
        case WM_APP_PROGRESS: {
            std::unique_ptr<ProgressPayload> pl(reinterpret_cast<ProgressPayload*>(lp));
            if (app && pl) {
                SendMessageW(app->hProgress, PBM_SETPOS, static_cast<WPARAM>(pl->percent), 0);
                app->append_log(utf8_to_wide(pl->message));
            }
            return 0;
        }
        case WM_APP_DONE: {
            std::unique_ptr<DonePayload> dl(reinterpret_cast<DonePayload*>(lp));
            if (app && dl) {
                if (app->worker.joinable()) app->worker.join();
                app->busy.store(false);
                app->set_controls_enabled(true);
                app->append_log(utf8_to_wide(dl->summary));
                if (dl->refresh_status) app->refresh_status_now();
                MessageBoxW(hwnd, utf8_to_wide(dl->summary).c_str(), kAppTitle,
                            dl->ok ? MB_ICONINFORMATION : MB_ICONERROR);
            }
            return 0;
        }
        case WM_CLOSE:
            if (app && app->busy.load()) {
                MessageBoxW(hwnd, L"Please wait for the current operation to finish before closing.", kAppTitle, MB_ICONWARNING);
                return 0;
            }
            DestroyWindow(hwnd);
            return 0;
        case WM_DESTROY:
            if (app) {
                if (app->worker.joinable()) app->worker.join();
                if (app->hFontTitle) DeleteObject(app->hFontTitle);
                if (app->hFontBody) DeleteObject(app->hFontBody);
                if (app->hFontMono) DeleteObject(app->hFontMono);
                if (app->hBrBg) DeleteObject(app->hBrBg);
                if (app->hBrPanel) DeleteObject(app->hBrPanel);
            }
            PostQuitMessage(0);
            return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

int run_cli(int argc, LPWSTR* argv) {
    std::wstring game_dir;
    std::vector<fs::path> packs;
    std::wstring mode;
    bool skip_conflicts = false;

    for (int i = 1; i < argc; ++i) {
        std::wstring a = argv[i];
        if (a == L"--install") mode = L"install";
        else if (a == L"--uninstall") mode = L"uninstall";
        else if (a == L"--status") mode = L"status";
        else if (a == L"--skip-conflicts") skip_conflicts = true;
        else if (a == L"--game-dir" && i + 1 < argc) game_dir = argv[++i];
        else if (a == L"--pack" && i + 1 < argc) packs.emplace_back(argv[++i]);
    }
    if (game_dir.empty()) {
        write_cli_line("ERROR: --game-dir is required in CLI mode.");
        return 2;
    }
    try {
        if (mode == L"status") {
            auto info = nax::inspect_patch_state(fs::path(game_dir) / L"0009", true);
            write_cli_line("STATUS=" + info.status + " ACTIVE=" + std::to_string(info.active_count) +
                           " PATCHED=" + std::to_string(info.patched_count) + " REASON=" + info.reason);
            return 0;
        } else if (mode == L"install") {
            if (packs.empty()) {
                fs::path ed = get_exe_dir();
                for (const wchar_t* fn : {L"textures_pack.naxp", L"body_pack.naxp", L"outfits_pack.naxp"}) {
                    auto p = find_pack_file(ed, fn);
                    if (!p.empty()) packs.push_back(p);
                }
            }
            auto res = nax::install_packs(
                fs::path(game_dir), packs,
                [](int pct, const std::string& m) {
                    write_cli_line("[" + std::to_string(pct) + "%] " + m);
                },
                skip_conflicts);
            write_cli_line("OK_INSTALLED=" + std::to_string(res.installed) +
                           " SKIPPED=" + std::to_string(res.skipped_conflicts));
            return 0;
        } else if (mode == L"uninstall") {
            bool r = nax::uninstall_all(fs::path(game_dir), [](int pct, const std::string& m) {
                write_cli_line("[" + std::to_string(pct) + "%] " + m);
            });
            write_cli_line(std::string("OK_UNINSTALLED=") + (r ? "1" : "0"));
            return 0;
        }
        write_cli_line("ERROR: specify --install, --uninstall, or --status.");
        return 2;
    } catch (const std::exception& ex) {
        write_cli_line(std::string("ERROR: ") + ex.what());
        return 1;
    }
}

}  // namespace

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE, PWSTR, int nCmdShow) {
    int argc = 0;
    LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argc > 1) {
        int rc = run_cli(argc, argv);
        LocalFree(argv);
        return rc;
    }
    if (argv) LocalFree(argv);

    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    INITCOMMONCONTROLSEX icc{sizeof(icc), ICC_PROGRESS_CLASS};
    InitCommonControlsEx(&icc);

    WNDCLASSEXW wc{sizeof(wc)};
    wc.lpfnWndProc = wnd_proc;
    wc.hInstance = hInst;
    wc.lpszClassName = kWndClass;
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hIcon = LoadIconW(nullptr, IDI_APPLICATION);
    RegisterClassExW(&wc);

    AppState app;
    UINT dpi = GetDpiForSystem();
    RECT rc{0, 0, scale_dpi(656, dpi), scale_dpi(570, dpi)};
    DWORD style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;
    AdjustWindowRectExForDpi(&rc, style, FALSE, 0, dpi);

    HWND hwnd = CreateWindowExW(
        0, kWndClass, kAppTitle, style,
        CW_USEDEFAULT, CW_USEDEFAULT, rc.right - rc.left, rc.bottom - rc.top,
        nullptr, nullptr, hInst, &app);
    if (!hwnd) {
        CoUninitialize();
        return 1;
    }

    ShowWindow(hwnd, nCmdShow);
    UpdateWindow(hwnd);

    MSG msg;
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    CoUninitialize();
    return 0;
}
