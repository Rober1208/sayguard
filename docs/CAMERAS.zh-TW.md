[English](CAMERAS.md) | 繁體中文

# 模擬攝影機與解碼確認

沒有真的攝影機或 NVR 時用的兩支腳本：

- `scripts/fake_cameras.py` 用常見攝影機品牌的網址送出 RTSP 串流，SayGuard 的攝影機對話框用品牌範本就連得上。它是開發和測試台，決賽時也跑在展示筆電 1 上，把串流送給筆電 2。
- `scripts/check_codecs.py` 檢查 OpenCV 內建的 FFmpeg（SayGuard 解碼用的就是它）：授權、H.264／H.265 解碼、RTSP 傳輸方式，以及讀很多路 H.265 串流的 CPU 負擔。

RTSP 串流由 mediamtx（MIT 授權）提供；每一路由一個 FFmpeg 行程推進去。mediamtx 和這個 FFmpeg 都不放進 SayGuard 安裝檔。

## 1. 工具（只要準備一次）

| 工具 | 從哪裡下載 | 放在 |
|---|---|---|
| mediamtx（測過：v1.21.3） | [github.com/bluenviron/mediamtx/releases](https://github.com/bluenviron/mediamtx/releases)，例如 `mediamtx_v1.21.3_windows_amd64.zip` | `<工作目錄>/tools/mediamtx/mediamtx.exe` |
| 有 libx264、libx265 的 FFmpeg（只給測試台用） | 任何這種建置，例如 [BtbN FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds/releases) 的 `ffmpeg-n8.1-latest-win64-gpl-8.1.zip`，或 `winget install Gyan.FFmpeg` | `<工作目錄>/tools/ffmpeg/bin/ffmpeg.exe`，或放在 `PATH` 上 |

工作目錄是 `SAYGUARD_WORK`（預設 `D:/ugen-work`，見 [SETUP.zh-TW.md](SETUP.zh-TW.md)）。兩支腳本找工具的順序：`--ffmpeg`／`--mediamtx`，再來是環境變數 `SAYGUARD_FFMPEG`／`SAYGUARD_MEDIAMTX`，再來是 `PATH`，最後是工作目錄的 `tools/` 資料夾。`PATH` 排在前面：電腦的 `PATH` 上如果有一支沒有 libx264／libx265 的 FFmpeg（例如裝好的 SayGuard 用的 LGPL 建置，見第 10 節），測試台會拒絕啟動並說明原因；這時用 `--ffmpeg` 或 `SAYGUARD_FFMPEG` 指到測試台用的那支。mediamtx 的 zip 最上層就是 `mediamtx.exe`；FFmpeg 的 zip 解開後是一個以建置命名的資料夾（例如 `ffmpeg-n8.1-latest-win64-gpl-8.1/bin/ffmpeg.exe`）：把那個資料夾改名成 `tools/ffmpeg`，路徑才會符合上表。測試台的 FFmpeg 是 GPL 建置，因為 x264／x265 編碼器是 GPL；它只用來產生測試串流，絕不隨產品出貨。兩支腳本只需要 Python 加上 `pip install opencv-python numpy pyyaml psutil`（psutil 是量負載用的）；完整的 `requirements.txt` 已經包含它們。

mediamtx（經代理的品牌則是 Python）第一次在網路上監聽時，Windows 防火牆會問要不要允許。要讓另一台電腦（筆電 2）連進來，就在筆電 2 連進來的那種網路上允許（Windows 認不出的網路，例如直接接的網路線，算公用網路）；只在本機用的話允不允許都可以。如果當時按了取消，或只允許在私人網路上，Windows 可能已經存了封鎖這個程式的規則（後者是封鎖公用網路），之後不會再問：到 Windows Defender 防火牆的輸入規則（`wf.msc`）裡找到它們，通常一個程式有兩條（TCP 和 UDP），刪掉或改成允許。規則是照程式分的，要看每條規則的程式路徑。`python.exe` 和 `pythonw.exe` 是兩個不同的程式；用 venv 時，真正在監聽的是建立這個 venv 的那個 Python，不是 venv 裡的 `Scripts\python.exe`。模擬攝影機在跑的時候，下面這行會列出在 RTSP 埠（`--port`，預設 8554）監聽的程式：

```powershell
Get-NetTCPConnection -LocalPort 8554 -State Listen | ForEach-Object { (Get-Process -Id $_.OwningProcess).Path }
```

## 2. 快速開始

工作目錄預設是 `D:/ugen-work`。電腦沒有 D 槽時，先用 `setx SAYGUARD_WORK C:/sayguard-work` 設定另一個，然後關掉這個終端機，下面的步驟都在新開的終端機裡做：`setx` 不會改到已經開著的終端機（VS Code 這類編輯器裡的終端機，要把整個編輯器重開）。`echo $env:SAYGUARD_WORK` 可以看目前這個終端機的值。

```powershell
python scripts/fake_cameras.py --brand hikvision --channels 4 --codec h265 --user admin --password demo-pass
# 另開一個終端機：
python scripts/check_codecs.py                                        # 授權、解碼器、傳輸方式
python scripts/fake_cameras.py --status
python scripts/fake_cameras.py --stop cam3
python scripts/fake_cameras.py --start cam3 --codec h264              # 重開，改成 H.264
python scripts/check_codecs.py --grab --user admin --password demo-pass   # 每支攝影機存一張 PNG：H.265 和 H.264
python scripts/fake_cameras.py --shutdown                             # 或在第一個終端機按 Ctrl+C
```

啟動時腳本會用這台電腦的位址印出每一路的主碼流和子碼流網址。在 SayGuard 的攝影機對話框（屬於 CCTV 整合，`sayguard/cctv.py`）選品牌，輸入這個位址加埠號 8554（`192.0.2.10:8554`；範本預設 554，所以要自己打埠號，或用 `--port 554` 執行），再填帳號、密碼和通道。要一次加好幾路，就不用選通道，改按「列出 NVR 通道」（B9，#36）：它只驗一次帳號密碼，列出每一路的畫面，勾選的通道會一起加入。VLC 這類 RTSP 播放器可以直接開印出來的網址。沒給 `--user`／`--password` 時誰都可以讀串流。印出來的是這台電腦位址清單裡的第一個；兩台筆電用網路線連時要填哪個位址，見第 5 節。

`check_codecs.py --grab` 透過 `sayguard.sources.VideoSource` 讀執行中實例的每一路送出中的通道，把 `<攝影機>_<編碼>.png` 和 `grid.png`（所有攝影機排成一張圖）存到 `<工作目錄>/b2_evidence`（用 `--out` 改）。沒有實例在跑時，它會自己開兩路（一路 H.264、一路 H.265），用完再關掉。`--codec h264` 只抓這種編碼；執行中的實例沒有送這種編碼時，它會告訴你要切換哪一路。

## 3. 品牌和網址

路徑照 SayGuard 攝影機對話框的品牌範本（`sayguard/cctv.py`，屬於 CCTV 整合）。`generic` 是測試台自己的格式，不是範本：在對話框裡把它的完整網址當成自訂網址輸入。`N` 是通道。

| `--brand` | 主碼流 | 子碼流 | 提供方式（預設 `--auth basic`） |
|---|---|---|---|
| `hikvision` | `/Streaming/Channels/N01` | `/Streaming/Channels/N02` | mediamtx 直接提供 |
| `uniview` | `/unicast/cN/s0/live` | `/unicast/cN/s1/live` | mediamtx 直接提供 |
| `generic` | `/chN/main` | `/chN/sub` | mediamtx 直接提供 |
| `dahua` | `/cam/realmonitor?channel=N&subtype=0` | `...&subtype=1` | 經代理 |
| `xmeye` | `/user=U&password=P&channel=N&stream=0.sdp` | `...&stream=1.sdp` | 經代理 |
| `hanwha` | `/profile1/media.smp` | `/profile2/media.smp` | 經代理，每路一個埠 |
| `vivotek` | `/live.sdp` | `/live2.sdp` | 經代理，每路一個埠 |

為什麼有些品牌要經代理（用 mediamtx v1.21.3 確認過）：

- **Dahua**：mediamtx 比對路徑前會丟掉查詢字串，所以 `/cam/realmonitor?channel=1&subtype=1` 和 `?channel=2&subtype=0` 全都會變成同一個路徑 `cam/realmonitor`。
- **XMEye**：mediamtx 拒絕這種路徑：名稱「只能有英數字、底線、點、減號、斜線」，而這些路徑有 `=` 和 `&`。
- **Hanwha、VIVOTEK**：範本路徑裡沒有通道。第 N 路聽在埠號 + N - 1（8554、8555……），就像不同位址上的不同攝影機。在攝影機對話框裡，每一路都當成一支獨立的攝影機：cam2 輸入 `位址:8555`，通道維持 1。

代理是 `fake_cameras.py` 的一部分，會把 RTSP 請求的網址改寫成該通道在 mediamtx 上的路徑。XMEye 把帳密放在路徑裡，代理會和 `--user`、`--password` 比對，相符才代替讀取端登入 mediamtx。經代理的串流只走 RTSP over TCP（RTP 走在 RTSP 連線裡），OpenCV 和 SayGuard 本來就會先要求 TCP。由 mediamtx 直接提供的串流也支援 UDP，可用 `--tcp-only` 關閉，或用 `--rtp-port` 指定 RTP 埠。

其他要知道的行為：

- 主碼流和子碼流是同一個畫面：編碼一次，送到兩個路徑。`--no-main` 只送子碼流。
- 預設用 HTTP Basic（`--auth basic`）。mediamtx 只接受英數字和 `! $ ( ) * + . ; < = > [ ] ^ _ - { } @ # &`。帳號或密碼含有逗號、空白等其他字元時，腳本會拒絕啟動。
- 要模擬 Hikvision 或 Dahua 的 RTSP Digest 登入，可用 `--auth digest`（MD5）或 `--auth digest-sha256`。兩者都要給 `--user` 和 `--password`，帳密可以包含特殊字元，但不能有換行、Tab 等控制字元。XMEye 的帳密在路徑裡，只能用 `--auth basic`。
- 選 Digest 時，各品牌的連線都經代理驗證。每條連線各有一個 `nonce`，讀取端必須在收到挑戰的同一條連線上回應。`OPTIONS` 免登入，同一條連線驗證成功後不必再驗。代理用每次啟動時產生的專用帳密登入 mediamtx。
- 在 GOP 中間連進來的讀取端，到下一個關鍵幀之前看到的是灰畫面（最多兩秒；GOP 是幀率的兩倍）。不讓每個用戶端從關鍵幀開始的真實攝影機也是這樣。FFmpeg 的 H.264 解碼器會等到關鍵幀才輸出畫面；H.265 解碼器則會輸出這些灰畫面。SayGuard 的攝影機對話框（`/api/cameras/test`）會跳過大部分是這種灰色填補的畫面，顯示第一張完整的畫面；大約再讀 5 秒（串流卡住時再加一次讀取逾時）還沒等到，就顯示最不灰的那張（見第 5 節）。

## 4. 選項

| 選項 | 預設 | 意思 |
|---|---|---|
| `--brand` | `hikvision` | 網址格式，見上節 |
| `--channels` | 4 | 攝影機數，或 NVR 通道數 |
| `--codec` | `h264` | `h264`、`h265`，或輪流套到各路的清單（`h264,h265`） |
| `--user`、`--password` | 無 | 讀取端要用的登入 |
| `--auth` | `basic` | 登入方式，可選 `basic`、`digest`（MD5）或 `digest-sha256`。兩種 Digest 都要給 `--user` 和 `--password` |
| `--port` | 8554 | RTSP 埠（每路一個埠的品牌：第一個埠） |
| `--listen` | 所有網路介面 | 接受 RTSP（以及 UDP 的 RTP）的位址；`127.0.0.1` 只在這台電腦上 |
| `--tcp-only` | 關 | RTSP 只走 TCP，不開 UDP 埠（經代理的品牌本來就只走 TCP） |
| `--rtp-port` | 8000 | 直接提供的品牌用的 UDP RTP 埠，要是偶數（mediamtx 的要求）；RTCP 用下一個埠 |
| `--size`、`--fps` | `640x360`、15 | 畫面大小和幀率（常見的子碼流）；fps 1 到 120 |
| `--bitrate` | 依編碼和大小 | 每路 kbit/s |
| `--input` | 見下方 | 影片檔、資料夾、萬用字元、`testsrc` 或 `webcam`；可重複給 |
| `--names` | 無 | 接在 `camN` 後面的標籤，逗號分隔 |
| `--mode` | `live` | `live` 或 `copy`（第 6 節） |
| `--font`、`--font-scale` | Windows 用 Arial，1.0 | 疊字字型；1.0 = 畫面高度的十分之一 |
| `--encoder-h264`、`--encoder-h265` | `libx264`、`libx265` | 改用其他 FFmpeg 編碼器 |
| `--control-port` | 9980 | 控制和狀態 API 的 127.0.0.1 埠 |
| `--status-file` | `<工作目錄>/fake_cameras/status.json`（換了控制埠時是 `status-<控制埠>.json`） | 每秒寫一次的狀態檔 |
| `--duration` | 直到停止 | 跑這麼多秒後結束 |

輸入：沒給 `--input` 時，各路輪流播工作目錄裡的錄影（`videos/streams/cam*.mp4`，沒有就用 `videos/site/*/Camera_*.mp4`，見 [VIDEO_SOURCES.zh-TW.md](VIDEO_SOURCES.zh-TW.md)），循環播放並縮放成 `--size`；都沒有時改用合成測試圖（FFmpeg `testsrc2`，每路色調不同），所以乾淨的電腦也跑得起來。`testsrc2` 會在左上角畫一個自己的小計時器，有一部分被名稱框蓋住；展示時請用錄影，讓疊字的時鐘是畫面上唯一的時鐘。

webcam（Windows，#138）：`--input webcam` 會送出環境變數 `CAMSIM_WEBCAM` 指定的 DirectShow 攝影機，名稱照 `ffmpeg -hide_banner -list_devices true -f dshow -i dummy` 印出來的寫（也可以直接給 `--input dshow:video=名稱`）。它是即時讀取、不循環，一樣縮放成 `--size`、加同樣的疊字；`CAMSIM_WEBCAM_OPTS` 可以加 FFmpeg 的輸入選項，例如 `-video_size 1280x720`。第 N 路拿第 N 個輸入，所以要放在影片檔後面，並多給一路（展示：12 支影片，webcam 是第 13 路）；會讓它沒被用到、或被兩路同時打開的設定，以及 `--mode copy`，都會被拒絕。拔掉時，它的 FFmpeg 會結束或停止送畫面；不管哪一種，這一路都會退避重開（10 秒沒有新畫面就當成停了），插回後用名稱重新打開。展示的步驟在 [DEMO_CHECKLIST.zh-TW.md](DEMO_CHECKLIST.zh-TW.md)。

日誌和產生的 mediamtx 設定檔在 `<工作目錄>/fake_cameras/run-<控制埠>/`（用 `--run-dir` 改）。設定檔裡的 `--password` 是明文，腳本結束時會刪掉；腳本被強制結束時會留下來。其他選項：`--no-main`（第 3 節）、`--loop-seconds`（第 6 節）。

數值超出範圍時，腳本會立刻停下，訊息裡寫出是哪個選項和它的範圍：埠號 1 到 65535（每路一個埠的品牌，最後一路的埠也要在範圍內），`--rtp-port` 要是偶數，`--fps` 1 到 120，`--channels` 1 到 64，`--size` 的寬和高要是偶數、至少 16，`--font-scale` 大於 0，`--loop-seconds` 大於 0、最多 3600（copy 模式下循環至少一幀長），`--bitrate` 和 `--duration` 不能小於 0。

用 GUI 版的 `pythonw.exe` 啟動時（例如從自己建的桌面捷徑），腳本和它的 mediamtx、FFmpeg 都不會開主控台視窗，腳本也不會印出任何東西，連啟動失敗的原因也不會印：用 `--status` 確認它有在跑（沒在跑的話，用 `python.exe` 跑同一行指令就看得到原因），用 `--shutdown` 結束。Python 安裝目錄裡的 `pythonw.exe`，和 `python -m venv` 建的 venv 裡的，都是 GUI 版。uv 建的 venv 裡的 `pythonw.exe`，有些 uv 版本是主控台程式，會開出一個黑色視窗：捷徑要改指向 GUI 版的。

## 5. 兩台筆電的展示

筆電 1 跑模擬攝影機；筆電 2 跑 SayGuard，在攝影機對話框加入它們。

```powershell
python scripts/fake_cameras.py --channels 8 --codec h265 --names "Gate,Office,Pit,Scaffold,Frame,Welding,Aisle,Dock" --user admin --password demo-pass
```

- **疊字。** 每一路都把名稱（`camN` 加標籤，左上）、筆電 1 的時鐘（到十分之一秒，左下）和幀數（右下）燒進畫面，字高是畫面高度的十分之一，底下墊深色框。時鐘是這一幀編碼的時間，所以筆電 2 的畫面裡就是這個時鐘；兩台的時鐘對準時，差值就是端到端延遲。中文標籤要用有中文字的字型，例如 `--font C:/Windows/Fonts/msjh.ttc`。
- **拔線。** `--stop cam3` 結束這一路的推流：cam3 的讀取端立刻斷線，新連線得到「404 Not Found」，就像 NVR 的某個通道離線。`--start cam3` 重新開始，幀數從 0 重算。真的攝影機被拔線時，讀取端會一直等到讀取逾時；這種情況沒有模擬。`--stop all`／`--start all` 對所有通道。SayGuard 從某一路連續 `streams.offline_after_s`（預設 10 秒）收不到畫面，才記一筆 `system_camera_offline`，畫面回來、持續約 3 秒後再記一筆 `system_camera_online`；更短的空檔不記。空檔會比停的時間長：`--start` 之後這一路要一點時間才重新推流，SayGuard 的讀取端重連也要幾秒（斷線頭 10 秒每秒重試一次，之後才拉長間隔；`offline_after_s` 設得比 10 秒長時，這 10 秒也不會跟著變）。這些是系統事件，不算警報（docs/INTERFACES.md 第 10 節）。在 SayGuard 改了攝影機（pipeline 重建）之後，`offline_after_s` 從重建完成重新算，所以那前後開始的斷線會晚一點記。
- **攝影機對話框的縮圖。** B6（#33）之後，在 SayGuard 的攝影機對話框加 H.265 的通道，縮圖是完整的畫面：測試會等過灰畫面（第 3 節）。人臉打碼開啟時（預設），縮圖整張以馬賽克顯示。
- **負載。** live 模式下筆電 1 自己編碼每一路。跑不動時減少路數、縮小 `--size`，或改用 `--mode copy`（沒有即時時鐘）。
- **確認網路這段通不通。** 從筆電 2 確認：用 VLC 開 `rtsp://admin:demo-pass@<筆電 1>:8554/Streaming/Channels/102`，或在筆電 2 上跑 `python scripts/check_codecs.py --grab --url <這個網址>`（每一路一個 `--url`）；這時在筆電 1 上跑 `python scripts/fake_cameras.py --status` 看得到讀取端。在筆電 1 上用它自己的區網位址做同樣的檢查，只能證明它有在網路上聽：這些封包不會離開這台電腦，所以既不經過防火牆，也不經過網路線。`fake_cameras.py` 第一次在筆電 1 上不加 `--listen 127.0.0.1` 跑時，防火牆會問第 1 節講的問題。
- **直接接網路線。** 沒有 DHCP 伺服器時，兩台筆電都會拿到 169.254.x.x 的位址；腳本不會把這種位址列為這台電腦的位址，Windows 也會把這條連線當成公用網路。請幫兩台的網路線網卡設定同一個子網路裡的固定位址，並在 Windows 給這條連線的網路類型上允許 mediamtx（經代理的品牌還有 Python）。筆電 2 要填筆電 1 網路線那張網卡的固定位址，它在啟動時「this PC:」那一行裡；各路網址、`--status` 和狀態檔用的是那一行的第一個位址，可能是 Wi-Fi 或 VPN。決賽時把筆電 1 的 Wi-Fi 和 VPN 關掉最保險。

## 6. 低負擔模式（量測用）

在同一台電腦上編碼又解碼，會扭曲解碼負載的量測。`--mode copy` 把每一路的循環片段只編碼一次（`--loop-seconds`，預設 20；快取在 `<工作目錄>/fake_cameras/cache/`），之後用 `-c copy` 循環送出，幾乎不吃 CPU。這時疊字是名稱、循環片段內的幀數和「pre-encoded loop」，沒有時鐘。`check_codecs.py --streams` 用的就是這個模式。

## 7. 控制和狀態

API 只聽 `127.0.0.1`（`--control-port`，預設 9980），而且只回應指名 `127.0.0.1`、`localhost` 或 `[::1]` 的請求，所以網頁沒辦法把自己的網域名稱指向這台電腦來連進來（DNS rebinding）。對網路開放的是 RTSP 埠，以及直接提供、沒加 `--tcp-only` 的品牌用的 UDP 埠 `--rtp-port` 和下一個埠；`--listen 127.0.0.1` 讓它們全部只在這台電腦上。mediamtx 自己的 API 也只在 127.0.0.1，而且要用只有執行中的腳本知道的帳密登入。

| 請求 | 作用 |
|---|---|
| `GET /status` | 下面的狀態 JSON（這台電腦上開著的任何網頁都可以讀：唯讀、不含密碼，但有這台電腦的位址（`lan_hosts` 和各個網址）、讀取端的帳號名稱、各個埠和程序 ID） |
| `GET /mediamtx/paths`、`GET /mediamtx/rtspsessions` | mediamtx 的路徑清單和 RTSP 連線清單（`check_codecs.py` 從這裡讀編碼和讀取端的傳輸方式） |
| `POST /channels/<id>/stop` | 停掉一路 |
| `POST /channels/<id>/start` | 開啟一路；可帶 JSON `{"codec": "h264"}` 換編碼 |
| `POST /shutdown` | 全部停掉並結束 |

每個 `POST`，以及兩個 `/mediamtx` 請求，都要帶標頭 `X-Fake-Cameras: 1`：別的網站的網頁送不出來。腳本的 `--stop`、`--start`、`--status`、`--shutdown` 用的就是這個 API，一次只能下其中一個；`--start` 加 `--codec` 時只能給一種編碼。同樣的狀態每秒寫進狀態檔（`--status-file`；預設 `status.json`，換了控制埠時是 `status-<控制埠>.json`；一次整檔替換），結束時再寫一次，`running: false`。腳本被強制結束時寫不了最後這一次：`updated_unix` 比現在早了好幾秒的狀態，請當成已經沒在跑。

### 狀態：頂層欄位

| 欄位 | 意思 |
|---|---|
| `schema` | 這份狀態的格式版本，目前是 1 |
| `running` | 實例停止後為 false |
| `updated`、`updated_unix` | 這份狀態產生的時間（本地 ISO 時間、Unix 秒） |
| `started` | 實例啟動的時間 |
| `brand` | `--brand` |
| `mode` | `live` 或 `copy` |
| `host` | 網址裡用的這台電腦位址（`lan_hosts` 的第一個，沒有就是 127.0.0.1） |
| `listen` | 實例只在某個位址接受連線時，就是那個 `--listen` 位址，否則為 null |
| `lan_hosts` | 別台電腦可以用的這台電腦 IPv4 位址；有 `--listen`（`0.0.0.0` 除外）時只有那個位址，`127.0.0.1` 時別台電腦連不到 |
| `rtsp_ports` | 使用中的 RTSP 埠 |
| `transports` | `["udp", "tcp"]` 或 `["tcp"]` |
| `auth` | 讀取端要登入時為 true |
| `control_port` | 這個 API 的埠 |
| `mediamtx` | `version`、`api_port`（只聽 127.0.0.1）、`pid` |
| `channels` | 每一路一筆，見下表 |

### 狀態：每一路的欄位

| 欄位 | 意思 |
|---|---|
| `id` | `cam1`、`cam2`……（`--stop`／`--start` 用的名字） |
| `channel` | 網址裡的通道號碼 N |
| `name` | 燒進畫面的文字 |
| `codec` | `h264` 或 `h265` |
| `size`、`fps_target` | 畫面大小和標稱幀率 |
| `state` | `starting`、`sending`、`stopped`，或 `restarting`（FFmpeg 結束了；隔一段越來越長的時間重試） |
| `sending` | FFmpeg 在跑而且 mediamtx 收到串流時為 true |
| `readers` | 現在讀這一路的 RTSP 用戶端數（主碼流加子碼流） |
| `frames_sent` | 這次 FFmpeg 執行送出的幀數；live 模式下約等於畫面上的數字（畫面上的從 0 算起，這個數字每秒才更新一次）（copy 模式畫面上是這一幀在循環片段裡的位置） |
| `frames_total` | 實例啟動以來所有執行送出的幀數 |
| `fps` | FFmpeg 回報的送出速率 |
| `bitrate_kbps` | 最近一秒到達 mediamtx 的子碼流位元率 |
| `port` | 這一路的 RTSP 埠 |
| `url_main`、`url_sub` | 給別台電腦用的網址，不含登入（XMEye 的密碼顯示成 `***`） |
| `user` | 讀取端登入用的帳號，或 null |
| `restarts` | FFmpeg 被重啟的次數 |
| `since` | 這次 FFmpeg 執行開始的時間 |
| `last_error` | 最近一次 FFmpeg 失敗的原因，或 null |
| `pid` | FFmpeg 行程編號，或 null |

## 8. check_codecs.py

| 指令 | 做什麼 |
|---|---|
| `python scripts/check_codecs.py` | OpenCV 和 FFmpeg 版本；OpenCV 內建 FFmpeg 的授權；用 OpenCV 解一小段 H.264 和 H.265 範例；`sayguard.sources` 怎麼開串流、走哪種傳輸。授權不是 LGPL，或範例解不出來時，結束碼為 1 |
| `... --grab [--user U --password P]` | 每一路存一張 PNG（第 2 節），附上 mediamtx 回報的編碼和每個讀取端的 RTSP 傳輸方式 |
| `... --grab --url 網址 [--url 網址 ...]` | 每個網址存一張 PNG（`url1.png`、`url2.png`……；兩個以上的網址讀到畫面時還有 `grid.png`），例如從另一台電腦讀。編碼顯示 `?`，mediamtx 回報的編碼那欄是空白，傳輸方式是 `-`：這些只有模擬攝影機自己的控制 API（127.0.0.1）查得到 |
| `... --codec h265 --streams 8 --seconds 60` | 解碼負載（見下）；`--streams 4,8,12,16` 和 `--hwaccel none,any` 每種組合一列 |

授權檢查讀 `cv2.getBuildInformation()`（Video I/O 段落裡有沒有 x264、x265 或 GPL），並掃描 opencv-python 附帶的 FFmpeg 函式庫（Windows 是 `opencv_videoio_ffmpeg*.dll`，Linux 是 `opencv_*.libs/libav*`），找 FFmpeg 編進去的授權字串，以及 `--enable-gpl`、`--enable-nonfree`、`libx264`、`libx265`。

**解碼負載。** 腳本自己用 copy 模式開模擬攝影機（`--mode live` 改成即時編碼），Hikvision 網址，只送子碼流，並且只透過 `sayguard.sources.VideoSource` 讀 N 路，和 pipeline 一樣。先讀 `--warmup` 秒，再量 `--seconds` 秒：

- 讀取端 CPU：check_codecs 行程（所有執行緒，psutil）在量測期間每秒用掉的 CPU 時間，換算成單核的百分比和所有邏輯核的百分比；模擬攝影機在別的行程。「整台電腦 CPU」是全機總量，當作參考；
- 每路解碼幀率，以及掉幀：量測期間模擬攝影機送出的幀數（`frames_total`）減去 VideoSource 解出的幀數，算整體和最差的一路。FFmpeg 每秒才回報一次送出的幀數，所以每路差距在一秒份的幀數以內，是這個數字的解析度，不是真的掉幀；
- 斷線：量測期間離線過的串流數；
- mediamtx 回報的讀取端 RTSP 傳輸方式。

它會印出電腦規格（CPU、核心數、記憶體、作業系統、Python、OpenCV）和一張 markdown 表格（Python 3.11 會把 Windows 11 印成 `Windows-10-10.0.<build>`：build 號 22000 以上就是 Windows 11）；加 `--json` 另存每一列。指令可以原樣重跑：輸入固定、循環片段有快取；數字每次會有些微差異。量到的數字不寫進文件；文件裡要引用的數字一律經過 [FACTS.md](FACTS.md)。

`--hwaccel` 要求 OpenCV 對 VideoSource 開的串流做硬體解碼（`CAP_PROP_HW_ACCELERATION`），做法是在量測期間包住它的開啟參數；不改 `sayguard/sources.py`。表格會列出要求的和 OpenCV 回報實際用的加速方式。

每一列都在自己的讀取行程裡量。硬體解碼器讓這個行程當掉時，那一列會寫明（「reader process crashed」；啟動後超過 `--seconds` + `--warmup` + 120 秒還沒結束則是「reader process hung」），其他列照常量；`--json` 每量完一列就重寫一次檔案。讀取行程印出的訊息（沒有畫面的串流、解碼器的訊息）會在那一列量完後印到 stderr；表格印到 stdout。

`--streams` 一次只量一種編碼，`--grab` 不寫 `--json`：兩者都是選項錯誤（結束碼 2），不會被默默忽略。`--streams` 的模擬攝影機是用 `--tcp-only` 開的，所以它的傳輸方式那一欄看不出 OpenCV 自己會選哪一種；要看這個，請對一個沒加 `--tcp-only` 的實例跑 `--grab`。

沒有 FFmpeg 指令列程式時做不出 H.264／H.265 範例：報告會對這些解碼器印 `NOT verified`，結束碼只看授權。指定的 `--ffmpeg` 不存在或執行不了時是錯誤（結束碼 2）。

數值超出範圍時以選項錯誤結束（結束碼 2），訊息寫出是哪個選項。`--seconds`、`--warmup`、`--settle`、`--timeout` 這幾個秒數最多 86400 秒（一天）。

## 9. 結論

在開發電腦上確認（Windows 11、opencv-python-headless 5.0.0.93、mediamtx v1.21.3）。這次授權檢查用的是上述版本的 headless wheel。開發用的 `requirements.txt` 列的是 `opencv-python`，安裝檔則附另一版 `opencv-python-headless`。發行前請用實際打包的 wheel 跑一次 `check_codecs.py`。那台電腦沒有錄影，所以模擬攝影機播的是合成測試圖；`--streams` 表格上方那一行和 `--json` 的檔案會寫出用的輸入。

- **授權：LGPL。** opencv-python 附帶的 FFmpeg（`opencv_videoio_ffmpeg500_64.dll`）帶著 FFmpeg 的授權字串「LGPL version 2.1 or later」，而且沒有 `--enable-gpl`、`--enable-nonfree`、`libx264`、`libx265` 任何一個；建置資訊的 Video I/O 段落也沒有 x264、x265 或 GPL。單元測試（`tests/test_check_codecs.py`）在每個跑測試的地方重做這項檢查，CI 上檢查的是 Linux 版 wheel：出現 GPL 建置就失敗；有裝 opencv-python 的 wheel、卻找不到它的 FFmpeg 函式庫時也失敗；只有沒裝這種 wheel 的地方才略過。
- **H.265 解得了。** OpenCV 解得了 H.265 和 H.264，不論是檔案還是模擬攝影機的 RTSP 串流。
- **RTSP 走 TCP。** `OPENCV_FFMPEG_CAPTURE_OPTIONS` 沒設定時，OpenCV 會要 FFmpeg 先用 RTSP over TCP，mediamtx 也回報模擬攝影機的每個 VideoSource 讀取端都是 TCP。伺服器拒絕 TCP 時會改走 UDP（用只允許 UDP 的 mediamtx 看到過）。設定這個變數會取代 OpenCV 的選項，這時必須自己加上 `rtsp_transport;tcp`；沒加的話 `check_codecs.py` 會警告。
- **用軟體解碼，硬體解碼沒有幫助。** 沒有特別要求時 OpenCV 用軟體解碼（`CAP_PROP_HW_ACCELERATION` 讀回 NONE），SayGuard 沒有要求，所以目前就是軟體解碼；負載量測裡軟體解碼的每一列，所有串流都以完整幀率解出。`CAP_PROP_HW_ACCELERATION` 設成 ANY 時，OpenCV 在這台電腦選了 D3D11，但 H.265 RTSP 串流幾乎解不出畫面：硬體解碼器回報錯誤（「Failed to execute: 0x80070057」），OpenCV 讀取失敗，VideoSource 一直重連。路數再多時，讀取行程直接當掉（存取違規）。只讀一路時，每次結果不同：同一天裡，有一次每一幀都解出來，另一次一幀都沒有。從檔案讀時，H.265 片段用 D3D11 解得出來，H.264 片段解不出來。可能的部分原因（未證實）是讀取端在 GOP 中間加入，軟體解碼撐得過去（到下一個關鍵幀前是灰畫面）。維持軟體解碼；要再試硬體解碼，得先讓 VideoSource 從關鍵幀開始讀。
- **一次開很多路時，啟動慢。** OpenCV 在同一個行程裡一次只開一個 FFmpeg 擷取（見 `sayguard/sources.py`），所以開八路時，最後一路的第一個畫面比第一路晚好幾秒出現。
- **解碼負載。** 4、8、12、16 路 H.265 子碼流的 CPU 和掉幀數字不放在這裡：它們隨電腦而不同，量到的數字也不寫進文件。請在要評估的電腦上跑第 8 節的指令，它會連同電腦規格印出表格。

## 10. 給安裝檔

安裝檔隨附 BtbN 的 LGPL 版 `ffmpeg.exe`、授權文字和原始碼取得方式。`installer/sayguard-service.xml` 把它的資料夾放在服務 `PATH` 最前面，讓 `sayguard/asr.py` 用它解瀏覽器送來的音訊。開發電腦 `PATH` 上的 `ffmpeg` 可能是測試台的 GPL 版。更新產品用的 FFmpeg 時，請從有日期的 [BtbN release](https://github.com/BtbN/FFmpeg-Builds/releases)（`autobuild-YYYY-MM-DD-HH-MM`，檔名像 `ffmpeg-n8.1.3-35-g<commit>-win64-lgpl-8.1.zip`）下載，不要用會一直換的 `latest`。BtbN 只保留最近 14 個每日建置（每個月最後一個建置保留兩年），所以請把 zip 本身、release 名稱和檔名裡的 FFmpeg commit 跟安裝檔的建置檔案放在一起，不要靠那個頁面。LGPL 建置沒有 x264 和 x265 編碼器（那兩個是 GPL），但用 FFmpeg 自己的解碼器就解得了 H.264、H.265 和瀏覽器的音訊格式（WebM/Opus、Ogg、MP4/AAC、WAV）。這個建置在這裡沒有測過；發行前請用它測一次 `sayguard/asr.py`。影像解碼不需要另外的 FFmpeg：用的是 opencv-python 裡的 LGPL FFmpeg。

## 11. 已知限制

- 主碼流和子碼流是同一個畫面。
- 經代理的品牌，以及使用任一種 Digest 驗證的串流，都只走 TCP。模擬器的 Digest 不提供 `qop`，也不回報 `stale`。廠商文件沒有說明這兩項、`nonce` 的有效時間，或同一條連線登入後是否逐一驗證請求，實機行為仍待確認。
- 代理最多同時接 512 條連線。每個位址的上限只算還沒送出請求的連線（同一個位址最多 16 條）；一條連線只要送過一個請求（OPTIONS 就算），就不再算進這個上限。每個請求都要在開始後 10 秒內送完整（第一個請求是連上後 10 秒內）；兩個請求之間沒有時間限制，因為正在播放的讀取端可能很久不送東西。30 秒都不收資料的讀取端會被斷開。所以網路上只要一台主機開很多連線、每條送一個請求，就能把 512 個名額全部占滿：展示時請用獨立的網路（兩台筆電直接用一條網路線連）。
- `--stop` 會立刻結束串流；不模擬「線還連著但不再送資料」的情況。
- 只有影像，沒有音軌。
- mediamtx 結束時，腳本會停掉所有通道並結束（結束碼 2，附上 mediamtx 的日誌），不會重開 mediamtx。展示時請再跑一次同一行指令。
- 啟動前只檢查 TCP 埠。UDP 埠 `--rtp-port`（或下一個埠）被占用時，是 mediamtx 自己拒絕啟動，顯示的是它原本的綁定錯誤。
- 用 mediamtx v1.21.3 測過。其他版本可能不接受產生的設定檔；啟動時會顯示它的錯誤（日誌在執行資料夾）。

## 12. 品牌範本的相容性

Hikvision 和 Dahua 的範本已依原廠文件核對，也用模擬器測過（#38）。所有品牌都還沒用實體攝影機或 NVR 驗證。各品牌的主碼流和子碼流路徑見第 3 節。

- **Hikvision** 的子碼流路徑是 `/Streaming/Channels/N02`。串流編號是通道號乘以 100 再加上串流類型（1 主碼流、2 子碼流、3 第三碼流）。有類比輸入的錄影機會先編類比通道，例如 16 路類比之後，網路攝影機從第 17 路起算。SayGuard 預設查第 1 到 32 路。原廠文件有 `Channels`、`channels` 兩種拼法，範本沿用前者。預設登入方式是 Digest MD5，也能選 SHA256、MD5/SHA256 或 digest/basic。請保留 MD5，受測版本的 OpenCV 無法用 SHA-256 Digest 取回畫面。[原廠 RTSP 範例](https://supportusa.hikvision.com/support/solutions/articles/17000129022-do-you-have-an-example-showing-the-format-for-getting-a-rtsp-stream-from-a-camera-)、[通道編號說明](http://enpinfo.hikvision.com/unzip/20201110210551_77443_doc/GUID-515FF2B5-5E01-4F03-8B81-4CA5BD621965.html)、[安全設定指南](http://pro-av.hikvision.com/content/dam/hikvision/eu/support/cybersecurity/Network-Security-Hardening-Guide-new-1.pdf)
- **Dahua** 的子碼流路徑是 `/cam/realmonitor?channel=N&subtype=1`。`channel` 從 1 起算，在 NVR 上要填錄影機分配給攝影機的通道號。`subtype=0` 是主碼流，`subtype=1` 是子碼流。預設用 Digest，也能選 Basic 或 None。[網路攝影機手冊第 4.6.2 節](https://www.dahuasecurity.com/asset/upload/uploads/soft/20191107/5-Dahua-Network-Camera-Web-3.0-Operation-Manual_V2.0.1.pdf)、[NVR 通道說明（表 7-13）](https://www.dahuasecurity.com/asset/upload/product/20180524/Villa-VTO-(Version-3_1)_Users-Manual_V1_01.pdf)
- **其他品牌**沿用原有範本，沒有核對原廠文件。Uniview 和 XMEye 可指定通道。Hanwha、VIVOTEK 的範本只支援通道 1，使用 NVR 要填自訂 RTSP 網址。Hanwha 的 `profile2` 是否一定是子碼流也還沒確認。

兩家的預設 RTSP 埠都是 554。Hikvision 有一份範例用 10554，若 554 連不上，請以裝置設定的埠號為準。對話框會將帳密中的特殊字元做百分比編碼，FFmpeg 會在登入前解碼。Hikvision 的文件沒有列出例外字元，Dahua 的密碼則不能含有 `' " ; : &`。[Dahua 密碼規則](https://www.dahuasecurity.com/about-dahua/news-events/notice/initialization-and-password-reset-for-networking-cameras-v1)

密碼錯誤時，「測試連線」通常會記一次登入失敗。若攝影機送出驗證要求就斷線，最多可能記三次。「列出 NVR 通道」只驗一次，失敗就停止，不會逐路試密碼。Hikvision 預設在連錯 7 次後封鎖來源位址 30 分鐘。Dahua 預設也會鎖帳號，Security Radar V1.0.3 手冊記載的是錯 5 次鎖 5 分鐘。

`tests/test_camera_brands.py` 用兩個品牌的模擬串流驗證 H.264、H.265 子碼流和含特殊字元的密碼。要重現測試的串流，對 `hikvision` 和 `dahua` 分別使用 `--auth digest --codec h264,h265 --channels 2`，並提供測試帳密。端對端測試需要 mediamtx 和 FFmpeg，CI 會略過。#38 也透過瀏覽器實際操作儀表板，測過單路測試、加入攝影機、勾選 NVR 通道，以及模擬器在同一個埠重新啟動後自動恢復畫面。用 OpenCV 5.0.0（libavformat 61.7.100）測 `--auth digest-sha256` 時，SayGuard 自己的登入檢查通過，但 OpenCV 內的 FFmpeg 收到 `401`，對話框會顯示沒有畫面。

## 13. 用 ONVIF 找攝影機

在攝影機對話框按「找 ONVIF 攝影機」（Find ONVIF cameras），SayGuard 會在區域網路送一次 WS-Discovery Probe，列出回應的裝置和推測的品牌。按「使用」（Use）可帶入位址和辨識出的品牌範本。填入帳密後按「用 ONVIF 取得子碼流」（Get the ONVIF sub-stream），SayGuard 會透過 `GetProfiles`、`GetStreamUri` 取得解析度最低的串流，填入自訂網址。密碼錯誤時，每按一次只會嘗試登入一次。請求和限制見 [INTERFACES.zh-TW.md 第 3 節](INTERFACES.zh-TW.md)。

許多攝影機出廠時沒開 ONVIF，Hikvision 從韌體 v5.5.0 起就預設關閉。如果找不到裝置，依對話框提示選品牌範本、手動填位址即可。現有測試使用本機的模擬裝置，涵蓋 WS-Security 摘要驗證和 HTTP Digest，還沒用實體 ONVIF 攝影機測過。`tests/test_camera_onvif.py` 也有播放模擬裝置所回報串流的測試，這項需要 mediamtx 和 FFmpeg，CI 會略過。

`scripts/fake_cameras.py` 和 `tools/camsim` 都不會回應 ONVIF 探索。要在本機展示，請在 SayGuard 電腦的專案根目錄開三個 PowerShell 視窗。前兩個視窗各先執行 `$cam = Get-Credential`，輸入同一組符合第 3 節 Basic 字元限制的模擬用帳密。

1. 在第一個視窗執行 `python scripts/fake_cameras.py --brand hikvision --channels 1 --listen ([Net.IPAddress]::Loopback.IPAddressToString) --user $cam.UserName --password ($cam.GetNetworkCredential().Password)`，啟動一路只限本機讀取的 Hikvision 串流。
2. 在第二個視窗執行 `python -m tests.test_camera_onvif --probe-port 37020 --user $cam.UserName --password ($cam.GetNetworkCredential().Password)`，啟動模擬 ONVIF 裝置。它預設會回傳本機 8554 埠的 RTSP 串流。
3. 在第三個視窗執行 `$env:SAYGUARD_ONVIF_PROBE_TARGET = "$([Net.IPAddress]::Loopback.IPAddressToString):37020"`，再從同一個視窗啟動 SayGuard，讓 Probe 送到模擬裝置。

在對話框依序找裝置、按「使用」、填入相同帳密，再按「用 ONVIF 取得子碼流」和「測試連線」（Test Connection）。看到畫面後即可加入。只按「使用」會帶入範本預設的 554 埠，這個範例必須取得子碼流才會帶入正確的 8554 埠。

安裝版的 Windows 服務從 `installer/sayguard-service.xml` 取得環境設定。終端機設定的 `SAYGUARD_ONVIF_PROBE_TARGET` 不會傳給服務。服務預設往區域網路送多播，本機的模擬裝置只監聽上述單播埠。透過服務展示時，變數要設在服務的環境裡，這個做法尚未設定或驗證。
