[English](INSTALL.md) | 繁體中文

# 安裝到客戶的電腦

這一頁說明 SayGuard 在 Windows 11 上的安裝前檢查、重裝與解除安裝、服務測試，以及 UGen300 驅動程式和 HailoRT 的安裝方式。

## 安裝畫面，一步一步

下面的截圖錄自一台還沒裝過 SayGuard 的 Windows 11 筆電，從隨身碟開始裝，整個過程大約 3 分鐘。錄影時那台電腦沒有接 UGen300，所以第 2 步的提醒寫著「No UGen300 was found」。

1. **準備兩個檔案**：SayGuard 安裝檔，和從 ASUS 官網下載的 UGen300 驅動程式（zip 檔，不用解壓縮）。放在隨身碟或電腦裡都可以。

   ![隨身碟裡的驅動程式 zip 和 SayGuard 安裝檔](img/install/install_01_usb.png)

2. **執行 `SayGuard_Setup_<版本>.exe`。** 一開始會先提醒：UGen300 要用 USB-C 線直接插在電腦本身的孔，不要經過集線器。還沒接 UGen300 也可以先裝，之後再插。

   ![安裝前的提醒](img/install/install_02_before.png)

3. **同意授權條款、選安裝位置**，照預設按 Next。

4. **選 UGen300 的驅動程式。** 還沒下載的話，按「Open the ASUS download page」到 ASUS 官網，在 Driver 底下下載 Windows 11 的版本；再按「Browse...」選剛下載的 zip。安裝檔會核對檔案是不是正確的版本。

   ![選擇從 ASUS 下載的驅動程式](img/install/install_03_driver.png)

5. **先看一下提醒**：等一下 Windows 會問你要不要信任 Hailo（UGen300 晶片的製造商）。

   ![Windows 等一下會問你一個問題](img/install/install_04_windows_will_ask.png)

6. **勾「永遠信任來自 Hailo Technologies LTD 的軟體」，按「安裝」。** 這個視窗有時會跑到安裝畫面後面，找不到就看一下工作列。按「不要安裝」的話晶片不能用，但之後可以重跑安裝檔。

   ![Windows 安全性：信任 Hailo 並安裝](img/install/install_05_trust_hailo.png)

7. **等進度條跑完。**

   ![正在安裝 UGen300 的驅動程式](img/install/install_06_progress.png)

8. **設定 PIN。** 裝好後瀏覽器會自動打開 SayGuard（桌面也會多一個「SayGuard Dashboard」捷徑），第一次會跳出設定精靈。先設一組 6 到 12 位數的管理員 PIN，之後改規則、加攝影機都要用它登入；接著照精靈加入攝影機、選安全模式、設規則和警報音。

   ![設定精靈第一步：設定管理員 PIN](img/install/install_07_wizard_pin.png)

每一步背後在做什麼、驅動程式怎麼核對，見下面各節。

## 安裝前檢查

安裝程式一開始就會執行 `installer/precheck.ps1`，這時還沒安裝任何程式，也不需要 Python。

- 電腦必須執行 64 位元 Windows 11，系統磁碟也要有至少 18 GB 可用空間。任一條件不符，安裝程式就會說明原因並停止。空間按警報快照每天約 0.9 GB、保留 14 天估算，另加程式和模型所需空間。保留天數見 `configs/product.yaml` 的 `retention_days`。
- **只會警告**的情況包括記憶體少於 8 GB、已安裝其他版本的 HailoRT、找不到 UGen300，或晶片仍在 Loader 模式。安裝程式一律會提醒你把 UGen300 直接接到電腦本身的 USB-C 埠。請自行確認中間沒有接集線器，程式無法偵測這項接法，也不會把它列為通過。
- 用 `/VERYSILENT` 安裝時，遇到必須停止的情況會以結束碼 1 離開。加上 `/LOG` 就能在紀錄檔看到原因。也可以手動執行 `powershell -NoProfile -ExecutionPolicy Bypass -File installer\precheck.ps1`。

## 重裝、升級和解除安裝

