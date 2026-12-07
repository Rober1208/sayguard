[English](README.md) | 繁體中文

# SayGuard

**SayGuard 用現場既有的攝影機找出沒戴安全帽、工人太靠近車輛的情況。工安人員可以用語音新增規則。**

ASUS UGen AI League・Battlefield Lightning・Workplace AI

**[觀看決賽影片](https://youtu.be/eridUM5wwdE)** · [Stage I 的 PC 示範影片](https://youtu.be/SH1x9OGXXZQ)

Stage II 已在一台 ASUS UGen300 上跑起偵測器、CLIP 影像編碼器、Whisper 和 Qwen。這些模型在同一個 SayGuard 程序內共用一個 HailoRT `VDevice`。[安裝與驗證](#安裝與驗證) · [Stage I 原型的成果](#stage-i-原型的成果)

![SayGuard 儀表板](docs/img/dashboard_zh.png)

<sub>Stage I 安全帽儀表板錄自雲端 GPU。每格顯示的是錄影當時的幀率。</sub>

## 要解決的問題

工地和倉庫已有攝影機，卻很少有人隨時盯著畫面。有人沒戴安全帽或走得太靠近堆高機，往往事後調錄影才發現。SayGuard 讓現場人員沿用攝影機和錄影主機，自己改規則。

## SayGuard 做什麼

- **安全帽。** 違規持續一段時間就記錄警報並存快照。有頭部裁切圖時，複核器會補上判定。還沒複核的警報也看得到。
- **倉庫。** 校正過的鏡頭共用一張平面圖。系統合併不同鏡頭拍到的同一位工人，統計區域人數，並以公尺計算人車距離。
- **規則和日報。** 用國語或英文說出或輸入規則。程式檢查模型的草稿，再由工安人員確認。需要日報時，系統從事件紀錄統計數字，列出建議措施。
- **隱私和通知。** 影像在現場處理。主機根據偵測框估算臉部位置，在畫面和快照上打馬賽克。瀏覽器可以響警報，webhook 可以按區域送通知。

![倉庫模式：11 支攝影機整合在一張平面圖上](docs/img/warehouse_zh.png)

<sub>Stage I 畫面使用合成場景 Warehouse 010。決賽用的是 Warehouse 009。</sub>

## 系統怎麼整合

每個監看區域用一台 Windows 主機，透過 USB-C 接上 UGen300。客戶沿用既有的攝影機和錄影主機。

```mermaid
flowchart LR
  CAM["IP 攝影機 / NVR<br/>現有的 RTSP 串流"]
  subgraph HOST["主機（迷你電腦）"]
    DEC["解碼、組成批次"]
    TRK["追蹤<br/>倉庫模式在平面圖上以公尺整合位置"]
    RUL["規則引擎<br/>持續時間、區域、冷卻"]
    PRIV["臉部馬賽克"]
    LOG[("警報紀錄與快照")]
    HEAD["是非判斷的線性分類層"]
    CHK["規則檢查<br/>（程式）"]
    REP["日報數字<br/>（程式）"]
    UI["儀表板"]
  end
  subgraph UGEN["ASUS UGen300・Hailo-10H"]
    DET["目前模式的 YOLOv8s"]
    YN["CLIP ViT-B/32 影像編碼器"]
    STT["Whisper-Small"]
    LLM["Qwen2.5-1.5B（HailoRT GenAI）"]
  end
  FILE["已校正的倉庫錄影"] --> DEC
  CAM --> DEC --> DET --> TRK --> RUL
  RUL -- "頭部裁切圖" --> YN --> HEAD -- "更新複核結果" --> LOG
  RUL --> LOG
  TRK --> PRIV --> UI
  LOG --> UI
  UI -- "語音規則" --> STT --> LLM -- "規則草稿" --> CHK -- "工安人員確認" --> RUL
  LOG --> REP --> LLM -- "挑選問題和已審過的措施" --> UI
```

| 模型 | 決賽設定的用法 |
|---|---|
| 微調過的 YOLOv8s | 兩種模式各用一個 HEF。安全帽分兩類。倉庫分六類，輸入為 544×960。HailoRT 在主機上解碼偵測框、執行非極大值抑制（NMS）。 |
| CLIP ViT-B/32 | 晶片編碼頭部裁切圖，主機用 512→2 的線性分類層判斷是否戴安全帽。 |
| Whisper-Small 和 Qwen2.5-1.5B-Instruct | 需要時才執行。Whisper 把語音轉成文字，Qwen 起草規則、為日報挑選措施。 |

倉庫模式略過 CLIP。開放詞彙偵測 YOLO-World 需要 PC 上的 PyTorch，三份晶片設定都關閉這項功能。[共用裝置的程式](sayguard/chip_session.py) · [硬體整合](docs/HAILO_PORT.zh-TW.md)

## 為什麼可行

- **硬體便宜**：一台 UGen300（台灣售價 NT$6,380、功耗 2.5 W）放在現有錄影主機旁，就能顧好最多 12 支攝影機的區域（這是我們訂的涵蓋規格；倉庫模式在晶片上的負載，Stage II 實測）；場地更大就每區加一台。
- **是移植，不是重做**：當初選模型，就是因為它們都已經有 Hailo-10H 版本。Stage II 已把偵測模型、CLIP 影像編碼器、Whisper 和 Qwen2.5 搬到 UGen300 上，主機負責解碼、複核的判斷層和儀表板。
- **商業模式清楚**：每個區域一台盒子，由監視器安裝商賣給、裝給已經有攝影機的營造廠、工廠和倉庫。

## Stage I 原型的成果

以下是 Stage I 的結果。語音測試使用雲端 GPU，其他數字來自 PC GPU 或 Hailo 模擬器。

| 評估 | 結果 |
|---|---|
| 安全帽偵測，PC GPU | 2,001 張測試影像的 **mAP50 為 0.939**。[偵測結果](docs/results/detector_metrics.json) |
| 安全帽複核，PC GPU | 193 張有標註的頭部裁切圖，答對 **95.3%**，平均每張 **15.2 毫秒**。[複核結果](docs/results/probe_train.json) |
| 安全帽語音規則，雲端 GPU | 合成語音加上工地噪音後，**90%** 的錄音產生完全正確的規則。[語音評估](docs/results/rule_parsing_spoken.json) |
| 倉庫偵測，Hailo 模擬器 | 200 張驗證影格，輸入為 544×960。後處理相同時，**mAP50 為 INT8 0.9512、浮點 0.9475**。[比較結果](docs/results/site_r544_same_nms.json) |
| 工人靠近堆高機，六棟合成測試倉庫 | 修正兩處警報邏輯後，61 個事件中涵蓋 56 個，其中 25 個各有自己的警報，另 31 個發生在同一位工人的冷卻期間。修正前的凍結版涵蓋 54 個。[結果與評估方式](docs/results/README.zh-TW.md#各類區域的警報) |

Stage II 負載測試會在服務接收 H.265 串流時送入語音規則。用 `--videos` 指定可供量測的影片，`--speech` 指定規則錄音。晶片實測數字留在測試機。[負載測試程式](scripts/load_test.py)

## 限制

- 倉庫評估用的是合成影片。兩棟測試倉庫裡，大部分堆高機都沒被偵測到。工人編號可能改變。每個場地都要有平面圖，鏡頭也要校正。
- 決賽的倉庫配置有 12 路畫面。其他場地能接幾路，要看串流和主機。
- 語音測試用的是合成語音。載入模型和語音辨識時，攝影機畫面可能暫停。偵測漏掉的人臉仍可能出現在畫面上。

## 安裝與驗證

1. 在 Windows 11 x64 主機上，把 UGen300 直接插進 USB-C 埠。以系統管理員身分執行 `SayGuard_Setup_<version>.exe`，選取 ASUS 官方 HailoRT 5.3.2 驅動套件。要自行建置安裝檔，請在裝有 Python、pip 和 Inno Setup 6 的 Windows 上執行 `installer\build.ps1`。[安裝說明](docs/INSTALL.zh-TW.md) · [韌體檢查](docs/UGEN300.zh-TW.md)
2. 原始碼另需模型和影片。假設展示隨身碟已備妥，安裝後以系統管理員身分執行 `E:\sayguard\provision_laptop2.ps1 -Stick E:\sayguard -Step Models`。偵測器和 CLIP 的 HEF 放在 `%ProgramData%\SayGuard\models`。用晶片特徵訓練的 `helmet_probe_hailo.npz` 在隨身碟上就要取名 `helmet_probe.npz`。配套的 Whisper 和 Qwen HEF 放在 `models\genai`。[模型清單與來源](docs/DEMO_LAPTOPS.md)
3. 在主機開啟 `http://127.0.0.1:8000`。全新安裝的攝影機清單是空的。先設 PIN，在精靈測試並新增一支 RTSP 攝影機，再檢查它的畫面和狀態頁上的偵測器。[產品設定](configs/product.yaml)
4. 儀表板切成英文，說「Alert me if anyone is without a hard hat for more than 5 seconds」。確認卡顯示 **LLM + checker** 代表模型參與起草，**Rule extractor** 代表使用備援解析。確認規則後，要驗警報和快照，請選畫面中確實看得到的條件。

**決賽配置。** 筆電 1 把錄影當 RTSP 攝影機送出。筆電 2 接 UGen300、執行 SayGuard。安全帽模式連四路網路攝影機。倉庫模式則讀筆電 2 上的 12 路同步錄影。Warehouse 009 的畫面沒有堆高機，現場用進入區域的規則示範。用隨身碟腳本切換模式。[安全帽設定](configs/demo_helmet.yaml) · [倉庫設定](configs/demo_warehouse.yaml) · [展示清單](docs/DEMO_CHECKLIST.zh-TW.md)

**從原始碼啟動。** 安裝對應的 HailoRT Python wheel 和 `requirements-hailo.txt`，把 FFmpeg 加進 `PATH`，模型放到 `SAYGUARD_WORK` 下。確認晶片可用後，在專案根目錄執行下列指令。

```powershell
python -m sayguard serve --config configs/product.yaml
```

手邊沒有晶片時，安裝 `requirements-hailo.txt` 後可執行 `python -m pytest -q tests/test_config_demo.py tests/test_chip_session.py`，用模擬環境檢查展示設定和裝置共用。

## 延伸閱讀

[PC 環境與 HEF 編譯](docs/SETUP.zh-TW.md) · [倉庫校正與追蹤](docs/SITE_MODE.zh-TW.md) · [評估方法與限制](docs/results/README.zh-TW.md)

SayGuard 採用 [GNU AGPL-3.0](LICENSE)。Hard Hats v2 和 NVIDIA PhysicalAI-SmartSpaces 採用 CC BY 4.0。工地展示影片是 Mixkit 的免費素材，不重新散布；儀表板截圖裡的畫面依 Mixkit 授權使用。Hailo 執行環境與 GenAI 模型須依各自的條款另外取得。[資料與模型授權](docs/LICENSES.zh-TW.md) · [安裝包授權聲明](installer/THIRD_PARTY_NOTICES.txt) · [影片來源](docs/VIDEO_SOURCES.zh-TW.md)
