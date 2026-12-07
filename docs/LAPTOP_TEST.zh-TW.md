# 兩台筆電上機測試：從空的筆電開始

這份給第一次把兩台展示筆電接在一起測試時照著做。前提是**兩台都是剛裝好的 Windows 11，什麼都沒有**（沒有 Python、沒有 repo、沒有工具）。照順序做，每一步都寫了要打的指令和該看到什麼。最後一節是**這次要確認的項目**，測完照清單勾，結果貼回對應的 issue。

- **筆電 1（b1 的筆電）**：假裝 8 台監視攝影機（camsim），把影像用網路線送給筆電 2。
- **筆電 2（c1 的筆電）**：用我們的安裝檔裝 SayGuard，UGen300 也接在這台。
- **UGen300**：平常插在共用機上，這次由隊長帶來接在筆電 2，測完插回共用機。

英文版的詳細說明在 `docs/DEMO_LAPTOPS.md`（Laptop 1、Laptop 2 兩節）、`docs/CAMERAS.md`、`docs/INSTALL.md`、`docs/UGEN300.md`；這份是照上機順序整理的中文版。

---

## 0. 先知道的事

### 分工

| 誰 | 做什麼 |
|---|---|
| 隊長 | 約時間；前一天在 #1 說要把晶片從共用機帶走，跟 a1 錯開；搬晶片（或授權別人搬）；測完插回共用機 |
| b1 | 筆電 1 從零裝到 8 路 LIVE；測拔線、拔網路線；關掉後確認沒有殘留 |
| c1 | 出門前做好隨身碟；筆電 2 從零裝 SayGuard、接晶片、放模型、設 PIN 和區網；加攝影機 |
| a1 | 晶片不在共用機的這段時間，a1 的晶片工作先停。模型檔交給 c1。 |
| lead | 收大家貼的結果，對照驗收，合併、開後續 |

### 兩台怎麼接

- 一條網路線直接接兩台的有線網孔（或接一台小交換器），**不用 Wi-Fi，不用外網**。
- 位址固定，不設閘道：**筆電 1 是 `192.0.2.1`，筆電 2 是 `192.0.2.2`**，子網路長度 24（遮罩 `255.255.255.0`）。
- 筆電 2 的機身 USB-C 要留給 UGen300。筆電 2 沒有有線網孔的話，用 **USB-A** 轉 RJ45。

| 用途 | 在哪一台 | 埠 |
|---|---|---|
| 假攝影機的影像（RTSP） | 筆電 1 | TCP 8554，另有 UDP 8000～8001 |
| camsim 的展示畫面 | 筆電 1 本機 | 9990（只有筆電 1 自己開得到） |
| SayGuard 的 dashboard | 筆電 2 | 8000 |

### 這次會看到、不是你弄錯的狀況

1. **晶片和模型沒放好之前，SayGuard 牆上的攝影機格子不會有畫面**，狀態頁還會說攝影機斷線。這是因為每一格畫面都要先經過偵測器。所以順序是：**先接晶片、放好模型，再加攝影機**。斷線警報不靠晶片。
2. **SayGuard 一啟動就會去開晶片**（安裝檔有放偵測器模型），不管有沒有加攝影機。晶片一次只能給一個程式用，所以要用 `hailortcli` 檢查晶片時，要先停 SayGuard 的服務（第 4 節）。
3. 安裝檔最後會等 dashboard 回應，最多 150 秒。等不到會跳「…within 150 s failed… SayGuard is not fully installed」，安裝就停在那裡，**這算失敗**，要記下來貼到 #50（第 10 節有怎麼處理）。
4. **語言模型和語音也在晶片上跑**，跟偵測器、複核器共用晶片。它們的兩個模型檔安裝檔沒有帶，要從隨身碟的 `models\genai\` 放進去（第 1 節、第 4 節）。缺檔時 SayGuard 照常跑，狀態頁會寫缺哪個檔、去哪裡拿、放哪裡。
   - **用講的只能在筆電 2 本機**。筆電 1 是用純 HTTP 開網頁，瀏覽器不給麥克風，所以在筆電 1 上規則要用打字的。
   - **語音照 dashboard 介面的語言聽**。demo 講英文，所以講之前先按標題列的「EN」，把介面切成英文。
   - 第一次講、第一次產生規則都會比較久，因為要先把模型載進晶片。
5. 狀態頁**不會**提醒「網路變成公用」，要自己用指令查（第 5 節）。
6. 筆電 2 冷開機後，服務是延遲啟動，大約 **3～4 分鐘**才起來，之後還要載入晶片。
7. dashboard 一開始是英文介面，標題列的「EN／中文」可以切換，瀏覽器會記住。這份文件的按鈕名稱大多照中文介面寫，第 10 節狀態頁的訊息照英文寫；找不到文件寫的按鈕或訊息時，先切一下語言。

### 大概要多久

筆電 1 從零開始，用 A15 素材包約 45～60 分鐘，自己下載、製作素材約 1～1.5 小時。筆電 2 約 45 分鐘，兩台都裝好後再留約 1 小時測試。現場無法上網的話，先把第 1 節列的安裝檔放進隨身碟。

---

## 1. 出門前要準備的

### c1：做筆電 2 的隨身碟（在自己的開發機上）

1. **建安裝檔**。開發機要有 Inno Setup 6、Python（有 pip）和網路，在 repo 根目錄執行：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File installer\build.ps1 -Version 0.1.0 -Models <放偵測器 HEF 和 head 的資料夾>
   ```
   - `-Models` 指的資料夾要有 `helmet_yolov8s.hef` 和 `helmet_probe.npz`。沒有的話建置只會警告，裝好的機器就沒有偵測器模型。
   - 建好後打開 `installer\build\contents.txt`，`Models seed` 那行**不能是 `(none)`**。
   - 安裝檔在 `dist\SayGuard_Setup_0.1.0.exe`，約 100 MB。
