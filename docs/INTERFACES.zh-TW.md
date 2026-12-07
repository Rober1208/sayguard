[English](INTERFACES.md) | 繁體中文

# 工作包之間的介面

三個工作包各做 SayGuard 的一部分：

- **A**：晶片與模型。
- **B**：攝影機與 Dashboard。
- **C**：安裝包、Windows 服務與兩台展示筆電。

這份文件是三個包彼此的約定，程式照這份文件寫。

**要改這裡的任何東西，先告訴 lead**（`python tools/team.py say "…" --to lead --issue <N>`）。lead 改好文件，程式再跟著改。

**這份文件和任務本身的寫法不一致時，以這份文件為準**；刻意取代任務寫法的地方，都會寫「取代」。

誰負責哪些檔案寫在 `OWNERS`。

括號裡的任務代號（例如（B4））代表由那張任務實作；沒標代號的，就是 PR #9 和這個 PR 合併後程式已經這樣運作。

PR #9 帶進 UGen300 後端、`sayguard/chiplock.py`、`tools/chip.py`、`docs/UGEN300.md`，以及 `/api/state` 的 `detector_state`。請先合併 PR #9，再合併這份文件。

這個 PR 本身加上：

- `sayguard/runtime.py`（第 4 節）；
- `sayguard/state.py`（第 7 節）；
- `sayguard/codes.py`（第 6 節）。

**`sayguard/__main__.py`** 由 c1 和 lead 共管：

- C2 負責服務那一側：`uvicorn.Server`、把它放在 `app.state.server`，以及結束代碼 3（第 1、5 節）。
- B5（#32）已經接上：`bind_host` 和 `--host auto`、`proxy_headers=False`、`serve.lock`（第 2 節「啟動」第 1 步），以及 `reset-pin` 子指令（第 4、5 節）。
- 其他部分由 lead 在各項功能上線時接上：
  - 命令列覆寫參數：PR #9 和這個 PR 合併後立刻接；
  - `load_and_build` 和它的退回機制（第 2 節「啟動」第 2～4 步）：B4 之後。

