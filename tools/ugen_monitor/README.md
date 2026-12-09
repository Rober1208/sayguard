# SayGuard 算力分布監控

即時顯示 SayGuard 的工作各跑在哪裡：AI 模型在 UGen300（Hailo-10H）上，影片解碼、影像處理、網頁伺服器和儀表板渲染在筆電的 CPU／GPU 上。給評審看「重負載都放在 UGen300」用。它讀 SayGuard 自己回報的 `GET /api/compute`，也能顯示 UGen300 忙碌比例和它的圖表（見下面「四種檢視」）。

本監控是**唯讀**的：只讀 Windows 的計數器、SayGuard 的 `/api/state` 和 `/api/compute`（都只有本機能讀）、SayGuard 的設定檔和模型檔的大小。它**不會**打開 UGen300，也不改任何設定。它本身約用 0.06–0.1 個核心、45 MB 記憶體（算在「Windows 其他」），而且以「低於一般」的優先順序執行，不會跟 SayGuard 搶 CPU。

## 裝在哪、怎麼開

在裝了 SayGuard 的電腦上，把這個資料夾的檔案放到 `C:\Program Files\SayGuard\monitor\`，用 SayGuard 自己的 Python 跑。打開後瀏覽器開 `http://127.0.0.1:8090/`，右上角可以切換 EN／中文（網址也可以加 `?lang=zh`）。關掉黑色視窗，監控就停了。

- **A. 本機，不用管理員（平常用這個）**：雙擊 `open_monitor.cmd`，桌面捷徑「SayGuard compute monitor」也是它。
  - 用目前登入的使用者開，不會跳管理員視窗。
  - SayGuard 要有 `/api/compute`，CPU 才能依工作拆開。
  - 它會加 `--show-chip`，顯示 UGen300 忙碌比例（見下面「四種檢視」）。
- **B. 本機，用管理員**：`start_monitor.cmd`。給沒有 `/api/compute` 的舊版 SayGuard 用，從外面量 SayGuard 的 CPU，所以要管理員。
- **C. 從另一台電腦看**：`view_on_laptop1.cmd`。用 SSH 在 SayGuard 電腦上啟動監控，經通道在另一台電腦打開。
  - 那台電腦的 SSH 設定要有一個 `laptop2-wifi` 主機（指到 SayGuard 電腦，含帳號和金鑰）。
  - SayGuard 電腦的位址寫在同資料夾的 `laptop2_address.txt`（一行）。這個檔只放在本機，`.gitignore` 已經排除，位址不會進 repo。
  - 好處：SayGuard 電腦的螢幕專門給儀表板，監控頁不會被算進「儀表板渲染」。

三種開法都會加 `--replace`：已經有一份監控在跑（例如上次 Wi-Fi 斷線留下的）就先關掉它。只關同一個資料夾裡的 monitor.py，不會關自己、不會關啟動它的視窗，也不會碰 SayGuard。

在 SayGuard 電腦的 Edge 開監控頁時，它的耗用會算進「儀表板渲染」那一列。

## 四種檢視

| 檢視 | 怎麼開 | 會顯示 | 右上角 | 給外人看 |
|---|---|---|---|---|
| 公開（預設） | 不加參數 | 筆電端實測數字、模型公開的運算量、每項工作的運算量、模型檔大小 | 灰色「公開檢視」 | 可以 |
| `--show-chip` | 加 `--show-chip` | 另外顯示 UGen300 忙碌比例（每個模型那列和資料流向下方的「近 5 秒」，以及左下「最近 2 分鐘」的圖），和晶片自己回報的神經網路核心、晶片 CPU、晶片記憶體 | 加上「＋UGen300 忙碌比例」 | **要先取得同意** |
| `--show-rate` | 加 `--show-rate` | 另外顯示「設定的攝影機數 × 每秒張數」算出的算力需求（例如 16 × 10 × 28.6 GFLOP ≈ 4.58 TFLOP/s） | 黃色「顯示設定的每秒張數」 | **要先取得同意**：SayGuard 自己的儀表板連設定的每秒張數都藏起來 |
| `--internal` | 加 `--internal` | 再加上在晶片上量到的數字（每秒張數、批次時間、負載估計、各模型平均時間），紅字顯示 | 紅色「內部：顯示晶片數字」 | **不可以** |