2. **ASUS 驅動**：從 ASUS 的 UGen300 支援頁下載 Windows 11 64 位元的「Driver Package」5.3.2（`UGen300_USB_5.3.2_driver_Windows_amd64.zip`）。這個檔不能放進 repo，只放隨身碟。
3. **模型檔**（跟 a1 拿）：
   - `helmet_yolov8s.hef`：安全帽偵測器。
   - `clip_vit_b_32.hef`：複核用的 CLIP。**一定要 A4 重建的那一份**，SHA-256 開頭是 `4ea51e50`（完整值在 `docs/results/clip_hef_int8.json`）。**共用機 `work\models` 裡同名的舊檔不能用**：它會被默默載入，判斷卻是錯的。
   - `helmet_probe.npz`：複核用的 head。**要用 A12 用晶片特徵重訓的那一份**：a1 那邊的檔名是 `helmet_probe_hailo.npz`，複製到隨身碟時改名成 `helmet_probe.npz`，雜湊跟 a1 確認。
   - `genai\Qwen2.5-1.5B-Instruct.hef`（約 2.5 GB）和 `genai\Whisper-Small.hef`（約 400 MB）：晶片上的語言模型和語音。用共用機 `work\models\genai` 裡的那兩個（對應 HailoRT 5.3），**檔名不要改**。
4. **兩個腳本**：筆電 2 上沒有 repo，所以把 `tools\demo\provision_laptop2.ps1` 和 `installer\test_service.ps1`（C3 的服務測試，第 7 節 D 會用）也複製到隨身碟。
5. 隨身碟上放一個資料夾，例如 `E:\sayguard\`：
   ```
   E:\sayguard\
     SayGuard_Setup_0.1.0.exe
     UGen300_USB_5.3.2_driver_Windows_amd64.zip
     provision_laptop2.ps1
     test_service.ps1
     models\helmet_yolov8s.hef
     models\clip_vit_b_32.hef
     models\helmet_probe.npz
     models\genai\Qwen2.5-1.5B-Instruct.hef
     models\genai\Whisper-Small.hef
     SHA256SUMS.txt
   ```
   以上檔案約 3 GB，隨身碟用 8 GB 以上的。準備展示時，做雜湊清單前要先備齊 `configs\` 和 `data\` 裡的檔案，內容見[操作清單第 1 節](DEMO_CHECKLIST.zh-TW.md)。
6. **最後才做 `SHA256SUMS.txt`**，照 `docs/DEMO_LAPTOPS.md`「Laptop 2」裡的 PowerShell 指令。核對時資料夾裡**多一個沒列到的檔也會失敗**（例如 Windows 自己產生的 `Thumbs.db`），所以全部檔案放好之後再做，做完不要再放東西。

### b1：筆電 1 要的東西

- 現場沒有網路的話，先下載好放隨身碟：Python 3.12 64 位元安裝檔、repo 的 ZIP、mediamtx、FFmpeg、素材（見第 2 節）。
- **素材**有兩種來源，二選一：
  - **A15 的素材包**（a1 做的）在共用機上。照 #53 的留言用 `sftp` 複製，或直接從 c1 隨身碟的 `data\videos\streams\` 複製 `cam01.mp4`～`cam08.mp4`。共用機的連線資訊和素材位置只私下傳。
  - **自己做**：照第 2 節第 6 步。Mixkit 的影片**只能在瀏覽器手動下載**，它的條款禁止用程式下載。

### 隊長

- 前一天在 #1 說哪個時段要把晶片從共用機帶走，請 a1 錯開。
- 拔之前在共用機登入後先跑 `env.ps1 <你的名字>`（沒跑的話 `chip` 指令都不會動），再看 `chip status` 和 `chip jobs --all`（只打 `chip jobs` 只會列你自己的工作），確定沒有人在用晶片才拔。
- 準備一條網路線（Cat5e 以上）。兩台的充電器各自帶。

---

## 2. 筆電 1（b1）：從空的 Windows 到 8 路 LIVE

下面的指令都在 **PowerShell** 打。要「系統管理員」的地方會特別寫。

1. **裝 Python 3.12（64 位元）**：從 python.org 下載 Windows installer，安裝時勾「Add python.exe to PATH」。裝好後開一個新的 PowerShell，確認：
   ```powershell
   python --version
   ```
2. **拿 repo**：在瀏覽器登入 GitHub，打開我們的 repo，按「Code → Download ZIP」，解壓縮到 `C:\sayguard`（路徑不要有空白或中文）。也可以用 git clone。**整個 repo 都要**：camsim 會用到 `scripts\` 和 `sayguard\` 裡的程式。
3. **裝兩個套件**：
   ```powershell
   python -m pip install opencv-python-headless pyyaml
   ```
   `opencv-python-headless` 負責畫縮圖，沒有它格子會是黑的；`pyyaml` 沒有的話根本啟動不了。
4. **設定工作資料夾**：
   ```powershell
   setx SAYGUARD_WORK C:\sayguard-work
   ```
   然後**關掉這個 PowerShell，重開一個新的**（`setx` 不會改到已經開著的視窗）。確認：
   ```powershell
   echo $env:SAYGUARD_WORK
   ```
5. **放 mediamtx 和 FFmpeg**：
   - mediamtx：到 mediamtx 的 GitHub releases 下載 `mediamtx_v1.21.3_windows_amd64.zip`（我們測過的版本，別的版本可能不吃我們產生的設定），把 `mediamtx.exe` 放到 `C:\sayguard-work\tools\mediamtx\mediamtx.exe`。
   - FFmpeg：要**有 libx264 和 libx265 的 GPL 版**，例如 BtbN 的 `ffmpeg-n8.1-latest-win64-gpl-8.1.zip`。解開後把資料夾改名，變成 `C:\sayguard-work\tools\ffmpeg\bin\ffmpeg.exe`。
   - 這兩個只放在筆電 1，不會進安裝檔。
6. **素材**：要放在 `C:\sayguard-work\videos\streams\`。
   - **用 A15 素材包**：把 `720p_h264` 那組的檔案複製進 `videos\streams`，或在第 7 步把 `--input` 指到那個資料夾。
   - **自己做**（安全帽模式的 10 段 Mixkit 影片）：
     ```powershell
     cd C:\sayguard
     python scripts\fetch_videos.py list
     ```
     它會列出 10 個 Mixkit 網址，以及每段要存成的檔名（`mixkit-<編號>.mp4`）和要放的資料夾。**在瀏覽器一個一個手動下載**，存到它說的資料夾。接著：
     ```powershell
     python scripts\fetch_videos.py check
     $env:Path += ";C:\sayguard-work\tools\ffmpeg\bin"
     python scripts\make_streams.py
     ```
     `fetch_videos.py check` 會列出還缺哪幾段。如果下載的檔名是 Mixkit 自己的名字，可以用 `--inbox <下載資料夾> --rename` 讓它幫你改名。`make_streams.py` 要在 PATH 上找得到 `ffmpeg` 和 `ffprobe`，所以先加 PATH。做完會有 `videos\streams\cam01.mp4`～`cam10.mp4`。
   - 第 7 節 D 用 **House Frame**（Mixkit 1459）測沒戴安全帽的情境。A15 素材包裡是 `cam05.mp4`，對應 `configs/demo_footage.yaml` 的 `cam05`，也就是 camsim 第 5 路 `Framing`。自己做素材時通常也是 `cam05`，開 camsim 後看畫面確認。
   - 保留給最終評估的測試場景只拿來評估，不要拿來調設定。
7. **camsim 的設定檔**。把 `C:\sayguard\tools\camsim\camsim.env.cmd.example` 複製成同一個資料夾裡的 `camsim.env.cmd`，將 `--names` 改成[操作清單第 2 節](DEMO_CHECKLIST.zh-TW.md)的八個名稱，順序如下。
   ```
   set "CAMSIM_ARGS=--channels 8 --codec h264,h264,h264,h264,h264,h264,h265,h265 --names Gate,Office,Excavation,Scaffold,Framing,Welding,Aisle,Dock --input C:\sayguard-work\videos\streams"
   set "CAMSIM_PYTHON=pythonw.exe"
   ```
   `--input` 要指到素材真的在的資料夾。這個檔只留在筆電 1，不要 commit。
8. **桌面捷徑**：在 `C:\sayguard\tools\camsim\start_camsim.cmd` 上按右鍵 →「傳送到 → 桌面（建立捷徑）」。
9. **防火牆**（**系統管理員**的 PowerShell）：
   ```powershell
   netsh advfirewall firewall add rule name="SayGuard demo cameras" dir=in action=allow protocol=TCP localport=8554 profile=any
   netsh advfirewall firewall add rule name="SayGuard demo cameras" dir=in action=allow protocol=UDP localport=8000-8001 profile=any
   ```
10. **電源**（**系統管理員**的 PowerShell）：插電時不睡眠、螢幕不關、蓋上螢幕不做任何事：
    ```powershell
    powercfg /change standby-timeout-ac 0
    powercfg /change monitor-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0
    powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
    powercfg /setactive SCHEME_CURRENT
    ```
    筆電睡著，串流就會斷，醒來後 camsim 會把攝影機全部停掉。
11. **自己先試一次**：雙擊桌面捷徑，大約 1 分鐘內會開一個視窗，8 格都是紅點 **LIVE**。
    - mediamtx 第一次啟動時，Windows 防火牆會詢問是否允許連線。按「允許」後，規則可能只套用到當時的網路類型（11/25 只有「公用」）。如果有 mediamtx 的封鎖規則，先照第 10 節處理。在筆電 1 用**系統管理員 PowerShell** 執行下列指令，讓允許規則同時適用「私人」和「公用」。
      ```powershell
      Get-NetFirewallApplicationFilter | Where-Object { $_.Program -match '\\mediamtx\.exe$' } | Get-NetFirewallRule | Set-NetFirewallRule -Profile Private, Public
      ```
    - 視窗被蓋住或縮小沒關係。**關掉視窗，攝影機就全部停掉**。
    - 結束：按「全部停止」或關掉視窗，幾秒內 mediamtx 和 FFmpeg 都會結束。

---

## 3. 筆電 2（c1）：從空的 Windows 到 SayGuard 跑起來

1. **先確認**：Windows 11 64 位元，C: 至少還有 **18 GB** 可用空間（安裝檔一開始會檢查，不夠就不讓你裝）。
2. **插隨身碟，先核對**。一般的 PowerShell 就可以。下列指令的 `E:\sayguard` 都要換成隨身碟上放檔案的那個資料夾。c1 的資料夾叫 `stick`，如果磁碟代號是 `E:`，就用 `E:\stick`。
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File E:\sayguard\provision_laptop2.ps1 -Stick E:\sayguard -Step Verify
   ```
   每個檔都要是 `OK`。出現 `MISSING`、`NOT LISTED`、`WRONG SHA-256`、`NOT THE PINNED FILE` 就不要繼續，先把隨身碟修好。
   - 清單裡**要有** `models\genai\Qwen2.5-1.5B-Instruct.hef` 和 `models\genai\Whisper-Small.hef` 兩行。隨身碟整個少了 `genai` 資料夾時它不會報錯，要自己看。
