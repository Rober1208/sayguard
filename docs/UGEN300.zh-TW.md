[English](UGEN300.md) | 繁體中文

# UGen300 使用說明

ASUS UGen300 是一顆 USB-C 的 AI 加速器，裡面是 Hailo-10H 晶片和 8 GB 記憶體，負責跑神經網路。插著它的電腦負責解碼影像、跑其他程式，並透過 HailoRT 和晶片溝通。這份文件整理我們在 Windows 11、HailoRT 5.3.2 上啟用 UGen300 USB 的經驗。

## 設定一台機器

1. 把 UGen300 直接插到 USB-C 孔，不要經過 hub。
2. 到 [ASUS 下載頁](https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download?model2Name=UGen300-USB-8G)下載 Windows 11 的驅動程式，裡面有 `HailoRT_5.3.2_windows_installer.msi`。安裝時**所有元件都要勾選**。
3. Windows 要信任 Hailo 這個驅動程式發行者一次，因為 USB 驅動只有 Hailo 的簽章，沒有微軟認證。還沒信任之前，無人值守的安裝會失敗。ASUS 的指南用安裝精靈，這條路我們沒試過。下面是我們實際成功的做法，要在桌面上用系統管理員身分開 PowerShell：

   ```powershell
   msiexec /a HailoRT_5.3.2_windows_installer.msi /qn TARGETDIR=C:\hailo_unpacked     # 只解開檔案
   pnputil /add-driver C:\hailo_unpacked\HailoRT\driver\hailo10h_usb\hailokm_usb.inf /install
   # 勾選「永遠信任來自 Hailo 的軟體」，按安裝
   pnputil /enum-drivers                              # 找出 hailokm_usb.inf 的 oemNN.inf
   pnputil /delete-driver oemNN.inf /uninstall        # 驅動已經存在時，安裝程式會中止
   msiexec /i HailoRT_5.3.2_windows_installer.msi /qn /norestart ADDLOCAL=ALL
   ```

4. 從開始功能表打開 **Hailo USB FW Update**，按 Start。只有顯示 `Firmware is not up to date` 才需要更新，更新完要重開機。
5. 確認晶片：

   ```powershell
   hailortcli scan                    # 會列出 usb/... 裝置
   hailortcli fw-control identify     # 會顯示韌體版本和 HAILO10H
   ```

剛裝好時，Hailo USB 服務會載入裝置，裝置名稱會從 `UGen300 USB Loader` 變成 `UGen300 USB AI Accelerator`。載入完成前，`hailortcli` 可能回 `LIBUSB_ERROR_ACCESS`。重插和重開機後的情況我們還沒測過。

USB 裝置沒有轉進 WSL 的話，WSL 看不到板子，所以請在 Windows 上跑。只有編譯 HEF 例外，因為 Hailo 的編譯器只有 Linux 版。

## 從 Python 使用

HailoRT 的 Python 套件不在 PyPI 上。安裝程式會放好 Python 3.10 到 3.13 各版本的 wheel：

```powershell
pip install "C:\Program Files\HailoRT\python\hailort-5.3.2-cp312-cp312-win_amd64.whl"
```

用隨機輸入跑編譯好的模型，確認載得起來。Hailo-10H 要用 `run2`，`run` 不支援：

```powershell
hailortcli run2 -t 10 set-net model.hef --batch-size 1
```

從 Python 使用時，就算出錯也一定要照下面的順序釋放。完整範例在 `sayguard/chip_session.py`（呼叫它的例子見 `sayguard/detectors/hailo_backend.py`）。

```python
import gc
import numpy as np
from hailo_platform import VDevice, FormatType

vdevice = VDevice()
model = vdevice.create_infer_model("model.hef")
model.set_batch_size(8)
model.output().set_format_type(FormatType.FLOAT32)
configured = model.configure()
binding = None
try:
    binding = configured.create_bindings()
    binding.input().set_buffer(np.ascontiguousarray(image))   # uint8 RGB，大小是 model.input().shape
    out = np.full(model.output().shape, np.nan, dtype=np.float32)   # 結束後還是全 NaN：回報成功卻什麼都沒寫
    binding.output().set_buffer(out)
    seen = []
    job = configured.run_async([binding], lambda completion_info: seen.append(completion_info.exception))
    job.wait(10000)                                           # 單位 ms；超過就丟 HailoRTTimeout（最久可能等到兩倍）
    if not seen or seen[0] is not None or np.isnan(out).all():
        raise RuntimeError(f"inference failed: {seen}")       # 工作失敗只有 callback 會知道
    # NMS 模型：每個類別一個陣列，每列是 y1, x1, y2, x2, score，已對輸入正規化
    per_class = binding.output().get_buffer()
finally:
    del binding
    configured.__exit__(None, None, None)   # 1. 先放 configured model
    del configured, model                   # 2. 再放 model
    gc.collect()
    vdevice.release()                       # 3. 最後放裝置
```