- 公開檢視的資料裡完全沒有晶片數字：監控程式根本不會把它們放進送給網頁的資料（`tests/test_ugen_monitor.py` 會檢查）。
- 用 `--show-chip`、`--show-rate` 或 `--internal` 錄下來的資料，重播時也要加同一個參數才肯播，右上角會同時標「重播」和檢視種類。
- **UGen300 忙碌比例**：近 5 秒裡，至少有一項 AI 工作在晶片上的時間比例，另外每個模型各一個比例。
  - 從 SayGuard 把工作交給晶片算到結果回來，含 USB 收送和工作裡的主機步驟（例如偵測的縮放和框的解碼）。
  - 它**不是**晶片內部核心的使用率。
  - 由 SayGuard 的 ChipSession 自己記，不會另外去問晶片；監控每 5 秒讀一次 `/api/compute`。
- **晶片自己回報的數字**：神經網路核心使用率、晶片 CPU、晶片記憶體，來自 HailoRT 的 `query_performance_stats`。
  - pyhailort 的版本讀的時候會佔住 Python 的 GIL，所以 SayGuard 改用自己編的小 DLL（`tools/sg_hailo_perf`）經 ctypes 呼叫，讀的時候 SayGuard 照常跑。
  - 只在有人問 `/api/compute` 時讀，每 5 秒一次、每次取樣 0.2 秒，沒人問 60 秒就停。

## 數字從哪來

| 數字 | 來源 | 性質 |
|---|---|---|
| 筆電 CPU、記憶體、GPU、各處理程序／各執行緒的 CPU | Windows 計數器（跟工作管理員同一組） | 實測，每秒更新；畫面上的 CPU 數字是 5 秒平均，下方圖表是每秒的值 |
| SayGuard 內部 CPU 拆成「影片解碼／影像處理／網頁伺服器」 | SayGuard 的 `/api/compute`；沒有時依每條執行緒的起始模組分類（FFmpeg 解碼執行緒有名字 `av:h264:df*`，要管理員） | 實測 |
| 哪些模型跑在 UGen300、哪些已載入 | SayGuard 狀態頁的 `device`/`backend` 和 `chip.users`；模型還沒載入、狀態頁沒寫時看 SayGuard 設定檔的 `backend`；兩邊都沒寫就顯示「未回報」 | 實際狀態（不是寫死的）。「載入中」、晶片未連接或出錯時都不算「已載入」；左上角「在 UGen300 上跑的 AI 模型」只數現在能用的；SayGuard 沒在跑時顯示「–」 |
| UGen300 忙碌比例 | SayGuard 的 `/api/compute`（ChipSession 記下每個模型的工作在晶片上的時間） | 實測，只在 `--show-chip`／`--internal` 顯示 |
| 攝影機數（幾路 RTSP、幾個影片檔） | SayGuard 的設定檔（只數數量，不讀位址或密碼） | 設定值 |
| SayGuard 處理程序沒有載入筆電端的 AI 執行環境 | 掃 SayGuard 處理程序載入的 DLL，共檢查 8 種：PyTorch、ONNX Runtime、CUDA、OpenVINO、DirectML、TensorFlow、CTranslate2、llama.cpp | 實測證據；另外會看到 UGen300 的執行環境 HailoRT。只檢查 SayGuard 的處理程序，不包含 Edge 等其他程式 |
| 影片在 CPU 解碼 | SayGuard 在 GPU「影片解碼」引擎上的使用率是 0% | 實測證據 |
| 儀表板渲染的狀態 | Edge 最近約 8 秒明顯在畫 →「執行中」；瀏覽器連著 SayGuard（:8000）在接收，但 Edge 幾乎沒在畫 →「頁面開著，沒在畫」；都沒有 →「閒置」 | 實測（Edge 的 CPU 與 GPU 3D 引擎使用率、對 :8000 的連線）；監控程式自己的連線不算 |
| YOLOv8s 每張 28.6 GFLOP | Ultralytics 文件、Hailo Model Zoo（Hailo-10H yolov8s 28.6 GOPs） | 公開數據 |
| CLIP ViT-B/32 每張 8.8 GFLOP | Hailo Model Zoo、open_clip | 公開數據 |
| SenseVoice-Small 每 10 秒音訊約 79 GFLOP（編碼器在晶片上），CTC 輸出層約 4.4 GFLOP 在 CPU | 由公開架構推算（2 × 2.21 億參數 × 171 列，加注意力） | **估算** |
| Whisper-Small 每 10 秒音訊約 110 GFLOP、每 token 約 0.3 GFLOP（`asr.backend: hailo` 時） | 由公開架構推算（Hailo 的 Whisper 用 10 秒視窗） | **估算** |
| Qwen2.5-1.5B 每 token 約 3.1 GFLOP；一條規則約 2.1 TFLOP | 2 × 15.4 億參數；提示約 600 token、回答約 80 token | **估算** |
| 筆電 CPU 理論峰值 | 核心數 × 32（AVX2 FMA，FP32）× 基礎時脈～最高時脈；只算得出 Intel Core 第 4–11 代，其他 CPU 不顯示這項比較 | 理論值，實際程式遠低於理論值 |
| UGen300 規格 | ASUS 規格頁：40 TOPS INT4／20 TOPS INT8、8 GB LPDDR4、典型 2.5 W | 原廠規格 |
| 模型檔大小 | SayGuard 電腦上的 .hef 檔 | 實測的檔案大小；不等於晶片上實際佔用的記憶體（頁面寫「模型檔大小」） |