- **重裝或升級**時，直接用相同 `AppId` 的安裝檔覆蓋安裝。它會先停止服務，更換程式檔後再啟動服務。`%ProgramData%\SayGuard` 裡的攝影機設定（`local.yaml`）、規則、警報、快照、PIN 和登入工作階段都會保留。目前只測過用 0.1.0 重裝 0.1.0，跨版本升級還沒測過。
- **解除安裝**可從 Windows 的 Settings > Apps 或「開始」功能表的捷徑執行。解除安裝程式會停止並移除服務，清除防火牆規則、程式資料夾、捷徑，以及安裝程式新增的 `OLLAMA_HOST`。接著會詢問是否刪除 `%ProgramData%\SayGuard`，**預設選 Yes（刪除）**，因為裡面有拍到人的警報快照，也有含加密密碼的攝影機設定。要保留請選 No。靜默解除安裝（`/VERYSILENT`）也會刪除資料，要保留請加 `/KEEPDATA`。
- 其他程式可能還會用到 ASUS UGen300 驅動程式和 HailoRT，因此解除安裝 SayGuard 會保留兩者，以及 `%ProgramData%\SayGuard-HailoRT` 裡的 MSI 複本。若也要移除驅動，先到 Settings > Apps 解除安裝 HailoRT，再從系統管理員命令提示字元執行 `pnputil /enum-drivers`。若還有原始名稱為 `hailokm_usb.inf` 的 UGen300 驅動，將 `pnputil /delete-driver oemNN.inf /uninstall` 裡的 `oemNN.inf` 換成該項的發佈名稱再執行。

## 測試 Windows 服務（C3，#54）

在已安裝 SayGuard 的電腦上接好 UGen300，並讓設定裡至少一路 RTSP 攝影機持續送影像（可以用筆電 1 的模擬攝影機）。確認晶片沒被其他程式占用。從專案根目錄開系統管理員 PowerShell，執行下列指令（`C:\temp` 須已存在）。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File installer\test_service.ps1 -Log C:\temp\c3.txt
```

腳本會啟動服務，需要時先註冊，再逐項印出 `PASS`、`FAIL` 或 `SKIP`。檢查項目包括服務能回應 `/api/state`、以 Windows 本機系統身分在 Session 0 執行、`detector_state.code` 為 `ok`、至少一路攝影機上線，以及 `%ProgramData%\SayGuard\state-product\events.db` 存在且有內容。接著腳本會停止服務，用 `hailortcli scan` 確認其他程式找得到晶片。

腳本會移除這次才註冊的服務。原本就有的服務會留在停止狀態，測完用 `Start-Service sayguard` 恢復。**已安裝 SayGuard 的筆電請勿加 `-Remove`**，這個選項連原有服務也會刪除。加 `-DryRun` 只會列出測試步驟。如果 SayGuard 無法以服務身分運作，#54 的備案是讓展示筆電自動登入，再由工作排程器在登入時啟動 SayGuard。

## UGen300 驅動程式和 HailoRT

驅動程式不是我們能重新散布的東西，所以 SayGuard 安裝檔裡不放它。由老闆從 ASUS 下載，我們在安裝前核對它就是我們測過的那個檔案。

### 下載的檔案

在 [ASUS UGen300 支援頁](https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download?model2Name=UGen300-USB-8G)選 Windows 11 64-bit 的「Driver Package」，版本 5.3.2，頁面上的日期是 2026/05/18（2026-11-16 查）：

| 檔案 | 大小（位元組） | SHA-256 |
| --- | --- | --- |
| `UGen300_USB_5.3.2_driver_Windows_amd64.zip` | 159,439,462 | `19A7DF7F74307F97D07DABA54F71D1C84AFC7C0B4DE5AB77B1357F666C80A64B` |
| `HailoRT_5.3.2_windows_installer.msi`（zip 裡只有這個檔案） | 161,652,736 | `88D503616C70497E0B72F58483D7199F84F82E661B721F7979C74024E1D9D43F` |

zip 的 SHA-256 和 ASUS 頁面上寫的一樣。MSI 有 Hailo Technologies LTD 的有效 Authenticode 簽章。MSI 裡面有：

- `driver\hailo10h_usb\hailokm_usb.inf`：UGen300 的 USB 驅動程式。**只有 Hailo Technologies LTD 的簽章**，所以 Windows 會問要不要信任 Hailo。
- `driver\hailo10h\hailokm.inf`：PCIe 驅動程式，簽章是微軟的 Windows Hardware Compatibility Publisher，不會跳提示。

### 安裝

在桌面開 64 位元的系統管理員 PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File installer\driver\install_driver.ps1 -Path <ASUS 的 zip 或 MSI>
```

安裝程式的驅動步驟會呼叫 `install_driver.ps1`。手動執行同一支腳本時，步驟也相同。