3. **跑安裝檔**：雙擊 `E:\sayguard\SayGuard_Setup_0.1.0.exe`。
   - 使用者帳戶控制問的時候按「是」，發行者會顯示「未知」，因為安裝檔沒有簽章。
   - 如果出現「Windows 已保護您的電腦」，按「其他資訊 → 仍要執行」。
4. **「Before you install」提示框**：晶片還沒接，所以會說「No UGen300 was found」，這是預期的。另外一定有一句提醒：用機身 USB-C 直接接 UGen300、不要經過 hub。按確定。
5. **授權頁、資料夾頁**：先出現授權頁（SayGuard 的 AGPL-3.0），選「I accept the agreement」按 Next；接著是資料夾頁，用預設的 `C:\Program Files\SayGuard`，按 Next。
6. **「AI chip driver」頁**：按 Browse，選隨身碟上的 ASUS zip，按 Next。
   - 如果它說「This is not the driver package SayGuard was tested with」，按 **No**，回頭檢查是不是下載錯檔。
7. **「Windows will ask you something」頁**：按 Next，再按 Install。
   - 安裝到一半，Windows 會問「您要安裝此裝置軟體嗎？」（發行者 Hailo Technologies LTD）。**勾著「永遠信任…」，按「安裝」**。
   - 這個視窗**可能躲在安裝程式後面**，到工作列找。安裝程式會一直等你回答。
   - 如果按了「不要安裝」或失敗，會跳白話說明和「重試」；按取消也照樣會把 SayGuard 裝好，只是沒有驅動。