1. [平台、安裝路徑和埠](#1-平台安裝路徑和埠)
2. [設定：基礎 YAML 和 local.yaml](#2-設定基礎-yaml-和-localyaml)
3. [攝影機、祕密保存與重建 pipeline](#3-攝影機祕密保存與重建-pipeline)
4. [HTTP API：router、登入和 API 金鑰](#4-http-apirouter登入和-api-金鑰)
5. [區網連線：lan.enabled](#5-區網連線lanenabled)
6. [狀態原因碼](#6-狀態原因碼)
7. [/api/state 的內容](#7-apistate-的內容)
8. [ChipSession](#8-chipsession)
9. [模型後端](#9-模型後端)
10. [事件：kind、系統事件和 subscribe](#10-事件kind系統事件和-subscribe)
11. [Webhook payload](#11-webhook-payload)
12. [Dashboard 的前端檔案](#12-dashboard-的前端檔案)

## 1. 平台、安裝路徑和埠

**只支援 Windows 11 64 位元。** ASUS 只提供 Windows 11 的 UGen300 驅動程式。

CI 的單元測試跑在 Linux 上，所以呼叫 Windows API 的程式，在測試時要有替代做法，或直接跳過。

| 項目 | 位置 | 說明 |
|---|---|---|
| 程式 | `%ProgramFiles%\SayGuard\` | 執行時唯讀。放打包好的 Python、`sayguard\`、`web\`、`configs\product.yaml` 和服務包裝程式（C5、C2）。 |
| 資料（`SAYGUARD_WORK`） | `%ProgramData%\SayGuard\` | 所有會變動的東西。升級時保留；解除安裝時問老闆要不要保留，預設刪除（C9）。 |
| 設定與紀錄 | `…\SayGuard\state-product\` | 產品的狀態資料夾（第 2 節）：`local.yaml`、`rules.json`、`events.db`、`snapshots\`、PIN 和 session 檔（B5），以及 webhook 的待送佇列（C6）。 |
| 模型 | `…\SayGuard\models\` | 我們自己的 HEF 和權重，由安裝檔放進來（C5）。Hailo GenAI 的 HEF（`genai\Qwen2.5-1.5B-Instruct.hef`、`genai\Whisper-Small.hef`）不在安裝包裡：由 C10 的 provision 腳本從隨身碟核對 SHA-256 後放進來。缺檔時 SayGuard 照常跑，狀態頁會寫缺哪個檔（C5）。 |
| Log | `…\SayGuard\logs\` | 服務的 log（會輪替，C2）和安裝的 log（C7）。 |
| 晶片鎖 | `…\SayGuard\chip.lock` | `SAYGUARD_CHIP_LOCK` 指向這裡。 |

- 設定檔一律用 `@work/…` 指資料檔，由 `sayguard.config.resolve` 換成 `SAYGUARD_WORK` 底下的路徑，不寫絕對路徑。
- 開發用的電腦上，`SAYGUARD_WORK` 預設是 `D:/ugen-work`。

**誰能打開資料資料夾（C5）**

安裝檔要做三件事：

- 把整個 `%ProgramData%\SayGuard\` 的擁有者設成 Administrators（`icacls … /setowner *S-1-5-32-544 /T`）；
- 把權限換成只有 SYSTEM 和 Administrators 有完全控制；
- 關掉從 `%ProgramData%` 繼承的權限。

**只有整個資料夾本來就是這個樣子，安裝檔才會沿用。** `%ProgramData%` 預設讓任何使用者都能建資料夾，所以有人可能在安裝前先建好 `SayGuard\`，放進服務之後會信任的檔案，例如 `local.yaml`、API 金鑰的雜湊或權重檔。

- **怎麼檢查。** 每次安裝和升級，在動到已存在的 `%ProgramData%\SayGuard\` 之前，安裝檔先走遍整個資料夾。只有每個資料夾和檔案的擁有者都是 Administrators 或 SYSTEM、而且沒有其他帳戶能寫入任何一個時，才沿用它。
  - SayGuard 自己留下的資料夾（升級，或解除安裝時選擇保留資料，C9）會通過檢查。
  - 別人建的不會。
- **沒通過檢查**時，改名成 `SayGuard.untrusted-<時間>`，從空資料夾開始。
  - 改名失敗（裡面有檔案被開著）時，安裝停下來並顯示說明，絕不繼續用那個資料夾。
- **新建資料夾。** 新建的資料夾在權限換掉之前，會從 `%ProgramData%` 繼承「任何使用者都能新增檔案」。所以安裝檔要：
  1. 用「資料夾已存在就失敗」的方式建立它。沿用既有資料夾的做法（例如 Inno Setup 的 `[Dirs]`）不行。如果改名之後資料夾又出現了，或因為其他原因建立失敗，安裝停下來並顯示說明；
  2. 接著做上面那三件事；
  3. 再確認資料夾還是空的；裡面有任何東西，就照上面的方式改名移開並停止安裝；
  4. 確認之後，才把模型等檔案複製進去。

整個資料夾要這樣保護，原因有三：

- 狀態資料夾裡有攝影機密碼和 PIN 的雜湊。能讀到這個檔，就能解開攝影機密碼（第 3 節）。
- 以 LocalSystem 身分跑的服務會載入 `models\` 裡的檔案，而有些權重格式在載入時會執行程式碼。
- 能寫 `chip.lock` 的人，就能讓 SayGuard 拿不到晶片。

因此在產品機上手動執行時，要用系統管理員身分開命令列。

**服務（C2）**

這張表取代 PR #5 裡的 WinSW 設定草稿。

| | |
|---|---|
| 名稱 | `sayguard`（顯示名稱「SayGuard」） |
| 帳戶 | LocalSystem，延遲自動啟動。服務 SID 類型設成 `unrestricted`（`sc sidtype sayguard unrestricted`），下面的防火牆規則需要它。 |
| 依存服務 | **不設**，取代 C2 原本寫的 `depend`。如果 SayGuard 依存於 Hailo USB 服務，而那個服務不存在，Windows 會直接拒絕啟動 SayGuard，狀態頁就永遠沒機會說「驅動沒裝」。延遲啟動已經讓 Hailo USB 服務有時間先起來；之後 SayGuard 會回報 `loading` 或 `no_driver` 並持續重試。 |
| 指令 | `python -m sayguard serve --config "%ProgramFiles%\SayGuard\configs\product.yaml" --host auto --port 8000` |
| 環境變數 | `SAYGUARD_WORK=%ProgramData%\SayGuard`、`SAYGUARD_CHIP_LOCK=%ProgramData%\SayGuard\chip.lock`、`SAYGUARD_SERVICE=1` |
| 重新啟動 | 任何失敗都重啟：依序等 5 秒、5 秒、30 秒，之後每 60 秒一次；1 小時內沒再失敗就重新計數。log 會輪替，所以就算一直重啟也不會塞滿磁碟。要求重啟時以結束代碼 3 結束，包裝程式一樣把它算成一次失敗（第 5 節）。 |
| 停止 | `stoptimeout` 設 90 秒。閒置時停止只要幾秒，C2 的測試要求 10 秒內結束；多留的時間是給還在跑的晶片推論或語言模型回覆，它們要先結束，才能放開晶片。強制結束會讓裝置重置。 |

`serve` 啟動 uvicorn 時設 `proxy_headers=False`（B5），這樣請求的來源位址一定是真正的 TCP 對方（第 4 節）。

**埠**

| 埠 | 誰用 | 聽在哪裡 |
|---|---|---|
| 8000 | SayGuard：dashboard 和 API | 127.0.0.1；開啟區網後是所有網路介面（第 5 節） |
| 11434 | hailo-ollama 或 Ollama，只在 D4 決定把語言模型獨立成一個伺服器時才有 | **只能聽 127.0.0.1。** hailo-ollama 預設聽所有介面的 8000 埠，會跟 SayGuard 搶埠，也會對外開放，所以要用 `OLLAMA_HOST=127.0.0.1:11434` 啟動（A8、C7）。 |
| 8001 | 同一台開發電腦上的第二個 SayGuard，展示多台主機用（B14） | 只聽 127.0.0.1（見下方） |
| 8554 | 筆電 1 模擬的攝影機（RTSP，mediamtx 的預設埠；B2、C16） | 筆電 1 的區網位址 |

**8001 埠的第二個 SayGuard**（B14）只用在裝了 PC 後端（PyTorch）的開發電腦；安裝版產品不帶 PyTorch。

- 它用自己的設定檔，所以狀態資料夾、設定、紀錄和 PIN 都各自獨立（第 2 節）。
- `SAYGUARD_WORK` 和 `SAYGUARD_CHIP_LOCK` 跟第一個相同，所以模型共用，兩邊也看得到同一個晶片鎖。
- 晶片一次只能給一個程序用，所以它跑 PC 後端：它會顯示晶片在第一個手上，不跟它搶。
- 它只聽 127.0.0.1；第一個 SayGuard 用 `http://127.0.0.1:8001` 把它當成其他主機連線。

**防火牆（C5、C9）**

安裝檔加一條輸入規則：

- 只給 `sayguard` 服務用（`-Service sayguard`），其他程式不能借用；
- 本機埠 TCP 8000；
- 遠端位址 `LocalSubnet`；
- 適用「私人」和「網域」設定檔。

這條規則要成立，靠兩件事：

- **服務 SID 類型**（見上表）。Windows 只對 SID 類型是 `unrestricted` 或 `restricted` 的服務套用限定服務的規則。
- **Python 子程序。** C5 要在筆電 2 上確認，這條規則也涵蓋服務包裝程式啟動的 Python 程序；不涵蓋的話，先告訴 lead 再換做法。

其他規則：

- 這是 C5 新增的工作。
- 解除安裝時一律移除（C9），取代 C9「有開區網才移除」的寫法。
- SayGuard 本身不改防火牆。
- Windows 11 會把新連上的網路當成「公用」，公用網路上這條規則不適用。區網連線開著時，`/api/state` 會回報這件事（第 7 節），狀態頁也會提醒老闆把網路改成「私人」。

**環境變數**

| 變數 | 用途 |
|---|---|
| `SAYGUARD_WORK` | 資料資料夾。預設 `D:/ugen-work`。 |
| `SAYGUARD_CHIP_LOCK` | 晶片鎖檔。預設 `<SAYGUARD_WORK>/chip.lock`。 |
| `SAYGUARD_USER` | 誰在用晶片，`tools/chip.py` 會顯示。共用開發機時用。 |
| `SAYGUARD_CHIP_HELD` | 由 `tools/chip.py` 設給它代為執行的指令，不要自己設。 |
| `SAYGUARD_SERVICE` | （C2）由服務包裝程式啟動時是 `1`。這時要求重啟會讓程序結束（第 5 節）。 |
| `SAYGUARD_TEST_SECRETS` | （B4）設成 `1` 時，測試可以不用 DPAPI 存祕密（第 3 節）。只給測試用。 |

## 2. 設定：基礎 YAML 和 local.yaml

**基礎設定檔**跟著程式一起出貨，執行時不改：

- 安裝版用 `configs/product.yaml`（C5）；
- 開發時用 `configs/site.yaml` 等。

**local.yaml（B4）。** 老闆在 dashboard 改的東西都存在另一個檔案 `local.yaml`，絕不寫回基礎設定檔。

**只有要求的設定檔才會儲存設定。** 基礎設定檔用這個鍵要求：

```yaml
local_file: "@work/state-product/local.yaml"
```

這取代 #19「一律合併 `SAYGUARD_WORK/state/local.yaml`」的寫法。

**沒設 `local_file` 的設定檔**

- 沒有已儲存的設定。`update_local` 會丟出 `sayguard.config.SettingsOff`，由 `create_app` 裡的例外處理（B4）轉成 409、代碼 `settings_off`。所以下表的每個鍵都一樣回應，不管是哪個包寫的。
- **也沒有登入。** 它存不了 PIN，所以原本要 session 的事，本機請求都能直接做，跟現在一樣。`/api/auth` 底下的端點對本機請求回 409 `settings_off`；區網來的會先回 403 `lan_off`（第 4 節）。
- **從區網永遠連不到。** 沒有 PIN 時，serve 不會綁區網位址（第 5 節）。
- **dashboard 不會自己打開設定精靈。** 精靈的每一步都會回 409，進度（`setup`）也存不了。
  - B4 在這種設定檔的 `/api/config` 加上 `saves_settings: false`，B8 讀它來判斷。
  - 在這種設定檔上，這取代 B8「沒有 PIN 或沒有攝影機時自動打開」的寫法。
- **照常能用的。** 規則存在 `rules_file`，屬於紀錄、不是設定，所以照常能用。
  - 評估用的設定檔（`configs/eval/*.yaml`）、Stage I 的展示設定（`configs/site.yaml`、`configs/warehouse.yaml`），以及用預設設定檔跑的 `serve`，都照常能用，A8、A9 的驗收也一樣。
  - 它們永遠不會混進老闆的設定。
- **開發時要試儲存設定、登入或重建 pipeline**，就用有設 `local_file` 的設定檔：
  - B4 為自己的測試加一個 `configs/dev_local.yaml`（`configs/site.yaml` 加上 `local_file`）。
  - A5 驗收第 3 條和 B5 的登入測試也用它，取代 A5 原本寫的 `configs/site.yaml`。

**每個設定檔一個狀態資料夾。** 有設 `local_file` 的設定檔，所有紀錄都放在 `local.yaml` 所在的資料夾，名稱是 `@work/state-<設定檔名稱，不含 .yaml>/`：

- `rules_file`、`events_db`、`snapshots_dir`；
- PIN 和 session 檔（B5；取代 #32 寫的 `SAYGUARD_WORK/state/`）；
- webhook 待送佇列（C6）。

| 設定檔 | 狀態資料夾 |
|---|---|
| `configs/product.yaml`（C5） | `@work/state-product/` |
| b1 的 `configs/demo_*.yaml` 執行設定，例如 `configs/demo_wizard.yaml` | `@work/state-demo_wizard/` |
| `configs/dev_local.yaml`（B4） | `@work/state-dev_local/` |
| 8001 埠第二個 SayGuard 的設定檔（B14） | `@work/state-<它的名稱>/` |

- 這樣不同設定檔的規則、事件和 PIN 不會混在一起。Stage I 的設定檔照舊用自己的資料夾（`@work/state/`、`@work/state_site/`），沒有任何設了 `local_file` 的設定檔會用到。
- 要重置設定精靈，就清掉那個設定檔的狀態資料夾。這取代 B8 寫的「清掉 `SAYGUARD_WORK/state`」。

**設定精靈的進度（B8）。** 存在 `local.yaml` 的 `setup`。`sayguard/wizard.py` 透過 `GET` 和 `PUT /api/setup` 讀寫：

```yaml
setup:
  step: rules        # pin | cameras | mode | rules | alarm：精靈下次從這一步開始
  mode: helmet       # helmet | warehouse：在精靈裡選的防護模式（只記錄，見下）
  done: true         # 按了精靈的「完成設定」
```

- **dashboard 自己打開精靈的條件**：設定檔會存設定、`done` 不是 `true`，而且還沒有 PIN 或還沒有攝影機（`wizard.wants_wizard`）。PIN 檔壞掉算已經有 PIN。打開時從存好的 `step` 開始；瀏覽器還沒登入時，先經過 PIN 那一步。
- **PIN 和攝影機都有了、做到一半關掉的精靈**，不會在每次載入時蓋住 dashboard（例如警衛的畫面）。⚡ 按鈕會從存好的 `step` 打開它；`done` 不是 `true`、而且存了 `pin` 以外的步驟時，dashboard 會在這個按鈕上做記號。
- `done` 是 `true` 之後就不會再自己打開；⚡ 按鈕照樣打得開，從第一步開始。
- **`GET /api/setup`** 回 `{saves_settings, has_pin, cameras, step, mode, done, open}`；`open` 就是上面的判斷。沒設 `local_file` 的設定檔：`saves_settings` 和 `open` 都是 `false`。
- **`PUT /api/setup`** `{step?, mode?, done?}` 只存送來的鍵（`null` 當作沒送），這個格式的其他鍵保留，回應和 `GET` 一樣；`setup` 底下其他的東西會拿掉。其他鍵或值回 422，`done` 不是 JSON 的 `true`／`false`（例如 `"yes"`、`1`）也回 422；沒設 `local_file` 回 409 `settings_off`；和所有寫入一樣，要 session 或 `write` 金鑰（第 4 節）。
- **手動改過、不合格式的值**當作沒存：step 是 `pin`、沒有模式、沒有完成。只有 `done: true` 算完成。下一次 `PUT` 會把這種值拿掉，不會寫回去。
- **模式只記錄。** 倉儲模式要安裝人員在設定檔裡校正平面圖（`site:`），所以在精靈裡選它不會改變正在跑的 pipeline；精靈會照實說明。
- 精靈其他步驟都用現有的功能存：PIN 用 `/api/auth`（B5），攝影機用 `/api/cameras`（B4、B6），規則用 `/api/rules`。警報音開關就是 B3 的靜音，由各瀏覽器自己記；B8 不寫 `alarm` 鍵。

**讀取設定**

`sayguard.config.load_config(path)` 先讀基礎設定檔；基礎設定檔有設 `local_file`、而且那個檔案存在時，再把它合併上去：

- 對照表（mapping）逐鍵合併，每一層都一樣。
- `local.yaml` 裡的清單或單一值，會整個取代基礎設定的值。例如 `cameras: []` 就代表沒有攝影機。
- 基礎設定檔有 `site:` 區塊時（倉庫模式，例如 `configs/warehouse.yaml`），`load_config` 不採用 `local.yaml` 裡的 `cameras` 和 `camera_next`：校正過的攝影機只能來自設定檔。

`sayguard/config.py` 裡還有這幾個函式（B4）：

```python
from sayguard.config import read_local, update_local, effective, apply_overrides, load_and_build

read_local(cfg) -> dict                  # 只有已儲存的設定；沒有的話回 {}
update_local(cfg, lambda d: d.setdefault("notify", {}).update(outputs=outputs))   # 沒有 local_file 時丟 SettingsOff
effective(cfg) -> dict                   # 基礎設定合併當下的 local.yaml
apply_overrides(cfg, {"detector.backend": "hailo"})       # 點號分隔的鍵 -> 巢狀的鍵
load_and_build(config_path, overrides, use_local=True) -> (cfg, pipe)   # 建構失敗就丟例外
```

- **`effective(cfg)`** 給不必重建就會改變的設定用：`shifts`、`notify`、`alarm`、`lan`。API 金鑰（`auth.api_keys`）只從 `local.yaml` 讀，不和基礎設定合併（第 4 節）。`effective(cfg)` 每次呼叫都重讀 `local.yaml`，所以透過 `update_local` 改了班別，C6 的路由馬上跟著變。`rt.cfg` 只是建 pipeline 時用的那一份。
- **`apply_overrides`** 把命令列的覆寫參數（點號分隔的鍵，例如來自 `serve --backend hailo`）轉成巢狀的鍵。
- **`load_and_build`** 讀設定（`use_local` 是 false 時不讀 `local.yaml`），套用覆寫參數，建好 pipeline，兩個一起回傳。建構失敗就丟例外，本身沒有退路，由下面的呼叫端決定怎麼退。

**啟動**（在 `__main__.py`；第 1 步是 B5 的，第 2～4 步是 lead 的）：

1. 基礎設定有設 `local_file` 時，先鎖住那個檔案所在資料夾裡的 `serve.lock`，一直拿到程序結束：
   - 鎖法跟 `sayguard/chiplock.py` 一樣，直接鎖那個路徑；`SAYGUARD_CHIP_HELD` 不能跳過它。程序不論怎麼結束，鎖都會自動放開。
   - 已經被別的程序拿著時，印出是誰拿著（`chiplock.holder(path)`），以結束代碼 2 結束。
   - 兩個 SayGuard 程序不會共用同一個狀態資料夾，靠的就是這把鎖。
2. `load_and_build(path, overrides)`。
3. 失敗的話，改呼叫 `load_and_build(path, overrides, use_local=False)`，並把第一次的錯誤以 `config_error` 傳給 `create_app`。
4. 還是失敗，代表基礎設定本身壞了：帶著錯誤結束程序。

**重建**：見第 3 節。

**寫入 local.yaml。** 程式只能用 `update_local(cfg, fn)` 寫 `local.yaml`。它會：

- 讀檔，讓 `fn` 直接修改這個 dict，再寫回去；
- 讓同一個程序裡一次只有一個人寫。程序裡的讀取（`read_local`、`effective`、`load_config`）也拿同一把鎖，所以換檔時程序裡不會有人開著這個檔；
- 先寫暫存檔再 `os.replace`，不會寫到一半。Windows 上只要有其他程式（防毒、索引服務）開著這個檔，`os.replace` 就會失敗，所以最多重試 2 秒才放棄；
- 存成 UTF-8 的 YAML，鍵的順序不變；
- 保留 `fn` 沒動到的每個鍵。

**local.yaml 的其他規則**

- **只有 SayGuard 的伺服器程序會寫 `local.yaml`。** 唯一的例外是 `reset-pin`（第 4 節），它會先確定 SayGuard 已經停下來。兩個 SayGuard 程序也不共用同一個 `local_file`，由 `serve.lock`（見上方「啟動」）把關。
- **絕不從 `rt.cfg` 組出 `local.yaml`。** `rt.cfg` 在記憶體裡存著每支攝影機含密碼的播放網址（第 3 節）。寫進檔案和放進 API 回應的設定，只能來自 `read_local()` 或基礎設定檔。
- **`local.yaml` 壞掉**（不是合法的 YAML）時，改名成 `local.yaml.bad-<時間>`，SayGuard 用基礎設定啟動，並由 `config_state` 回報（第 7 節）。

**改了之後怎麼生效**

- 攝影機和區域名稱需要新的 pipeline，所以都走 `rebuild()`（第 3 節）。
- `notify`、`shifts`、`alarm`、`lan` 用到時透過 `effective(cfg)` 讀；`auth.api_keys` 透過 `read_local(cfg)` 讀（第 4 節）。
- `lan` 在下次啟動時生效（第 5 節）。
- 規則的靈敏度（B12）不是 `local.yaml` 裡的設定，而是 `rules_file` 裡每條規則的欄位（見下方），所以不用重建，沒有 `local_file` 的設定檔也能用。

**最上層的鍵。** 每個鍵只有一個負責人，各包只寫自己的鍵：

| 鍵 | 負責 | 內容 |
|---|---|---|
| `cameras` | b1（B4） | 攝影機清單（第 3 節） |
| `camera_next` | b1（B4） | 下一支攝影機 id 的編號。一定大於 `local.yaml`、基礎設定、`rules_file` 裡的規則和 `events_db` 事件中出現過的最大 `camNN`，所以 id 不會重複使用，壞掉的 `local.yaml` 被移開後也一樣。 |
| `zones` | b1（B12） | 區域名稱，合併進基礎設定的 `zones`：`{<區域 id>: {zh, en}}`，由 `PATCH /api/zones/{id}` 寫入（見下方） |
| `shifts` | b1（B12） | 班別（格式見下方） |
| `sensitivity` | b1（B12） | 不使用。B12 把靈敏度做成每條規則的欄位（見下方）。 |
| `setup` | b1（B8） | 設定精靈的進度和選的模式 |
| `alarm` | b1（B3） | 警報音設定 |
| `lan` | b1（B5） | `enabled: true \| false`（第 5 節） |
| `auth` | b1（B5） | API 金鑰的雜湊（第 4 節）。PIN 不放這裡，B5 另外存一個檔在狀態資料夾。 |
| `peers` | b1（B14） | 其他 SayGuard 主機和它們的金鑰。金鑰屬於要保存的祕密（第 3 節）。 |
| `notify` | c1（C6） | 警報出口，以及哪些警報送給誰（第 11 節） |
| `dashboard` | b1（B16） | `chip_numbers: auto \| hide \| show`。`hide` 時，dashboard、畫面格和狀態頁都不顯示晶片的數字：幀率、每批或每次的耗時、容量和負載估計。`auto` 是預設（沒寫或寫了不認得的值也算）：這份設定只要有模型在 UGen300 上跑，就隱藏。這裡的「在 UGen300 上跑」指偵測、語言模型或語音的 backend 是 `hailo`，或複核是 `clip_hailo`。晶片上量到的數字不對外公開（AGENTS.md 第 8 節第 9 條）。`/api/config` 用 `hide_chip_numbers` 告訴 dashboard 結果；`/api/state` 的數字一個都不少。通常寫在基礎設定，不寫在 `local.yaml`。 |

其他最上層的鍵會蓋過基礎設定裡同名的鍵。要新增前先告訴 lead，好在這張表加一列。

**班別。** C6 要依班別決定警報送給誰，B12 負責編輯班別，所以格式在這裡先定好：

```yaml
shifts:
  - id: day                        # [a-z0-9_]+，不能重複
    name: {zh: "早班", en: "Day shift"}
    start: "06:00"                 # 當地時間，HH:MM
    end: "14:00"
  - id: night
    name: {zh: "夜班", en: "Night shift"}
    start: "22:00"
    end: "06:00"                   # end 比 start 早：跨過午夜
```

- 一個班別包含 `start`、不含 `end`。
- `start` 不能等於 `end`。
- 班別重疊時，某個時間點算在清單裡第一個符合的班別。

`sayguard/shifts.py`（b1，B12 寫的）提供 `current_shift(cfg, ts) -> str | None`，每次呼叫都從 `effective(cfg)` 讀，所以改了班別馬上算數。這是給 C6（#41）用的，C6 現在還沒呼叫它。它不會丟例外：一時讀不到設定時（`local.yaml` 被其他程式開著、基礎設定檔被移走或壞掉），用預設班別，`GET /api/shifts` 的 `error` 會說明原因。

- **預設值。** `local.yaml` 和基礎設定都沒有 `shifts` 時，用這三班：早班（`day`）06:00–14:00、中班（`evening`）14:00–22:00、夜班（`night`）22:00–06:00。
- **檢查。** `id` 符合 `[a-z0-9_]+`（最多 32 個字元）而且不重複。`name` 要有 `zh` 或 `en`（或兩個都有），每個 2 到 20 個字、不能有控制字元或壞掉的字元（落單的 UTF-16 半個字）。1 到 8 個班別：空的清單會讓 C6 沒有班別可依，而且在 dashboard 上沒辦法回到預設值。`start`、`end` 是 `HH:MM`；`24:00` 存成 `00:00`。手寫的 `local.yaml` 可以不加引號：YAML 1.1 會把 `23:00` 讀成 60 進位的數字 1380（`07:00` 還是文字），程式會把它轉回 23:00。比 60 小的數字（`start: 22`）是只寫了小時，會被拒絕；送到 `PUT /api/shifts` 的數字也一律拒絕。
- **給 parser 的檢查，只在 `PUT /api/shifts` 做**，而且只查還沒在用的名稱（dashboard 的編輯器會把名稱原樣送回）：照 parser 比對班別名稱的方式，不能和別的班別的名稱重疊（「夜班」和「深夜班」、「夜間班」和「夜间班」，句子裡分不清），也不能是 parser 在一般規則句子裡就會找到的字（`shifts.py` 的 `PLAIN_RULES`，例如 "Alert"）。兩個班別用同一個名稱，就算都已經在用也會被拒絕。手寫的清單只檢查格式，所以 C6 依班別分派時，不會因為 parser 分不清兩個名稱就少了一個班。
- **沒通過檢查的清單**（手改的）不會用：改用預設值，`GET /api/shifts` 的 `error` 會說明原因。
- **`GET /api/shifts`** 回 `{shifts, saved, error, saves_settings}`；`local.yaml` 有自己的清單時 `saved` 是 true。**`PUT /api/shifts`** `{shifts: [...]}` 先檢查，再整份換掉：422 `invalid_shift`（新的班別名稱裡含有區域的 id 或名稱時也一樣，照 parser 比對名稱的方式：有一區叫「大門」/ Gate 時，「大門」「大門班」"Gate shift" 都不行，因為這種班別永遠講不出來；班別名稱在區域名稱裡面則沒關係，例如「夜班」和「夜班休息區」；攝影機名稱也一樣，班別名稱裡含有攝影機名稱就不行，例如有一支攝影機叫 "Dock" 時的 "Dock shift"）；沒有 `local_file` 的設定檔回 409 `settings_off`；一時讀不到設定時回 503 `config_unreadable`（帶 `Retry-After`）；body 不是 `{shifts: [...]}` 時，先回 422。這是一般寫入，不會重建。
- **口述班別。** `/api/rules/parse` 會把班別交給規則 parser（`parse(..., shifts=)`），所以「夜班進 A 區沒戴安全帽超過 5 秒要警報」會得到夜班的時段。`scripts/eval_rules.py` 也這樣解析。
  - 句子裡明確講的時間比班別名稱優先。只有看不出早晚的鐘點（1 到 12 點、沒講晚上、早上、am、pm），起點又不在那個班別裡時（「夜班10點以後」會讀成 10:00），才列為時間問題，因為看不出老闆指的是幾點；講清楚的時間就算在班別外面也照用（「夜班晚上9點到早上6點」是 21:00–06:00）。句子有鐘點時，排除班別的說法照樣列為時間問題（不然「晚上8點以後A區不能有人，夜班除外」會把夜班也包進去）；看不出早晚的鐘點，下面列的班別問題除了「誰收警報」都照樣列（「早班和中班10點以後」）。在班別裡、只講起點的（「早班10點以後」），結束時間用班別的結束，不是 06:00：10:00–14:00。
  - 班別和別的時間詞連在一起（「白天和夜班」「下班後和夜班」、"the night shift and weekends"）也列為時間問題：只取班別會悄悄把規則的範圍縮小。
  - 只在區域和攝影機名稱以外找班別名稱：叫「夜班區」的區域還是一個地方。
  - 這個場地沒有的班別（小夜班、深夜班、大夜、白班、白天班、下午班、甲班、第三班、"graveyard shift"、"late night shift"、"3rd shift"、"PM shift"、"on nights"），以及拿班別當時間起點或終點的說法（「夜班結束後」、「早班下班後」、「下夜班」、"after the night shift"、"once the day shift is over"），會在確認卡上列為問題，老闆要直接說時間，或在確認卡上選一個時段，才能啟用（問題還在時，快選不會顯示任何一個已選，「全天」也一樣）。
  - 把班別排除的說法（「除了夜班以外」「非夜班」「沒有夜班的時候」、"except on the night shift"：是相反的時段），以及一句講兩個以上班別（「早班和中班」「日夜班」「早中班」、"the day and evening shifts"）也一樣列為問題：一條規則只有一個時段。
  - 這些說法列不完，所以中文班別名稱後面幾個字內（到下一個逗號為止）出現排除或起點終點的字（「夜班例外」「夜班免戴」「夜班不用戴」「夜班還沒開始」；「前」「後」只看緊接在名稱後面、還沒講到地點的：「早班上班前」「早班過後」「夜班最後一小時」算，「夜班時有人進入A區後」不算），或英文班別所在的那一句裡有排除的字（"not required in Zone A on the night shift"、"skip the night shift"、"the night shift is exempt"；"…, ignore forklifts" 不算），也列為問題。講結束時間或班別的一部分也一樣（「夜班凌晨2點以前」「夜班到凌晨2點」「夜班後半段」「夜班頭兩小時」、"on the night shift until 2 am"），「夜班不適用」「夜班外的時間」、"when it isn't the night shift"、"the night shift doesn't need…" 也是。班別旁邊的「還沒戴安全帽」不算起點終點。還是沒認出來的說法會得到那個班別的時段，確認卡會顯示（「夜班 22:00–06:00」），老闆啟用前看得到。
  - `/api/rules/parse` 另外回 `time_problems`：只跟時間有關的問題（也都在 `problems` 裡）。老闆在確認卡上選了時段，確認卡就不再列這些。
  - 班別名稱用在人或一群人身上（「夜班班長說」「夜班長說」、"the night shift supervisor"），或指別的東西（「早班車」「早班機」「中班表」），講的是誰或什麼，不是什麼時候：不給時段，也不列問題。
  - 跟在「通知、提醒、告訴」這類動詞後面（「通知夜班」、"tell the night shift"）是指誰收警報，規則還不能指定（C6），老闆也可能是指那個班的時段：列為時間問題，在確認卡上選時段就解決。
  - 口語的說法比 parser 認得的多。不論句子怎麼講，確認卡在啟用前都會顯示規則的時段和班別名稱。
  - 一時讀不到班別時（`local.yaml` 被其他程式開著、基礎設定檔被移走或手改成不合法的 YAML），解析改用預設班別，不會失敗。
  - 規則存的是時段本身，所以之後改班別時間，已經用它訂的規則不會跟著改。

**區域名稱（B12）。** `PATCH /api/zones/{id}` `{zh?, en?}` 改區域名稱。名稱寫進 `local.yaml` 的 `zones`，這個寫入會重建（第 3 節），所以 parser、語音模型的詞彙和 `config_id` 都會跟著變。把攝影機指到某個區域用 B6 的 `PATCH /api/cameras/{id}` `{zone}`；API 不能新增或刪除區域。

- 下面的長度和控制字元檢查，每個送來的名稱都查；其他檢查只查有改的名稱：區域的 id 和原樣送回的名稱不拿去比對（所以 aisle_1 和 aisle_10 這種區域還是能改名）。
- 名稱 2 到 40 個字、不能有控制字元或壞掉的字元（422 `invalid_zone_name`）。不能是規則 parser 會和別的區域搞混的名稱（422 `duplicate_zone_name`，訊息會說是哪一區）：名稱裡找得到別的區域的 id 或名稱，或別的區域的名稱裡找得到它。由 parser 自己判斷，所以大小寫、全形、簡體字、空格、結尾的「區」都算：有一區叫「大門」時，「大門區」「大門外」「大门」都不行。
- parser 在一般規則句子裡就會找到的名稱（`shifts.py` 的 `PLAIN_RULES`："in"、"Hat"、「安全」），會讓幾乎每條口述規則都套到這一區：422 `invalid_zone_name`。
- parser 會在班別名稱裡找到的名稱（「夜班區」，結尾的「區」可省略；「早班」；"Night"）會搶走每一句口述的班別：422 `zone_name_is_shift`。只是名稱裡含有班別名稱（「夜班休息區」）則沒關係。
- 改成區域原本的名稱時回 200，不會重建。
- **攝影機名稱（B12）。** `POST /api/cameras`，以及名稱有改的 `PATCH`（dashboard 每次移區都會把名稱送回），不收 parser 會在班別名稱裡找到的攝影機名稱（"Night"、「夜班」，連 "Day shift" 裡的單一個 "y" 也算）：422 `camera_name_is_shift`。parser 找班別名稱之前會先把攝影機名稱塗掉，這種攝影機會吃掉每一句口述的班別。
- parser 單獨或前面加 "at" 就能讀出時間的名稱（「夜間停車場」「下班後休息室」、"After Hours Store"、"Night Store"："at Night Store" 有 "at night"）會讓這一區的每條規則都帶時段：422 `invalid_zone_name`。parser 能從名稱讀出規則種類、人數、秒數或低嚴重度的也一樣（「安全帽倉庫」、"Helmet Store" 會讓這一區的每條規則都變成安全帽規則，「記錄室」會讓警報只記錄）。只會讓嚴重度變高的名稱可以（「危險區」「緊急出口」、"Danger Zone"：這一區的規則都是高，確認卡會顯示）；物件是在區域名稱以外找的，所以「堆高機停放區」也可以。
- 改名之前訂的規則，名稱和警報文字照舊（兩者都是解析時寫下的文字）；規則清單的「位置」顯示區域現在的名稱。
- 和別的區域裡的攝影機名稱重疊的名稱：422 `duplicate_zone_name`（訊息會說是哪支攝影機）。同時講到兩者的規則會同時限定那支攝影機和這一區，兩者交集沒有任何攝影機。只有改區域名稱時會查；攝影機的寫入（B6）不查，這種規則在確認卡上會顯示 "no camera matches this scope"。
- `local.yaml` 的 `zones` 裡不是 mapping 的項目（手改的，例如 `yard: Yard2`），以及裡面不是文字的 `zh`、`en`，讀設定時會略過，log 只留一次警告；基礎設定的區域照舊，改名時會把它換掉。合併本身還是逐鍵合併（B4），所以基礎設定沒有的 id 照樣會加進來。
- 404 `unknown_zone`；倉儲模式回 409 `site_mode`（它的區域是平面圖上的多邊形，跟攝影機一樣在設定檔裡改）；沒有 `local_file` 回 409 `settings_off`。

**靈敏度（B12）。** 每條規則有 `sensitivity`：`low`、`medium`（預設）或 `high`。它是 `rules_file` 裡規則的欄位，用 `PATCH /api/rules/{id}` `{sensitivity}` 設定（同一個請求也可以帶 `enabled`）。

- `medium` 就是 B12 之前每條規則的行為，所以沒有這個欄位的規則行為不變。
- `min_duration_s` 存的是目前這一段的值。切換時以中的值換算：`low` ×2、`high` ×0.5。句子裡講的秒數（「超過 5 秒」）就是中的值。它必須是有限的數字：切換後會變成無限大的，回 422；送來的規則帶這種值也一樣。
- `low` 另外只算有把握的偵測：信心至少 0.35，也就是 tracker 自己的標準（`sayguard.tracking.LOW_CONF`：這麼有把握的偵測才能開一個新的追蹤）。人和開放詞彙的物件都一樣（物件從 0.20 起就會回報）。`medium` 和 `high` 偵測器回報的都算（`detector.conf`、`open_vocab.conf`）；偵測器不會回報比這更低的，所以 `high` 沒辦法比 `medium` 算更多。只用在每台攝影機各自判斷的模式：倉儲模式的判斷（`RuleEngine.evaluate_site`）不套用它，所以那裡只有秒數會變。
- 這些值是給老闆選的，沒有用任何資料集調過。
- 靈敏度是每條規則各自設定，不是每支攝影機（任務說兩種都可以）。只看一支攝影機的規則，就等於給那支攝影機自己的靈敏度；而且老闆本來就在規則卡上看規則。

## 3. 攝影機、祕密保存與重建 pipeline

### 攝影機欄位（B4）

`local.yaml` 的 `cameras` 和 `/api/cameras` 都用這些欄位：

| 欄位 | 型別 | 說明 |
|---|---|---|
| `id` | 字串 | 由伺服器依 `camera_next` 指定（`cam01`、`cam02`…）；POST 時帶 `id` 會回 422。**刪掉之後也不會再用**，因為規則和事件都用 id 指攝影機。 |
| `name` | 字串 | 顯示在畫面格上，必填 |
| `zone` | 字串 | `zones` 裡的一個鍵，必填；設定精靈會給一個預設值 |
| `brand` | 字串 | `hikvision`、`dahua`、`uniview`、`hanwha`、`vivotek`、`xmeye`、`custom` |
| `ip` | 字串 | 單純的主機名稱或 IP 位址：不帶協定、不含 `/` 或 `@`。`custom` 不用。 |
| `port` | 整數 | RTSP 埠，預設 554 |
| `channel` | 整數 | 從 1 開始，預設 1 |
| `stream` | 字串 | `sub`（預設，子碼流）或 `main`（主碼流） |
| `user` | 字串 | 可以空白 |
| `password_enc` | 字串 | 保護過的密碼（見下方），絕不送到瀏覽器 |
| `source` | 字串 | 只有 `custom` 用：網址範本，裡面不含任何帳號密碼（見下方） |
| `local_copy` | 字串 | 選填（B16）。這台電腦上的一個影片檔，內容和這支攝影機的串流是同一段錄影（`@work/...`、絕對路徑，或相對於 repo 的路徑）。只在設定檔裡手寫，不經過 `/api/cameras`，也不會送給瀏覽器：`/api/config` 只給 `has_local_copy: true`。給 `POST /api/cameras/local-copy` 用（見下方「本機錄影」）。 |

**攝影機怎麼存**

- 沒有 `brand` 的攝影機（例如 Stage I 的設定檔）當成 `custom`。
- 基礎 YAML 裡的攝影機只是第一次啟動的預設值：
  - `local.yaml` 沒有 `cameras` 鍵時，用基礎清單。
  - 第一次透過 API 修改時，把整份清單寫進 `local.yaml`。
- 倉庫模式（基礎設定檔有 `site:` 區塊）的攝影機只能來自設定檔；這時對 `/api/cameras` 的寫入回 409，並說明原因。
- 一支攝影機都沒有也是合法的設定：`serve` 照常啟動，dashboard 會帶使用者進設定精靈。

**pipeline 拿到什麼**

`load_config`（B4）會用 `sayguard.cameras.source_for(cam)`，在記憶體裡替每支攝影機補上 `source`：

- 品牌攝影機用品牌範本組出網址。
- `custom` 則把範本填好。
- 帳號和解開的密碼都用 `urllib.parse.quote(value, safe="")` 編碼，所以裡面就算有 `/`、`@` 或 `:`，也改變不了網址指向哪台主機。

所以 `pipeline.py` 照舊讀 `c["source"]`。

- 填好的網址只存在記憶體裡，不寫進檔案、log 或 API 回應；也絕對不要把設定整個寫進 log。
- **密碼在這台電腦解不開的攝影機**，照樣留在攝影機清單裡，但 `source: None`、`needs_password: True`。
  - pipeline 不啟動 `source` 是 `None` 的攝影機；`pipeline.py` 的這個檢查由 lead 在 B4 需要之前加好。
  - `build_state`（B4）把它列成 `online: false`、`reason: "needs_password"`（第 7 節）。

**SayGuard 依請求去開的網址**

這包括 `custom` 的來源、`/api/cameras/test` 和 `/api/cameras/nvr-channels`。

- 只接受 `rtsp://`、`rtsps://`、`http://`、`https://` 開頭的網址，其他一律回 422。
- 這是因為 FFmpeg 也接受 `file:`、`concat:` 這類寫法；服務以 LocalSystem 身分執行，等於能讀電腦上的任何檔案。
- 影片檔（`@work/…`）只能寫在設定檔裡當來源，不能透過 API 設定。展示用的就是這種。
- `ip` 必須是單純的主機名稱或位址（見上表），帶協定或路徑的值回 422。
- **測試端點只用請求裡送來的東西。**
  - `/api/cameras/test` 和 `/api/cameras/nvr-channels` 絕不填入已存的密碼。
  - 要測試已存的攝影機又不想重打密碼，就用不帶內容的 `POST /api/cameras/{id}/test`，它只測已存的那個位址。

**攝影機測試回什麼**（B6）

- 欄位組不出網址時回 422 `{code, message}`：`invalid_ip`、`invalid_port`、`invalid_url`（包括 `file:` 網址）、`invalid_channel`、`single_channel`、`unknown_brand`、`credentials_twice`、`invalid_stream`、`invalid_credentials`（帳號或密碼裡有控制字元）、`field_too_long`。這取代 B6 之前 `/api/cameras/test` 和 `/api/cameras/nvr-channels` 回的 400 加中文字串（lead 在 PR #79 初審第 3 點的決定）。`POST` 和 `PATCH /api/cameras` 用同一個函式、同樣的順序檢查欄位，回同樣的 code，所以測試接受的欄位，存檔也接受：
  - 位址只填主機或 IP，可加 `:通訊埠`；貼上 `rtsp://` 或路徑，兩邊都是 `invalid_ip`；
  - `port` 不在 1–65535 時是 `invalid_port`，就算位址裡自己帶了 `:通訊埠` 也一樣；
  - `stream` 只能是 `sub` 或 `main`（空字串是 `invalid_stream`）；自訂網址是單一串流，`channel` 不是 1 就是 `single_channel`；
  - 自訂網址的帳密部分有控制字元（直接打的或寫成 `%0D%0A`）是 `invalid_credentials`。
  測試沒有名稱和區域，所以存檔仍可能回 `unknown_zone` 這類 code。`PATCH` 檢查的是改完之後的攝影機：沒送的欄位用存著的值。例外是自訂網址的攝影機：存著的通道、通訊埠和碼流不檢查（自訂網址沒有這幾樣；改成自訂網址時，原本品牌的也不帶過去），所以不會擋住改名。PATCH 自己送的通道、通訊埠或碼流照樣檢查。自訂網址的通訊埠寫 `:0` 是 `invalid_port`，和品牌的 `:0` 一樣。`PATCH` 沒送 `source`、`user` 或 `password` 時（`source` 或 `password` 送 `null`，以及送回和存著的、或和 `GET` 顯示的一樣的 `source`，都算沒送），自訂網址的攝影機存著的網址照原樣保留、不檢查（設定檔裡的攝影機可能播影片檔，API 本身不接受這種網址）：存著 `rtsp://192.0.2.10:0/live` 的攝影機，送 `{"name": …}` 仍回 200；同一個 PATCH 加上 `password` 就會檢查網址，回 422 `invalid_port`。測試的 `custom_url` 會把任何品牌當成自訂網址；存檔時，自訂以外的品牌帶 `source` 會被拒絕。一個欄位同時有兩個問題（太長又有控制字元）時，先報哪一個不保證。以下只有直接打 API 才碰得到，dashboard 碰不到：測試會忽略它不認得的欄位（包括存檔用的 `source`；測試用 `custom_url`）；測試和 NVR 掃描的 `password` 送 `null` 時是 FastAPI 自己的 422，沒有 `code`；NVR 掃描讀 `ip` 的規則一樣（不能帶協定、路徑或帳密），但不先檢查 `port` 欄位（`ip` 裡的 `:通訊埠` 優先）。自訂網址的攝影機，`port` 和 `stream` 會檢查但不會用到：它的網址自己帶通訊埠，而且只有一個串流。
- 有跑測試就回 200。`{"ok": true, …}` 帶 `width`、`height`、`latency_ms`（收到第一張解得出來的畫面花的時間）、`snapshot_jpeg_b64`、`snapshot_blurred`、`complete`。`{"ok": false}` 帶三種 `code` 之一：
  - `unreachable`：連不上這個位址（TCP 連線失敗），或位址根本不是查得到的名稱（例如打成 `192.168..10`）。
  - `bad_credentials`：照攝影機要的方式（Basic，或 MD5、SHA-256 的 Digest）送了帳號密碼，攝影機對 RTSP DESCRIBE（`http(s)` 串流則是 GET）還是回 401；或網址裡根本沒有帳密。被標成 `stale` 的 401 一律不算。RTSP：回應 Digest 挑戰的請求送在收到挑戰的同一條連線上（live555 把 nonce 綁在連線上），只有送在那條連線上的 401 才算數；攝影機在挑戰之後明說要關連線（`Connection: close`）時，回應送在新連線上，那裡的 401 也算數。`http(s)`：送在新連線上也算，因為 FFmpeg 的 HTTP 本來就會開新連線回應 401。
  - `no_video`：連上了但沒有畫面。攝影機回 404（沒有這個通道或串流）時帶 `hint: "not_found"`；這個位址 10 秒內一個位元組都沒回、沒回就斷線、或是網頁伺服器回應了 RTSP 請求（通訊埠打錯）時帶 `hint: "no_answer"`；FFmpeg 沒解出畫面時不帶 hint。回應讀不懂（別的協定、方言）的，交給 FFmpeg 判斷。
- 這些檢查都在 FFmpeg 開任何東西之前做。OpenCV 整個程序一次只開一個 FFmpeg 串流，所以大部分打錯位址、密碼或通訊埠的情況，不會再拖住正在重連的攝影機。以下交給 FFmpeg 判斷（這時密碼錯會顯示成 `no_video`）：
  - SayGuard 不回應的 Digest 挑戰（`MD5-sess`、`SHA-512-256`，或 realm、nonce、opaque 不是 ASCII）、只能部分回應的（只給 qop `auth-int`），以及被標成 `stale` 的；
  - RTSP 攝影機在挑戰之後沒說就關連線，而且在新連線上又這樣（檢查會在新連線上回應它自己的挑戰一次）；
  - 其他狀態碼（403、454、503 等）、讀不懂的回應、無法建立的 TLS；
  - 30 秒內還沒判斷出來的檢查。
- **一次只跑一個測試。** `/api/cameras/test`、`/api/cameras/{id}/test`、`/api/cameras/nvr-channels`，以及 B15 的 `/api/cameras/onvif-discover`、`/api/cameras/onvif-stream` 共用一把鎖；鎖被拿走時，每一個都馬上回 409 `probe_busy`。NVR 掃描過了 60 秒就不再開始新的工作（見下方）。
  - `POST /api/cameras/{id}/test` 在拿鎖之前也可能回：503 `starting`、404 `unknown_camera`、409 `needs_password`（這台電腦讀不出存著的密碼）、422 `not_network` 或 `invalid_url`，或是存著的欄位組不出網址時，回那個欄位的 code（`single_channel`、`invalid_ip`、`invalid_port`、`unknown_brand` 等，`local.yaml` 被手改過時）。兩種 409 靠 `code` 分辨。
- **縮圖。** 取第一張沒有 FFmpeg 灰色填補的畫面。從兩個關鍵影格之間連進 H.265 串流時，畫面在下一個關鍵影格之前會是一片灰，所以測試會再讀大約 5 秒（串流卡住時再加一次讀取逾時）；`complete: false` 表示畫面可能還有灰色區塊。dashboard 有打碼人臉時（`privacy.blur_faces`，預設開啟），縮圖整張以馬賽克顯示，橫向 16 格，因為測試沒有跑偵測器去找臉。
- 一次測試通常幾秒。最壞的情況：
  - FFmpeg 之前的檢查 30 秒內結束（每次連線 4 秒，名稱查到幾個位址就依序各試一次、但不超過 30 秒；每次等回應 10 秒，最多三次請求）；
  - 接著 FFmpeg 開串流最多 8 秒、第一張畫面最多 8 秒、等完整畫面大約再 5 秒，串流卡住時再加一次讀取逾時（8 秒）；
  - 加起來大約一分鐘（dashboard 等 90 秒），另外還要加上主機名稱的 DNS 查詢，以及在 FFmpeg 開串流的佇列裡排在重連攝影機後面的時間。

**NVR 掃描回什麼**（B9，`POST /api/cameras/nvr-channels`）

送 `{brand, ip, port, user, password, max_channels}`；`max_channels` 是 1～64，預設 32。只有範本裡有通道的品牌能掃（`hikvision`、`dahua`、`uniview`、`xmeye`）；`custom`、`hanwha`、`vivotek` 回 422 `single_channel`，欄位有問題時回上面那些 422 code。有些 NVR 登入失敗幾次就鎖帳號，所以**帳號密碼在做任何其他事之前先驗一次**：

1. 先對這個位址做一次 TCP 連線。
2. **驗一次帳密。** 先對通道 1 送不帶帳密的 RTSP DESCRIBE。回 401 時，在收到挑戰的那條連線上送唯一一次帶帳密的 DESCRIBE（Basic，或 MD5、SHA-256 的 Digest）。這一次回 401 就停：`{"ok": false, "code": "bad_credentials"}`，不會用這組密碼問任何通道。不帶帳密時回的既不是 401 也不是 2xx 的通道（404：那一路沒有攝影機），就改問下一個通道。XMEye 的帳密在路徑裡，所以它的第一個 DESCRIBE 就是那唯一一次。
   - NVR 在挑戰之後沒說就關連線時，會在新連線上不帶帳密再要一次挑戰。
   - 判斷不出來時就不再問任何東西：`{"ok": false, "code": "login_unknown"}`。這包括回不了或不確定的 Digest（`MD5-sess`、只有 `auth-int`、`stale`）、讀不懂的回應、第二次挑戰後又被關連線且第三條連線回 401，以及時間用完。
3. **其他通道**一次 8 個，每個都用上面連線測試的檢查，帶剛驗過的帳密。
4. **縮圖**：回 200 的通道，以及回應讀不懂的通道，一次 8 個。FFmpeg 照連線測試的方式讀一張畫面；dashboard 有打碼人臉時整張打馬賽克。

從掃描開始算 60 秒後就不再開始新的工作（TCP 連線和驗帳密也算在內）。正在跑的會跑完，所以最壞約一分半，dashboard 等 150 秒。

一律回 200：

- `{"ok": false, "code", "message", "brand", "ip", "port", "channels": []}`。`code` 是下面其中一個：
  - `unreachable`：TCP 連不上；
  - `bad_credentials`；
  - `no_answer`：沒有東西像 NVR 一樣回應，請看通訊埠；
  - `login_unknown`。
- `{"ok": true, "login", "brand", "ip", "port", "channels": [...]}`。
  - `login` 是 `checked`、`not_needed`（通道不用登入就回應）或 `not_checked`（沒有任何通道回 401 或 2xx）。
  - `ip` 和 `port` 是 `POST /api/cameras` 存檔時的寫法，dashboard 用來判斷哪些通道已經加過。
  - 每一路有 `channel`、`online`、`code`、`url`（已遮蔽）。有畫面的通道再加上和連線測試一樣的 `width`、`height`、`latency_ms`、`snapshot_jpeg_b64`、`snapshot_blurred`、`complete`。
  - `online` 為 true 有兩種情況：收到畫面（`code` 是 null）；或通道回了 200，但讀畫面前時間就到了（`code: "not_scanned"`，沒有縮圖）。
  - 其他情況 `code` 說明原因：
    - `not_found`：404，這一路沒有攝影機；
    - `no_video`：有回應，但 FFmpeg 讀不到畫面；
    - `no_answer`、`unreachable`；
    - `bad_credentials`：登入時接受的密碼，這一路卻拒絕；
    - `unknown`：回應讀不懂，也沒有畫面；
    - `not_scanned`：時間到了還沒問到。

**掃描會對 NVR 送什麼。** 不改 NVR 的任何設定。SayGuard 自己只送 RTSP DESCRIBE。縮圖是 FFmpeg 一般的 RTSP 讀取（OPTIONS、DESCRIBE、SETUP、PLAY、TEARDOWN），和連線測試、攝影機本身的串流一樣。

一個缺口：通道 1 不用登入就回 2xx（`not_needed`），之後別的通道卻要登入時，那個通道會用沒驗過的帳密各試一次。

**一次加入多支攝影機**（B9，`POST /api/cameras/batch`）

- 送 `{"cameras": [...]}`：1～64 個物件，每個和 `POST /api/cameras` 收的一樣。
- 每一支在存任何東西之前，先照 `POST /api/cameras` 的方式檢查。
- 有一支被拒就全部不存：回 422 和那一支的 code。`message` 開頭是 `Camera N: `，N 從 1 數起。
- 全部通過時，id 連號、一起存檔、只重建一次：回 201 `{"cameras": [...]}`，每支的格式和 `GET /api/cameras` 列的一樣。
- dashboard 的 NVR 勾選畫面用它加入勾選的通道。

**找 ONVIF 攝影機**（B15，`POST /api/cameras/onvif-discover` 和 `POST /api/cameras/onvif-stream`，在 `sayguard/onvif.py`）

Hikvision 從韌體 v5.5.0 起預設關閉 ONVIF，所以這是加分項：主要還是靠品牌範本。兩個請求都只讀，不會改裝置的任何設定。

- `POST /api/cameras/onvif-discover`（不用 body）送一次 WS-Discovery Probe（找 `dn:NetworkVideoTransmitter`）到 239.255.255.250:3702，收 3 秒內的回應。
  - Probe 送兩次，間隔 0.25 秒，UDP TTL 1。只從 IPv4 位址不對外的網卡送：用 Python 的 `is_private`，包含 10/8、172.16/12、192.168/16，以及文件網段（例如 demo 網路線用的 192.0.2.0/24）。不從 loopback、link-local 或公開位址送，也不帶任何帳密。
  - 回 200 `{"devices": [...], "more": bool}`：最多 64 台，每個回應的 IP 一台，照 IP 排序。回應的比這多時 `more` 是 true。
  - 每台有 `ip`（回應來源的位址）、`brand`（從名稱、型號或廠商 scope 猜的品牌 id，猜不到是 `""`）、`name` 和 `model`（各最多 80 字），以及 `xaddr`。`xaddr` 是它的 XAddrs 裡第一個在同一個 IP 上的，沒有就用 `http://<ip>/onvif/device_service`；指到別台主機的 XAddr 一律不用。
  - 回應都當成不可信：超過 32 KB 的封包、有 DOCTYPE 的 XML（所以不會展開任何 entity）、回覆別的 Probe 的（`RelatesTo` 不同）都丟掉。
  - `SAYGUARD_ONVIF_PROBE_TARGET=<IP>:<port>` 讓 Probe 改成單播到那裡，不送到多播群組：給測試和 127.0.0.1 上的假裝置用。值不是 IP 加通訊埠時，什麼都不送。
- `POST /api/cameras/onvif-stream` 送 `{xaddr, user, password}`，向 `xaddr` 那台要解析度最低的串流，當子碼流。依序呼叫 GetSystemDateAndTime（裝置的時鐘，一律不帶帳密）、GetCapabilities（media 服務在哪）、GetProfiles，再對像素最少的 profile 呼叫 GetStreamUri（RTP over RTSP）。
  - `xaddr` 必須是 `http(s)://<IP 位址>[:port]/路徑`，不能有帳密，否則回 422 `invalid_xaddr`。上面的欄位 code 也適用（`field_too_long`、`invalid_credentials`）。
  - **帳密只送到那一台，而且只試一次。** 每個呼叫先不帶帳密送；裝置因為要登入而拒絕（401、403 或 `NotAuthorized` fault）時，才帶帳密再送一次：WS-Security UsernameToken（PasswordDigest），裝置有要求時再加 HTTP Digest（只提供 Basic 時用 Basic）。這一次被拒就什麼都不再問（`bad_credentials`）。接受之後，後面的呼叫直接帶帳密。
  - media 服務或串流網址指到別台主機時，改成裝置自己的位址（通訊埠和路徑不變），所以帳密和串流不會送到老闆沒選的主機。
  - 200 `{"ok": true, "ip", "uri", "width", "height", "profile", "profiles", "rewritten"}`。`uri` 不含帳密；`rewritten` 表示主機被改過。
  - 200 `{"ok": false, "code", "ip"}`，`code` 是下面其中一個：
    - `unreachable`：TCP 連不上；
    - `no_answer`：沒有及時回應，或 20 秒用完；
    - `not_onvif`：回的不是 SOAP，或 GetProfiles 失敗；
    - `needs_login`：裝置要求登入，但沒填帳密（什麼都沒送）；
    - `bad_credentials`；
    - `login_unknown`：SayGuard 無法回應的 HTTP 驗證方式（帳密沒有送出）；
    - `no_profile`：沒有 profile，或沒有能用的串流網址；
    - `uri_has_credentials`：串流網址裡帶著帳號或密碼，不採用。
  - 整個請求 20 秒內結束：每次連線最多等 4 秒、每次讀最多等 6 秒，到 20 秒還在送的裝置會被切斷（`no_answer`）。超過 256 KB 的回應算不是 ONVIF。
- 兩個都拿探測鎖（忙時回 409 `probe_busy`），跟所有寫入一樣要登入，也不拿寫入閘門。
- dashboard（新增攝影機對話框和精靈第 2 步）：
  - 「找 ONVIF 攝影機」列出裝置。
  - 「使用」用猜到的品牌範本帶入裝置的 IP（品牌不明時改成自訂網址）。
  - 「用 ONVIF 取得子碼流」把 `uri` 填成自訂網址。之後老闆照平常一樣測試、加入。
  - 都沒有回應時，對話框說明 Hikvision 從 v5.5.0 起預設關閉 ONVIF，並引導回品牌範本。
- 沒有在真的 ONVIF 攝影機上試過（手邊沒有）。是用 127.0.0.1 上的假回應者和假 ONVIF 裝置測的（`tests/test_camera_onvif.py`）。

**存檔前先把帳號密碼拆出來**

伺服器認得兩種寫法：

- 主機前面的帳號資訊（`user:pass@`）。主機從*最後一個* `@` 之後才開始，因為密碼裡可能有 `@`。
- 路徑或查詢字串裡的參數，大小寫不拘。完整清單：

  > `user`、`username`、`usr`、`login`、`loginuse`、`password`、`pass`、`passwd`、`pwd`、`pw`、`psw`、`loginpas`、`auth`、`token`、`key`、`secret`、`sig`

  XMEye 把它們放在路徑裡，便宜的 IP 攝影機則用 `loginuse`／`loginpas`。

伺服器把值移到 `user` 和 `password_enc`，在原來的位置留下 `{user}` 和 `{password}` 兩個佔位符，例如：

```
rtsp://{user}:{password}@cam-host:554/Streaming/Channels/102
rtsp://cam-host:554/user={user}&password={password}&channel=1&stream=1.sdp
```

`source_for` 再把它們填回去。拆完網址裡還留有第二組帳密參數時，回 422。

**遮蔽。** `sayguard.sources.redact(url)` 會把清單裡每一種寫法都遮住，不管出現在網址哪裡；log 和 API 回應裡的攝影機網址都要經過它。

- 現在的 `redact` 只遮 `user:pass@`，由 B4 擴充。
- C4 用同一個函式。
- webhook 網址完全不寫進 log，遮過也不寫；log 裡用出口的 id 指稱它（第 11 節）。

**要保存的祕密一律只能寫、不能讀。** 下面這些都算，而且一律用 `dpapi.protect` 保存（見下方）：

- 攝影機密碼；
- 其他主機的金鑰（B14）；
- webhook 網址和 webhook 的簽章金鑰（C6，第 11 節）。

規則：

- API 在 POST、PATCH 收這些值，但永遠不回傳；回應裡只有 `has_password`（或 `has_key`、`has_url`、`has_secret`）是 true 或 false。
- PATCH 沒帶值就保留原本的；給空字串代表清掉。
- **改了送往哪裡，祕密就清掉。** PATCH 改了攝影機的 `ip`、`port`、`brand` 或 `source`，或改了其他主機的網址，卻沒有再附上祕密時，舊的會被清掉。否則改個位址，舊密碼就被送到新的主機去了。
- **在這台電腦解不開的祕密**（例如狀態資料夾是從別台電腦複製過來的）當成沒有：攝影機顯示 `needs_password`；其他主機和 webhook 出口則暫停，標成 `needs_secret: true`，等老闆重新輸入。

### 祕密保存：`sayguard/dpapi.py`（b1，B4）

```python
protect(secret: str) -> str       # "dpapi:<base64>"
unprotect(token: str) -> str      # 讀不了的一律丟 ValueError
```

- **Windows 上**呼叫 `CryptProtectData`，加上 `CRYPTPROTECT_LOCAL_MACHINE` 和 `CRYPTPROTECT_UI_FORBIDDEN`。
  - 這台電腦上任何讀得到這個值的帳戶都能解開，所以服務（LocalSystem）和系統管理員手動執行都讀得到；也因為這樣，資料資料夾要鎖權限（第 1 節）。
- **加密結果只在產生它的那套 Windows 上有效。**
  - 在同一套 Windows 上重裝 SayGuard，祕密還在（C9）。
  - 把狀態資料夾複製到別台電腦，或重灌 Windows 本身，祕密就會失效（見上方）。
- **其他系統（CI）上**，沒有設 `SAYGUARD_TEST_SECRETS=1` 時 `protect` 會丟例外；設了就改存 `test:<base64>`。`unprotect` 也只在設了同一個變數時才接受 `test:` 開頭的值。

### 重建 pipeline（B4）

改攝影機或區域名稱時，伺服器不停機，直接重建 pipeline。

**`sayguard.cameras.rebuild(app, change) -> str | None`**（B4）是唯一的重建方式；B4 的攝影機寫入用它，B12 的區域寫入也用它（第 2 節）。

- `change` 是修改已存設定的函式，會交給 `update_local`。
- 成功回傳 `None`，否則回傳沒套用的原因。

**寫入閘門**（B4，`sayguard/cameras.py` 裡的 middleware）

- **共用閘門。** 會改變狀態的請求，執行期間都以共用方式拿著閘門。「會改變狀態」指 `/api/` 底下所有寫入，但這些除外：
  - 下面那些會重建的寫入；
  - `/api/rules/parse`、`/api/report`、`/api/asr`；
  - `/api/cameras/test`、`/api/cameras/{id}/test`、`/api/cameras/nvr-channels`；
  - `/api/cameras/onvif-discover`、`/api/cameras/onvif-stream`（B15）；
  - `/api/notify/test`。
- **會重建的寫入**不拿共用閘門，改由 `rebuild()` 獨占閘門。
  - 它們就是所有會呼叫 `rebuild()` 的寫入，不多也不少；路徑統一列在 `cameras.py` 的一份清單裡。
  - 目前清單上有 `POST /api/cameras`、B9 的 `POST /api/cameras/batch`、`PATCH` 和 `DELETE /api/cameras/{id}`，以及 B12 的 `PATCH /api/zones/{id}`。B12 的靈敏度跟著規則存，不會重建。新增會呼叫 `rebuild()` 的寫入時，要在同一個 PR 把路徑加進這份清單。
  - `rebuild()` 先等共用的請求做完；獨占期間，其他寫入一律回 503 並帶 `Retry-After: 2`。這樣換 pipeline 時不會有寫入落進來，重建也不會等到自己。
  - **漏列會立刻出錯。** middleware 會在一個 context variable 裡標記「正拿著共用閘門」；呼叫端拿著共用閘門時，`rebuild()` 會丟 `RuntimeError`，所以漏列的路徑會在測試裡失敗，而不是卡住。
- **router 自己絕不拿閘門。**
- **讀取**照樣由當下的 Runtime 回應。

**步驟。** `rebuild()` 在背景執行緒裡做這些事，這條執行緒拿著重建鎖（一把 `threading.Lock`，跟閘門是分開的）。就算觸發重建的 HTTP 請求被取消，這把鎖也照樣拿著。

1. 先備份 `local.yaml`，再透過 `update_local` 套用 `change`。
2. 停掉舊的 Pipeline，這會關掉它的晶片 handle（第 8 節）。到第 4 步之前，`/api/state` 的 `config_state.code` 是 `"loading"`。
3. `load_and_build(rt.config_path, rt.overrides)`，一樣的命令列覆寫參數會再套用一次。
   - **丟例外時**：還原備份的 `local.yaml`，再呼叫一次 `load_and_build`；請求回應失敗的原因。
   - **還是丟例外**：呼叫 `load_and_build(…, use_local=False)`，什麼都不存。dashboard 照樣能開，並由 `config_state` 回報錯誤。
4. 在 `app.state` 換上新的 Runtime（第 4 節），有退回的話一併帶上錯誤。

**重建時一定要做到的事**

- **建構失敗不能漏東西。**
  - `Pipeline.__init__` 和 `SitePipeline.__init__` 失敗時，要先關掉已經開啟的東西（包括晶片 handle）再丟出例外。
  - `pipeline.py`、`site_pipeline.py` 是 lead 的檔案，lead 會在 B4 需要之前加好。
  - B4 也要在建構前先檢查攝影機欄位。
- **關閉和重建絕不重疊。**
  - 關閉的處理函式先設 `app.state.stopping`，再等重建鎖，最多等 30 秒，然後停掉當下的 pipeline。
  - `stopping` 設了之後，`rebuild()` 拒絕開始。
  - 如果重建在 `stopping` 設了之後才建好，就停掉自己建的新 pipeline，不換上去。
  - 所以永遠不會留下一個沒人負責停止的 pipeline。
- **停兩次也沒關係。** `Pipeline.stop()` 和所有的 `close()` 都可以重複呼叫。
- **退回的錯誤會自己消失。** 之後某次建構成功（下一次改攝影機或重新啟動），錯誤就清掉。
- **攝影機清單以已儲存的為準。**
  - `/api/cameras` 列的是 `read_local()`（或基礎清單），不是 `rt.cfg`。
  - 退回之後，讓建構失敗的那支攝影機仍會列出，老闆才能修正或刪掉它。
- **開著的攝影機畫面要跟著重建走。**
  - `/stream/{cam_id}` 每一張畫面都從 `current(app)` 找攝影機。例如只改了密碼的重建，畫面格也會繼續播。
  - 被刪掉的攝影機，畫面串流會結束。
  - 攝影機清單、名稱或區域改變時 `config_id` 會變。這取代 #19「每次套用都換新 config_id」的寫法。
  - 開著的 dashboard 這時重抓 `/api/config`，就地重畫攝影機格子、平面圖、規則清單和草稿的涵蓋攝影機數（B6）。絕不重新整理頁面：重新載入的頁面在有人點一下之前不能出聲（瀏覽器的自動播放規定），警報音（B3）會錯過下一個警報。

**B4 要改的 `server.py`**

- 現有的每個端點，以及啟動、關閉的處理函式，都改成讀 `current(app)`，不再用 `create_app` 現在抓住的 `pipe`、`cfg`、`cams`、`config_id` 等值。這也包括 `asr()` 這個輔助函式：它要用當下的設定組語音模型的詞彙。不改的話：
  - 規則解析還在用舊的攝影機清單比對；
  - 停止服務時關掉的是第一個 pipeline，而不是正在跑的那個。

  `/api/state` 已經改由 `build_state` 組出（第 7 節）。
- 算 `config_id` 的部分抽成函式，讓重建時可以呼叫。
- **語音模型**
  - 它屬於整個程序，不屬於 pipeline（第 9 節），放在 `app.state.asr`。
  - A9 讓 `transcribe` 每次呼叫都能帶詞彙之前，如果重建改變了 `site_vocabulary(cfg)`，B4 就把 `app.state.asr` 設成 `None`。它本來就是用到才載入，下一次 `/api/asr` 會用新詞彙重建。
  - B4 不在 `asr.py`（a1 的檔案）加任何方法。

**B4 的測試**

- 換掉 runtime 之後，確認 `/api/config` 列出新的攝影機；重建途中關閉時，不會留下還在跑的 pipeline。
- 串流要直接測逐張查找的函式（交給 `mjpeg()`、讀 `current(app)` 的那個），或直接驅動 generator；無限的 MJPEG 回應在 `TestClient` 裡永遠不會結束。

### 本機錄影（B16，#53）

給兩台展示筆電之間的網路線用，攝影機網路壞掉時也適用。

- `POST /api/cameras/local-copy`（不帶 body）就是屋主按的那一下。有 `local_copy`、而且網路串流沒有畫面的攝影機，全部改播那個檔案；串流還有畫面的攝影機不動。
- 串流自己的讀取程式會繼續重連。串流回來的第一張畫面就結束本機錄影，所以網路線插回去，攝影機會自己切回串流。
- 斷線紀錄照樣留著：串流斷多久，這支攝影機就算離線多久（第 10 節）。只有畫面改從檔案來。
- 回應只有攝影機 id，不會有路徑：`{"local": [...], "delivering": [...], "missing": [...]}`。
  - `local`：呼叫之後正在播本機錄影；
  - `delivering`：串流還有畫面，所以沒動；
  - `missing`：這台電腦上找不到那個檔案。
- 不改任何設定，也不需要重建，所以任何設定檔都能用。但它還是算寫入：要登入，或用 `write` 金鑰（第 4 節）。
- 重建時，沒改到的攝影機會沿用原本的讀取程式，正在播的本機錄影也跟著留下。倉儲模式的同步檔案沒有本機錄影。

## 4. HTTP API：router、登入和 API 金鑰

### Router

每個包把自己的端點放在自己的模組，用自己的 `APIRouter`。

- `server.py` 只加一行 `app.include_router(…)`。包裡有背景工作的，另外在啟動時加一行 `start(app)`、關閉時加一行 `stop()`。
- `web/index.html` 只加一行 script（第 12 節）。
- 這兩個檔案都是 b1 的。請 b1 幫你加，或自己加，並在 PR 裡用 `team.py say --to b1` 告訴 b1。

| 模組 | 路徑前綴 | 負責 |
|---|---|---|
| `sayguard/cameras.py` | `/api/cameras` | b1（B4） |
| `sayguard/auth.py` | `/api/auth` | b1（B5） |
| `sayguard/wizard.py` | `/api/setup` | b1（B8） |
| `sayguard/peers.py` | `/api/peers` | b1（B14） |
| `sayguard/status.py` | `/api/status` | c1（C4） |
| `sayguard/notify.py` | `/api/notify` | c1（C6） |
| `sayguard/server.py` | 現在已有的端點 | b1 |

**Router 不能留著一開始拿到的 pipeline**，每次請求都要拿當下的那一個：

```python
from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from sayguard.runtime import Runtime, get_runtime
from sayguard.state import build_state

router = APIRouter(prefix="/api/status")

@router.get("/plain")
async def plain(request: Request, lang: str = "zh", rt: Runtime = Depends(get_runtime)):
    s = await run_in_threadpool(build_state, request.app)   # 和 /api/state 回傳的是同一份（第 7 節）
    ...
```

**Runtime**（`sayguard/runtime.py`）

- 裡面有：
  - `pipe`、`cfg`、`config_id`、`boot_id`；
  - `config_path` 和 `overrides`，重建時會再套用一次；
  - `config_error`：退回的原因。
- `create_app(pipe, overrides=…, config_error=…)` 會放一份在 `app.state.runtime`，參數由 `__main__.py` 傳進來。
- B4 重建 pipeline 時整份換掉，不改舊的那份。
- `cfg` 當成唯讀，它就是建這個 pipeline 用的設定。需要新 pipeline 的設定走 `rebuild()`，其他的透過 `effective(cfg)` 讀（第 2 節）；API 金鑰（`auth.api_keys`）例外，只從 `local.yaml` 讀（第 4 節）。
- 背景工作每次要用 pipeline 時，呼叫 `sayguard.runtime.current(app)`。

**端點的規則**

- **會卡住的工作**：`pipe.status()`、讀寫磁碟、連網路這類工作，放在一般的 `def` 端點，或用 `run_in_threadpool`，不要直接寫在 `async def` 裡。
- **錯誤訊息**
  - dashboard 會把字串形式的 `detail` 原封不動顯示出來（`app.js` 的 `errDetail`）。
  - 所以老闆會看到的錯誤，用 `HTTPException(status, {"code": "<snake_case>", "message": "<白話英文>"})`，由該包自己的前端依 `code` 翻譯。
  - b1 在 B4 裡讓 `errDetail` 在 `detail` 是物件時顯示 `message`，因為 B4 是第一個回這種錯誤（`settings_off`）的任務；同一個變更裡，也讓 `api()` 丟出的例外保留 `code`（第 12 節）。在那之前，router 用純字串回英文訊息。
  - 除此之外，純字串的 `detail` 只用在只有開發者會看到的錯誤。
- **`ChipUnavailable`**（第 8 節）一律回 503，`Retry-After` 帶它的 `retry_in_s`；是 `None` 時帶 30。
  - `/api/asr` 的轉換由 A9 在它的 PR 裡加上，並告訴 b1。
  - 規則解析和日報本來就會接住語言模型的錯誤，改走純程式的做法。
- **名稱和時間**：JSON 欄位名稱用 snake_case；時間用 `ts`，單位是 Unix 秒，跟 `/api/events` 一樣。

### 登入（B5）

**誰能寫入**

- **寫入要有 session cookie 或 `write` 權限的 API 金鑰。** `/api/` 底下所有的寫入（POST、PUT、PATCH、DELETE）都一樣。
  - 由 `sayguard/auth.py` 的 middleware 統一檢查，router 不用自己檢查。
  - 例外只有三個：
    - 登入和登出；
    - 還沒有 PIN 時設定第一組 PIN（改 PIN 要 session，由端點自己檢查）；
    - 沒設 `local_file` 的設定檔收到的本機寫入，這種設定檔根本沒有登入（第 2 節）。
  - 登入、登出、setup 是連得到伺服器的人都能送的，所以 body 最多 4 KB、不能用 chunked，否則在讀任何東西之前就回 413 `too_large`。
- **第一組 PIN** 只能由本機請求設定。
  - 設好之前，本機任何程序都能搶先設定。我們接受這個風險：它只發生在剛裝好的時候，這時安裝的人就在電腦前，而且安裝檔最後一步會直接打開設定精靈（C5）。

**不登入能看什麼**

- 讀取（GET）和攝影機畫面串流對本機請求開放。從區網要有 session、`write` 金鑰，或用在那五個路徑的 `read` 金鑰（D5，11/16 決定照 #13 的預設）；`/`、`/static/…` 和 `/favicon.ico` 開放，頁面才能請人輸入 PIN。已經開著的串流每 3 秒重新檢查一次，所以登出、改 PIN 或撤銷金鑰之後，串流會停。
- 在有登入（有 `local_file`）的設定檔上，帶了對不上任何金鑰的 `X-SayGuard-Key`（或送了不只一個），本機也一律回 401 `bad_key`；http 請求只有 `/`、`/static/…`、`/favicon.ico` 不檢查（這三個什麼都不用）；沒有 `local_file` 的設定檔不檢查金鑰。WebSocket 見下面。
- `/api/auth/` 底下要 session 的路徑（例如 `GET /api/auth/keys`），本機沒登入也回 401。
- `/api/docs` 和 OpenAPI 的 JSON 即使在本機也要登入（B14，第 12 節），沒設 `local_file` 的設定檔除外。
- **沒設 `local_file` 的設定檔**沒有登入：本機請求什麼都能做。區網來的請求回 403 `lan_off`，但 `/`、`/static/…`、`/favicon.ico` 的讀取照樣開放，頁面本身才載得出來；登入、登出、setup 太大的請求先回 413；WebSocket 用 1008 關閉。
- **WebSocket**（目前沒有任何包有）：Host 必須是 LocalGuard 接受的，有送 `Origin` 時必須同站（瀏覽器一定會送），本機也一樣，因為瀏覽器對 WebSocket 不套同源規則，而 LocalGuard 只檢查 http 請求。符合之後，本機可以連，區網要有 session。金鑰不能讓 WebSocket 連進來；區網來的如果帶了對不上任何金鑰的 `X-SayGuard-Key`，也一樣關閉（本機的不看金鑰）。其他的在端點看到之前就用 1008 關閉。
- session 檔或 `local.yaml` 暫時讀不到時，本機的讀取照樣放行、不認身分（守衛電腦的 dashboard 才能繼續輪詢 `/api/state`）；需要知道是誰的請求回 503 `settings_busy`。
- D5 說口述規則只在本機用。伺服器不擋區網來的 `/api/asr`（有 session 或 `write` 金鑰就能送音訊）；這條規則靠瀏覽器成立：區網上的頁面是純 HTTP，瀏覽器不給麥克風（lead 11/16 在 #13）。

**什麼算「本機」**

- 「本機」的意思是 TCP 連線的對方位址（`scope["client"]`）是 loopback 位址。`serve` 關掉了 uvicorn 的代理標頭處理（第 1 節），所以這一定是真正的連線對方。
- 不看 Host 標頭、`Origin` 或 `X-Forwarded-For`，因為 LocalGuard 對任何人送來的 `Host: 127.0.0.1` 都會放行。
- 所以 SayGuard 主機上不要在它前面放代理、轉發或通道（包括 WSL 的 mirrored 網路）：經過它們的請求是從 loopback 位址進來的，會被當成本機。

**PIN** 是 6～12 位數字。D5 已決定：照 #13 的預設（11/16），「6 位數以上」；上限 12 位是 B5 自己定的，保留。規則在 `auth.PIN_DIGITS`，`app.js` 裡另有一份備用值 `[6, 12]`。PIN 以加鹽的 scrypt 雜湊（n = 2^14、r = 8、p = 1、16 位元組的鹽）存在狀態資料夾的 `pin.json`。PIN 檔存在但讀不到，算成「已設 PIN」（503 `pin_damaged`），絕不當成沒有 PIN。讀得到 `pin.json` 的人可以離線把所有 6 位數 PIN 試一遍，幾個小時內就能試完，不受輸錯次數限制；所以狀態資料夾只能讓系統管理員和執行 SayGuard 的帳號讀取，安裝程式要這樣設權限（C5）。

**PIN 輸錯。** 這取代 #32「連錯 5 次鎖 5 分鐘」的單一計數：

- 依來源位址分開計算。同一個位址連錯 5 次，那個位址鎖 5 分鐘。所有 loopback 位址算同一個（「本機」）：整個 127.0.0.0/8 都是同一台電腦。
- 輸錯的紀錄 15 分鐘後忘記；輸對一次，那個位址的計數就歸零。計數只存在記憶體，SayGuard 重開就歸零。
- 還在驗的嘗試，在驗完之前也算一次，所以平行送請求也超不過上限（429 `busy`）。
- 所有區網位址另外合計：10 分鐘內合計錯 20 次，區網的登入就暫停 10 分鐘，所以換很多位址來猜也沒用。
- 區網位址輸錯，絕不會鎖住本機的登入，所以區網上的人沒辦法把老闆鎖在主機外面。

**忘記 PIN** 只能在主機上用系統管理員身分重設（B5，`__main__.py` 的子指令也由 B5 接上）：

```
python -m sayguard reset-pin --config <設定檔> --work <SAYGUARD_WORK>
```

安裝檔會在開始功能表加一個「重設 SayGuard PIN」捷徑，以系統管理員身分、用產品的設定檔和資料資料夾執行它（C5）。兩個參數都是必填，這樣指令一定作用在執行中的 SayGuard 所用的那個狀態資料夾。那個狀態資料夾裡如果 `pin.json` 和 `local.yaml` 都沒有（`--work` 打錯），它會在詢問任何東西、停服務之前就拒絕（exit 2）。

1. 先在主控台請使用者輸入兩次新 PIN，並依 D5 的規則檢查。老闆在這一步放棄的話，什麼都不會改變。
2. 停掉 SayGuard：
   - 如果 `--config` 是安裝版的 `product.yaml`，而 `sayguard` 服務在跑或正在啟動，就停掉服務，最多等 2 分鐘。服務已經在停止中的話，不送停止，什麼都不改，exit 1，訊息和下表「1061，服務正在停止」相同；
   - 服務沒停下來，就什麼都不改，說明原因，exit 1（見下面「服務沒停下來時」）；
   - 從上面的檢查到送出停止之間，服務已經停了（sc 的結束碼 1062），就繼續做下去，第 4 步不啟動服務，並且會說出來。下面的鎖被別人拿著時，就照最後一點拒絕執行，只說服務已經停了、它沒有啟動（拿著鎖的可能是又被啟動的服務，也可能是手動啟動的 SayGuard）。這時是有人把它停了，或 SayGuard 自己結束了（當掉，或它自己要求的重開），之後服務的重啟設定（第 1 節）可能會自己把它啟動；
   - 接著拿下這個狀態資料夾裡的 `serve.lock`（第 2 節「啟動」），一直拿到第 3 步做完，這段期間任何 SayGuard 都啟動不了；
   - 鎖被別人拿著（例如有手動啟動的 SayGuard，或服務在這之間又被啟動了），就拒絕執行，請使用者先把它關掉。
3. 依序刪掉所有已存的 session、用 `update_local` 把 `lan.enabled` 設回 false、寫入新 PIN 的雜湊（這時 SayGuard 已經停了，所以可以寫）。某一步失敗時，會說明哪幾步做了；在最後一步之前，舊 PIN 仍然有效。
4. 放開 `serve.lock`；原本是它停掉的服務就重新啟動，第 3 步失敗或停止被中斷時也一樣；服務沒有起來的話會說出來。停止失敗、但停止之後仍可能生效時，也會再啟動（見下表）；停止根本沒送出時，服務照原樣不動。沒看到停止做完（1053、sc.exe 沒有回應、沒列出的結束碼，或等到時限），而啟動前最後一次查到的服務也不是已停止時，停止可能在再啟動之後才送到，所以服務重新跑起來之後，它也會請人幾分鐘後再確認服務。再啟動之後最後一次查詢讀不到服務狀態時，它會說無法確定服務有沒有在跑。sc 當場拒絕啟動時（服務被移除、被停用、沒有權限，或 sc.exe 跑不起來），送出啟動之後不再等待，直接說出來；但前一次查到服務正在啟動或在跑，就當成有起來。啟動時按了 Ctrl+C，它會說服務可能沒有在跑。停止在 sc 回答之前被中斷的，算成可能已經送出、但 sc 沒有確認，所以服務會再啟動，並附上那句提醒，即使剛好有別人在那時把它停了也一樣。要求停止時，服務就已經停了或正在停止（1062，以及服務正在停止或這時已經停了的 1061），它不啟動服務：這時是有人把它停了，或 SayGuard 自己結束了，服務的重啟設定可能會自己把它啟動。它會說出來。

**服務沒停下來時。** `reset-pin` 看的是 sc 的結束碼（Windows 的錯誤編號），因為 sc 的文字在中文版 Windows 上會被翻譯。只有結束碼 5 會請人改用系統管理員視窗執行 `reset-pin`。

| sc 停止的結束碼 | 發生什麼事 | `reset-pin` 請人怎麼做 | 第 4 步要不要再啟動 |
|---|---|---|---|
| 5 | 不是系統管理員視窗；停止沒送出 | 改用系統管理員視窗執行 | 不要 |
| 1051 | 還有其他執行中的服務依賴 SayGuard；沒送出 | 先停掉那些服務（`sc.exe enumdepend sayguard` 會列出來） | 不要 |
| 1052 | 服務不接受停止要求；沒送出 | — | 不要 |
| 1060 | 檢查之後服務被移除了；沒送出 | 再執行一次 | 不要，也不會空等 |
| 1061，服務正在啟動 | 沒送出 | 等服務跑起來再執行一次 | 不要 |
| 1061，服務正在停止 | 有人正在停它，或 SayGuard 正在自己重開；沒送出 | 過一分鐘再執行一次；那時服務還是停的，就維持停止 | 不要：不推翻正在進行的停止 |
| 1061，服務這時已經停了 | 有人把它停了，或它自己結束了、Windows 可能會再啟動它；沒送出 | 過一分鐘再執行一次；那時服務還是停的，就維持停止 | 不要 |
| 1061，其他狀態 | 沒送出 | 稍等再執行一次 | 不要 |
| sc.exe 跑不起來 | 沒送出 | 再執行一次 | 不要 |
| sc.exe 60 秒沒回應、被結束 | 停止之後仍可能送到 | 服務重新跑起來後：幾分鐘後再確認 | 要 |
| 1053 | 送出了，服務 30 秒內沒有接下停止，之後仍可能停下來 | 服務重新跑起來後：幾分鐘後再確認 | 要 |
| 0，等滿 2 分鐘時還在跑或還在停止中，或最後一次查詢讀不到狀態 | 送出了 | 服務重新跑起來後：幾分鐘後再確認（會說最後一次查詢有沒有讀到狀態） | 要：服務不再顯示停止中、或過了 2 分鐘，就送出啟動；這段等待和確認啟動共用這 2 分鐘，sc 接下的啟動，送出之後一定會再查一次 |
| 其他 | 不清楚 | 服務重新跑起來後：幾分鐘後再確認（會說出結束碼） | 要 |

啟動前最後一次查到服務已停止時，不加「幾分鐘後再確認」這句：那時停止已經做完了。停止時 sc.exe 最多等 60 秒（其他呼叫 30 秒），因為服務管理員會給服務 30 秒接下停止，超過才回 1053。遇到 1061 時，停止失敗之後會再查一次服務狀態，只用來決定說什麼；要不要再啟動，從來不看這次查到的結果。

它只會停安裝的服務。手動啟動、還在跑的 SayGuard 拿著 `serve.lock`，這時 `reset-pin` 會拒絕（exit 2）。第一次檢查時 sc.exe 跑不起來或沒有回應，安裝的服務也是一樣：這時服務看起來沒在跑，所以什麼都不會停，而服務拿著鎖，`reset-pin` 會拒絕（exit 2），請人先把它停掉。重設不會撤銷 API 金鑰，所以它會列出還有效的金鑰。

這取代 B5 的 HTTP 重設。重設端點不存在，所以 #32 的「非本機來源要求重設 PIN，回 403」變成：沒登入時 401 `login_required`（登入檢查在路由之前就回答），用 API 金鑰時 403 `session_required`，登入之後才是 404。新 PIN 是先在主控台輸入的，中間沒有任何「沒有 PIN」的空檔讓別的程序鑽。

**Session**

- **有效期照 D5**，11/16 決定照 #13 的預設：每台裝置記住 30 天。
- **重開也不會失效。** B5 把 session 以雜湊存在狀態資料夾，切換區網時不會把大家都登出。
  - 改 PIN 時，其他所有 session 一律失效。
  - `reset-pin` 會讓全部 session 失效。
  - 同一個瀏覽器重新登入時，它原本的 session 結束。
  - 完全沒有 `pin.json` 時，所有 session 都無效。
  - `sessions.json` 只存每個 token 的 SHA-256。
- **Cookie** 叫 `sg_session_<埠>`，設 HttpOnly、SameSite=Strict、Path=/。
  - 名稱帶埠號，是因為瀏覽器會把 cookie 送給同一台主機的每個埠；不帶的話，同一台電腦上的兩個 SayGuard 會共用登入。
  - 區網上是純 HTTP，所以不設 Secure。
  - 這代表長效 cookie 在區網上等於一張通行證；D5 以這個代價換取不必天天登入。

**其他規則**

- 原本的 `LocalGuard`（`netguard.py`）擺在 middleware 前面，照樣檢查主機名稱、擋跨站寫入。
- 收到 401 時，dashboard 跳出 PIN 輸入框。

**端點（B5，`sayguard/auth.py`）。** 沒設 `local_file` 的設定檔上，本機請求每一個都回 409 `settings_off`；區網來的會先回 403 `lan_off`。

| 端點 | 誰能用 | 回覆 |
|---|---|---|
| `GET /api/auth/status` | 連得到伺服器的任何人 | `{auth_required, has_pin, logged_in, local, pin_digits, lan: {enabled, active}}` |
| `POST /api/auth/setup {pin, old_pin}` | 還沒有 PIN：本機請求；已有 PIN：session 加上目前的 PIN | `{ok}`。設第一組 PIN 時同時登入（發 cookie），並結束之前留下的 session；改 PIN 時結束其他所有 session，而且是先結束、最後才寫入新 PIN。 |
| `POST /api/auth/login {pin}` | 任何人，受輸錯次數限制 | `{ok}` 和 cookie；這個瀏覽器原本的 session 結束 |
| `POST /api/auth/logout` | 任何人 | `{ok}`；session 檔寫不進去時回 503，但 cookie 照樣清掉 |
| `GET /api/auth/keys` | session | `[{id, name, scope, created}]`，不含雜湊 |
| `POST /api/auth/keys {name, scope}` | session | 201 `{id, name, scope, created, key}`；`key` 只在這次顯示 |
| `DELETE /api/auth/keys/{id}` | session | `{ok}` |
| `POST /api/auth/lan {enabled}` | session | `{enabled, restart_required, restarting}`（第 5 節） |

**B5 的錯誤碼。** `/api/auth` 和登入檢查給老闆看的錯誤，都是 `{"code", "message"}` 的 detail（第 4 節「端點的規則」），由 `app.js` 依 code 翻譯。這些不是第 6 節的狀態原因碼：這裡的 `busy` 是「其他 PIN 嘗試還在驗」，不是「別的程序占著晶片」。

| `code` | HTTP | 什麼時候 |
|---|---|---|
| `login_required` | 401 | 這個請求要 session（或金鑰），但沒有。 |
| `bad_key` | 401 | `X-SayGuard-Key` 對不上任何金鑰，或這個標頭送了不只一個；`/`、`/static/…`、`/favicon.ico` 以外的路徑都檢查，本機也一樣拒絕；只限有登入的設定檔（沒有 `local_file` 的不檢查金鑰）。 |
| `wrong_pin` | 403 | PIN 錯，或改 PIN 時目前的 PIN 錯；算一次輸錯。 |
| `local_only` | 403 | 第一組 PIN 從區網送來。 |
| `key_scope` | 403 | `read` 金鑰用在寫入，或用在它那五個路徑以外。 |
| `session_required` | 403 | API 金鑰用在要 session 的 `/api/auth/` 路徑，或文件頁。setup 不在內：它自己檢查，用金鑰改 PIN 回 401 `login_required`。 |
| `lan_off` | 403 | 沒設 `local_file` 的設定檔收到區網請求。 |
| `bad_pin` | 400 | 新 PIN 不合規則（6～12 位數字）。超過 64 個字元的 PIN 在請求檢查那一步就擋下，回 422。 |
| `bad_name` | 400 | API 金鑰的名稱只有空白，或含控制字元、格式字元、換行或分段符號。名稱是空字串或超過 64 個字元，在請求檢查那一步就擋下，回 422。 |
| `unknown_key` | 404 | 撤銷一把不存在的金鑰。 |
| `no_pin` | 409 | 還沒設 PIN 時登入，或開啟區網。 |
| `too_many_keys` | 409 | 已經有 50 把金鑰。 |
| `settings_off` | 409 | 沒設 `local_file` 的設定檔上的任何 `/api/auth` 端點（第 2 節），對本機請求；區網來的會先回 403 `lan_off`。 |
| `too_large` | 413 | 登入、登出、setup 的 body 超過 4 KB，或用 chunked 傳。 |
| `busy` | 429 | 這個位址（或整個區網）還有其他 PIN 嘗試在驗；`Retry-After` 2。 |
| `locked` | 429 | 這個位址被鎖，或區網登入暫停中；`Retry-After` 寫還要多久。 |
| `pin_damaged` | 503 | PIN 檔讀不到或解析不了（被其他程式佔用超過重試時間也算）：在讀得到或 `reset-pin` 之前，沒有 PIN 對得上；一律不算輸錯，檢查到一半變得讀不到也一樣。 |
| `state_unwritable` | 503 | PIN、session 或設定檔寫不進去；失敗的那一步沒有改變，訊息會說哪些做了。 |
| `settings_busy` | 503 | session 檔、`local.yaml` 或基礎設定此刻讀不到（登入時也一樣）；`Retry-After` 2。 |
| `rebuilding` | 503 | 套用攝影機變更時，攝影機寫入閘（第 3 節）擋住所有寫入；`Retry-After` 2。 |
| `starting` | 503 | app 還沒拿到設定時進來的請求（只會發生在啟動中）。 |

### API 金鑰（B5）

API 金鑰給其他系統用：其他主機（B14）、REST 文件裡說明的腳本和整合（B14），以及測試 webhook 的腳本。文件頁本身要登入才看得到。

**怎麼送、長什麼樣子**

- 放在標頭 `X-SayGuard-Key: <金鑰>`，絕不放在網址裡。
- 格式是 `sgk_<id>_<secret>`：
  - `<id>` 是 8 個小寫十六進位字元。
  - `<secret>` 是 32 個隨機位元組，用 base64url 編碼、不補 `=`。它可能含 `_` 和 `-`，所以拆金鑰要用 `key.split("_", 2)`。
  - 金鑰只在產生的當下顯示一次。

**權限範圍。** 每把金鑰有一種：

- `read`：只能 GET `/api/state`、`/api/config`、`/api/events`、`/api/cameras`、`/api/rules`。
  - 攝影機畫面、截圖和文件都不包含。
  - 其他主機用這種，因為它的金鑰每次輪詢都以明文經過區網，不能拿來看攝影機。
- `write`：登入的使用者能做的都能做，只有管理 PIN、金鑰和區網連線除外；這些 `/api/auth` 端點一定要 session。

**存法**

- 存在 `local.yaml` 的 `auth.api_keys: [{id, name, scope, sha256, created}]`：
  - `sha256` 是整把金鑰的 SHA-256（十六進位），比對時用 `hmac.compare_digest`。
  - 256 位元的隨機金鑰不需要慢速雜湊；PIN 才需要，所以 PIN 用 scrypt。
- 金鑰只能由 dashboard 產生，B5 只從 `local.yaml` 讀（`read_local`），檔案一變就重讀，所以撤銷的金鑰在下一個請求就回 401。
- 基礎設定檔裡的 `auth.api_keys` 不會用。只要它不是 null、空清單、空對照表或空字串，SayGuard 啟動時就在 log 寫一行警告說明；照樣會啟動。在有登入（有 `local_file`）的設定檔上，那些金鑰一律拒絕（401 `bad_key`）。沒有 `local_file` 的設定檔完全不檢查金鑰，警告會改說這件事。

## 5. 區網連線：lan.enabled

```yaml
# local.yaml
lan:
  enabled: false
```

「**區網連線開著**」指 SayGuard 此刻綁在非本機位址上（`/api/state` 的 `network.lan`）。`lan.enabled` 只是存下來的設定，下次啟動才生效。

**serve 綁哪個位址**

| `--host` | 還沒設 PIN | 已設 PIN |
|---|---|---|
| `auto`（服務用這個） | 綁 127.0.0.1。`lan.enabled` 是 true 也忽略，並記一筆警告。 | `lan.enabled` 是 true 時綁 0.0.0.0，否則綁 127.0.0.1。 |
| 非本機位址，例如手動打的 `0.0.0.0` | 拒絕啟動：serve 印出原因，以結束代碼 2 結束。 | 綁那個位址。 |
| loopback 位址：`127.0.0.1`（或任何 127.x）、`::1`、`localhost` | 照給的綁。 | 照給的綁。 |

PIN 檔存在但讀不到，在這裡算成沒有能用的 PIN：非 loopback 位址會被拒絕（exit 2），`auto` 綁 127.0.0.1。`auto` 不會因為沒設 PIN 而結束，所以服務不會一直重啟。沒設 `local_file` 的設定檔永遠沒有 PIN，所以永遠不會綁區網。

- 這個判斷由 `sayguard.auth.bind_host(requested: str, cfg: dict) -> str` 負責（B5），它透過 `effective(cfg)` 讀 `lan.enabled`。它回傳要綁的位址；拒絕時丟出 `sayguard.auth.HostRefused`（屬於 `ValueError`），附上原因。
- `__main__.py` 在 pipeline 開任何攝影機或晶片之前呼叫它（B5）；遇到 `HostRefused` 就印出原因並以 2 結束。`--host` 是空字串時當成 0.0.0.0。
- `__main__.py` 把實際綁定的位址放在 `app.state.bind_host`；`/api/state` 的 `network.lan` 和區網開關都讀它。

**要求重啟的流程**

1. `__main__.py` 用 `uvicorn.Server(uvicorn.Config(app, host=…, port=…, proxy_headers=False, timeout_graceful_shutdown=3))` 啟動 uvicorn，並把 server 放在 `app.state.server`（C2）。
2. `sayguard.runtime.request_restart(app)` 會設 `app.state.restart_requested`，再設 server 的 `should_exit`，也就是走正常的關閉程序。
3. 關閉的處理函式跑完（包括 `pipe.stop()`）；`server.run()` 返回後，整個程序共用的模型才關閉（第 9 節），晶片就此放開。
4. 有要求重啟的話，`__main__.py` 以 3 結束。絕不用 `os._exit`：沒放開晶片，裝置會重置。
5. 包裝程式把結束代碼 3 算成一次失敗（第 1 節），所以一小時內第二次重啟會等 5 秒，第三次等 30 秒。

**開啟區網**只能在已登入的 dashboard 上做，而且 PIN 要能用（否則 409 `no_pin`、503 `pin_damaged`）：

1. B5 寫入 `lan.enabled: true`。
2. 回應 `{"enabled": <bool>, "restart_required": <bool>, "restarting": <bool>}`：
   - `restart_required` 只在存下的設定和目前的綁定不一樣時才是 true；
   - `restarting` 要同時符合「需要重啟」、`SAYGUARD_SERVICE=1`、`app.state.server` 已設定，才是 true。`app.state.server` 由 C2 設定；在那之前，即使在服務底下 `restarting` 也一律是 false。
3. 只有 `restarting` 是 true 時，才接著呼叫 `request_restart(app)`，由服務包裝程式重新啟動（C2）。
4. 否則 dashboard 提示使用者自己重開 SayGuard。存下的設定在 SayGuard 以 `--host auto` 啟動時生效（服務就是這樣啟動的）。

**關閉區網**的流程一樣，只要登入就可以，不檢查 PIN 能不能用，因為關閉是安全的方向。

**其他規則**

- 從其他裝置開 dashboard 要用 IP 位址；想用主機名稱，那個名稱必須列在 `server.allowed_hosts`，否則 LocalGuard 會回 421。
- 在公用網路上，防火牆規則不適用（第 1 節），`/api/state` 會回報（第 7 節）。
- PIN 的規則，以及區網上不登入能看到什麼，照 D5（11/16 決定照 #13 的預設，見第 4 節）。

## 6. 狀態原因碼

每個模型元件的 `status()` 至少回傳下面這些（A3）：

```python
{"ok": bool, "code": str, "error": str | None, "retry_in_s": int | None}
```

- 原本就有的欄位都保留。
- 只有 `ok` 和 `idle` 時，`ok` 才是 true。
- `error` 和 `holder` 不放檔案路徑，也不放指令列，因為區網上的人讀得到 `/api/state`。`codes.scrub_paths()` 會把路徑縮成檔名；完整文字只在記錄檔裡。
- 代碼和每個代碼的等級，都定義成 `sayguard/codes.py` 裡的常數。
- 程式裡用常數，不要直接寫字串。
- 要新增代碼，在同一次修改裡加進 `codes.py`，以及 `INTERFACES.md` 和 `INTERFACES.zh-TW.md` 的代碼表；`tests/test_interfaces_doc.py` 會檢查三處一致。

**等級的意思**

- `ok`：不用處理。
- `warning`：應該會自己恢復，等一下。
- `error`：要有人處理：安裝、插上、啟動或更換某個東西。

**選配元件最多只顯示 `warning`。** 複核、開放詞彙偵測、語音辨識和語言模型是選配元件：少了它們，偵測和警報照常運作。`codes.level(code, component)` 會套用這個上限，C4 用它，總燈號則用 `codes.worst_level(...)` 算。

<!-- codes-table -->
| 代碼 | 意思 | 常見原因 | 會自己重試 | 等級 |
|---|---|---|---|---|
| `ok` | 正常運作 | | – | `ok` |
| `idle` | 第一次用到才載入，目前還沒用到 | 語音辨識或語言模型在第一次被呼叫之前 | – | `ok` |
| `disabled` | 設定裡關掉了 | `verifier.enabled: false`，關掉開放詞彙偵測，或偵測器被刻意關閉（B4 的 `rebuild()` 會先關掉舊的再建新的） | – | `ok` |
| `loading` | 啟動或載入中 | 模型載入中，不論是啟動時還是第一次被呼叫時；或 Hailo USB 服務還在載入裝置：啟動後、或裝置從 `unplugged` 恢復後 120 秒內，Python 收到 `HAILO_LIBUSB_FAILURE`（hailortcli 顯示 `LIBUSB_ERROR_ACCESS`） | 會 | `warning` |
| `no_runtime` | 這個後端需要的軟體沒裝 | `import hailo_platform` 失敗，也就是 HailoRT 或它的 wheel 沒裝；選用的 PC 元件（複核、開放詞彙、語音辨識）則是缺 torch、clip、ultralytics、transformers 或 opencc；PC 偵測器不會顯示這個代碼：它的建構子會直接丟例外，SayGuard 根本起不來 | 不會 | `error` |
| `no_driver` | 有 HailoRT，但 USB 驅動或 Hailo USB 服務沒裝或沒在跑 | `HAILO_DRIVER_NOT_INSTALLED`、`HAILO_INVALID_DRIVER_VERSION`、`HAILO_DRIVER_INVALID_RESPONSE` 或 `HAILO_DRIVER_INVALID_IOCTL`；這幾個都還沒在晶片上看過（`chip_session.classify()` 的 docstring 有寫） | 會，間隔較長 | `error` |
| `unplugged` | 找不到 UGen300 | 開啟裝置時或推論途中收到 `HAILO_OUT_OF_PHYSICAL_DEVICES` 或 `HAILO_DEVICE_NOT_CONNECTED`；沒有另外的裝置掃描，開啟時找不到裝置就會丟出其中一個 | 會 | `error` |
| `busy` | 晶片在別的程序手上 | ChipLock 被別的程序拿著；或在上面那 120 秒之外收到 `HAILO_LIBUSB_FAILURE` | 會 | `warning` |
| `no_model` | 少了模型檔 | 找不到 HEF、probe 或權重檔 | 不會 | `error` |
| `fault` | 晶片在推論途中沒有回應 | 連續幾次逾時，或推論時出現的錯誤沒有指到其他狀態（推論時因 `HAILO_OUT_OF_PHYSICAL_DEVICES` 失敗算 `unplugged`）；session 會重開 | 會 | `warning` |
| `unreachable` | 模型伺服器沒有回應 | Ollama 或 hailo-ollama 在 `llm.base_url` 沒有回應。沒有它，規則仍可用純程式的解析起草。 | 會 | `error` |
| `error` | 其他狀況 | 訊息放在 `error`。哪些晶片錯誤歸到這裡，寫在 `chip_session.classify()` 的 docstring（A5 之後，晶片上的每個模型都一樣）；複核、開放詞彙和語音是照 `codes.for_load_error()` 分類的 | 看情況 | `error` |
<!-- /codes-table -->

- 不認得的代碼一律當成 `error`（`codes.level()`），打錯字也不會被顯示成正常。
- **120 秒的期限**只適用於裝置還在載入的情況，從啟動、或從裝置脫離 `unplugged` 那一刻算起。
  - 由 session 計算：從它沒有任何模型、第一個模型 attach 的那一刻算起。所以重建時，只有在沒有別的模型（例如語言模型、語音辨識模型）留著 attach 的情況下，才會重新計時。
  - 過了之後，`HAILO_LIBUSB_FAILURE` 一律回報成 `busy`。
  - 這取代 A3 的對應方式：A3 把所有 `HAILO_LIBUSB_FAILURE` 都歸到 `busy`，`loading` 只對應 `LIBUSB_ERROR_ACCESS`；但 Python 只會收到 `HAILO_LIBUSB_FAILURE`。
- **重試要有人來叫。** 偵測器每次 `infer()` 收到影格就會再試著開晶片。沒有新影格時，處理流程每秒請晶片偵測器檢查一次是否到了重試時間（`retry_while_idle()`），所以服務啟動後才插上的 UGen300，就算沒有攝影機也會被接上；晶片被其他程序拿著時，這種空閒重試每次間隔 `SLOW_REOPEN_EVERY_S`。`retry_in_s` 是 0 表示下一次用到（下一幀、下一次警報、下一次空閒重試）就會再試。不過 `loading` 過了 120 秒，會自己變成 `busy`。複核在下一次警報時再試，語音在下一次請求時再試。
- **`busy` 另外附上** `holder: {"since": float}`，條件是 ChipLock 知道何時被拿走。不知道是誰時（程式沒走 ChipLock）或鎖檔沒寫有效時間時沒有這個鍵。不附使用者名稱（`who`）與對方的指令列，因為區網上的人也看得到。
- **`no_runtime` 和 `no_model` 只有晶片偵測器和開放詞彙是永久的。** 上次失敗滿 120 秒後，複核在下一次警報才再試（不論哪個代碼），並在 `retry_in_s` 說明；`retry_in_s` 是 0 時，表示下一次用到就會再試，沒有人用就不會試。語音辨識在下一次請求時再載入（`retry_in_s` 是 `null`，沒有倒數）。
- **文字由 C4 寫。** 每個代碼要轉成中英文說明和老闆做得到的處置；文字寫在 `status.py` 與 `web/status.js`，不寫在這裡。`loading` 和 `busy` 只適用於偵測器。在 C4 改 `web/app.js`（改成看 `code`）之前，舊儀表板的偵測器那一行，只要狀態帶有 error 文字就會變紅，`loading` 和 `busy` 也一樣。開放詞彙在設定裡關掉、卻有規則要偵測物件時，暫時回報 `disabled`，加上 `error: "disabled in config"`（`retry_in_s` 是 `null`）；沒有規則要偵測物件時，`disabled` 不帶 error 文字。

## 7. /api/state 的內容

**`sayguard/state.py` 提供 `build_state(app) -> dict`**，`/api/state` 回傳的內容全部由它組出。

- 這個 PR 已經加上，內容是現有的欄位加上 `config_state`。
- `/api/state` 回傳它，C4 也呼叫同一個函式，兩邊永遠一致。
- 它會卡住，所以要用 `run_in_threadpool` 呼叫。
- 各負責人把自己的部分加進去，並告訴這個檔案的負責人 b1：
  - A3：各個 `code`，以及由 `pipe.llm` 組出的 `llm` 物件（與其 `status()`）；
  - A5：`chip`，來自 `get_session().status()`；
  - B4：重建時的 `config_state.code: "loading"`，以及 `needs_password` 的攝影機；
  - B5：`network`；
  - B7：攝影機的欄位和 `system_24h`。

原本的欄位都保留，因為 dashboard 在用。欄位只加不改名。下面的值都只是範例。

```jsonc
{
  "detector_state": {"ok": true, "code": "ok", "error": null, "retry_in_s": null},   // A3 加上 code
  "verifier": {"state": "ready", "code": "ok"},                                     // A3 加上 code（其他欄位照舊）
  "open_vocab": {"loaded": false, "code": "idle"},                                   // A3 加上 code（其他欄位照舊）
  "asr": {"state": "idle", "code": "idle"},                                           // A3 加上 code；從 app.state.asr 讀
  "llm": {"backend": "ollama", "online": true, "code": "ok"},                         // A3、A8；llm_online 保留
  "chip": {                                                                          // 整個由 A5 組出
    "code": "ok",
    "owner": "self",        // 誰拿著 ChipLock："self"（這個 SayGuard）、"other"、"none" 或 "unknown"
    "holder": null,         // owner 是 "other" 時：{"since": 1794381843.0}
    "users": ["detector", "verifier"],   // 這個程序在晶片上開著的模型
    "active": ["detector"],              // 這一刻正在晶片上跑的模型
    "generating": false     // active 裡有 llm 或 asr 時為 true，這時偵測可能變慢（A11 讀它）
  },
  "config_state": {"code": "ok", "error": null},                                      // 這個 PR；B4 加上 "loading"
  "network": {"lan": false, "public_network": false},                                 // B5
  "cameras": {"cam01": {"fps": …, "online": true, "people": 2, "no_helmet": 0,
                        "reason": null, "offline_since": null,                       // B7 加上 reason、offline_since
                        "local_copy": false}},                                       // B16
  "alerts_24h": {"total": 3, "confirmed": 1, "false_alarms": 0, "unchecked": 1, "not_applicable": 1},  // B7：只算違規
  "system_24h": 2                                                                     // B7：最近 24 小時的系統事件數
}
```

**`chip`**

- 晶片目前誰在用：看 `chip.owner` 加上 `chip.active`。
- `generating` 由 A5 從 `active` 算出，A11 讀它；它是 true 時，C4 的狀態頁顯示「AI 正在起草規則，偵測暫時放慢」。
- 這個程序完全沒用晶片時（PC 後端），`chip.code` 是 `disabled`，但 `owner` 仍然看得出是不是別的程序拿著鎖。
- 在共用機上用 `chip start` 跑時（`SAYGUARD_CHIP_HELD`），鎖由 `tools/chip.py` 替這個 job 拿著。還沒有 handle attach 的時候（剛啟動、或重建的空檔），`owner` 會把這把鎖讀成 `other`，`holder.since` 是 job 開始的時間（其實那個 job 就是這個 SayGuard 自己）。開晶片失敗或故障之後、晶片還沒開著的時候（代碼不是 `busy` 或 `unplugged`），`owner` 也會讀成 `other`，`holder` 是 null。裝成服務的 SayGuard 不會用 `chip start` 跑。

**`config_state`**

| `code` | 什麼時候 |
|---|---|
| `ok` | 正常。 |
| `loading` | 正在重建，這樣停下來的 pipeline 不會被顯示成故障（B4）。 |
| `error` | `local.yaml` 讀不了而被移開，或重建、啟動時退回只用基礎設定；`error` 寫明是哪一種。之後某次建構成功就清掉。 |

**`network`**（B5）

- `lan`：區網連線開著（第 5 節）。
- `public_network`：區網連線開著、但目前網路是「公用」設定檔，防火牆規則不適用時是 true。

**攝影機的 `reason`**（B7，寫在 `sources.py`；`needs_password` 由 B4 加上）是下面其中之一：

- `connecting`：還沒收到任何畫面，也還沒記成斷線（第 10 節）；
- `lost`：畫面中斷，正在重連；
- `cannot_open`：位址或密碼錯，或攝影機沒開。還沒收到第一張畫面就被記成斷線的攝影機，顯示 `cannot_open`，不是 `connecting`；
- `needs_password`：存著的密碼在這台電腦解不開，這支攝影機不會啟動（第 3 節）；
- 上線時是 `null`。攝影機沒上線、但讀取端還在送畫面（只是 pipeline 沒在處理）時也是 `null`，原因看 `detector_state`。

**攝影機的 `offline_since`** 是這支攝影機還沒結束的斷線事件（第 10 節）的 Unix 時間，從事件表讀出來，所以重建和重新啟動之後都還在。上線時是 `null`；從來沒上線過、還在 `connecting` 的攝影機也是 `null`。斷線剛開始、斷線事件還沒記之前，也是 `null`（第 10 節）。

**攝影機的 `local_copy`**（B16）在這支攝影機播本機錄影時是 `true`（第 3 節）。這時它的串流還斷著，所以 `online` 仍是 `false`，`reason` 和 `offline_since` 也照舊。dashboard 在這格畫面上標「本機錄影」，不蓋離線的遮罩。

## 8. ChipSession

UGen300 一次只能給一個程序開（見 `docs/UGEN300.zh-TW.md`）。SayGuard 裡所有在晶片上跑的模型，都透過 `sayguard/chip_session.py` 共用同一個 VDevice（A5）：

- 偵測；
- CLIP 複核（A10）；
- YOLO-World（A14）：只在有 PyTorch 的電腦上用；展示機沒有 PyTorch，所以不用；
- Qwen2.5（A8）和 Whisper（A9）：D4（11/17 定案）把它們放在 SayGuard 程序裡。

```python
from sayguard.chip_session import ChipRunError, ChipUnavailable, get_session

session = get_session(group_id)    # 每個程序一份；這時還不會開晶片。group_id：chip.group_id，或 None

def build(vdevice):                # 每次（重新）開啟時呼叫；回傳模型，不能是 None
    model = vdevice.create_infer_model(hef_path)
    model.set_batch_size(8)
    model.output().set_format_type(FormatType.FLOAT32)
    return model, model.configure()

def release(built):                # 放開 VDevice 之前呼叫；不能等別的執行緒
    model, configured = built
    configured.__exit__(None, None, None)

handle = session.attach("detector", build, release)    # 第一次 attach 才開晶片

def infer(built):                  # 在 handle 裡面跑：這段期間 chip.active 裡有 "detector"
    model, configured = built
    try:
        raw = run_checked(configured, frames)          # 示意：A1 改好的推論，不會吞掉晶片錯誤
    except Exception as e:
        raise ChipRunError(e) from e                   # 這是晶片的錯
    return decode(raw)                                 # 解碼失敗不是晶片的錯：照原樣丟出去

try:
    result = handle.run(infer)     # 等 infer 的 frame（和模型）都不在了，才回報晶片失敗
except ChipUnavailable as e:       # e.code 是狀態原因碼（第 6 節）；另有 e.retry_in_s、e.holder
    ...
except Exception as e:             # infer 包成 ChipRunError 的原始錯誤（已經回報過），或 decode 的錯
    ...

handle.close()                     # 最後一個 close 時，放開模型、VDevice 和 ChipLock
```

**`get_session(group_id=None)`** 回傳這個程序唯一的 session，建立時不會開晶片。

- `group_id` 是設定檔的 `chip.group_id`，由 `make_detector` 傳進來。
- 晶片沒開著時（還沒開，或已經放開）給的 group id，下次開啟時使用。VDevice 已經開著或正在開時給的會被忽略，記一行警告，也不會記下來：要在晶片沒開著時再給一次才生效（例如重建時沒有別的模型 attach 著），不然就要重新啟動。
- `None` 表示「沒有意見」，不會清掉之前給的 group id。

**`session.attach(user, build, release) -> Handle`**

- `user` 是 `detector`、`verifier`、`open_vocab`、`llm`、`asr` 其中之一，會顯示在 `chip.users` 和 `chip.active`。
- 第一次 attach 時拿 ChipLock，開 VDevice（排程用 `ROUND_ROBIN`，加上 group id）。
- **從呼叫 `attach` 的那一刻起，handle 就算一個參照**，即使它的 `build` 還沒跑完。只要還有 `build` 在跑，session 就不會放開 VDevice，所以還在載入的語音模型也會讓晶片在重建期間保持開著。
- 晶片開不起來時，`attach` 照樣回傳 handle，只是這個 handle 的推論會一直丟 `ChipUnavailable`，直到晶片開起來為止。晶片不在，不會讓建構失敗。

**`build(vdevice)` 和 `release(built)`**

- `build` 建立模型並回傳。不能回傳 `None`：那代表「沒建好」，算一次建模型失敗（`error`）。`release` 負責放開它們。
- `release` 被呼叫時，session 的鎖還拿在手上，所以 `release` 不能去等可能也要用到 session 的別條執行緒（例如語言模型產生回覆的執行緒）。
- session 放開晶片時照這個順序：
  1. 對每個 handle 呼叫 `release`，然後丟掉自己手上 `build` 回傳值的參照；
  2. `gc.collect()`；
  3. `vdevice.release()`；
  4. 放開 ChipLock。
- 不呼叫 `shutdown()`。
- 呼叫端不能把 `build` 的回傳值或任何 binding 留到推論外面。只要還有參照，模型就會活過 `release`，等它最後被回收時，裝置會重置。

**`handle.run(fn, after_failed=None)`**：在晶片上推論請用這個。

- 在 handle 裡面呼叫 `fn(built)`，回傳 `fn` 的回傳值。別條執行緒正在用這個 handle 時，會一直等（沒有逾時）。
- `fn` 遇到晶片的錯，丟 `ChipRunError(e)`；丟出別的錯（例如解析失敗）會照原樣傳出去，不回報。
- 遇到 `ChipRunError` 時，`run` 會等 `fn` 的 frame 不在了、也清掉錯誤的 traceback 之後，才告訴 session（`failed()`），所以放開 VDevice 時沒有區域變數還拿著模型。接著呼叫 `after_failed(e)`（有給的話），再丟出原始的錯誤 `e`。
- `ChipUnavailable`（晶片還沒好，或這個模型沒建起來）照原樣傳出去。

**`handle.use(timeout_s=None)`** 是同一件事的 context manager 寫法：交出 `build` 的回傳值，或丟 `ChipUnavailable(code, message, retry_in_s, holder)`。

- 能用 `run` 就用 `run`。在 `with handle.use() as built:` 裡面，`built` 和錯誤的 traceback 都還拿著模型，所以不能在 `with` 裡面或它的 `except` 裡回報失敗（見 `failed()`）。
- 在裡面的期間，這個 user 會列在 `chip.active`。
- 不同的 handle 可以同時在 `use()` 裡面，由 HailoRT 的排程器分配晶片。
- **同一個 handle 一次只跑一個推論**（指不同的執行緒之間；同一條執行緒可以再進去）。第二條執行緒會等這個 handle，最多等 `timeout_s`（`None` 表示一直等），之後得到內建的 `TimeoutError`。這代表「忙」，不是晶片故障，絕對不要回報給 `failed()`。
- `close()` 之後再呼叫 `use()` 或 `run`，會丟出代碼 `loading`、訊息 "closed"、`retry_in_s` 為 2 的 `ChipUnavailable`。所以重建途中還拿著舊 Runtime 的端點，可以回 503 讓用戶端再試，而不是程式崩潰。
- 在 `use()`（或 `run`）裡面，不要去用另一個模型還沒建好的 handle：它建模型的時候（或連帶的重開）可能要等正在跑的推論，包括你現在這個；超過 5 秒就不等了，直接放開模型，正在跑的推論手上的模型會被抽走。一次只拿一個模型，用完再拿下一個。

**`handle.failed(exc)`** 告訴 session 這次晶片推論失敗。`run` 會呼叫它；要自己呼叫，只能在 `use()` 外面、拿著模型的 frame 已經不在、`exc.__traceback__` 也清掉之後（`chip_session.without_frames(exc)` 會清）。跟晶片無關的錯誤（輸入格式不對、解析失敗、`use()` 的 `TimeoutError`）不要回報到這裡。

- 只有 HailoRT 的 `HailoRTTimeout` 算逾時，和 A1 一樣。每個 handle 各自計數；推論順利跑完一次、晶片重開、或遇到其他失敗，計數就歸零。
- 連續 3 次逾時（`MAX_TIMEOUTS`），或任何其他錯誤，session 就進入故障狀態：狀態碼是 `fault`，或錯誤指明的代碼（`unplugged`、`no_driver`、`busy`；第 6 節）。
- 進入故障狀態後，session 會：
  1. 等還在跑的推論，最多 5 秒；
  2. 照上面的順序全部放開；
  3. 任何一個 handle 下一次推論時馬上重開，並對每個 handle 重新呼叫 `build`。重開失敗的話，3 秒後（`REOPEN_EVERY_S`）再試；沒有驅動時 30 秒後再試；沒裝 HailoRT（`no_runtime`）或缺 HEF（`no_model`）時，要等所有 handle 都關掉後、再有模型 attach，才會再試。
- 如果回報的失敗發生在舊的 VDevice 上（之後已經重開過），就不理它，所以兩個 handle 同時失敗只會重開一次。
- 某個 handle 的 `build` 因為不是晶片的原因失敗時，只標記那一個，其他的照常運作：`no_model` 和 `no_runtime` 會一直維持到晶片下次重開；其他的（`error`，例如 HailoRT 不接受這個 HEF）3 秒後再試。和 A5 之前的偵測器不同，這種 `error` 不會重開 VDevice。
- `build` 因為晶片的原因失敗（`unplugged`、`busy`、`loading`、`no_driver`）時，會等正在跑的推論最多 5 秒，再放開 VDevice，3 秒後重開。原因顯示在 session 的狀態，不在 handle 的狀態。

**`handle.close()`** 減少一個參照。

- 重複呼叫沒有害處。
- 這個 handle 還有推論在跑時，`close()` 會等它結束，最多 5 秒（`CLOSE_WAIT_S`），這段期間這個 handle 不會再開始新的推論。5 秒後還在跑的話，handle 會被標成已關閉，等那次推論結束時再放開，所以模型不會在推論中途被抽走。
- 還有其他 handle 時，要等其他模型正在跑的推論結束（最多 5 秒，`CLOSE_WAIT_S`）才放開這個模型，這段期間所有模型都不會開始新的推論。在 UGen300 上，別的模型的推論還在晶片上時放開一個模型，兩邊都會卡住（A10），`Pipeline.stop()` 就停不下來。
- 最後一個 handle 關閉時，session 立刻全部放開，不延遲保留。下一次 attach（重建）會馬上再開晶片。

**`handle.wait_ready(seconds)`** 最多等 `seconds` 秒，等晶片和這個 handle 的模型準備好；等的期間，到了可以重開晶片或重新建模型的時間，就去開晶片、建模型。handle 已關閉、程序正在結束，或缺模型檔、沒裝 HailoRT 時，馬上回傳 `False`。

**誰負責關哪些 handle**

- **pipeline 的模型**（偵測，以及之後的複核和開放詞彙偵測）：
  - 由 `Pipeline.stop()` 關閉，所以重建時會關掉。
  - 每張把這些模型搬上晶片的 A 任務，都要補上這個關閉：寫在元件自己的 `close()`／`stop()` 裡，或寫在 `Pipeline.stop()` 裡。`pipeline.py` 是 lead 的檔案，要告訴 lead。
  - 在自己的執行緒裡延遲 attach 的元件（例如複核的工作執行緒、開放詞彙偵測的載入執行緒），`stop()` 要等那條執行緒結束；如果 attach 在 `stop()` 開始之後才完成，要立刻關掉那個 handle。
- **語言模型和語音辨識模型**屬於整個程序，不屬於 pipeline（第 9 節）：
  - 由它們自己的模組透過 `atexit` 在程序結束時關一次；`atexit` 在 uvicorn 關閉之後才跑，所以一定在 `pipe.stop()` 之後。
  - 它們的 `close()` 也會等還在進行的載入或回覆結束。
  - 它們開著的期間，重建不會關掉晶片：偵測的 handle 關掉後，新的偵測直接 attach 到同一個 VDevice。
- **程序結束時**，session 把還開著的東西放開，當作最後一道保險：先讓還在跑的推論最多跑 5 秒，再照一般的順序放開。它的鎖被佔住超過 10 秒（`EXIT_WAIT_S`）的話，就放棄，交給程序結束時處理。每個元件還是要先關自己的 handle。

**`session.status()`** 回傳第 7 節的 `chip` 物件，不會開晶片，也不會等開晶片或建模型：那些用另一把鎖，這段期間它回 `loading`。session 的鎖拿著、正在放開模型或 VDevice 時，它只等 0.25 秒（`STATUS_WAIT_S`），就回上一次的狀態（沒有的話回 `loading`），所以 `/api/state` 不會被 USB 裝置卡住。

**設定**

```yaml
chip:
  group_id: null      # HailoRT VDevice 的 group id
```

**別的程序用晶片。** `docs/UGEN300.zh-TW.md` 實測過：第一個程序在跑時，第二個程序開不了晶片，設同一個 group id 也一樣。D4（11/17）把語言模型和語音辨識模型放在 SayGuard 程序裡，所以展示機上沒有別的程序用晶片，也不用 hailo-ollama。以後如果要改，這一節先補上 `group_id`、ChipLock 和 `chip.owner` 的新規則，之後才改程式。

**測試**照 A5 的驗收標準，用假的 `hailo_platform`。`tests/conftest.py` 在每個測試之前重置 session，測試結束時還有沒關的 handle 就讓那個測試失敗：測試裡 attach 的東西都要關掉。

## 9. 模型後端

| 鍵 | 可以填 | 沒寫時的預設 |
|---|---|---|
| `detector.backend` | `ultralytics`（PC）或 `hailo` | 必填 |
| `verifier.backend` | `clip_probe`、`vlm`，或 `clip_hailo`（A10，搭配 `verifier.hef`） | `clip_probe`。舊設定檔裡的 `vlm:` 區塊如果有 `model:`，則是 `vlm`。 |
| `open_vocab.backend`（A14） | `ultralytics`（PC，現在的做法）或 `hailo`（A14 的做法 a，搭配 `open_vocab.hef`）。D4 決定不用 YOLO-World 時，設定檔改設 `open_vocab.enabled: false`。這時新物件偵測無法運作，沒有 PyTorch 的機器也一樣；這兩種情況下，需要新物件（偵測器本身不認得的物件）的規則，在新增時和重新啟用時都會被拒絕，並顯示「這台設備還不支援這種物件」，白話狀態頁也會說明原因。沒有 PyTorch 的機器不會動這個設定，只在有規則要偵測物件時回報 `no_runtime`（永久，不重試），沒有規則時什麼都不回報；解除安裝後殘留的資料夾不算裝了 PyTorch。第一次載入失敗時依例外分類：ImportError（缺套件）同樣算 `no_runtime`，永久到 SayGuard 重新啟動或重建 pipeline（例如改了攝影機）為止，這類規則同樣會被拒絕。缺檔案算 `no_model`（永久）；其他的算 `error`，約每 120 秒重試一次。PyTorch 裝了但 DLL 載入失敗時，在 Windows 上三種都可能，看失敗在哪裡：「DLL load failed while importing _C」是 ImportError，算 `no_runtime`，規則會被拒絕；torch 自己載入 DLL 時丟的錯誤，大多數錯誤碼（126、127）是 OSError，算 `error`，只有錯誤碼 2、3 是 FileNotFoundError，算 `no_model`。`no_model` 和 `error` 這兩種情況裝置還修得好，所以新物件的規則不會被拒絕，但白話狀態頁會說明它們在載入成功之前不會觸發。 | `ultralytics` |
| `llm.backend`（A8） | `ollama`：任何相容 Ollama 的 HTTP 伺服器，位址是 `llm.base_url`，可以是 PC 上的 Ollama（CPU），也可以是 UGen300 上的 hailo-ollama。`hailo`：在 SayGuard 程序裡用 HailoRT GenAI，透過 ChipSession 跑（A8 的做法 a），搭配 `llm.hef`。 | `ollama` |
| `asr.backend`（A9） | `transformers`：透過 transformers 和 PyTorch 跑 Whisper（現在的做法，只用於開發）。`cpu`：不用 PyTorch，在 CPU 上用 faster-whisper（CTranslate2），搭配 `asr.cpu_model`（CTranslate2 格式的 Whisper 資料夾，預設 `@work/models/faster-whisper-small`）、`asr.compute_type`（預設 `int8`）和 `asr.threads`（預設 0，用全部核心）。`hailo`：透過 ChipSession 用 HailoRT GenAI 的語音轉文字，搭配 `asr.hef`（預設 `@work/models/genai/Whisper-Small.hef`）和 `asr.timeout_s`（預設 30）。它的 API 沒有 prompt，所以 `hailo` 不會用到 `transcribe` 的 `vocabulary`。`hailo_sensevoice`：SenseVoice-Small 的編碼器在 UGen300 上跑（ChipSession 的使用者是 `asr`），特徵、CTC 輸出層和解碼在主機上用 numpy 做（`sayguard/sensevoice.py`），搭配 `asr.sensevoice_dir`（預設 `@work/models/sensevoice`，裡面是 `hailo/build_sensevoice.py` 做出來的 `SenseVoiceSmall_encoder.hef`、`SenseVoiceSmall_host.npz`、`tokens.txt`）和 `asr.timeout_s`。它的 token 是整個字，不會像晶片上的 Whisper-Small 那樣，把拆成兩個 byte token 的字寫成 U+FFFD；輸出只留中文、英文字母、數字和標點，`auto` 聽成別的語言時改用中文重新解碼。一樣沒有 prompt。 | `transformers` |

**`configs/product.yaml`（C5）要把每個後端都設好，讓任何一個都不需要 PyTorch**，因為安裝包不帶 PyTorch（D4）：

- `detector.backend: hailo`；
- `verifier.backend: clip_hailo`（A10），或 `verifier.enabled: false`；
- `open_vocab.backend: hailo`（A14），或 `open_vocab.enabled: false`；
- `asr.backend: hailo`、`hailo_sensevoice` 或 `cpu`；
- `llm.backend` 照 D4 的決定。

這張表裡的預設值（`clip_probe`、`ultralytics`、`transformers`）都需要 PyTorch，所以產品絕不依賴預設值。

HEF 的路徑寫成 `@work/models/…`。

```yaml
llm:
  backend: ollama
  base_url: "http://127.0.0.1:11434"
  model: "qwen2.5:1.5b"        # 用 hailo-ollama 時，A8 把它的模型名稱寫在這裡
  timeout_s: 60
asr:
  backend: cpu
  language: zh
```

**SayGuard 其他部分只透過兩個工廠函式使用這兩個模型。**

- `sayguard.llm.make_llm(cfg)`（A8）回傳的物件有：
  - `available() -> bool`；
  - `chat(messages, fmt=None, temperature=0.2, max_tokens=512) -> str`；
  - `status() -> dict`；
  - `close()`。

  跟現在的 `LLMClient` 呼叫方式一樣，只多了 `status()` 和 `close()`。
- `sayguard.asr.make_asr(cfg)`（A9）回傳的物件有：
  - `transcribe(data, filename, language, vocabulary=None) -> dict`，`vocabulary` 是現在 `site_vocabulary(cfg)` 組出的各語言提示詞 dict；
  - `status() -> dict`；
  - `close()`。

**每個程序一份**

- 兩個工廠函式都在自己的模組裡，對同樣的設定保留同一個物件，所以重建後拿到的還是同一個：改攝影機絕不會重新載入語言或語音模型，晶片也一直開著（第 8 節）。
- 各模組用 `atexit` 在程序結束時把自己的物件關一次（第 8 節）。
- `Pipeline.stop()` 絕不關它們，建構失敗後的清理也不關。

**在哪裡呼叫**

- **語言模型**：`Pipeline.__init__` 照舊建 `self.llm`，A8 把那一行改成 `make_llm(cfg)`。`pipeline.py` 是 lead 的檔案，要告訴 lead。其他地方都照舊用 `pipe.llm`。
- **語音模型**：放在 `app.state.asr`，這個 PR 已經把它從 `create_app` 的閉包搬過去。
  - A9 把 `server.py` 裡建它的那一行改成 `make_asr(cfg)`，並在每次呼叫時傳 `vocabulary=site_vocabulary(當下的 cfg)`；要告訴 b1。
  - 在那之前，重建時怎麼處理它，見第 3 節。

## 10. 事件：kind、系統事件和 subscribe

### kind（B7）

每筆事件都有 `kind`：

- `violation`：觸發了安全規則。
- `system`：SayGuard 自己的狀況，例如攝影機斷線。

存檔和計數：

- `kind` 是 `events` 表的新欄位，預設 `violation`。
- 升級時，`rule_id` 以 `system_` 開頭的舊資料改成 `system`，並把 `verified` 設成 `null`（PR #5 的草稿把它們記成已確認）。它們的 `extra` 不改，所以這些舊資料可能有連續兩筆斷線、`reason` 是 `no_frames` 或 `stream_stopped`，以及沒有 `offline_s` 的恢復事件。最後一筆舊的攝影機事件是斷線的攝影機，升級後算還在斷線：等它送出畫面，會記一筆恢復，`offline_s` 可能長達好幾天。
- `counts()` 和 `alerts_24h` 只算違規。
- `/api/events` 每一筆都帶 `kind` 和 `seq`，也接受 `?kind=violation|system`。
- store 另外新增 `system_count(t0, t1)`、`offline_since()`（第 7 節），`recent()` 和 `between()` 也多了 `kind` 參數。
- 日報把系統事件另外列成一段。

### 系統事件（B7）

- `rule_id` 以 `system_` 開頭。
  - 這個前綴是保留的：`POST /api/rules` 拒收 id 以它開頭的規則（422）。
  - 從 `rules_file` 或設定檔的 `default_rules` 載入的規則不檢查（附的設定檔都沒有用這個前綴）。那裡有 id 以它開頭的規則時（手改的，或 B7 之前存的），它的事件會存成系統事件：`alerts_24h` 不算它們，日報和儀表板把它們當系統事件列，安全帽的二次確認結果永遠寫不進去，也不留截圖（pipeline 已經寫好的 JPEG 會留在磁碟上，保留期清理找不到它）。
- `rule_type` 是去掉前綴後的名稱。
- `verified` 保持 `null`，不會是 `true`：系統事件不是「確認過的違規」。
- 沒有截圖。

| `rule_id` | 什麼時候 | `severity` | `extra` |
|---|---|---|---|
| `system_camera_offline` | 攝影機超過 `streams.offline_after_s`（預設 10 秒）沒有送來畫面；細節見下面「攝影機事件什麼時候記」。展示用的影片播完重播不算。 | `high` | `{"reason": "lost"}` 或 `{"reason": "cannot_open"}` |
| `system_camera_online` | 同一支攝影機恢復：連續送畫面 3 秒（實際送得比回報少的攝影機：預設要 30 秒加最多一個畫面間隔，所以最多約 40 秒；細節見下面）。只在有斷線事件之後才記。 | `low` | `{"offline_s": 42.0}` |

斷線事件的 `reason`：

- `lost`：這支攝影機的讀取端啟動後送過畫面，之後斷了。
- `cannot_open`：讀取端啟動後一張畫面都沒送過。

之後的系統事件（例如晶片不見、磁碟快滿）用同樣的格式，先加進這張表再實作。

**哪些攝影機有還沒結束的斷線事件**，從事件表讀：看每支攝影機最後一筆 `system_camera_*` 事件。所以重建 pipeline、甚至重新啟動之後，配對都還在：

- 還斷著的攝影機不會再記一次斷線；
- 恢復的攝影機照樣會記一筆恢復；
- `add()` 在 store 的鎖裡檢查這兩條，所以重建時兩條 pipeline 重疊，也不會把同一段斷線記兩次；
- 保留期限不會刪掉還沒恢復的斷線事件；
- 斷線中被刪掉的攝影機（B4）不會有恢復事件。它的斷線事件一直沒結束，所以保留期清理會永遠留著它。日報把這種斷線列成「未恢復」，不算時長。

### 攝影機事件什麼時候記（B7）

- **兩種攝影機事件的時間都是記錄當下**（`time.time()`），不往前推。理由：`web/alarm.js` 找晚寫進來的事件時只往前找 10 秒，時間記成最後一張畫面的話，可能被漏掉，警報就不會響。
- **斷線事件**至少在最後一張畫面之後 `offline_after_s` 才記。
  - 讀取端還沒送過畫面的攝影機，從讀取端第一次開啟結束（不論成功失敗）起算。OpenCV 在一個程序裡一次只開一條 FFmpeg 串流，所以攝影機可能排在連不上的攝影機後面等。
  - 讀取端還卡在第一次開啟裡的攝影機，在讀取端啟動 60 秒後才記；`offline_after_s` 比 60 秒長時，照 `offline_after_s`。這 60 秒是 `sources.py` 的 `FIRST_OPEN_LIMIT_S`，寫死的，不是設定。
  - 重連的讀取端也要排這個隊，連不上的攝影機每試一次最多佔 5 秒。這種攝影機有好幾支時，另一支攝影機的短暫斷線可能拖過 `offline_after_s`，被記成斷線。攝影機對話框的連線測試和 NVR 掃描（B6）也在同一個程序裡用 OpenCV 開串流，測試一次最多開 8 秒（`cameras.py` 的 `PROBE_TIMEOUT_S`），掃描每個通道最多 6 秒（`cctv.py` 的 `NVR_OPEN_TIMEOUT_S`），所以讀取端也可能排在它們後面等。
  - 不會早於斷線看守啟動後 `offline_after_s`。SayGuard 啟動、pipeline 重建（B4）、電腦從睡眠醒來（或程序卡住超過約 2 秒）時，看守都從那時重新算，所以在這些時候前後開始的斷線會晚一點記。
- **恢復事件**在攝影機重新送畫面（比找到這段斷線時新的畫面）、連續 3 秒、中間空檔不超過 1 秒之後才記（`sources.py` 的 `RECOVER_AFTER_S` 和 `STEADY_GAP_S`，寫死的）。這 3 秒是看守的時間：從它第一次看到新畫面的那次檢查，算到最新一張畫面不超過 1 秒前的某次檢查。所以畫面連續回來 3 秒的一定過，不到 2 秒的一定不過，介於中間的看看守什麼時候看。看守每 0.5 秒看一次，所以最多約 1.5 秒的空檔可能沒被看到。每次畫面回來都不到 2 秒、而且每次中間都斷了 `offline_after_s` 以上的攝影機（例如每 11 秒只送 1 秒畫面），一直算同一段斷線；中間斷的時間比 `offline_after_s` 短的，下面的保底可能記它恢復。每次都過得了這條的，看守看到的每個 `offline_after_s` 以上的空檔都各記一筆斷線和一筆恢復（lead 在 #84 的決定：每一段都是真的斷線）。看守只在每次看的那一刻比較離最後一張畫面多久，所以比 `offline_after_s` 長不到約 0.5 秒的空檔可能不記。
  - 比 2.5 fps 慢的攝影機（看讀取端的 `native_fps`），畫面之間可以隔 2.5 個畫面間隔，而且要連續送到 3 秒和「比這個空檔多兩個畫面間隔」兩者中較長的時間：1 fps 是 4.5 秒，算法同上，所以畫面持續不到這段時間減掉空檔的一定不過（1 fps 是兩個畫面間隔）。
  - 這裡的 fps 是串流回報的值，讀取端把回報低於 1 fps 或高於 120 fps 的串流當成 10 fps。有些攝影機實際送的比回報的少很多（例如光線暗時，或 HTTP MJPEG 串流），永遠過不了上面這條。
  - 這種攝影機有一條保底：斷線之後，比這段斷線新的畫面一直有回來、每個空檔都短於 `offline_after_s`，連續 3 × `offline_after_s`（預設 30 秒；上面那條要的時間更長時照它）也記恢復。這段時間從看守看到的第一張（看守每 0.5 秒看一次）算到最新一張，而且最新一張要在 `offline_after_s` 以內。這個 3 是 `sources.py` 的 `RECOVER_FALLBACK_TIMES`，寫死的。所以恢復事件在那幾張畫面的第一張之後這段時間再加最多一個畫面間隔（一定短於 `offline_after_s`）才記：預設最多約 40 秒。空檔一到 `offline_after_s` 就重新計時。看守除了看空檔還沒結束的時候，也比較前後兩次檢查看到的最新畫面，所以空檔落在兩次檢查之間也看得到。這樣量的空檔算到下一次檢查時最新的那張畫面，不是空檔後的第一張，所以最多可能比實際長約 0.5 秒（看守被卡住時更長），空檔略短於 `offline_after_s` 的攝影機也可能被重新計時。一直這樣、畫面又從來過不了上面穩定那條的話，它就一直算同一段斷線；這段時間裡，這台的新斷線不會記，警報也不會響。這種攝影機如果每次都斷 `offline_after_s` 以上、畫面每次回來都不到保底要的時間、又過不了上面穩定那條（例如每 2 秒一張送 20 秒、停 12 秒，一直重複），也一樣。pipeline 重建也會重新計時。所以每 11 秒只送 1 秒畫面的攝影機還是同一段斷線。沒有這條保底時，這種攝影機的斷線永遠不會結束，之後的斷線 store 也都不收。
- **`offline_s`** 是恢復事件的 `ts` 減斷線事件的 `ts`，由 store 計算，取到 0.1 秒，不會是負的。
  - 所以它不是真正沒有畫面的時間：大約少 `offline_after_s`（斷線記得晚就少更多），又因為恢復要等 3 秒而多大約 3 秒（靠保底記到恢復的攝影機：預設多 30 秒加最多一個畫面間隔，所以最多約 40 秒）。
  - SayGuard 停著、電腦睡著的時間也算在裡面。

### EventStore 不會跟著 pipeline 重建（B7）

- 同一個程序裡，`EventStore.shared(db_path, snapshots_dir)` 對同一個資料庫檔回傳同一個物件，`Pipeline` 就用它。
- 所以 B4 重建 pipeline 之後訂閱還在，訂閱者只要在啟動時訂閱一次。

### 變更序號（B7）

- 真的寫進去的變更，才給事件一個新的 `seq`：存下事件的 `add()`，和改到一列的 `set_verified()`。它是這個資料庫上一個 `seq` 加一，在寫入的同一把鎖、同一個交易裡取得，所以 `seq` 不會跳號。
- 被 store 拒絕的 `add()`（回傳 `False`：第二筆斷線，或沒有斷線事件的恢復）和沒改到任何一列的 `set_verified()`（系統事件，或已經被刪掉的事件），不拿 `seq`，也不通知訂閱者。其他 `add()` 都回傳 `True`。
- `seq` 是新的欄位，事件的 dict 裡也帶著它。
- `store.changes_since(seq, limit=500)` 依 `seq` 順序，回傳最後一次變更在 `seq` 之後的事件。
- 所以漏掉變更的訂閱者（停下來過，或佇列滿了），都能精確補讀，連複核結果也補得到；用事件的 `ts` 補讀則會漏掉複核結果。
- **訂閱者怎麼發現漏了。** 收到的 `seq` 比自己處理過的最後一個大超過一，就代表中間有變更被丟掉；先用 `changes_since(<處理過的最後一個>)` 補讀，再繼續。

### subscribe（B7）

```python
unsubscribe = store.subscribe(callback)       # callback(event: dict, change: str)
```

- `event` 和 `/api/events` 回傳的每一筆格式相同，含 `kind` 和 `seq`。
- `change` 是下面其中之一：
  - `"added"`；
  - `"verified"`：透過 `set_verified` 收到了複核結果。

  所以系統事件只會以 `"added"` 出現。
- **複核結果可能是 `true`、`false` 或 `null`。**
  - 複核關掉、佇列滿了、截圖不能用或檢查失敗時，複核器記 `null`。
  - 有些安全帽警報完全不會有結果：找不到可用頭部截圖的，以及複核器停止時還在佇列裡的。所以第 11 節有 30 秒的退路。
- **`add()` 和 `set_verified()` 永遠不會等訂閱者。**
  - store 寫入完成後，用自己的一條執行緒依 `seq` 順序通知訂閱者。
  - 佇列最多放 1000 筆；滿了就丟掉最舊的一筆並記警告。訂閱者會從 `seq` 跳號發現，並補讀（見上方）。
- 訂閱者丟例外時會記 log，訂閱不會被取消。即使如此，訂閱者還是應該把工作丟進自己的佇列後馬上返回。
- 呼叫 `unsubscribe()` 後就不再通知；它返回時正在進行的那一次呼叫，可能在它返回之後才結束。

## 11. Webhook payload

webhook 是 C6 的一部分。通知用 HTTP POST 送出，內容是 UTF-8 編碼的 JSON（`Content-Type: application/json`）。

**出口（C6，存在 `local.yaml` 的 `notify`）**

`configs/product.yaml` 沒有預設出口。從 Integrations 新增出口後，設定會存到 `notify.outputs`。

- 每個出口有：
  - `id`、`name` 和 `zones` 清單。只用事件所屬的區域（通知裡的 `camera.zone`）決定送到哪些出口。清單留空就接收所有區域的通知。
  - `url`，加密後存成 `url_enc`（第 3 節），因為接收端常把 token 放在路徑裡。
- **API 回傳什麼**：`url_origin`（`scheme://host[:port]`，唯讀）、`has_url` 和 `needs_secret`，絕不回傳 `url` 本身。
- **修改出口**時，PATCH 沒帶 `url` 就保留原網址，帶了新網址就取代。POST 和 PATCH 只接受 `name`、`url` 和 `zones`。送出 `url_origin` 或 `secret` 會收到 HTTP 422。
- **能用的網址**：必須是 `http://` 或 `https://`。
- **log** 用 id 指稱出口，絕不顯示它的網址。
- **網址在這台電腦解不開時**，這個出口會暫停。API 回傳 `needs_secret: true`、`has_url: false` 和 `url_origin: null`（第 3 節）。
- demo 版（0.1.0）沒有做：儲存選填的簽章金鑰 `secret`，以及回傳 `has_secret`。原設計會在更換網址時保留金鑰，金鑰不會傳給接收端。金鑰解不開時會暫停該出口。
- **測試按鈕**用已儲存的出口 id 呼叫 `POST /api/notify/test`，內容是 `{"output": "<id>"}`。這支 API 只接受這個欄位，測試通知只送一次。

**標頭**

| 標頭 | 值 |
|---|---|
| `User-Agent` | `SayGuard/<版本>` |
| `X-SayGuard-Event` | `alert`、`system` 或 `test` |
| `X-SayGuard-Delivery` | 每次送出一個 UUID，這次送出的每次重試都不變，接收端可以用它去掉重複 |
| `X-SayGuard-Timestamp` | 這一次送出的時間，以整數表示的 Unix 秒 |
| `X-SayGuard-Signature` | demo 版（0.1.0）沒有做：送出通知時加上簽章。原設計只有在出口設了簽章金鑰時才帶 `sha256=<十六進位>`，值是用該金鑰對 `<timestamp>.<delivery>.<原始內容>` 計算的 HMAC-SHA256。timestamp 是整數、delivery 是 UUID，所以這個字串只有一種拆法。 |

**檢查簽章的方式（原設計）。** 接收端要：

- 拒絕時間早於 300 秒前、或晚於 60 秒後的請求；
- 把看過的 delivery id 至少記 400 秒。

這樣被側錄的通知，既不能事後重放，也不能換一個 delivery id 再送一次。

demo 版（0.1.0）沒有做：拒收簽章或時間戳記檢查失敗的通知，以及保證每個 delivery id 至少保留 400 秒。`tools/demo/webhook_receiver.py` 預設將通知標為 `unsigned`。加上 `--secret` 才會檢查 HMAC 和時間戳記。如果新通知的內容是有效的 JSON 物件，即使其中一項檢查失敗，接收器仍會顯示該筆通知、標示 `bad`，並回應 HTTP 200。兩種模式都用記憶體裡最近 2000 個不同的 delivery id 過濾重複通知。

**內容（版本 1）**

```json
{
  "version": 1,
  "type": "alert",
  "id": "3f9c2a1b7d4e",
  "time": "2026-11-11T15:24:03+08:00",
  "ts": 1794381843.0,
  "kind": "violation",
  "severity": "high",
  "camera": {"id": "cam01", "name": "Gate", "zone": "zone_a", "zone_name": {"zh": "A 區", "en": "Zone A"}},
  "rule": {"id": "5b0e9c2a", "name": "Hard hats at the gate", "type": "no_helmet"},
  "message": "…",
  "verified": true,
  "host": {"name": "Demo Plant", "url": null},
  "snapshot_url": null,
  "extra": {}
}
```

**欄位**

- **`type`** 是下面其中之一：
  - `alert`：違規；
  - `system`：系統事件；
  - `test`：測試按鈕送的。欄位填範例值，`id` 以 `test_` 開頭。
- **時間有兩個欄位**：`time` 是帶時區的當地時間，`ts` 是 Unix 秒。系統事件的時間是記錄的時間，不是攝影機最後一張畫面的時間（第 10 節）。
- **`message`** 就是事件存下來的訊息。
- **`extra`** 就是事件存下來的 `extra`。系統事件照第 10 節的表：斷線事件帶 `reason`，恢復事件帶 `offline_s`。
- **`host.name`** 是設定檔的 `site_name`。
- **`host.url` 和 `snapshot_url`** 一律是 `null`，即使開了區網連線而且事件有截圖也一樣。
  - demo 版（0.1.0）沒有做：僅在區網連線開啟時產生這兩個連結（第 5 節）。原設計優先用 `server.public_url`，沒設定就用 SayGuard 連到該接收端時本機使用的 IPv4 位址。
  - 依原設計，沒有截圖的事件仍是 `snapshot_url: null`。系統事件都沒有截圖。
  - 連回 SayGuard 讀取截圖時，LocalGuard 接受 IP 位址、`localhost`，以及列在 `server.allowed_hosts` 的主機名稱。
  - 開截圖要照 D5 對區網讀取的規定。

**什麼時候送**

- **安全帽警報**（`rule.type` 是 `no_helmet`）會經過複核。等複核結果，也就是 `change == "verified"`：
  - `true`：送出。
  - `false`：誤報，不送。
  - `null`：複核器判斷不了，立刻以 `verified: null` 送出。
  - 30 秒內完全沒有結果：以 `verified: null` 送出。
  - 逾時送出後，只要送出端還記得這筆警報，遲來的 `true` 或 `null` 會用新的 delivery id 再送一次。事件 `id` 相同，接收端依 `id` 更新警報。
  - demo 版（0.1.0）沒有做：收到遲來的 `false` 時再送更正通知。如果展示接收器收到了先前的通知，這筆警報的 `verified` 仍是 `null`，畫面顯示 `not checked`。
- **其他規則類型和系統事件**在 `"added"` 時送，`verified: null`。
- **攝影機事件不一定成對。** 接收端可能收到前面沒有斷線事件的恢復事件（例如斷線通知重試後仍未送達），也可能收到永遠等不到恢復的斷線事件（攝影機斷線中被刪掉，第 10 節）。

**送達**

- 回應 2xx 就算送達。
- 5 秒逾時，不跟隨轉址。
- 警報和系統事件先送一次，失敗後最多再試三次，每次重試前依序等 1、2、4 秒。
- 每個出口各有一個記憶體佇列，最多放 200 筆待送通知。佇列滿了就丟掉最舊的待送通知。同一筆通知送了四次都失敗，就丟掉該筆通知並清空該出口的佇列。
- demo 版（0.1.0）沒有做：讓重試間隔繼續增長到 60 秒、每個出口最多保留 1000 筆未送達警報且最久保留 24 小時（滿了先丟最舊的），以及在接收端恢復後依序補送。
- 接收端要能處理重複的通知，用 `X-SayGuard-Delivery` 分辨。

**重啟後補送。** demo 版（0.1.0）沒有做：下列 SQLite 待送佇列和補送流程。通知程式只訂閱新變更。輸入佇列最多放 1000 筆變更，滿了就丟掉新收到的那筆。待送通知和還在等複核的警報都會在重啟後遺失。通知程式不會記錄處理到的 `seq`，也不會呼叫 `store.changes_since` 補漏。停止時不用等重試做完。

原設計會把下列資料存在狀態資料夾（第 2 節）的 SQLite 檔裡。

- 還沒送達的通知（只記出口 id，網址和祕密留在 `local.yaml`）；
- 還在等複核結果的安全帽警報和它們的 30 秒期限；
- C6 處理到的最後一個 `seq`（第 10 節）。

原設計會在啟動時先訂閱，再讀 `store.changes_since(<那個 seq>)` 補回新增的事件和複核結果。這段期間從訂閱收到的變更，如果 `seq` 已經處理過就跳過。

這套設計要在切換區網、升級或當機重啟後找回中斷前剛寫入的變更，也要在訂閱佇列滿了時依 `seq` 跳號找出缺漏並補回。`changes_since` 對每個有變更的事件只傳回最後一次變更後的資料（第 10 節）。

**改 payload 的規則。** 版本 1 可以新增欄位；要刪除或改名欄位，就升成版本 2。

## 12. Dashboard 的前端檔案

**一個包一個檔案**

- 每個包的前端是 `web/` 底下自己的檔案，例如 `status.js`、`integrations.js`。
- `index.html` 只加一行載入它：`<script src="/static/status.js" defer></script>`；有自己的 `.css` 時再加一行 `<link>`。

**各自只動自己的元素**

- id 和 CSS class 用自己的前綴：狀態頁用 `st-`，整合設定用 `ig-`，以此類推。
- 面板放在自己建立的容器裡。

**共用的工具函式。** b1 隨 B5、B13 把這些加進 `app.js`，放在 `window.SayGuard`：

| 函式 | 做什麼 |
|---|---|
| `api(path, opts)` | 帶 cookie、解析 JSON，出錯時丟例外。例外帶 `status`、`code`（`detail` 是物件時取它的 `code`，否則是 `null`）和 `detail`（`errDetail` 顯示的文字）；遇到 401 就跳出 PIN 輸入框。 |
| `lang()` | 回傳 `"zh"` 或 `"en"`。 |
| `onLang(fn)` | 切換語言時呼叫 `fn`。 |
| `onState(fn)` | 每次輪詢 `/api/state` 的結果都交給 `fn`，所以各檔案不用自己輪詢 `/api/state`。 |

這些還沒做好之前：

- 語言從 `document.documentElement.lang` 讀，`app.js` 會把它設成 `zh-Hant-TW` 或 `en`；
- `fetch` 加上 `credentials: "same-origin"`。

**把伺服器資料放進畫面**

- 用 `textContent`，或只用跳脫過的文字組成的 HTML（像 `app.js` 顯示日報的做法）。絕不把未處理的伺服器資料塞進 `innerHTML`。
- 用伺服器資料組成的連結（例如其他主機的網址），協定必須是 `http:` 或 `https:` 才使用，用 `new URL(…)` 檢查。存這類網址時，伺服器也做同樣的檢查（其他主機由 B14 負責，webhook 出口由 C6 負責）。

**不用外部函式庫或 CDN。** 產品要能離線運作。FastAPI 的文件頁也一樣（B14）：

- `/api/docs` 改從 `/static` 提供一份 Swagger UI，或在產品版關掉；
- OpenAPI 的 JSON 搬到 `/api/openapi.json`；
- 關掉 `/redoc`（`redoc_url=None`）；
- 這些頁面都要登入才看得到，沒設 `local_file` 的設定檔除外。