1. 核對 SHA-256 和簽章；
2. HailoRT 5.3.2 和 USB 驅動 5.3.2.0 已經裝好就停下；裝的是別的 HailoRT 版本就不動它。這個檢查只看解除安裝項目和驅動程式存放區，不看服務有沒有在跑。Windows 不信任 Hailo 時仍回 0，但會印一行說明下次裝 Hailo 的驅動還會再問；
3. 在自己的暫存資料夾解開 MSI；Windows 還不信任 Hailo 時：先移除驅動程式存放區裡已有的 USB 驅動套件（這樣 Windows 才真的會問），加入 USB 驅動，讓 Windows 問一次，並確認 Windows 現在信任 Hailo。這一步成功之前，`C:\ProgramData` 裡什麼都不會寫。這一步失敗、而且之前就有裝 USB 驅動套件時，訊息會說它被移除了；之後再跑一次成功就會回來。「永遠信任」沒打勾就按「安裝」時：執行前就有 USB 驅動的電腦，套件會留著；本來沒有的，會再拿掉；兩種都回結束碼 3。已裝 HailoRT、但不信任 Hailo 的電腦上加 `-Force`（或 USB 驅動不見、版本不同）時也一樣：可用的 USB 驅動會在提示之前先移除，所以拒絕後電腦會沒有 USB 驅動；
4. 把 MSI 複製一份到 `C:\ProgramData\SayGuard-HailoRT\`：Windows Installer 會記住 MSI 是從哪裡裝的，之後修復 HailoRT 時還要用到，所以這份要留著。不放在 `C:\ProgramData\SayGuard\`，因為那是 SayGuard 的資料資料夾（`SAYGUARD_WORK`，見 [INTERFACES.md](INTERFACES.md)），解除安裝 SayGuard 時預設會刪除，也可以選擇保留。`SayGuard-HailoRT` 裡的 MSI 複本會留給 HailoRT 使用。這個資料夾的處理方式和資料資料夾一樣，只差 Users 能讀（裡面只有公開的 MSI）：已經存在、而且它或裡面的東西的擁有者不是 Administrators／SYSTEM、可以被他們以外的人改、是連結，或讀不到時，改名成 `SayGuard-HailoRT.untrusted-<時間>`；用「已存在就失敗」的方式建新的，設成只有 Administrators 和 SYSTEM 能改（Users 能讀），再確認是空的。解除安裝 HailoRT 不會刪掉這個資料夾；
5. 再把另外加的驅動套件移除，用靜默模式裝 MSI 的全部元件。每次跑 msiexec 之前都再核對一次 MSI 的 SHA-256（第 3 步的解開；這一步則在移除驅動之前核對）。移除之後任何一步失敗、而且執行前就有 USB 驅動時，腳本會從這個 MSI 加入 5.3.2 的 USB 驅動套件（不一定是被移除的那個版本）；本來沒有的電腦不會加。第 5 步失敗後，Hailo 仍然受信任，`SayGuard-HailoRT` 裡的 MSI 也留著；執行前沒有 USB 驅動的電腦，之後也沒有（第 3 步加的套件會為了 MSI 先移除）；
6. 檢查結果。

一次只能跑一個：第二個會以結束碼 5 結束。

加了 `-Force`，或已裝 HailoRT 5.3.2 但缺 USB 驅動時，第 5 步會在已裝好的產品上再跑一次 MSI。`ADDLOCAL=ALL` 會讓 Windows Installer 再跑一次它的 USB 驅動步驟（情境 4 的 MSI 紀錄有 `Feature: CM_C_driver_usb; Installed: Local; Request: Local; Action: Local`，`UsbDriverInstall` 也有執行）。

手動做的話是：

```powershell
msiexec /a HailoRT_5.3.2_windows_installer.msi /qn TARGETDIR=C:\hailo_unpacked
pnputil /add-driver C:\hailo_unpacked\HailoRT\driver\hailo10h_usb\hailokm_usb.inf /install
#   會跳出下面說的提示；「永遠信任」維持打勾，按「安裝」
pnputil /enum-drivers                         # 找出原始名稱是 hailokm_usb.inf 的 oemNN.inf
pnputil /delete-driver oemNN.inf /uninstall
msiexec /i HailoRT_5.3.2_windows_installer.msi /qn /norestart ADDLOCAL=ALL
```

| 結束碼 | 意思 |
| --- | --- |
| 0 | 裝好了，或本來就裝好了 |
| 1 | 用法不對：不是系統管理員、32 位元 PowerShell、用 SYSTEM 或在 session 0（服務）跑、找不到檔案。`powershell.exe` 自己啟動不了腳本時也會回 1；印出的訊息可以分辨。沒給 `-Path` 時，PowerShell 會要你輸入並一直等，只有用 `-NonInteractive` 啟動才會回 1，所以沒有視窗的呼叫方要加 `-NonInteractive` |
| 2 | 不是我們核對過的檔案（SHA-256 或簽章），或留下的 MSI 被改過 |
| 3 | Windows 不信任 Hailo：提示被拒絕、Windows 回報沒人能回答，或「永遠信任」沒打勾 |
| 4 | pnputil 因為其他原因失敗 |
| 5 | msiexec 失敗（紀錄在紀錄資料夾），或有別的安裝、或這個腳本的另一次執行正在跑 |
| 6 | msiexec 說成功，但之後找不到 HailoRT 或驅動 |
| 7 | 預期外的錯誤（會印出訊息和紀錄資料夾）；另外：`SayGuard-HailoRT` 沒辦法改名放旁邊或建立、建立時裡面冒出檔案，或 MSI（SHA-256 正確）裡沒有 USB 驅動 |
| 8 | 裝的是別的 HailoRT 版本；升級還沒測，所以腳本停下 |
| 9 | `-CheckOnly`（不改任何東西、不需要 `-Path`）：HailoRT 5.3.2 或它的 USB 驅動還沒裝，需要安裝。`-AcceptDifferentPackage` 是老闆被警告檔案不是我們核對過的套件後，仍選擇繼續 |
| 3010 | 裝好了；Windows 要求重新開機 |

提示是「Windows 安全性」的「您要安裝此裝置軟體嗎?」（英文 Windows：「Would you like to install this device software?」），名稱「ASUS 通用序列匯流排裝置」，發行者 Hailo Technologies LTD。
「永遠信任來自 "Hailo Technologies LTD" 的軟體」預設就打勾。打勾並按「安裝」，會把 Hailo 的憑證加進這台電腦的受信任的發行者（`Cert:\LocalMachine\TrustedPublisher`，指紋 `4F30BED6FEBB3B569D21C11A67F4C02328BB2DDC`），之後 Hailo 用同一張憑證簽的驅動就不會再問。沒打勾就按「安裝」，這一次驅動會裝上，但什麼都不會被信任，下一次裝驅動還會再問；這時腳本會停下，結束碼 3。

要告訴老闆的事：

- 提示視窗可能開在安裝程式視窗的**後面**，而且沒有鍵盤焦點。工作列上看得到它。
- 它會一直等，沒有時間限制。我們測試時它開了 16 分鐘，直到我們回答；安裝程式也一直等著。把腳本藏起來跑的安裝程式，要讓人看得出它在等這個提示。
- SayGuard 安裝檔要在桌面上、由回答提示的人來跑這一步。用 SYSTEM 跑（服務、排程工作）時 Windows 沒辦法問，安裝會失敗；腳本會拒絕，結束碼 1。透過 SSH，或在沒人看的桌面上（中斷連線的遠端工作階段），會怎樣還沒測：在 session 0 時腳本會回 1，pnputil 也可能回報沒人能回答（結束碼 3），或提示一直等。包裝這個腳本的安裝程式分不出「提示在等」和「卡住了」。
- 腳本要在 64 位元 PowerShell 裡跑；在 32 位元 PowerShell 裡會停下，結束碼 1。`installer/sayguard.iss` 用 Inno Setup 的 64 位元安裝模式（`ArchitecturesInstallIn64BitMode`），在這個模式下 `{sys}\WindowsPowerShell\v1.0\powershell.exe` 會啟動 64 位元的 PowerShell；只有 32 位元的安裝程式才要用 `%SystemRoot%\Sysnative\WindowsPowerShell\v1.0\powershell.exe`。下方記錄的是驅動腳本整合進安裝程式前的測試。
- 腳本執行中關掉視窗，`%TEMP%` 裡會留下它的暫存資料夾；下次執行時會刪掉。

為什麼腳本要先問，而不是直接跑 MSI：直接跑 `msiexec /i … /qn` 也會跳提示（下面的 1a），按「安裝」也會成功。但提示被拒絕時，MSI 只會回 1603，而其他所有失敗也都是 1603。先問的話，腳本能清楚告訴老闆發生了什麼事、在長時間的安裝開始前確認「永遠信任」有打勾，並在 MSI 加入驅動前先把驅動套件移除；這是在接著 UGen300 的機器上成功過的順序（見 [UGEN300.zh-TW.md](UGEN300.zh-TW.md)）。

### 測了什麼

都在乾淨的 Windows 11 專業版 VM（VirtualBox 7.2.0，繁體中文，版本 26H2，OS 組建 26300.9457）裡做，**沒有插 UGen300**。每個情境都從同一個乾淨快照（C0，#45 建的）開始，把 MSI 複製進 VM，在桌面開好系統管理員 PowerShell；寫「在同一台」的情境例外，接著上一列的機器做。`step.ps1`（情境 4）是包住表中指令、順便記紀錄的小腳本。

| # | 情境 | 結果 |
| --- | --- | --- |
| 1a | 在桌面的系統管理員 PowerShell 跑 `msiexec /i … /qn /norestart ADDLOCAL=ALL` | 就算加了 `/qn`，MSI 的驅動步驟也會跑 `pnputil /add-driver … /install`，Windows 還是會跳信任提示。回答「不要安裝」：pnputil `0xE0000243`（發行者不受信任），MSI 回復，結束碼 **1603**，沒有留下任何東西。「永遠信任」打勾並按「安裝」：MSI **0**，Hailo 加進受信任的發行者。沒打勾就按「安裝」：MSI **0**，Hailo **沒有**加進去。 |
| 1b | 同一行指令用 SYSTEM 跑，沒有桌面（見下面） | 不會跳提示。pnputil `0xE0000242`（尚未建立信任），MSI 回復，結束碼 **1603**。 |
| 2 | 解開、`pnputil /add-driver … /install`、按「安裝」、`pnputil /delete-driver oemNN.inf /uninstall`，再裝 MSI | pnputil 0，刪除 0，MSI **0**。 |
| 3 | 跟 2 一樣解開、加入驅動並信任 Hailo，然後**不刪**驅動就裝 MSI | MSI **0**：MSI 裡的 pnputil 回 0。沒有看到 [UGEN300.zh-TW.md](UGEN300.zh-TW.md) 記的結束碼 259 失敗，原因見下面。 |
| 4 | 在已裝好 5.3.2 的電腦上再跑一次同一個 MSI（再跑一次 `step.ps1 install`：`msiexec /i … /qn /norestart ADDLOCAL=ALL /l*v <紀錄>`） | Windows Installer 把它當成修復（「Configuration completed successfully」），結束碼 **0**。 |
| 5 | 用 zip 跑 `install_driver.ps1`，再跑 `msiexec /fa {8B45A73A-813F-5FEC-A362-F761623E2CA2} /qn`（修復） | 修復結束碼 **0**，來源在 `C:\ProgramData\SayGuard\driver\` 找到。 |
| 6 | 在同一台：`install_driver.ps1 -Force`；再 `pnputil /delete-driver oemNN.inf /uninstall` 後跑一次 `install_driver.ps1` | 兩次都是 **0**；每次 MSI 的 `UsbDriverInstall` 都有執行（pnputil 0），之後驅動程式存放區裡都有 USB 驅動。 |
| 7 | 用 zip 跑 `install_driver.ps1`；回答「不要安裝」 | 結束碼 **3**：「The prompt was answered 'Don't install' (pnputil 0xE0000243)」。什麼都沒裝。 |
| 8 | 在同一台：再跑一次，「永遠信任」不打勾就按「安裝」 | pnputil 加入了套件；Hailo 仍不受信任，所以腳本又把它移除。結束碼 **3**。 |
| 9 | 在同一台：從 32 位元 PowerShell（`SysWOW64`）、從沒有提升權限的 PowerShell，以及用 SYSTEM 從排程工作跑 | 都是結束碼 **1**，各有對應的訊息。 |
| 10 | 從快照開始：一般使用者先建立 `C:\ProgramData\SayGuard\driver\` 並放一個檔案進去；「永遠信任」不打勾加入 USB 驅動（在存放區裡，Hailo 不受信任）；再跑 `install_driver.ps1`，打勾按「安裝」 | 腳本移除了套件，提示有出現，結束碼 **0**。資料夾的擁有者是 Administrators，繼承的權限關掉，Administrators 和 SYSTEM 完全控制，Users 只能讀；那位使用者的檔案不見了。 |
| 11 | 在同一台：再跑一次 `install_driver.ps1`；再用 `-Path` 指向另一個檔案 | **0**（「already installed. Nothing to do」）；**2**（SHA-256 不符）。 |
| 12 | 從快照開始：一般使用者建立 `C:\ProgramData\SayGuard\driver\`，兩個資料夾各放一個檔案；「永遠信任」不打勾加入 USB 驅動；在第二個視窗啟動 `install_driver.ps1`，停在提示；在第一個視窗再啟動一次；然後提示回答「不要安裝」 | 第二次執行回 **5**（「already running in another window」）。第一次回 **3**，並說之前裝的 USB 驅動套件被移除了。 |
| 13 | 在同一台：`install_driver.ps1`，「永遠信任」打勾按「安裝」；再跑一次 | **0**，再來 **0**（「already installed」）。`C:\ProgramData\SayGuard` 和它的 `driver` 資料夾：擁有者 Administrators，繼承的權限關掉，Administrators 和 SYSTEM 完全控制，Users 只能讀。`driver` 裡那位使用者的檔案不見了；`SayGuard` 裡的那個留著。 |
| 14 | 從快照開始：一般使用者建立 `C:\ProgramData\SayGuard-HailoRT\` 和 `C:\ProgramData\SayGuard\`，各放一個檔案；「永遠信任」不打勾加入 USB 驅動；跑 `install_driver.ps1`，回答「不要安裝」 | 結束碼 **3**，並說之前裝的 USB 驅動套件被移除了。`SayGuard-HailoRT` 裡仍然只有那位使用者的檔案：`C:\ProgramData` 裡什麼都沒寫。 |
| 15 | 在同一台：再用「永遠信任」不打勾加入 USB 驅動；跑 `install_driver.ps1`，不打勾就按「安裝」 | 結束碼 **3**：「The USB driver package stays installed; HailoRT was not installed」。之後套件還在驅動程式存放區裡；Hailo 不受信任。 |
| 16 | 在同一台：`install_driver.ps1`，「永遠信任」打勾按「安裝」 | 結束碼 **0**。腳本把那位使用者的資料夾改名成 `SayGuard-HailoRT.untrusted-20261117-190237`（使用者的檔案還在裡面），另建新的 `SayGuard-HailoRT`：擁有者 Administrators，繼承的權限關掉，Administrators 和 SYSTEM 完全控制，Users 只能讀；裡面只有 MSI。`C:\ProgramData\SayGuard` 沒被動到（擁有者仍是那位一般使用者）。 |
| 17 | 在同一台：再跑一次 `install_driver.ps1`；再跑 `msiexec /fa {8B45A73A-813F-5FEC-A362-F761623E2CA2} /qn`（修復） | **0**（「already installed」）；修復 **0**，紀錄寫 `Resolved source to: 'C:\ProgramData\SayGuard-HailoRT\'`。 |
| 18 | 從快照開始，之前沒有 USB 驅動：一般使用者建立 `C:\ProgramData\SayGuard-HailoRT\locked\`，放一個檔案，並把 `locked` 的權限拿到只剩自己（Administrators 列不出內容）；跑 `install_driver.ps1`，回答「不要安裝」 | 結束碼 **3**（「The prompt was answered 'Don't install'」），沒有「被移除了」那句。沒有 USB 驅動，Hailo 不受信任。 |
| 19 | 在同一台：跑 `install_driver.ps1`，「永遠信任」不打勾就按「安裝」 | 結束碼 **3**。腳本加入了套件，又把它拿掉（「Hailo is not trusted, so it is taken out again」）；之後沒有 USB 驅動。 |
| 20 | 在同一台：跑 `install_driver.ps1`，「永遠信任」打勾按「安裝」 | 結束碼 **0**。含讀不到的 `locked` 的資料夾被改名成 `SayGuard-HailoRT.untrusted-20261117-193007`；新的 `SayGuard-HailoRT` 擁有者和權限和情境 16 一樣，裡面只有 MSI。 |
| 21 | 在同一台：`install_driver.ps1 -Force`；再不加 `-Force` 跑一次；再跑 `msiexec /fa {8B45A73A-813F-5FEC-A362-F761623E2CA2} /qn` | **0**（「Windows already trusts Hailo」，情境 20 建的資料夾留著，MSI 再跑一次）；**0**（「already installed」）；修復 **0**，來源 `C:\ProgramData\SayGuard-HailoRT\`。 |
| 22 | 從快照開始，之前沒有 USB 驅動：和情境 18 一樣的 `locked` 資料夾；跑 `install_driver.ps1`，「永遠信任」打勾按「安裝」（之前沒有先回答「不要安裝」或不打勾） | 結束碼 **0**。資料夾被改名成 `SayGuard-HailoRT.untrusted-20261117-195728`（擁有者仍是那位一般使用者，`locked` 還在裡面）；新的 `SayGuard-HailoRT` 擁有者和權限和情境 16 一樣，裡面只有 MSI。 |
| 23 | 在同一台：`install_driver.ps1 -Force`；再不加 `-Force` 跑一次；再跑 `msiexec /fa {8B45A73A-813F-5FEC-A362-F761623E2CA2} /qn` | **0**（情境 22 建的資料夾留著，MSI 再跑一次）；**0**（「already installed」）；修復 **0**，來源 `C:\ProgramData\SayGuard-HailoRT\`。 |
| 24 | 從快照開始，和情境 22 一樣 | 結束碼 **0**，資料夾被改名成 `SayGuard-HailoRT.untrusted-20261117-202108`。 |
| 25 | 在同一台：`install_driver.ps1 -Force`；再不加 `-Force` 跑一次；再數系統管理員 `%TEMP%` 裡的 `sayguard-driver-*` 資料夾 | **0**（資料夾留著）；**0**（「already installed」）；沒有留下工作資料夾。 |

情境 5 和 6 跑的是較早版本的腳本，那時它還不會移除存放區裡已有的套件（第 3 步）、不會設定資料夾權限，MSI 失敗後也不會把驅動加回去。情境 7 到 11 跑的是最後一次修改之前的版本（還沒有：一併鎖住 `C:\ProgramData\SayGuard`、每次 msiexec 前核對雜湊、一次只跑一個、只加回之前就有的驅動）。情境 12 和 13 跑的是 MSI 複本還放在 `C:\ProgramData\SayGuard\driver\` 時的版本（那個版本會鎖 `C:\ProgramData\SayGuard`，現在的版本不碰它；而且那時是先留複本才問）。情境 14 到 25 直接寫出跑的是哪個 commit 的腳本：情境 14 到 17 是 d1fc64f（還沒有：先檢查資料夾本身再看裡面、第 5 步任何失敗都加回驅動，以及下面列的全部）；情境 18 到 21 是 ba10a66（還沒有：Ctrl+C 後加回驅動、更小心地清舊暫存資料夾、msiexec 回 1641 時馬上停、用 SID 讀資料夾擁有者）；情境 22 和 23 是 cb3f186（還沒有：工作資料夾裡沒有連結才刪，成功後也還會試著加回驅動）；情境 24 和 25 是 538113c，就是現在的腳本邏輯（情境 23 的修復沒有重跑；之後的 commit 只改了註解和文件）。「不要安裝」、不打勾按「安裝」、之前就有 USB 驅動的機器，這三種在現在的版本沒有重跑；最近一次跑的是情境 14、15、18、19。

1b 怎麼跑的：從系統管理員 PowerShell 建一個用 SYSTEM 執行的排程工作，跑同一行 msiexec 指令。我們是透過一個會記紀錄的小腳本啟動的；不用那個腳本的等效寫法是：

```powershell
$a = New-ScheduledTaskAction -Execute msiexec.exe -Argument '/i C:\temp\HailoRT_5.3.2_windows_installer.msi /qn /norestart ADDLOCAL=ALL /l*v C:\temp\msi.log'
Register-ScheduledTask -TaskName msi-as-system -Action $a -User SYSTEM -RunLevel Highest
Start-ScheduledTask -TaskName msi-as-system      # 之後看 C:\temp\msi.log 和 (Get-ScheduledTaskInfo msi-as-system).LastTaskResult
```

為什麼 3 跟 UGEN300 的紀錄不同：MSI 的腳本會在前後各數一次插著的 UGen300（`instanceFilter='USB\VID_0B05&PID_1D6F*'`；這裡兩次都是 0）。沒插板子時 pnputil 沒有裝置可以綁，所以回 0。UGEN300 的紀錄來自接著 UGen300 的機器，所以我們認為 259 失敗要有裝置在才會出現，但還沒證實。腳本保留刪除那一步，因為那是在真的硬體上成功過的順序。插著板子時，`/delete-driver /uninstall` 也會把驅動從裝置上拿掉，直到 MSI 再裝回去，而且可能要求重新開機（這時腳本回 3010）；這部分還沒測。

### 怎麼判斷已經裝了 HailoRT

- 解除安裝項目：`HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{8B45A73A-813F-5FEC-A362-F761623E2CA2}`，`DisplayName` 是 `HailoRT`，`DisplayVersion` 是 `5.3.2`，`InstallLocation` 是 `C:\Program Files\HailoRT\`。要用 `DisplayName` 找：別的版本有別的產品代碼。
- 檔案在 `C:\Program Files\HailoRT\`（`bin\hailortcli.exe`、`bin\libhailort.dll`、`bin\hailo-ollama.exe` 等），`C:\Program Files\HailoRT\bin\` 會加進系統的 `PATH`。
- 驅動程式存放區：`pnputil /enum-drivers` 或 `Get-WindowsDriver -Online` 會列出 `hailokm_usb.inf`（提供者 ASUS，5.3.2.0）和 `hailokm.inf`（提供者 Hailo Technologies）。
- 服務 `hailo_usb_service`（「Hailo USB Service」），啟動類型「自動」。裝完當下在執行；沒插板子重開機後是停止的。
- `HKLM\SOFTWARE\Hailo\HailoRT` 裡只有 GStreamer 外掛的設定，沒有版本。

### `ADDLOCAL=ALL` 會讓 hailo-ollama 自動啟動嗎？

**不會，至少沒插 UGen300 時不會。** 裝完以及重開機後，都沒有 hailo-ollama 的服務、排程工作、Run 機碼或「啟動」資料夾捷徑，沒有 hailo-ollama 程序，port 8000 和 11434 也沒有人在聽。插著板子時沒有檢查。

但是沒設 `OLLAMA_HOST` 就啟動時，`hailo-ollama.exe` 會聽在 **0.0.0.0:8000**（所有網路；它的紀錄寫 `Using 'OLLAMA_HOST' server connection: 0.0.0.0:8000`）。MSI 不會設 `OLLAMA_HOST`。我們手動啟動 `C:\Program Files\HailoRT\bin\hailo-ollama.exe` 8 秒，用 `Get-NetTCPConnection -State Listen` 和 `Get-NetFirewallRule` 查看。Windows 防火牆問要不要允許 hailo-ollama（「發行者：未知」）存取公用和私人網路；問題還開著的時候，Windows 就已經替它加了兩條輸入的**封鎖**規則（TCP 和 UDP，公用設定檔）。SayGuard 直接用 HailoRT GenAI。安裝程式只在系統尚未設定 `OLLAMA_HOST` 時填入 `127.0.0.1:11434`。上面的 MSI 自動啟動檢查是在沒插晶片時做的。

### 事先信任 Hailo（只記錄，不採用）

可行。從乾淨快照開始，我們解開 MSI，從 USB 驅動的類別目錄取出簽章憑證並匯入，再用 SYSTEM 跑 MSI（沒有桌面、沒人能回答，跟 1b 一樣）：

```powershell
$sig = Get-AuthenticodeSignature C:\hailo_unpacked\HailoRT\driver\hailo10h_usb\hailokm_usb.cat
[IO.File]::WriteAllBytes('C:\temp\hailo-signer.cer', $sig.SignerCertificate.Export('Cert'))
Import-Certificate -FilePath C:\temp\hailo-signer.cer -CertStoreLocation Cert:\LocalMachine\TrustedPublisher
```

憑證是 Hailo Technologies LTD，指紋 `4F30BED6FEBB3B569D21C11A67F4C02328BB2DDC`。沒有跳提示，MSI 回 **0**。這和在提示裡勾「永遠信任」加進去的是同一筆。

安裝檔不這樣做：替老闆信任第三方發行者，是應該由老闆自己在 Windows 的提示裡做的安全決定。

### 還沒測的

- 插著 UGen300 時：259 失敗、綁定到裝置、從已綁定的裝置移除驅動、韌體更新。
- 從其他版本的 HailoRT 升級（腳本會停下，結束碼 8），以及解除安裝。
- 腳本的這些路徑從沒觸發過：結束碼 8 和 3010、pnputil 259、msiexec 1618 和 1641、有別的安裝正在跑、移除驅動套件後 MSI 失敗（執行前就有 USB 驅動時，腳本會加入 5.3.2 的套件）、`SayGuard-HailoRT` 被換成連結、核對雜湊後到 msiexec 之間 MSI 被換掉、透過 SSH 跑腳本，以及 Ctrl+C 或關掉視窗。
- 其他 HailoRT 版本是不是也用 `HailoRT` 這個名稱登記（腳本靠這個名稱找它們），以及只裝給單一使用者的 HailoRT：腳本只看 HKLM，只登記在 HKCU 的看不到。
- HailoRT 是從別處裝的（不是這個腳本裝的），再加 `-Force` 或缺驅動時：MSI 的來源會是當初安裝的位置。
- 驅動程式存放區裡有別家廠商的 `hailokm_usb.inf`：腳本會移除所有原始名稱是這個的套件。其他版本的 UGen300 USB 驅動也一樣，包括較新的：沒有 HailoRT 項目時，腳本不會回 8 停下，而是把它換成 5.3.2。
- 腳本執行時有程式正在用晶片（SayGuard 服務、hailo-ollama、Hailo 自己的 USB 服務）：腳本在移除驅動或在已裝的 HailoRT 上跑 MSI 前，不會停掉它們。呼叫腳本的一方（C7，#51）要先停掉。
- 用提示右上角的 X 關掉，而不是按「不要安裝」：沒查過 pnputil 會回什麼，可能變成結束碼 4 而不是 3。
- 提示開著時按 Ctrl+C，或第 3 步的移除做到一半失敗：之前就有的驅動可能已經沒了，而且訊息不會有「被移除了」那句。
- msiexec 回 1641（Windows 自己重新開機）後的結束碼 3010：腳本沒檢查安裝結果就停了；重新開機後再跑一次。
- 同一位使用者動手腳：第 1 到 3 步在系統管理員的 `%TEMP%` 裡做，那位使用者自己（沒提升）的程式也能寫進去。`msiexec /a` 前的雜湊核對擋不住在這之間被換掉的檔案；只有 `SayGuard-HailoRT` 裡的複本有保護。腳本刪工作資料夾前會檢查有沒有連結，但在檢查和刪除之間才建的連結還是會被跟著走。
- 磁碟滿了：用 zip 時大約要 800 MB 空間（zip、解出來的檔案、暫存複本、解開的 MSI、留下的複本）；腳本不檢查，磁碟滿了會回 5 或 7。
- 一般使用者跑的程式先建立 `Global\SayGuardDriverInstall` 這個鎖：那個程式一直開著它時，每次執行都會失敗（回 5；Windows 不讓腳本存取這個鎖時回 7）。
- 組建 26300 以外的 Windows 11，以及繁體中文以外的語言（提示的文字不同；腳本只看結束碼）。