8. **快裝完時，瀏覽器會自己打開 `http://127.0.0.1:8000`**（在完成頁出現之前），設定精靈也會跟著跳出來。這時晶片、模型、網路都還沒好，所以**精靈先關掉**（PIN 可以先設），第 6 節再從標題列的「設定精靈」打開。
9. **完成頁**：它會提醒最後一步，要開「Hailo USB FW Update」（第 4 節）。按 Finish。
10. **確認服務在跑**：
    ```powershell
    sc.exe query sayguard
    ```
    要看到 `RUNNING`。「設定 → 應用程式」裡也要有 SayGuard。
11. **還沒接晶片時看一次狀態頁**：按標題列的「白話狀態」。要說找不到 UGen300（或驅動相關的說明），dashboard 照常能開、不會當掉。截這個畫面（#50 驗收 3）。

---

## 4. 筆電 2：接上 UGen300、放模型

SayGuard 一啟動就會去開晶片，而晶片一次只能給一個程式用。所以接晶片、更新韌體、檢查晶片的這段時間，**先把 SayGuard 的服務停掉**，全部做完再啟動。

1. **開一個新的系統管理員 PowerShell**（安裝驅動時改了 PATH，之前開的視窗找不到 `hailortcli`），先停服務：
   ```powershell
   Stop-Service sayguard
   ```
   可能要等一下（最多 90 秒），等它回來再往下做。
2. **接晶片**：USB-C 對 USB-C，**直接插筆電機身的 USB-C 孔，不要經過 hub**（能供電 3 A 的孔最好）。
3. **看裝置管理員**：會先出現「UGen300 USB Loader」，驅動載入完會變成「UGen300 USB AI Accelerator」。一直停在 Loader 的話，見第 10 節。
4. **更新韌體**：開始功能表 →「Hailo USB FW Update」→ 按 Start。如果它說「Firmware is not up to date」，就照畫面更新，**更新完重開機**。重開機後服務會自己起來（約 3～4 分鐘），所以要再開一個系統管理員 PowerShell，跑一次 `Stop-Service sayguard` 再做下一步。
5. **檢查驅動和晶片**（服務是停著的）：
   ```powershell
   pnputil /enum-drivers | findstr /i hailo
   hailortcli scan
   hailortcli fw-control identify
   ```
   - `pnputil` 要列出 `hailokm_usb.inf` 和 `hailokm.inf`。
   - `scan` 要列出一個 usb 裝置。
   - `identify` 要顯示韌體版本和 `HAILO10H`。
   - 出現 `LIBUSB_ERROR_ACCESS` 表示晶片還在載入，或還有程式在用。確認服務真的停了，等一下再試。
6. **再把服務開回來**：
   ```powershell
   Start-Service sayguard
   ```
   如果服務啟動後才插晶片，先等裝置管理員顯示「UGen300 USB AI Accelerator」。確認驅動和偵測器 HEF 已就緒。還沒加攝影機時，SayGuard 每秒檢查一次，到了重試時間就會再開晶片，正常會自己接上。等一分鐘後「白話狀態」仍顯示找不到晶片，再用系統管理員 PowerShell 執行 `Restart-Service sayguard`，回狀態頁確認。晚插這個情境只用模擬裝置測過，還沒在真晶片上驗過。
   之後 **SayGuard 在跑的時候，不要再開別的程式去用晶片**（hailortcli、Python、hailo-ollama）。
7. **放模型**（**系統管理員**的 PowerShell）。要照第 6 節從零加攝影機做裝機測試，先留在產品模式，執行下面這行。
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File E:\sayguard\provision_laptop2.ps1 -Stick E:\sayguard -Step Models
   ```
   它會先核對每個檔（CLIP HEF 要符合釘死的雜湊），有一個不對就全部不複製。全部對了才會停服務、複製進 `C:\ProgramData\SayGuard\models`、再啟動服務。
   - `models\genai\` 的兩個檔也在這一步一起核對、複製（約 3 GB，要等一下），輸出裡這兩個檔也要是 `OK`。
   - **不要自己用檔案總管把模型拖進那個資料夾**。裡面只要有一個檔不是系統管理員擁有的，下次升級時整個資料夾會被改名挪開，攝影機、PIN、規則看起來就全不見了。
   - 準備展示時，安裝檔裝好、網路線接好且筆電 1 開著，就可以在筆電 2 的系統管理員 PowerShell 切到隨身碟資料夾，整段貼上[操作清單第 2 節](DEMO_CHECKLIST.zh-TW.md)的指令。它會依序放模型、複製 `data\`、設定電源和 Windows Update、設定有線網路，再切到安全帽展示模式（`-Mode helmet`）。
8. **電源和 Windows Update**（**系統管理員**的 PowerShell）：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File E:\sayguard\provision_laptop2.ps1 -Stick E:\sayguard -Step Power,Updates
   ```
   - 插著電把螢幕蓋上再打開，筆電不應該睡著。
   - Windows Update 會暫停 35 天，到「設定 → Windows Update」看一下有沒有寫「已暫停」。12/19 前要再跑一次這步。

---

## 5. 把兩台接起來

1. **插好兩台之間的網路線。** 如果 AI agent 是透過 Wi-Fi 遠端操作，先保留 Wi-Fi，現在關掉就會斷線。先設好兩台的有線位址，等第 6 步確認連通，再由現場的人關 Wi-Fi、重開 camsim。
2. **筆電 1 設位址**（**系統管理員**的 PowerShell）。先查有線網卡的名稱：
   ```powershell
   Get-NetAdapter
   ```
   找「狀態 Up」、不是 Wi-Fi 的那張，例如「乙太網路」。最簡單是用「設定 → 網路和網際網路 → 乙太網路」：IP 指派按「編輯」改成「手動」，打開 IPv4，IP 填 `192.0.2.1`、子網路首碼長度 `24`（或遮罩 `255.255.255.0`），閘道留空，儲存；同一頁的「網路設定檔類型」選「私人網路」。用指令的話（`乙太網路` 換成你的網卡名稱）：
   先用 `Get-NetIPAddress -InterfaceAlias "乙太網路" -AddressFamily IPv4` 查看這張網卡的位址。若有要換掉的手動位址（`PrefixOrigin` 是 `Manual`），先把舊位址填入 `Remove-NetIPAddress -InterfaceAlias "乙太網路" -IPAddress "<舊位址>"` 執行，否則 `New-NetIPAddress` 會讓新舊位址並存。已經是 `192.0.2.1/24` 就略過新增位址那一行。
   ```powershell
   Set-NetIPInterface -InterfaceAlias "乙太網路" -Dhcp Disabled
   New-NetIPAddress -InterfaceAlias "乙太網路" -IPAddress 192.0.2.1 -PrefixLength 24
   Set-NetConnectionProfile -InterfaceAlias "乙太網路" -NetworkCategory Private
   ```
