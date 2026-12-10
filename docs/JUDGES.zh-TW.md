[English](JUDGES.md) | 繁體中文

# 給評審：工程摘要

SayGuard 用倉庫現有的 IP 攝影機和現場原本的電腦做工安監控。電腦插上一支 ASUS UGen300 USB（Hailo-10H），所有 AI
模型都在這支 UGen300 上跑：盯所有攝影機的偵測模型、複查安全帽警報的影像模型、語音辨識、把一句話變成規則的語言模型，
以及門口的人臉模型。電腦負責解碼影像、套用規則和顯示儀表板。

這一頁列出用了哪些模型、各自跑在哪裡，以及我們在 UGen300 上實際量到的結果。原始紀錄放在
[`docs/results/device/`](results/device/)。安裝和日常使用看 [README](../README.zh-TW.md)；產品介紹看
[簡報](slides/SayGuard_deck_zh-TW.pdf)和 [3 分鐘影片](https://youtu.be/eridUM5wwdE)。

## 什麼跑在哪裡

```mermaid
flowchart LR
  CAM["現有的 IP 攝影機<br/>（最多 16 路）"]
  MIC["主管用說的新增規則"]
  subgraph PC["現有的筆電或桌機（CPU）"]
    DEC["解碼串流<br/>每一輪每路取一張"]
    RULES["追蹤、區域、人數、<br/>時段、規則引擎"]
    HEAD["是非判斷層<br/>（安全帽、反光背心）"]
    CHECK["規則檢查器"]
    UI["儀表板、人臉馬賽克、<br/>離線語音警報"]
  end
  subgraph U["ASUS UGen300 USB（Hailo-10H）"]
    YOLO["YOLOv8s 偵測模型<br/>（我們微調、編譯的 HEF）"]
    CLIP["CLIP ViT-B/32<br/>影像編碼器"]
    SV["SenseVoice-Small<br/>（我們移植）"]
    QWEN["Qwen2.5-1.5B-Instruct"]
    FACE["SCRFD + ArcFace<br/>（門口）"]
  end
  CAM --> DEC --> YOLO --> RULES --> UI
  RULES -- "疑似沒戴安全帽" --> CLIP --> HEAD --> UI
  MIC --> SV --> QWEN --> CHECK --> RULES
  DEC -- "門口攝影機" --> FACE --> UI
```

## 模型

| 工作 | 模型 | 跑在哪裡 | 我們做了什麼 |
|---|---|---|---|
| 每張畫面找出人、頭和車輛 | YOLOv8s，兩個版本：倉庫版（6 類：人、堆高機、拖板車、搬運車、移動機器人、人形機器人）和安全帽版（2 類：戴安全帽、沒戴） | UGen300 | 兩個都自己微調（倉庫版用 NVIDIA PhysicalAI-SmartSpaces 8 個訓練場景的 8,000 張畫面；安全帽版用 Roboflow Hard Hats v2），用 512 張校正圖加上活化值裁切量化成 INT8，再編譯成 HEF，NMS 也包在裡面。決賽用的倉庫版是 544×960，配合攝影機的 16:9 畫面 |
| 每一則「沒戴安全帽」警報都先複查 | CLIP ViT-B/32 影像編碼器 + 2×512 是非判斷層 | 編碼器：UGen300。判斷層：電腦（一次很小的矩陣運算） | 量化並編譯編碼器；判斷層先用 2,950 張切圖訓練，再用晶片實際算出的特徵重新訓練 |
| 把語音轉成文字（中文、英文） | SenseVoice-Small | 編碼器：UGen300。聲音特徵和 CTC 解碼：電腦 | 自己轉換、編譯成 Hailo-10H 的 HEF（70 個 context），取代官方現成的 Whisper-Small HEF；後者會把部分中文字寫成「?」 |
| 把一句話變成規則卡 | Qwen2.5-1.5B-Instruct（Hailo GenAI HEF）+ 規則檢查器 | 模型：UGen300。檢查器：電腦 | 模型起草的每個欄位都先經過檢查器，主管才看得到規則卡；主管按「啟用規則」才生效 |
| 門口：來的人是誰 | SCRFD-2.5G（找臉）+ ArcFace MobileFaceNet（認臉） | UGen300 | 把 Hailo Model Zoo 的 HEF 接進同一個晶片連線；比對登記名單時，跟誰都不夠像就算「未登記」，不會硬套到某個人名上 |
| 門口：安全帽和反光背心 | 偵測模型的框，或 CLIP + 安全帽判斷層；CLIP + 反光背心判斷層 | UGen300 + 電腦 | 反光背心判斷層用 Construction-PPE 的切圖訓練，再用晶片特徵重新訓練 |
| 其他所有工作 | — | 電腦 | 串流解碼、追蹤、區域、人數、規則引擎、人臉馬賽克、儀表板、語音警報 |

## 多個模型怎麼共用一支 UGen300

- **一個程式、一台裝置。** SayGuard 只開一次 UGen300（HailoRT 5.3.2），所有模型都接在同一個連線上
  （[`sayguard/chip_session.py`](../sayguard/chip_session.py)）：偵測、複查、語音、語言模型、門口的模型。
- **所有攝影機一次送。** 每一輪從每路各取一張畫面，湊成一批交給偵測模型，所以 16 路每一輪只要一趟 USB 來回，
  不是十六趟。下面的負載測試裡，16 張一批平均 132 毫秒。
- **其他模型有需要才跑。** CLIP 只在疑似違規時跑；語音和語言模型只在有人新增規則時跑；人臉模型只在偵測模型看到門口
  有頭時才看（每秒最多 3 次）。
- **載入大模型不卡住晶片。** 載入大模型（SenseVoice 有 70 個 context）之前，新的晶片工作先暫停，等晶片空下來再繼續。
- **即時看晶片狀態。** `/api/compute` 和 [`tools/ugen_monitor`](../tools/ugen_monitor/) 會顯示晶片有多忙、正在跑哪個模型。

### 平常監控：每一張畫面

```mermaid
flowchart TD
  A["攝影機畫面"] --> B["電腦：解碼，每路取一張"]
  B --> C["UGen300：YOLOv8s 一次看完所有攝影機"]
  C --> D["電腦：追蹤、區域、人數、時段"]
  D -->|"違反規則"| E{"是沒戴安全帽嗎？"}
  E -->|"不是：區域或人數"| H["發出警報"]
  E -->|"是"| F["UGen300：CLIP 編碼器看頭部切圖"]
  F --> G["電腦：是非判斷層"]
  G -->|"確定沒戴"| H
  G -->|"判定有戴"| I["留在清單裡，變淡顯示"]
  H --> J["快照（人臉打馬賽克）、紀錄、語音唸出"]
```

### 用說的新增規則

```mermaid
flowchart LR
  A["按住麥克風說一句話"] --> B["UGen300：SenseVoice 編碼器"]
  B --> C["電腦：CTC 解碼、場地詞彙校正"]
  C --> D["UGen300：Qwen2.5-1.5B 起草規則"]
  D --> E["電腦：規則檢查器"]
  E --> F["畫面上出現規則卡"]
  F -->|"主管按啟用"| G["規則套用到攝影機"]
```

### 門口人員管制

```mermaid
flowchart LR
  A["門口攝影機"] --> B["偵測模型看到頭"]
  B --> C["UGen300：SCRFD 找臉"]
  C --> D["UGen300：ArcFace 算臉部特徵"]
  D --> E["電腦：比對登記名單"]
  B --> F["安全帽：偵測模型的框或 CLIP 判斷層"]
  B --> G["反光背心：上半身切圖交給 CLIP + 背心判斷層"]
  E --> H["綜合約 1 秒的畫面"]
  F --> H
  G --> H
  H --> I["綠燈通行／黃燈提醒裝備／紅燈未登記，並唸出來"]
```

## UGen300 實測

### 1. 一支 UGen300 接多路攝影機（2026-11-22）

**條件。** 實驗室電腦接一支 UGen300 USB。所有模型在同一個 SayGuard 程式裡、都在晶片上：安全帽偵測、CLIP 複查、
語音辨識（當時是 Whisper-Small）、Qwen2.5-1.5B。模擬的 H.265 攝影機（640×360、每秒 15 張），每路最多分析每秒 10 張。
每種路數先暖機 60 秒，再量 180 秒，量的期間各說兩句英文規則。工具：[`scripts/load_test.py`](../scripts/load_test.py)。

| 路數 | 每路每秒分析張數（目標 10） | 每秒總張數 | 警報延遲 中位／p95 | 複查延遲 中位／p95 | 有複查的警報 | SayGuard CPU（單核心 %） |
|---|---|---|---|---|---|---|
| 4 | 10.13 | 40.1 | 0.22／0.36 秒 | 0.33／0.36 秒 | 4／4 | 1.5 |
| 8 | 10.13 | 80.1 | 0.22／0.62 秒 | 0.26／0.62 秒 | 17／17 | 2.6 |
| 12 | 9.03 | 107.9 | 0.28／0.53 秒 | 0.34／0.64 秒 | 26／26 | 3.2 |
| 16 | 7.19 | 114.6 | 0.31／0.56 秒 | 0.35／0.71 秒 | 30／30 | 4.5 |
| 12（每路目標 8） | 8.04 | 96.0 | 0.34／0.52 秒 | 0.37／1.01 秒 | 17／17 | 3.4 |

同一次測試裡，每路分到的張數都一樣（各路最多差每秒 0.01 張）。實驗室電腦有 28 個硬體執行緒。紀錄：
[`load_test_20261122-133728.json`](results/device/load_test_20261122-133728.json)、
[`load_test_20261122-135559.json`](results/device/load_test_20261122-135559.json)。

### 2. 展示筆電的 USB-C 連跑一小時（2026-12-02）

**條件。** 展示用的筆電 2（MSI GF65 Thin 10UE，接著電源），UGen300 直接插筆電本身的 USB-C，沒經過集線器。
倉庫模式，12 路攝影機（NVIDIA Warehouse_009 錄影），跑一小時。

- USB 斷線：**0 次**。Windows 的裝置移除事件（Kernel-PnP 1010）測試前後數量一樣。
- 每 10 秒讀一次狀態，共 345 筆：晶片 `ok`、偵測 `ok` **345 筆全部都是**。
- 這一小時內，Qwen2.5-1.5B 在晶片上起草規則 3 次，3 次都完成。
- 這一小時的 SayGuard 紀錄：沒有晶片斷線，也沒有重開晶片。

### 3. 安全帽複查在晶片上（2026-11-18）

- **15.5 分鐘的工地錄影**，偵測和 CLIP 複查都在 UGen300 上：複查 78 則警報，77 則確定、1 則判為誤報。
  每次複查平均 19.2 毫秒。
- **晶片和電腦比，578 張驗證切圖：** 晶片算出的 CLIP 特徵跟電腦的平均餘弦相似度 0.968，是非判定 97.2% 一致。
- **對警報的效果**（193 張保留測試切圖，用 Hailo 編譯器模擬晶片的 INT8 運算）：沒有複查時警報正確率 51%，
  加上複查後 97%。細節見[結果](results/README.zh-TW.md)。

### 4. 語音辨識在晶片上（2026-12-05）

**條件。** 展示用的筆電 2，16 路偵測同時在跑。合成語音：中文三個聲音；英文由一個英文聲音和兩個台灣口音的聲音念。
開著場地詞彙校正。句子在 [`hailo/sensevoice_sentences.json`](../hailo/sensevoice_sentences.json)，評估句從沒用在量化上。
比對前先把數字統一成阿拉伯數字、去掉標點。

| 句子 | 段數 | 錯字率 | 整句全對 |
|---|---|---|---|
| 中文評估句 | 36 | 3.4% | 31 |
| 英文評估句 | 24 | 1.9% | 15 |
| 中文校正句 | 60 | 2.0% | 48 |
| 英文校正句 | 30 | 1.1% | 22 |

- 210 段裡被寫成「?」的字：**0 個**（官方現成的 Whisper-Small HEF 在中文會出現）。
- 每次請求中位數 **0.26 秒**（含上傳），期間 16 路偵測照常在跑。
- 決賽要講的句子在晶片上：「Alert me if anyone is at the entrance.」9 段全對（3 個聲音 × 3 種語速）；
  「入口有人就通知我」3 段全對。

紀錄：[`sensevoice_chip_20261205.jsonl`](results/device/sensevoice_chip_20261205.jsonl)。重算上面的表：
`python docs/results/device/recompute_sensevoice_cer.py`。

### 5. 門口人員管制，真人實測（2026-12-06）

**條件。** 展示用的筆電 2，門口接即時 webcam，兩位登記過的隊員。SCRFD 和 ArcFace 在 UGen300 上跑，結果跟電腦上的
ONNX 版本一致；反光背心判斷層用晶片特徵重新訓練過。

- 綠燈（已登記、安全帽和背心都有）、黃燈（已登記、缺裝備）、紅燈（未登記）三種情況，真人實測都判對。
- 從走到鏡頭前到畫面跳出結果卡並唸出來，約 **2 秒**。

### 6. 轉成 INT8 之後準確度不掉

用 Hailo Dataflow Compiler 5.4.0 的模擬器量，它會重現晶片的 INT8 運算（[結果](results/README.zh-TW.md)）。

| 模型 | 浮點 | 晶片用的 INT8 |
|---|---|---|
| 安全帽偵測，mAP50（2,001 張測試圖） | 0.8927 | 0.889 |
| 倉庫偵測 544×960，mAP50（200 張驗證畫面） | 0.9475 | 0.9512 |
| 倉庫偵測 960×960，mAP50（同一批畫面） | 0.9474 | 0.9472 |
| 安全帽複查準確率（193 張保留測試切圖） | 95.3% | 95.3% |

## 程式在哪裡

| 內容 | 位置 |
|---|---|
| 所有模型共用的晶片連線 | [`sayguard/chip_session.py`](../sayguard/chip_session.py) |
| 攝影機流程和偵測模型 | [`sayguard/pipeline.py`](../sayguard/pipeline.py)、[`sayguard/detectors/`](../sayguard/detectors/) |
| 安全帽複查 | [`sayguard/verify.py`](../sayguard/verify.py)、[`scripts/train_probe.py`](../scripts/train_probe.py)、[`hailo/build_clip.py`](../hailo/build_clip.py) |
| SenseVoice 上晶片 | [`sayguard/sensevoice.py`](../sayguard/sensevoice.py)、[`hailo/build_sensevoice.py`](../hailo/build_sensevoice.py) |
| 用說的新增規則 | [`sayguard/asr.py`](../sayguard/asr.py)、[`sayguard/genai.py`](../sayguard/genai.py)、[`sayguard/rules/`](../sayguard/rules/) |
| 門口人員管制 | [`sayguard/gate.py`](../sayguard/gate.py)、[`scripts/build_vest_crops.py`](../scripts/build_vest_crops.py) |
| 負載測試 | [`scripts/load_test.py`](../scripts/load_test.py) |
| 晶片監控 | [`sayguard/chip_perf.py`](../sayguard/chip_perf.py)、[`tools/ugen_monitor/`](../tools/ugen_monitor/) |
