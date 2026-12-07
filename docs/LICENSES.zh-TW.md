[English](LICENSES.md) | 繁體中文

# 第三方資料、模型與程式碼

競賽規則要求參賽者對作品用到的每張圖片、每段影片、每個模型和資料集都要有使用權。以下項目都依各自公開的授權條款使用，這個 repo 也沒有再散布任何受限制的內容。

SayGuard 本身：Copyright (C) 2026 逼寶隊，以 GNU AGPL-3.0 授權釋出（[LICENSE](../LICENSE)）。

## 資料

| 項目 | 來源 | 授權 | 用途 |
|---|---|---|---|
| Hard Hats v2（19,745 張圖片，類別 `hardhat` / `no-hardhat`） | Roboflow Universe "hard-hats-fhbh5"；Hugging Face 鏡像為 `keremberke/hard-hat-detection` | CC BY 4.0（需標示出處） | 安全帽偵測模型的訓練、驗證與測試（`scripts/prepare_dataset.py` 把類別改名為 `helmet` / `head`）；裁切圖用於警報複核；Hailo INT8 編譯用的校正圖片（不取自測試集） |
| 工地模式的示範畫面 | Mixkit（見 `docs/VIDEO_SOURCES.zh-TW.md`） | Mixkit Stock Video Free License | 模擬監視器串流；影片**不放**在 repo 裡，需從列出的頁面手動下載（`scripts/fetch_videos.py list` / `check`） |
| Ultralytics Construction-PPE（1,000 張圖片，12 類，其中有 `vest` / `no_vest`） | [docs.ultralytics.com/datasets/detect/construction-ppe](https://docs.ultralytics.com/datasets/detect/construction-ppe) | CC BY 4.0（需標示出處） | 門口管制：用 `vest` / `no_vest` 框切出軀幹圖（`scripts/build_vest_crops.py`），以 CLIP 影像特徵訓練反光背心探針（`scripts/train_probe.py`）。不放在 repo 裡 |
| 門口管制的登記名單：登記隊員的照片和人臉特徵 | 隊員同意後由團隊自己拍 | 不分享 | 只放在展示筆電的 `@work/gate`，不放進 repo |
| NVIDIA PhysicalAI-SmartSpaces，MTMC_Tracking_2026（合成倉庫：時間同步、已校正的多鏡頭影片，附校正參數、平面圖和 2D/3D 標準答案） | [huggingface.co/datasets/nvidia/PhysicalAI-SmartSpaces](https://huggingface.co/datasets/nvidia/PhysicalAI-SmartSpaces) | CC BY 4.0（需標示出處） | 倉庫模式的示範畫面、評估，以及倉庫偵測模型的訓練資料；用到的每個場景及用途列在下方。不放在 repo 裡；`scripts/fetch_smartspaces.py` 一次下載一個場景 |

所有儀表板畫面和存檔快照裡的人臉，都在現場打上馬賽克（`sayguard/privacy.py`；目前在 PC 原型上執行，Stage II 改在 UGen300 上）：工地模式遮住偵測到的頭部，倉庫模式遮住每個人員框的上緣區域（人員框下半被畫面或貨架切掉、或人蹲著時，遮得更高）。偵測模型漏掉的人臉不會打上馬賽克，漏掉的比例尚未量測。

### Hard Hats v2

出處標示："Hard Hats v2, Roboflow Universe (https://universe.roboflow.com/roboflow-universe-projects/hard-hats-fhbh5), CC BY 4.0"，透過 Hugging Face 鏡像 https://huggingface.co/datasets/keremberke/hard-hat-detection 取得。修改內容：類別改名為 `helmet` / `head`，標註從 COCO 格式轉成 YOLO 格式（`scripts/prepare_dataset.py`）。

### Ultralytics Construction-PPE

出處標示："Ultralytics Construction-PPE Dataset, Ultralytics team, November 2026, CC BY 4.0"（https://docs.ultralytics.com/datasets/detect/construction-ppe）。修改內容：只用 `vest` 和 `no_vest` 的框；每個框稍微放大後切出來，置中貼在灰底正方形上，縮放成 224 × 224。原始圖片不另外散布。

### NVIDIA PhysicalAI-SmartSpaces：用到的場景

出處標示："NVIDIA PhysicalAI-SmartSpaces (MTMC_Tracking_2026), CC BY 4.0"。場景名稱沿用資料集路徑；`train/`、`val/` 是 NVIDIA 的資料夾名稱，不代表 SayGuard 怎麼使用該場景。SayGuard 給每個場景的用途見第二欄（評估方式見 [SITE_MODE.zh-TW.md](SITE_MODE.zh-TW.md)，數字見 [FACTS.md](FACTS.md)）。

| 場景 | 在 SayGuard 的用途 | 使用內容 |
|---|---|---|
| `train/Warehouse_010` | **測試**場景（`configs/warehouse.yaml`）。只在兩台 demo 筆電上播（`configs/demo.yaml` 用它的 3 支攝影機），不拿來調任何參數（隊長 12/2）。不算盲測：追蹤器是看著這個場景開發的，管制區沿用舊的示範設定 | 11 支攝影機的影片、校正參數、平面圖；標準答案只用來評分 |
| `train/Warehouse_013`、`train/Warehouse_015`、`train/Warehouse_018`、`train/Warehouse_019`、`val/Warehouse_022` | **測試**：偵測模型沒用這些場景訓練過，量測用的參數也不是在這裡決定的；平面圖都和訓練場景不同。W018 和開發警報邏輯用的 W017 是同一棟建築、同一組鏡頭 | 攝影機影片、校正參數、平面圖；標準答案只用來評分 |
| `train/Warehouse_012` | **驗證** | 攝影機影片、校正參數、平面圖；標準答案只用來評分 |
| `val/Warehouse_020` | **驗證**：倉庫模式的參數（工人信心門檻、車輛信心門檻、堆高機距離補償、「看得到」的 40 px 高度門檻）只用這個場景決定。和訓練場景 W000-W007 是同一棟建築；有 16 支攝影機，超出 12 支的規格 | 攝影機影片、校正參數、平面圖；標準答案只用來評分 |
| `train/Warehouse_009`、`train/Warehouse_017` | **開發**用；W009 也是現場展示倉儲模式的場景（`configs/demo_warehouse.yaml`）。W009 和訓練場景 W008 是同一棟建築、同一組鏡頭，W017 和測試場景 W018 也是 | 攝影機影片、校正參數、平面圖；標準答案只用來評分 |
| `train/Warehouse_000`、`_002`、`_004`、`_006`、`_008`、`_011`、`_014`、`_016` | **倉庫偵測模型訓練**：5 棟建築、8 個場景，共 8,000 張圖片（W000、002、004、006 是同一棟建築；W016 的攝影機 0-8 用於訓練，其餘攝影機當作訓練時的驗證集）；從未用於評估 | 從攝影機影片取樣的影格，標籤取自標準答案中看得到的 2D 框（`scripts/prepare_site_dataset.py`） |
| `train/Warehouse_001`、`_003`、`_005`、`_007`、`val/Warehouse_021` | 未用於訓練或評估 | 只有校正參數、平面圖和標準答案，沒有影片 |

修改內容（依 CC BY 4.0 要求註明）：

- 示範與評估串流：每 3 張來源影格保留 1 張（30 → 10 fps），縮放成 1280 px 寬，重新編碼為無音軌的 H.264（`scripts/make_site_streams.py`）；儀表板上另外疊加 SayGuard 的標示和人臉馬賽克。
- 偵測模型訓練：取樣的影格存成 1280 px 寬的 JPEG，YOLO 標籤由標準答案轉換而來（`scripts/prepare_site_dataset.py`）。
- 標準答案不會進入即時流程，只有 `scripts/eval_site.py` 用它來評分。

## 模型

| 模型 | 授權 |
|---|---|
| YOLOv8s（COCO 預訓練）與我們微調的權重（安全帽偵測模型，2 類；倉庫偵測模型，6 類）、YOLO-World v2-S 權重 | AGPL-3.0（Ultralytics） |
| CLIP ViT-B/32：文字編碼器（YOLO-World 的類別嵌入）與影像編碼器（警報複核）；Hailo Model Zoo 的 Hailo-10H 版 `clip_vit_b_32_image_encoder` | MIT（OpenAI） |
| Whisper-Small | MIT（OpenAI） |
| SenseVoice-Small（FunAudioLLM，阿里巴巴通義實驗室）；k2-fsa sherpa-onnx 的 ONNX 匯出（Apache-2.0）；我們的 `SenseVoiceSmall_encoder.hef` 和 `SenseVoiceSmall_host.npz` 由 `hailo/build_sensevoice.py` 從它建出 | FunASR Model Open Source License 1.1：可以使用、複製、修改和分享；要註明來源和作者，並保留模型名稱 |
| 門口管制的 SCRFD-2.5G（找臉）和 ArcFace MobileFaceNet（認臉）：Hailo Model Zoo 的 `scrfd_2.5g`、`arcface_mobilefacenet`，Hailo-10H 版（v5.5.0） | Hailo Model Zoo：MIT。權重來自 InsightFace，它的預訓練模型**只限非商業研究用途** |
| Qwen2.5-1.5B-Instruct | Apache-2.0（Alibaba Qwen） |
| Qwen2-VL-2B-Instruct（選用的 VLM 複核） | Apache-2.0（Alibaba Qwen） |

我們微調的權重不在這個 repo 裡（放在 `@work/models/`）。倉庫偵測模型是用 SmartSpaces 的影格訓練的，分享這份權重時，請一併附上前述的 CC BY 4.0 出處標示。門口管制的反光背心探針（`vest_probe*.npz`）是用 Construction-PPE 的切圖訓練的，分享時也要附上它的 CC BY 4.0 出處標示。

## 程式相依套件

Ultralytics（AGPL-3.0）、FastAPI/Starlette（MIT）、Uvicorn（BSD-3）、OpenCV（Apache-2.0）、PyTorch（BSD-3）、Transformers（Apache-2.0）、Ollama（MIT）、opencc-python-reimplemented（Apache-2.0）、huggingface_hub（Apache-2.0，`scripts/fetch_smartspaces.py`）、motmetrics（MIT，`scripts/eval_site.py`）、pycocotools（BSD-2-Clause，`hailo/eval_int8.py`）、NumPy（BSD-3）、PyYAML（MIT）、Pydantic（MIT）、HTTPX（BSD-3）、psutil（BSD-3）、Accelerate（Apache-2.0）、Pillow（MIT-CMU）、python-multipart（Apache-2.0）、ftfy（Apache-2.0）、regex（Apache-2.0）、Ultralytics 的 CLIP 分支（MIT）、pytest（MIT）、onnxruntime（MIT，`hailo/eval_same_nms.py`）、edge-tts（LGPL-3.0，只有 `scripts/eval_spoken_rules.py` 使用）、Hailo Model Zoo（MIT）；Hailo Dataflow Compiler 與 HailoRT（Hailo 授權，需從 Hailo Developer Zone 下載，本專案不再散布）。

串流與資料集腳本會把 FFmpeg 當作獨立程式執行，授權依建置方式為 LGPL 或 GPL。SayGuard 安裝檔隨附 LGPL 版 `ffmpeg.exe`。mediamtx（MIT）是模擬攝影機測試台（`scripts/fake_cameras.py` 和 `scripts/check_codecs.py`，見 `docs/CAMERAS.zh-TW.md`）的 RTSP 伺服器，另外下載，不再散布。

偵測模型的程式用到 Ultralytics（AGPL-3.0），因此本專案也以 AGPL-3.0 釋出（見 `LICENSE`），讓整體授權保持相容。另外，競賽的智慧財產條款（得獎者授權 ASUS/Intel/Hailo 使用參賽作品）不影響第三方授權。


## Stage II 安裝檔的內容和授權

`installer/build.ps1` 建置的安裝檔會在第一頁顯示 AGPL-3.0 全文，並將 `LICENSE` 和 `THIRD_PARTY_NOTICES.txt` 安裝到程式資料夾。隨附的第三方清單由人工維護，打包的 Python 套件只要有一個沒列入，建置就會停止。各套件的完整名稱、版本和授權見 [第三方清單第 2 節](../installer/THIRD_PARTY_NOTICES.txt)。

| 元件 | 授權 | 安裝檔如何處理 |
|---|---|---|
| SayGuard（逼寶隊） | GNU AGPL-3.0 | 隨附 `sayguard\` 和 `web\` 的原始碼，內嵌 Python 可直接載入 SayGuard |
| Python 3.12.10 內嵌版 | PSF-2.0 | 隨附，只有模組搜尋路徑 `python312._pth` 經過調整。授權全文在 `python\LICENSE.txt` |
| 27 個 Python 套件（含 FastAPI、Starlette、Uvicorn、OpenCV headless、NumPy、Pillow、Pydantic、HTTPX 及其相依套件） | 主要有 MIT、BSD-3-Clause、Apache-2.0、PSF-2.0、MIT-CMU 等，certifi 為 MPL-2.0 | 隨附，各套件保留自己的 `dist-info` 授權檔 |
| OpenCV 內的 FFmpeg DLL（`cv2\opencv_videoio_ffmpeg510_64.dll`） | LGPL-2.1 | 隨 wheel 附上獨立的 DLL，授權全文在 wheel 的 `LICENSE-3RD-PARTY.txt` |
| `ffmpeg.exe`（BtbN 的 LGPL 建置，FFmpeg n8.1.3，commit `8dca1586f4`） | LGPL-3.0，未含 GPL 元件 | 原樣隨附，以獨立程式執行。建置版本與原始碼來源見 `ffmpeg\SOURCE.txt`，授權全文見 `ffmpeg\LICENSE.txt`。LGPL 涵蓋程式碼，H.264、H.265 的專利授權須另行確認 |
| WinSW 2.12.0（`sayguard-service.exe`） | MIT | 隨附，用來執行 Windows 服務 |
| 自製模型 `helmet_yolov8s.hef`、`helmet_probe.npz` | AGPL-3.0。HEF 源自微調的 YOLOv8s 權重，依 Ultralytics 的授權說明處理。線性探針使用 CLIP（MIT）的影像特徵 | 建置時模型資料夾裡有哪個檔案，就附上哪個。兩個檔案都不放進 git |
| Inno Setup 6 | Inno Setup License，允許各種用途，也允許散布產生的安裝檔 | 安裝檔含執行階段元件，編譯器只在建置時使用 |
| HailoRT 5.3.2、UGen300 驅動程式、hailo-ollama | Hailo 授權。EULA 在 HailoRT 安裝目錄的 `copyright\hailo_firmware_eula`，`hailort` wheel 本身沒有附授權文字 | 不隨附。由使用者下載 ASUS 官方套件，SayGuard 安裝程式會核對後執行 |
| Hailo GenAI HEF（語言和語音模型的晶片版本） | Hailo 授權 | 不隨附，另從 Hailo 官方取得。展示機從事先備妥的隨身碟複製 |
| Qwen2.5-1.5B-Instruct | Apache-2.0（Alibaba Qwen） | 不隨附，第三方清單有標示出處 |
| Whisper、CLIP ViT-B/32 | MIT（OpenAI） | 不隨附 |
| YOLO-World v2-S 權重、Ultralytics | AGPL-3.0 | 不隨附 |
| mediamtx | MIT | 不隨附，只在開發和展示電腦上供模擬攝影機使用 |