3. **筆電 2 設位址**（**系統管理員**的 PowerShell，網路線要插著、筆電 1 要開機）。若操作清單第 2 節的整段展示指令已顯示 `ALL DONE`，直接做第 4 步。單獨設定網路時，執行下面這行。
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File E:\sayguard\provision_laptop2.ps1 -Stick E:\sayguard -Step Network
   ```
   它會把有線網卡設成 `192.0.2.2/24`、不設閘道，網路類別改成「私人」。筆電 2 的防火牆規則只在「私人」網路生效，所以這步一定要做。它只挑「實體、有線、已連上」的那張網卡；找到不只一張時會停下來，這時加 `-Adapter "<網卡名稱>"` 指定。
4. **確認兩台都是私人網路**（兩台都打）：
   ```powershell
   Get-NetConnectionProfile
   ```
   Windows 會把直連的有線網路列為「無法辨識的網路」。對方改網路設定或重插網路線時，`Private` 可能跳回 `Public`（11/25 發生兩次）。兩台都設好、第 6 步確認有線連通後，再各查一次。若變成 `Public`，照第 10 節改回 `Private`。
   有線網卡那行的 `NetworkCategory` 要是 `Private`。筆電 2 再確認一下安裝檔加的防火牆規則（TCP 8000、只開給本機子網路、只在私人和網域網路）：
   ```powershell
   Get-NetFirewallRule -DisplayName "SayGuard (LAN dashboard)" | Format-List DisplayName,Enabled,Profile
   Get-NetFirewallRule -DisplayName "SayGuard (LAN dashboard)" | Get-NetFirewallAddressFilter
   ```
   `Enabled` 是 `True`、`Profile` 是 `Private, Domain`、`RemoteAddress` 是 `LocalSubnet`。
5. **筆電 1 開 camsim**：雙擊桌面捷徑，等 8 格 LIVE。
6. **從筆電 2 確認連得到**：
   ```powershell
   Test-NetConnection 192.0.2.1 -Port 8554 -InformationLevel Detailed
   ```
   `InterfaceAlias` 應是有線網卡，`TcpTestSucceeded` 要是 `True`。Windows 防火牆可能擋 `ping`，以這個 TCP 測試確認連通。
   - 若網孔燈亮、連線速度顯示 1 Gbps，兩邊互相 `ping` 卻都沒回應，在測試前後各看一次 `Get-NetAdapterStatistics -Name "乙太網路" | Format-List Received*`（換成有線網卡的名稱）。如果收到的封包數也沒增加，先把網路線兩頭都拔下再插緊，然後重測。11/25 現場重插後就通了。
   - 有線連通後，由現場的人關掉兩台的 Wi-Fi，在筆電 1 關閉 camsim 再雙擊捷徑重開。camsim 會在啟動時讀取當下的網路位址。等 8 格都顯示 LIVE，照第 4 步確認兩台仍是 `Private`，再從筆電 2 測一次 8554。

---

## 6. 筆電 2：設定精靈、加攝影機、打開區網

在**筆電 2 本機**的瀏覽器（`http://127.0.0.1:8000`）做。第一個 PIN **只能在筆電 2 本機設**，從筆電 1 設會被擋。

1. **打開設定精靈**：按標題列的「設定精靈」（第 3 節關掉的那個）：
   1. **PIN**：在「設定管理 PIN 碼（6~12 位數字）」輸入兩次，按「下一步：接攝影機 →」。第 3 節已經設過的話照畫面往下。**PIN 不要寫進任何文件或留言。**
   2. **攝影機**：見下一步。
   3. **模式**：選「🦺 安全帽模式」。
   4. **規則**：產品預設已經有一條「Hard hat required on site」（要戴安全帽）。為了之後驗重裝（第 7 節 F），**用打字加一條自己的規則**，例如「有人沒戴安全帽超過 5 秒就警告」，按檢查，卡片出來後啟用。不想現在加就按「略過，保留目前的規則」，之後在主畫面加。
   5. **警報**：按「測試警報」聽一下有沒有聲音。
   6. 看完摘要，按「完成設定」。
2. **加攝影機**（精靈第 2 步，或之後按「新增攝影機」）：
   - 品牌選 **Hikvision**，IP 填 **`192.0.2.1`**，埠填 **`8554`**（SayGuard 預設是 554，一定要改），通道填 **1**，帳號密碼留空。
   - 先按「測試連線」，看到一張畫面後，**幫攝影機取個名字**，再按「加入攝影機」。
   - 再用同樣方式加入通道 **2**，以及 **House Frame 的通道**。用 A15 素材包就加第 **5** 路 `Framing`，自己做素材則照第 2 節第 6 步確認。
   - 也可以按「列出 NVR 通道」（最多約一分半），勾要的幾路，按「加入勾選的通道」。
3. **確認牆上有畫面**：加入的幾格要有影像。筆電 1 的畫面上方會顯示筆電 2 已連上，那幾格的接收端數字會變 1。
4. **打開區網存取**：按標題列的「PIN 防護」，登入後會打開「PIN 與存取」，按「**開啟區網存取**」。畫面會說 SayGuard 正在重新啟動，頁面會自己重新連上（大約 5 秒）。
5. **從筆電 1 連進來**：在筆電 1 的瀏覽器開 **`http://192.0.2.2:8000`**，輸入 PIN 登入，應該看到跟筆電 2 一樣的 dashboard。
   - PIN 連續輸錯 5 次，那台電腦會被鎖 5 分鐘。
   - 忘記 PIN：在筆電 2 用開始功能表的「Reset SayGuard PIN」重設。

---

## 7. 這次要確認的項目