FLOPs 一律算「2 × 乘加次數」，跟 Ultralytics 的 GFLOPs、Hailo 的 OPS 同一種算法。

## 已知限制（被問到就照實講）

- 晶片自己回報的數字要 SayGuard 有 `/api/compute` 和 `tools/sg_hailo_perf` 的 DLL。HailoRT 文件寫 `query_performance_stats` 只支援 Linux；UGen300 在 Windows 上也回得出來，但沒有官方保證。
- Python 執行緒和 HailoRT 的執行緒分不開，所以「影像處理」那一列也包含驅動晶片收送資料的執行緒。
- 模型是用到才載入：語音模型在第一次語音指令、Qwen 在第一次產生規則、CLIP 在第一則安全帽警報時才載入，之前會顯示「等待中 · 第一次用到才載入」。
- 轉錄語音或載入模型時，SayGuard 的狀態頁可能慢幾秒才回應。這時頁面沿用最後一筆狀態（最多 15 秒，上方會寫「模型狀態是 N 秒前的」）；超過 15 秒才改成「還沒讀到 SayGuard 的狀態」，不會亂填 0。
- 轉錄語音時 SayGuard 的影像處理會暫停一下；LLM 產生規則時影像處理會變慢。這是 SayGuard 本身的行為，不是監控造成的。
- 「儀表板渲染」是所有 Edge 處理程序的總和。SayGuard 電腦的螢幕關掉或 Edge 被遮住時，Edge 幾乎不畫，數字會接近 0，狀態會寫「頁面開著，沒在畫」並註明原因。
- SayGuard 電腦鎖定時（鎖定畫面 LogonUI 在跑），Edge 完全停住：不收資料、不用 CPU，過一陣子連線也會斷，狀態就變「閒置」。
- 資料流向圖裡通往儀表板的那條線，只有 Edge 真的在畫的時候才會動。
- 四個 AI 模型那幾列的「筆電 CPU」欄寫「推論在晶片上」，不寫數字：推論在 UGen300 上跑，筆電這邊的前處理和收送算在「影像處理」那一列。模型出錯、關掉或狀態不明時改寫「–」。比 0.005 核心還小的值寫「<0.01」。
- 「每項工作的運算量」是做一次工作要算的量（例如 16 支攝影機各一張 = 458 GFLOP），不是每秒的量，因為每秒張數不公開。
- 下方兩張「最近 2 分鐘」的圖，是從頁面打開開始累積的：剛打開時只有右邊一小段，要開滿 2 分鐘才是滿的。
- 監控停掉、網路斷了或監控程式一直回報錯誤，4 秒後頁面會變暗、線條停止流動，上方出現紅色警告，寫出從幾點起沒收到資料（有錯誤訊息會一起寫出來）。
- 如果 SayGuard 回報某個 AI 模型不在 UGen300 上，資料流向圖裡那個方塊下方會標「不在 UGEN300」；SayGuard 沒說在哪裡的會標「位置未回報」。這頁不會把沒回報的模型畫成在晶片上。

## 檔案

- `monitor.py`：主程式（取樣、網頁伺服器）。
  - `--dump N` 印出 N 筆資料。
  - `--replay 檔案` 重播：右上角會標「重播」，時鐘顯示錄下的時間。資料裡有 `sim: {keys, at}` 的是從實錄改出來的示意圖，頁面會在四個地方用紫色標「模擬」，這些標記一定要保留。
  - `--replace` 先關掉已經在跑的同一支監控。
  - `--exit-on-eof` 在 SSH 連線關掉時一起結束（輸入一關就結束，所以從沒有輸入的程式呼叫時要讓輸入保持開著）。
- `probe_win.py`：Windows 量測（程序、執行緒、GPU 計數器）。
- `workloads.py`：SayGuard 的知識：哪些模型、跑在哪、運算量多少、哪些數字要藏。只用標準函式庫，測試在 `tests/test_ugen_monitor.py`。
- `index.html`：網頁（離線、單一檔案）。
- `open_monitor.cmd`：本機、不用管理員。`start_monitor.cmd`：本機、用管理員。`view_on_laptop1.cmd`：從另一台電腦啟動並觀看。