## 要注意的地方

- **一次只能一個程序用。** 第一個程序在跑時，第二個程序開不起來，設同一個 group id 也一樣。它會收到 `LIBUSB_ERROR_ACCESS`（在 Python 裡是 `HAILO_LIBUSB_FAILURE`），第一個程序不受影響。`python tools/chip.py jobs` 可以看是誰在用。hailo-ollama 也不能和另一個程序共用晶片。同一個程序裡，偵測、語言模型和語音可以一起載入同一個 `VDevice`，但語言模型生成的期間，偵測會停擺（偵測請求逾時），生成結束才恢復。原因（任務 #26 量過）：`LLMGeneratorCompletion.read()` 等下一個 token 時握著 Python 的 GIL，程序裡其他執行緒都不能跑；晶片本身會分時。所以 `sayguard/genai.py` 每次 read 只等幾毫秒，沒有 token 就先 sleep 再問，生成期間偵測會繼續跑，只是變慢。載入模型（`LLM(vdevice, hef)`）和語音的 `generate_all_text` 整個呼叫期間仍握著 GIL。這段時間所有鏡頭都會停住，所以開機後第一次講規則時（兩個模型都要載入），鏡頭可能短暫顯示離線；展示清單規定每次重開後先講一句不要的規則來暖機。
- **不要用 `ConfiguredInferModel.run()`。** 在 HailoRT 5.3.0 裡它就是不帶 callback 的 `run_async()` 加 `job.wait()`。工作失敗時交給 callback 的錯誤碼，在沒有 callback 時會被丟掉，所以 `run()` 可能照常回傳、看不出出錯，輸出緩衝區裡是什麼就是什麼。先填 NaN 也擋不住：NMS 輸出的 binding 讓工作跑在自己的緩衝區，結束時整塊複製回我們的陣列。5.3 和 5.4 不論成敗都複製，失敗時是 0，所以就算工作失敗，先填的 NaN 也會被蓋掉；5.5.0 只在成功後複製，失敗時 NaN 還在，但 callback 會先收到錯誤。三個版本上擋住失敗工作的，都是 callback 回報的錯誤。「回報成功卻沒寫輸出」也因此分不出來，全 0 就等於沒有偵測到東西。上面範例裡的 NaN 檢查只是防將來有 binding 回報成功卻什麼都沒寫。（讀公開的 v5.3.0 Python 與 binding 原始碼，複製的部分另對照 v5.4.0 與 v5.5.0；共用機裝的 5.3.2 沒比對，也還沒在晶片上重現。）請照上面的寫法用帶 callback 的 `run_async()`；`HailoDetector._run_chunk` 就是這樣做的。
- **不要呼叫 `ConfiguredInferModel.shutdown()`。** 在我們的 UGen300 上它偶爾會逾時，裝置接著透過 USB 重置。不呼叫的話，開關幾百次都正常。
- **不要把裝置留給垃圾回收。** 沒有釋放就結束也可能重置裝置。它會自己恢復，通常只要幾秒，但那段時間開晶片的人會收到 `HAILO_OUT_OF_PHYSICAL_DEVICES`。
- **SSH 斷線不會停掉程式。** 程式會繼續跑，也繼續佔著晶片。
- **驅動已經存在。** 如果 USB 驅動已經單獨裝過，靜默安裝會復原並失敗，因為它的腳本把 `pnputil` 回傳的 259 當成錯誤。要照上面設定步驟先移除驅動。
- **版本。** 我們用 Dataflow Compiler 5.4.0 編的 HEF 可以在 HailoRT 5.3.2 上跑。預先編好的模型要另外看：Hailo Model Zoo 的 `master` 分支跟的是較新的 HailoRT，請從符合你版本的 tag 下載，例如 `v5.3.0`。

## 在晶片上跑 SayGuard

```powershell
python -m sayguard serve --config configs/demo_helmet.yaml          # 所有模型都在晶片上
python -m sayguard serve --config configs/site.yaml --backend hailo  # 只有偵測模型在晶片上
python hailo/eval_chip.py helmet    # 用驗證集量這個安全帽 HEF 的準確度，結果寫到 @work/results
python scripts/load_test.py --cams 4,8 --videos "@work/measurement/hardhat" --speech rule.wav    # 用可供量測的影片
```

`configs/product.yaml` 和兩份展示設定（`demo_helmet.yaml`、`demo_warehouse.yaml`）把用到的模型都放在晶片上，而且在同一個程序裡：偵測（`detector.backend: hailo`）、複核（`verifier.backend: clip_hailo`；倉儲模式沒有安全帽規則，也沒有複核）、語音（`asr.backend: hailo`）和語言模型（`llm.backend: hailo`）。只有開放詞彙物件（YOLO-World）還需要 PyTorch，所以這幾份設定把它關掉。倉庫偵測模型請用 `configs/warehouse.yaml` 和 `hailo/eval_chip.py site`。Python 環境和 HEF 見 [SETUP.zh-TW.md](SETUP.zh-TW.md)。