**怎麼記錄**：每一項做完就勾。截圖、錄影直接拖進對應 issue 的留言（截圖前把使用者名稱、通知擋掉）。最後在 #1 貼一則總結：哪些過了、哪些沒過、沒過的看到什麼。晶片的效能數字（FPS、延遲、晶片負載百分比）只能貼在 issue 留言裡，不能寫進 repo 的檔案。

### A. 筆電 2 安裝（貼 #50、#51、#55、#56）

- [ ] 安裝前檢查只有預期的提醒（沒接晶片時說找不到 UGen300，加上 USB-C 提醒），沒有擋下。截「Before you install」那個框。
- [ ] 驅動頁選了 ASUS zip，沒有跳「不是測過的驅動」警告；Windows 問的時候按了「安裝」；完成頁有提醒開「Hailo USB FW Update」。截這三個畫面。
- [ ] 安裝沒有停在「within 150 s failed」；`sc.exe query sayguard` 是 `RUNNING`；瀏覽器自動打開了 dashboard；「設定 → 應用程式」裡有 SayGuard。
- [ ] 還沒接晶片時，狀態頁說找不到 UGen300（或驅動相關的說明），dashboard 沒有當掉（第 3 節第 11 步的截圖）。
- [ ] 8000 埠只有 SayGuard 在聽；11434 沒有人聽，或只聽 `127.0.0.1:11434`（聽 `0.0.0.0` 或區網位址才算不過）：
  ```powershell
  netstat -ano | findstr ":8000 :11434"
  ```
  8000 那行的 PID 要是 SayGuard 的 python（工作管理員「詳細資料」可以對 PID）。

### B. 晶片（貼 #52）

- [ ] 裝置管理員顯示「UGen300 USB AI Accelerator」（不是一直停在 Loader）；韌體已更新，或工具說已是最新。
- [ ] `hailortcli scan` 找得到裝置，`hailortcli fw-control identify` 顯示 `HAILO10H`。
- [ ] `-Step Models` 每個檔都是 OK，服務有重新啟動。
- [ ] 狀態頁（標題列「白話狀態」）說晶片在加速偵測，沒有紅燈。
- [ ] 筆電 2 插著電蓋上螢幕不會睡著；「設定 → Windows Update」寫「已暫停」；防火牆規則符合第 5 節第 4 步。

### C. 兩台互連（貼 #46）

- [ ] 筆電 1 雙擊捷徑後，**1 分鐘內 8 格都是 LIVE**。
- [ ] 筆電 2 用「新增攝影機」或「列出 NVR 通道」加入通道 1、2（加上 House Frame 那一格，共 3 格），**這幾格都有影像**；筆電 1 顯示筆電 2 已連上。
- [ ] **兩台並排錄一段影片**（手機錄就可以）：筆電 1 的 camsim 畫面和筆電 2 的 dashboard 同時入鏡，兩邊畫面上燒進去的時鐘要對得上。
- [ ] 在筆電 1 某一格按「拔線」：**大約 10 秒內，筆電 2 跳出那台攝影機的斷線警報**；按「接回」：**筆電 2 自己接回來**，不用動任何東西。
- [ ] **拔掉兩台之間的網路線，等至少 15 秒再插回**：筆電 1 顯示筆電 2 斷開、又連上；筆電 2 的攝影機也自己接回。兩邊都不用重開程式。
- [ ] 關掉 camsim 視窗後，工作管理員裡**沒有 mediamtx 或 ffmpeg**。
- [ ] 筆電 1 的畫面上沒有任何晶片數字。

### D. 偵測、複核和語音（貼 #52）

- [ ] House Frame 那一格，沒戴安全帽的人身上出現紅框（框上的字是英文，例如 `no hat?`，警報成立後會顯示規則名稱和秒數），並跳出安全帽警報。
- [ ] 警報上的複核標記從「複核中…」變成「複核確認」或「已濾除誤報」。第一次會比較久，因為要先載入 CLIP。如果一直是「未檢查」，看狀態頁是不是說缺模型檔。
- [ ] 狀態頁沒有出現「語音辨識的模型檔 Whisper-Small.hef 找不到」「語言模型的模型檔 Qwen2.5-1.5B-Instruct.hef 找不到」，也沒有「語音辨識需要的軟體還沒安裝」「語言模型需要的軟體還沒安裝」（英文介面是 “…is missing”、“The software … needs is not installed”）。
- [ ] **用講的加規則**（在筆電 2 本機）：按標題列「EN」切成英文，按住「Hold to talk」用英文講一條規則，例如 “Warn me if anyone is not wearing a hard hat for more than ten seconds”。放開後，轉出來的字會填進規則欄，接著自動產生規則卡片；卡片出來時，麥克風旁會顯示「Heard on hailo」（語音在晶片上跑；B16 起畫面不顯示耗時，中文介面是「辨識完成（hailo）」）。
  - **卡片上的解析方式要是「LLM + checker」才算過**，表示語言模型在晶片上跑。是「Rule extractor」的話，代表語言模型沒跑成、改用內建的簡單解析；這種卡片內容常常一樣對，所以**不能算過**。
  - 第一次要先把模型載進晶片，可能跳「The server took too long to answer」或「The speech model cannot load right now…」，或卡片是「Rule extractor」。這時看狀態頁，等語言模型和語音那兩行不再寫 “…is loading”，再重試：規則欄的字還在就再按一次「Check」，字沒出來就再講一次。**第二次還是這樣才算沒過**，把卡片上的說明、狀態頁語音和語言模型那兩行抄下來貼 #52。
  - 用手機的碼錶記下從放開按鈕到卡片出來大約幾秒（畫面不顯示耗時）。秒數只寫在 #52 的留言，不要寫進 repo。卡片不用啟用。
