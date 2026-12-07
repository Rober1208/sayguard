[English](VIDEO_SOURCES.md) | 繁體中文

# 示範影片來源

現場展示安全帽模式時，筆電 1 用 [A15 素材包](#展示素材包展示筆電-1) 的八段錄影（`cam01`～`cam08`）模擬八路攝影機。`scripts/convert_footage.py` 依 [`configs/demo_footage.yaml`](../configs/demo_footage.yaml) 轉檔。倉庫模式由筆電 2 播放本機錄影，各鏡頭都已校正並同步。兩種模式的影片都存放在 repo 外。

## 自製安全帽模式的備用串流（十段 Mixkit 影片）

需要自己做串流時，依下表準備十段 [Mixkit](https://mixkit.co/) 影片（見[筆電上機測試](LAPTOP_TEST.zh-TW.md)第 2 節第 6 步）。十段影片都採用 [Mixkit Stock Video Free License](https://mixkit.co/license/#videoFree)，可免署名。`scripts/make_streams.py` 會從表列的起點剪出 60 秒，不足的部分用循環播放補滿，輸出為寬 960 px、10 fps 的無聲影片。

| 攝影機 | 名稱 | Mixkit 影片 | 存檔名稱 | 起點（秒） | 授權 |
|---|---|---|---|---|---|
| cam01 | Site Gate | [Man on the phone near a construction site](https://mixkit.co/free-stock-video/man-on-the-phone-near-a-construction-site-1442/) | `mixkit-1442.mp4` | 0 | Mixkit Stock Video Free License |
| cam02 | Site Office | [Young people working together in the office](https://mixkit.co/free-stock-video/young-people-working-together-in-the-office-42641/) | `mixkit-42641.mp4` | 0 | Mixkit Stock Video Free License |
| cam03 | Excavation Pit | [Excavation crane lifts a rock into a truck](https://mixkit.co/free-stock-video/excavation-crane-lifts-a-rock-into-a-truck-4069/) | `mixkit-4069.mp4` | 0 | Mixkit Stock Video Free License |
| cam04 | Scaffold | [Two construction workers](https://mixkit.co/free-stock-video/two-construction-workers-1436/) | `mixkit-1436.mp4` | 0 | Mixkit Stock Video Free License |
| cam05 | House Frame | [Construction workers at a house under construction](https://mixkit.co/free-stock-video/construction-workers-at-a-house-under-construction-1459/) | `mixkit-1459.mp4` | 0 | Mixkit Stock Video Free License |
| cam06 | Welding Bay | [Welder working at a construction](https://mixkit.co/free-stock-video/welder-working-at-a-construction-4125/) | `mixkit-4125.mp4` | 0 | Mixkit Stock Video Free License |
| cam07 | Warehouse Aisle | [Young worker doing inventory](https://mixkit.co/free-stock-video/young-worker-doing-inventory-4705/) | `mixkit-4705.mp4` | 0 | Mixkit Stock Video Free License |
| cam08 | Loading Dock | [Courier worker preparing boxes on a loading truck](https://mixkit.co/free-stock-video/courier-worker-preparing-boxes-on-a-loading-truck-31346/) | `mixkit-31346.mp4` | 0 | Mixkit Stock Video Free License |
| cam09 | Maintenance Shop | [Mechanic pouring oil into an engine](https://mixkit.co/free-stock-video/mechanic-pouring-oil-into-an-engine-41937/) | `mixkit-41937.mp4` | 0 | Mixkit Stock Video Free License |
| cam10 | Site Walk | [Architect talking to businessmen](https://mixkit.co/free-stock-video/architect-talking-to-businessmen-4648/) | `mixkit-4648.mp4` | 0 | Mixkit Stock Video Free License |

### 取得影片

授權禁止散布原始影片，Mixkit 也禁止用程式大量下載。要重製 A15 素材包，請用瀏覽器手動下載 `configs/demo_footage.yaml` 列的八段影片，再依下方「展示素材包」的說明轉檔。以下步驟供自製十段備用串流時使用。

1. `python scripts/fetch_videos.py list` 會列出上表的頁面、每段影片該存成的檔名，以及 raw 資料夾的位置（`<work dir>/videos/raw`；工作目錄預設是 `D:/ugen-work`，可用 `SAYGUARD_WORK` 改到別處）。
2. 用瀏覽器開啟各影片頁面，按 Download，照「存檔名稱」欄把影片存進 raw 資料夾，例如 `mixkit-1442.mp4`。備用串流可用任何解析度的來源影片。
3. `python scripts/fetch_videos.py check` 會列出缺少或損壞的檔案。如果瀏覽器存成 Mixkit 原本的檔名（或預期檔名的檔案其實是一個網頁），可以把影片留在 raw 資料夾，或用 `--inbox` 指向下載資料夾，再加上 `--rename`：檔名含影片 id 的檔案會改成預期的檔名（來自 `--inbox` 的檔案則是複製過去）。十段都到齊後，`check` 會寫出 `raw/manifest.json`；如果 `videos/selection.json` 還不存在，也會依上表的攝影機分配產生這個檔案（加 `--force` 則覆蓋既有檔案）。
4. `python scripts/make_streams.py` 把影片轉成 `videos/streams/cam01.mp4` … `cam10.mp4`。

舊工具 `scripts/score_clips.py` 預設會從影片抽取影格，用已訓練的偵測模型辨識內容，再依結果選片。影片分數寫入 `videos/clip_scores.json`，攝影機分配寫入 `videos/selection.json`。A15 直接讀取 YAML 裡的攝影機清單，自製十段備用串流則可用 `fetch_videos.py check` 寫出的預設清單，兩種做法都不必執行評分工具。SayGuard 的安全帽偵測器用 Hard Hats v2 訓練，Mixkit 影片只供展示。Mixkit 授權禁止用這些影片訓練或改進 AI。

## 倉庫模式：NVIDIA PhysicalAI-SmartSpaces 場景

倉庫模式使用 **NVIDIA PhysicalAI-SmartSpaces，MTMC_Tracking_2026**：一組合成倉庫場景，以時間同步、已校正、視野互相重疊的 1080p 30 fps 攝影機拍攝，附平面圖和標準答案，授權為 **CC BY 4.0**（[資料集說明頁](https://huggingface.co/datasets/nvidia/PhysicalAI-SmartSpaces)）。出處標示："NVIDIA PhysicalAI-SmartSpaces (MTMC_Tracking_2026), CC BY 4.0"；修改內容：每 3 張影格保留 1 張（10 fps）、縮放到 1280 px、加上 SayGuard 的標示和人臉馬賽克。現場展示（[`configs/demo.yaml`](../configs/demo.yaml)）時，筆電 1 串流 `train/Warehouse_009` 的 12 支攝影機，筆電 2 從自己的硬碟播放 `train/Warehouse_010` 的第 0、5、10 支。`train/Warehouse_010` 是保留測試場景：只在兩台 demo 筆電上播，不拿來調任何參數（隊長 12/2）。所有用到的 SmartSpaces 場景（包括偵測模型的訓練場景）見 [LICENSES.zh-TW.md](LICENSES.zh-TW.md)。

### 轉成串流的場景

| 場景 | 用途 | 攝影機數 | 串流影格數（10 fps） | 設定檔 |
|---|---|---|---|---|
| `train/Warehouse_010` | 保留測試 | 11 | 3000 | `configs/warehouse.yaml` |
| `train/Warehouse_013` | 測試 | 10 | 3000 | `configs/eval/warehouse_013.yaml` |
| `train/Warehouse_015` | 測試 | 10 | 3000 | `configs/eval/warehouse_015.yaml` |
| `train/Warehouse_018` | 測試 | 3 | 3000 | `configs/eval/warehouse_018.yaml` |
| `train/Warehouse_019` | 測試 | 3 | 3000 | `configs/eval/warehouse_019.yaml` |
| `val/Warehouse_022` | 測試 | 4 | 3090 | `configs/eval/warehouse_022.yaml` |
| `train/Warehouse_012` | 驗證 | 8 | 3000 | `configs/eval/warehouse_012.yaml` |
| `val/Warehouse_020` | 驗證：倉庫模式的參數在這裡決定；16 支攝影機，超出 12 支的規格 | 16 | 3000 | `configs/eval/warehouse_020.yaml` |
| `train/Warehouse_009` | 現場展示與開發（和訓練場景 W008 是同一棟建築、同一組鏡頭） | 12 | 3000 | `configs/demo_warehouse.yaml`（展示）、`configs/eval/warehouse_009.yaml`（開發） |
| `train/Warehouse_017` | 僅供開發（和測試場景 W018 是同一棟建築、同一組鏡頭） | 3 | 3000 | `configs/eval/warehouse_017.yaml` |

偵測模型從沒用測試場景訓練，參數也是在驗證場景上決定的，測試場景的建築和訓練場景不同。團隊開發追蹤器時看過 W010，W018 則和開發用的 W017 是同一個空間，因此這兩個場景都不算盲測。偵測模型的訓練場景不轉成串流：`scripts/prepare_site_dataset.py` 直接從下載的影片取樣影格。

### 製作串流

兩支腳本都用資料集路徑指定場景，輸出寫到工作目錄（預設 `D:/ugen-work`，可用 `SAYGUARD_WORK` 改到別處）。下載需要 `huggingface_hub`；轉檔需要 PATH 上有 `ffmpeg` 和 `ffprobe`。

```bash
python scripts/fetch_smartspaces.py train/Warehouse_009     # 校正參數、平面圖、標準答案、所有影片
python scripts/make_site_streams.py train/Warehouse_009     # 影格鎖定的 10 fps 串流
```

1. `fetch_smartspaces.py` 會把 `calibration.json`、`map.png`、`ground_truth.json` 和 `videos/Camera_XXXX.mp4` 放到 `@work/datasets/smartspaces/<split>/<scene>/`。深度圖不下載；中斷後可以續傳，失敗會自動重試。`--no-videos` 只抓校正參數、標準答案和平面圖，`--no-gt` 不抓標準答案，`--cameras 0 1 2` 只抓指定的攝影機。
2. `make_site_streams.py` 會寫出 `@work/videos/site/<scene>/Camera_XXXX.mp4`（1280×720、10 fps、H.264、無音軌）和 `streams.json`。選項：`--cameras`、`--step`（預設 3：30 → 10 fps）、`--width`（預設 1280）、`--jobs`（同時執行的 ffmpeg 行程數，預設 4）、`--threads`（每個行程的執行緒數）、`--force`（已通過驗證的輸出也重新編碼）。

`make_site_streams.py` 怎麼產生串流，以及為什麼這樣做：

- **影格鎖定**：倉庫模式把所有攝影機整合到同一張平面圖上，標準答案又是依來源影格編號建立索引，所以每支攝影機輸出的第 k 張都必須是來源的第 3k 張。腳本依編號挑影格（對影格編號做 `select`，事後再改寫時間戳），而不用 `fps=`：`fps=` 依時間戳挑選，可能差一張。結尾湊不滿一組的影格直接捨棄，讓每支攝影機都停在同一張。
- **檢查**：還在複製中（檔案大小仍在變動）或不完整（封包數比容器索引記載的少）的來源會直接跳過。每次編碼都要確認解碼器輸出了每一張來源影格，且沒有解碼錯誤（ffmpeg 6.1 以上才會回報這項資訊；版本較舊時，腳本會警告無法確認對齊）；輸出也必須剛好是 ⌊來源影格數 / step⌋ 張、影格率為來源 fps / step、寬度符合設定。輸出會先寫到 `.part.mp4`，所以中途中斷也不會留下看似已完成的串流。
- **固定影格率**：播放檔案來源時，速度依 OpenCV 回報的影格率而定，所以每路串流都以精確的固定影格率編碼；如果各攝影機的平均影格率不同，腳本會發出警告，因為其中一路會播得比較快，逐漸失去同步。
- **`streams.json`** 記錄場景、來源 fps、step、fps、畫面尺寸、影格數（以最短的攝影機為準）和攝影機清單。`scripts/eval_site.py` 從這裡讀取 step 和 fps，把每張串流影格對回對應的標準答案影格。
- 重新執行時，會先驗證既有的輸出，通過就跳過；如果某路串流的來源已經不在磁碟上，只有在上一次的 `streams.json` 以相同設定列出它時才會保留。

即時示範時，伺服器以影格鎖定的方式播放這些檔案（`sayguard/sources.py` 裡的 `SyncedFileGroup`）：同一個讀取器取出每個檔案的第 k 張影格，一起送出；播到最短的檔案結尾時，所有檔案一起回到開頭。

準備評估場景也是同樣兩個指令，換成該場景的路徑即可，例如 `python scripts/fetch_smartspaces.py val/Warehouse_022` 和 `python scripts/make_site_streams.py val/Warehouse_022`。每個 `configs/eval/warehouse_0XX.yaml` 的檔頭都附上了這兩個指令；評估方式見 [SITE_MODE.zh-TW.md](SITE_MODE.zh-TW.md)。

## 展示素材包（展示筆電 1）

現場展示時，展示筆電 1 的八路「攝影機」都播放錄影（安全帽模式，見 [DEMO_CHECKLIST.md](DEMO_CHECKLIST.md)）。素材包由 [`configs/demo_footage.yaml`](../configs/demo_footage.yaml) 描述：每路攝影機一筆，記錄來源頁面、授權和署名文字。倉庫模式不在素材包裡：筆電 2 直接播自己硬碟上的 Warehouse_009（[`configs/demo_warehouse.yaml`](../configs/demo_warehouse.yaml)）。影片本身不放在這個 repo；轉好的檔案放在隊上的雲端，路徑私下給 lead。

| 步驟 | 指令 | 做什麼 |
|---|---|---|
| 1 | `python scripts/convert_footage.py --list` | 列出所有影片、要轉的格式，以及來源檔案在這台電腦上有沒有 |
| 2 | `python scripts/footage_check.py <影片或資料夾>` | 每支影片產生一張縮圖總表（每 10 秒抽一格，標上時間），並算出循環接縫比值 |
| 3 | `python scripts/convert_footage.py` | 產生 `<work dir>/footage/demo/720p_h264/cam01.mp4` … `cam08.mp4`、H.265 版 `720p_h265/cam07.mp4` 和 `cam08.mp4`，並寫出 `convert_manifest.json`（記錄每個檔案用哪個編碼器做的） |
| 4 | 把 `720p_h264/cam01.mp4` … `cam08.mp4` 複製到筆電 1 的 `<work dir>/videos/streams/`，筆電 2 的本機錄影也放一份 | 筆電 1 依檔名順序，把第 N 個檔案給第 N 路。這些檔案取代 `make_streams.py` 寫在那裡的檔案（同樣的影片、同樣的順序）：之後不要再跑它 |

檔案怎麼做出來：剪段的結尾會淡入接到開頭（`loop.crossfade_s`），播放器從頭重播時不會跳一下；剪段比 `loop.min_loop_s` 短就重複到夠長；影格率固定、每 2 秒一個關鍵格（封閉 GOP）、沒有 B 格、沒有聲音。編碼在顯示卡能用時走 NVENC，否則用 libx264 / libx265（`--encoder auto|nvenc|cpu`）。設定檔的 `caption`（"Simulated scene: Mixkit stock footage, actors"）會燒在每個檔案的右上角。設定檔的 `formats` 是每支影片都要轉的格式（720p H.264）；個別影片的 `extra_formats` 再加格式；`--formats` 會取代這兩者。

| 規則 | 原因 |
|---|---|
| 每支影片都寫明來源頁面、授權、授權全文網址和署名文字 | 使用前由 lead 審過授權；下面的署名頁照抄這些內容 |
| 素材包不放保留測試場景（W010、W013、W015、W018、W019、W022）；真要放，該支必須標 `use: demo-laptops-only` | 保留場景只能放在兩台展示筆電，不能放共用晶片機，也不能拿來調參數；所以倉庫模式改播 Warehouse_009（lead，#53） |
| Mixkit 影片只拿來展示：不拿來校準、調門檻或量數字 | Mixkit 授權禁止拿來訓練或改進 AI（lead 11/14 審授權，#44） |
| 工地模式的影片手動下載到 `<work dir>/videos/raw`（見上面「取得影片」） | Mixkit 禁止用腳本下載 |
| 每支影片都燒上 "Simulated scene: Mixkit stock footage, actors" | Mixkit 授權禁止對畫面裡的真人做不實或誤導的描述：他們是演員，而展示會對他們跳「沒戴安全帽」的警示（lead 11/14 審授權，#44） |
| 人臉照原樣播放：不做人臉檢查、不打碼 | 隊長 11/14 的決定（#44） |

### 展示素材署名

工地模式，八支素材影片，筆電 1 每路攝影機一支。授權：Mixkit Stock Video Free License（<https://mixkit.co/license/#videoFree>）。署名文字（照抄，不翻譯）：

> Not required by the licence. Credit shown anyway: Video by Mixkit (https://mixkit.co), Mixkit Stock Video Free License

| 影片 | 攝影機 | 來源 |
|---|---|---|
| cam01 | Gate | <https://mixkit.co/free-stock-video/man-on-the-phone-near-a-construction-site-1442/> |
| cam02 | Office | <https://mixkit.co/free-stock-video/young-people-working-together-in-the-office-42641/> |
| cam03 | Excavation | <https://mixkit.co/free-stock-video/excavation-crane-lifts-a-rock-into-a-truck-4069/> |
| cam04 | Scaffold | <https://mixkit.co/free-stock-video/two-construction-workers-1436/> |
| cam05 | Framing | <https://mixkit.co/free-stock-video/construction-workers-at-a-house-under-construction-1459/> |
| cam06 | Welding | <https://mixkit.co/free-stock-video/welder-working-at-a-construction-4125/> |
| cam07 | Aisle | <https://mixkit.co/free-stock-video/young-worker-doing-inventory-4705/> |
| cam08 | Dock | <https://mixkit.co/free-stock-video/courier-worker-preparing-boxes-on-a-loading-truck-31346/> |

上列授權抄自本頁和 [LICENSES.zh-TW.md](LICENSES.zh-TW.md)；Mixkit 授權由 lead 在 11/14 審過。