`scripts/load_test.py` 會開 N 支模擬的 H.265 攝影機（`scripts/fake_cameras.py`），用一份設定（預設 `configs/demo_helmet.yaml`）讓 SayGuard 處理這些畫面，跑的期間把每個 `--speech` 錄音當成口述規則送出，最後把每支鏡頭的每秒張數、警報和複核的延遲、主機 CPU，以及偵測讓晶片忙到什麼程度，寫到 `@work/results/load_test`。晶片忙碌程度是在主機上估算的：每秒批次數乘上一次批次呼叫的時間，這段時間也包含主機自己的處理和 USB 傳輸，所以是上限（HailoRT 的監看功能 `HAILO_MONITOR=1` 在 Windows 上沒有輸出）。請透過 `tools/chip.py start … --wait` 執行。這些是在晶片上量的數字，所以只留在那裡，不放進 repo。要改任何設定值就用 `--set`，例如 `--set verifier.probe=<檔案>`。

## 共用晶片

多人共用的機器要用 `tools/chip.py` 開工。它會顯示誰在用晶片，並幫每個任務標上主人。斷線後任務會繼續跑。你還有任務在跑時，`start` 和 `run` 會擋下新任務，除非加 `--also`；`jobs` 也會列出沒有透過工具開的晶片程式。規則寫在 [CONTRIBUTING.md](../CONTRIBUTING.md)。

要先把 `SAYGUARD_USER` 設成你的名字。如果大家用不同的 `SAYGUARD_WORK` 資料夾，還要把 `SAYGUARD_CHIP_LOCK` 指到同一個共用路徑。

```powershell
python tools/chip.py status                                  # 誰在用晶片、你有哪些任務
python tools/chip.py jobs                                    # 開新任務前先看這個
python tools/chip.py start i6-eval -- python hailo/eval_chip.py helmet
python tools/chip.py start i6-eval --wait -- python hailo/eval_chip.py helmet   # 排隊等晶片
python tools/chip.py start i6-test --no-chip -- python -m pytest tests          # 不用晶片
python tools/chip.py logs i6-eval -f                         # 斷線後接回去
python tools/chip.py stop i6-eval
python tools/chip.py run -- hailortcli fw-control identify   # 一分鐘內的短指令
```

`status` 只看得到有上鎖的程式，所以 `hailortcli` 這類會用到晶片的指令請透過 `chip.py` 跑。

## 官方資源

| 資源 | 用途 | 注意 |
|---|---|---|
| [ASUS 驅動下載](https://www.asus.com/motherboards-components/ai-accelerator/ugen/ugen300-usb-8g/helpdesk_download?model2Name=UGen300-USB-8G) | 驅動程式和 HailoRT 安裝檔 | 選 Windows 11 64-bit |
| [Windows 使用指南](https://github.com/Asus-UGen-Series/UGen300-Demo-Package-Windows-User-Guide) | 一步步安裝驅動、韌體和示範程式 | 只講安裝和示範，沒有提到怎麼跑自己的模型 |
| [11 個即用示範](https://github.com/Asus-UGen-Series/UGen300-Series-11-Ready-to-run-AI-Demos-for-Windows) | 看晶片能做什麼：偵測、姿態、看圖問答、會議記錄 | 程式碼和安裝步驟在這頁連到的 [ugen300-demos](https://github.com/erp0917-stack/ugen300-demos)。要求 Python 3.10，大部分示範需要網路攝影機和桌面環境，不適合在 SSH 裡跑 |
| [模型清單](https://github.com/Asus-UGen-Series/ugen-pretrained-model-reference) | 查 UGen300 列出哪些 LLM、視覺語言和 Whisper 模型 | 只有連結，模型要向 Hailo 取得 |
| [Hailo Model Zoo](https://github.com/hailo-ai/hailo_model_zoo) 和 [GenAI Model Zoo](https://github.com/hailo-ai/hailo_model_zoo_genai) | 預先編好的 HEF | 版本要配合你的 HailoRT |
| [UGen Utility](https://github.com/Asus-UGen-Series/Ugen-Utility) | 用圖形介面試跑預訓練模型 | 只支援 Linux |
| [USB 韌體升級](https://github.com/Asus-UGen-Series/UGen300-USB-Firmware-Upgrade) | 新機第一次使用時在 Linux 上更新韌體 | 不適用已經在 Windows 更新過的板子；Windows 請用 Hailo USB FW Update |
| [OpenClaw 遠端監控](https://github.com/Asus-UGen-Series/ugen300-openclaw-edge-remote-monitor) | 從 Python 呼叫視覺語言模型的範例 | 只支援 Linux，需要攝影機和 Telegram 機器人 |