- [ ] 轉錄和產生規則的時候，看牆上的攝影機格子（語音、語言模型和偵測器共用晶片）：**畫面頓一兩秒可以接受**；超過 10 秒不動、之後紅框不再出現，或狀態頁出現 “The UGen300 stopped answering; SayGuard is reconnecting”、“The UGen300 that speech recognition（或 the language model）uses stopped answering”（中文介面是「UGen300 暫時沒有回應」），就算沒過。記下頓了幾秒；沒過的話，把狀態頁晶片那一行和那段時間的 log（位置見下面 F 的拔插晶片）貼 #52。
- [ ] **長一點、吵一點的錄音**（demo 現場比較吵，看噪音會不會讓轉錄拖很久）：還是英文介面，旁邊放一段吵雜的聲音（例如手機播人聲很多的影片），按住「Hold to talk」講 15～20 秒（同一句講兩三次也可以）。卡片內容對不對都沒關係；攝影機格子和狀態頁的判斷跟上一項一樣，記下頓了幾秒。測完按「中文」切回中文。
- [ ] **服務身分測試**（C3，貼 #54）：上面幾項都做完、牆上畫面正常之後，在筆電 2 用系統管理員的 PowerShell 跑：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File E:\sayguard\test_service.ps1 -Log C:\c3.txt
  ```
  - **不要加 `-Remove`**，加了會把安裝檔註冊的服務刪掉。
  - log 寫在 `C:\c3.txt`（不寫到桌面：桌面有 OneDrive 備份時，`$HOME\Desktop` 可能不存在，log 會寫不出來）。
  - 每一行會印 PASS、FAIL 或 SKIP。開頭和結尾各有一行 SKIP 是預期的（服務本來就註冊著、跑完留著）；驗收 2 的「sc query 查不到測試服務」在筆電 2 不適用，因為服務是安裝檔註冊的。
  - 最後它會停掉服務，再用 `hailortcli scan` 看晶片拿不拿得到，所以跑完服務是停著的：打 `Start-Service sayguard`，等 dashboard 回來再往下做 E。
  - 如果只有 `hailortcli scan` 那一行是 FAIL：趁服務還停著，自己打一次 `hailortcli scan`，看有沒有列出一個裝置，一起記下來（腳本比對的輸出格式還沒在真的晶片上看過）。只寫「有／沒有列出裝置」和輸出的格式，**裝置編號不要貼**。
  - 把 `c3.txt` 的內容和你的結論（服務身分能不能用）貼 #54。

### E. 從筆電 1 連進來、冷開機（貼 #52）

- [ ] **沒登入時拿不到資料**：在筆電 1 開一個 **InPrivate 視窗**（Edge 按 Ctrl+Shift+N；一般視窗登入過一次，30 天內都不用再登入，就測不出來），開 `http://192.0.2.2:8000/api/state`。要看到被擋的回應（內容有 `login_required`，狀態碼 401），而不是一大串攝影機資料。
- [ ] 筆電 1 開 `http://192.0.2.2:8000`，用 PIN 登入，看得到 dashboard。
- [ ] **冷開機第 1 次**：在筆電 2 用系統管理員的 PowerShell 跑 `shutdown /s /full /t 0`，關好後再按電源開機。**不要用開始功能表的「關機」**：Windows 11 預設有「快速啟動」，那樣關機其實是休眠，服務不會真的重新啟動，測不到驗收要的情況。開機後**不碰筆電 2**（不用登入 Windows）。從筆電 1 一直重新整理 `http://192.0.2.2:8000`，**記下從按電源到連得上花了幾分鐘**。連上後，狀態頁要顯示晶片正常、收得到筆電 1 的串流。
- [ ] **冷開機第 2 次**：用同樣的方式再做一次，結果一樣。
- [ ] 每次冷開機後，在筆電 2 打 `Get-NetConnectionProfile`，有線網卡還是 `Private`。變成 `Public` 的話記下來，再照第 10 節改回去。
- 驗收寫「3 分鐘內」，文件寫延遲啟動要 3～4 分鐘，所以**實際花幾分鐘一定要記**。超過 3 分鐘的話，lead 再看要改驗收還是改服務的啟動方式。

### F. 選做（有時間再做）

- [ ] **拔插晶片**（貼 #60）：SayGuard 在跑的時候，拔掉 UGen300 再插回，做兩次。狀態頁應該會從「找不到 UGen300」或「準備中」回到正常，不用重開 SayGuard。記下每次從插回到正常大約多久、狀態頁說了什麼。
- [ ] **開機時不接晶片，開好再插**（貼 #60）：看會不會自己接上。
- 上面兩項要附 log：SayGuard 的 log 在 `C:\ProgramData\SayGuard\logs`，這個資料夾只有系統管理員能開，所以用系統管理員的 PowerShell 看。把每次拔插前後的幾行（偵測停下 → 重新接上）複製貼到 #60。
- [ ] **重裝**（貼 #56）：再跑一次同一個安裝檔（**直接再裝，不要先解除安裝**）。裝完攝影機、你在第 6 節打的那條規則、PIN 都還在，服務自己起來。
- [ ] **手機**（貼 #37，B10 驗收 3）：用手機自己的熱點，這個網路上只有那支手機。
  1. 筆電 2 暫時打開 Wi-Fi，連上手機的個人熱點；
  2. 在筆電 2 把這個 Wi-Fi 網路設成「私人網路」；
  3. 筆電 2 打 `ipconfig`，看 Wi-Fi 那張網卡的 IPv4；
  4. 手機瀏覽器開 `http://<那個位址>:8000`，用 PIN 登入，手機版面正常、看得到即時警報。
  5. 測完筆電 2 斷開熱點、關掉 Wi-Fi。

  手機的位址不要寫進留言或 repo。不要用學校或公共的 Wi-Fi 做這項。

### 這次不測的

- 筆電 1 用 A15 素材包連送 8 路 1 小時（#46）。
- #60 的服務模式腳本測試和負載測試、8 小時連跑（C14，12/7 晚上）、倉儲模式（決賽用錄影展示）。

---

## 8. 測完收尾

1. **筆電 1**：按「全部停止」或關掉 camsim 視窗，確認工作管理員沒有 mediamtx、ffmpeg。
   - 這台之後還要彩排，固定位址、電源設定、防火牆規則可以先留著。要回到平常用的網路時，網卡要改回自動取得（`乙太網路` 換成你的網卡名稱，系統管理員的 PowerShell）：
     ```powershell
     Remove-NetIPAddress -InterfaceAlias "乙太網路" -IPAddress 192.0.2.1 -Confirm:$false
     Set-NetIPInterface -InterfaceAlias "乙太網路" -Dhcp Enabled
     ```
     電源改回來：「設定 → 系統 → 電源」把睡眠和關螢幕的時間改回原本的值。
2. **筆電 2**：SayGuard **留著不要解除安裝**。解除安裝預設會把攝影機、規則、PIN、警報一起刪掉；一定要解除安裝的話，用系統管理員的 PowerShell 跑 `& "C:\Program Files\SayGuard\unins000.exe" /VERYSILENT /KEEPDATA` 保留資料。
3. **晶片搬回共用機**（隊長，或隊長授權的人）：
   - 先在筆電 2 用**系統管理員**的 PowerShell 停服務，等它停好再拔晶片：
     ```powershell
     Stop-Service sayguard
     ```
     **不要直接結束 SayGuard 的程式**，強制結束會讓晶片重置。停止最多可能要 90 秒。
   - 插回共用機後，在共用機的 PowerShell 先 `env.ps1 <你的名字>`，看 `chip jobs --all` 沒有別人的工作，再用 `chip run -- hailortcli fw-control identify` 確認認得到（在筆電 2 更新過韌體的話，也看一下版本）。
   - 在 #1 說晶片回到共用機了，讓 a1 繼續跑晶片工作。
4. **貼結果**：照第 7 節，各項貼到對應的 issue，#1 貼總結。

---

## 9. 這次測試以外，要記得的事

- 筆電 2 之後要換新版，就直接跑新的安裝檔蓋過去，資料會保留。不過目前只測過同版本重裝（0.1.0 蓋 0.1.0），換版本號的升級還沒測過，換之前先告訴 lead。
- 安裝檔每次安裝都會檢查 C: 有沒有 18 GB；彩排兩週後，SayGuard 自己存的警報圖也會佔空間，裝最終版前先確認。
- Windows Update 暫停 35 天，12/19 前要再跑一次 `-Step Updates`。

---

## 10. 出問題時

| 狀況 | 怎麼辦 |
|---|---|
| 筆電 1：雙擊後什麼都沒出現 | 在 PowerShell 跑 `python C:\sayguard\tools\camsim\camsim.py`，它會印出哪裡出錯，例如找不到 mediamtx 或 FFmpeg |
| 筆電 1：說找不到資料夾、或想用 `D:/ugen-work` | `SAYGUARD_WORK` 沒設好，重跑 `setx` 後開新的 PowerShell |
| 筆電 1：說 FFmpeg 沒有 libx264／libx265 | PATH 上先找到了另一個 FFmpeg；在 `CAMSIM_ARGS` 加 `--ffmpeg C:\sayguard-work\tools\ffmpeg\bin\ffmpeg.exe` |
| 筆電 1：某一格一直 OFFLINE 或 STARTING | 那一路的 FFmpeg 在重試；`python C:\sayguard\scripts\fake_cameras.py --status` 看 `last_error` |
| 筆電 1：9980 或 9990 埠被佔用 | 上一次沒關乾淨：`python C:\sayguard\scripts\fake_cameras.py --shutdown` |
| 筆電 2 連不到筆電 1（測試連線失敗） | 位址、網路線、筆電 1 的防火牆規則；mediamtx 第一次問防火牆時按了取消的話，到 `wf.msc` 的「輸入規則」把 mediamtx 的封鎖規則刪掉或改成允許 |
| 筆電 2 牆上格子沒有畫面、狀態頁說攝影機斷線 | 先看狀態頁的晶片那行：晶片沒接好、韌體沒更新、或模型沒放，偵測器起不來就不會出畫面 |
| 裝置管理員一直是「UGen300 USB Loader」 | 等一兩分鐘；開「Hailo USB FW Update」更新韌體後重開機；還是不行就拔插 USB-C，或換一個機身 USB-C 孔 |
| `hailortcli` 出現 `LIBUSB_ERROR_ACCESS` | 晶片還在載入，或 SayGuard 正在用晶片；先 `Stop-Service sayguard` 再試，試完 `Start-Service sayguard` |
| 找不到 `hailortcli` 這個指令 | 驅動安裝改了 PATH，開一個新的 PowerShell 再試 |
| 狀態頁：「HailoRT is installed, but the UGen300's USB driver…」 | 驅動或 Hailo 服務沒在跑：重開機，不行就再跑一次安裝檔的驅動步驟 |
| 狀態頁：「The detection model file is missing」 | 偵測器 HEF 沒放好：重跑 `-Step Models` |
| 狀態頁：「Another program is using the UGen300」 | 有別的程式開著晶片（hailortcli、Python、hailo-ollama），關掉它 |
| 狀態頁：「The speech model file Whisper-Small.hef is missing」或「The language model file Qwen2.5-1.5B-Instruct.hef is missing」 | 隨身碟的 `models\genai\` 少了這個檔或檔名不對：補好、重做 `SHA256SUMS.txt`，再跑一次 `-Step Models`。不要照狀態頁說的自己複製進 `C:\ProgramData\SayGuard\models\genai`（第 4 節第 7 步） |
| 用講的：「The server took too long to answer」「The speech model cannot load right now…」，或卡片是「Rule extractor」 | 第一次要先把模型載進晶片，比較久：等半分鐘再按一次「Check」或再講一次。第二次還是這樣，截圖、抄下狀態頁語音和語言模型那兩行，貼 #52 |
| 安裝檔說「within 150 s failed… SayGuard is not fully installed」 | 這是失敗：截圖貼 #50。看 `sc.exe query sayguard`，等一兩分鐘再開桌面的「SayGuard Dashboard」；開得了就照常往下測，開不了就再跑一次安裝檔 |
| 冷開機後服務好像沒重新啟動 | 用 `shutdown /s /full /t 0` 關機，不要用開始功能表的「關機」（快速啟動會讓它變成休眠） |
| 筆電 1 開不了 `http://192.0.2.2:8000` | 筆電 2 的網路類別是不是 `Private`（`Get-NetConnectionProfile`）；區網存取有沒有打開；冷開機後是否已經等滿 3～4 分鐘 |
| 網路類別變成 `Public` | 系統管理員 PowerShell：`Set-NetConnectionProfile -InterfaceAlias "乙太網路" -NetworkCategory Private`（換成你的網卡名稱），並記下來 |
| 忘記 PIN | 在筆電 2 用開始功能表的「Reset SayGuard PIN」 |
