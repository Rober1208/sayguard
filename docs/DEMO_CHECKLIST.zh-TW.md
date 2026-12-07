[English](DEMO_CHECKLIST.md) | 繁體中文

# 12/19 展示：操作清單（B16，#53）

這份是決賽現場用兩台筆電展示的操作清單。兩台筆電怎麼設定在 [DEMO_LAPTOPS.md](DEMO_LAPTOPS.md)。

展示只有一種設定（隊長 12/2）：`configs/demo.yaml`，不用切模式。

- **筆電 1** 當攝影機：tools/camsim 送出 13 路串流。第 1～12 路是 Warehouse_009 的 12 段錄影，每段 5 分鐘、循環播放；第 13 路是安全帽 webcam（#138）。筆電 1 只當攝影機（隊長 12/2）。
- **筆電 2** 跑 SayGuard，接 UGen300，用 `configs/demo.yaml`：16 支攝影機。其中 13 支是筆電 1 的串流；W10-01 … W10-03 從筆電 2 自己的硬碟播 Warehouse_010（另一個倉庫）的 3 段錄影。
- 所有倉庫影片都是合成的（NVIDIA PhysicalAI-SmartSpaces，CC BY 4.0），dashboard 左上角的 Site 那一行有寫。Warehouse_010 是保留的測試場景：只在兩台 demo 筆電上播，不拿來調任何參數（隊長 12/2）。
- 警報在筆電 2 上看：畫面格的紅框、警報聲和事件列（隊長 12/2）。
- 兩台用一條網路線連起來：筆電 1 是 `192.0.2.1`，筆電 2 是 `192.0.2.2`。沒有網際網路。
- 筆電 1 不登入筆電 2 的 dashboard（隊長 12/2），所以不開區網存取，網路也不用設成私人。

台上流程以隊長口述的為準（隊長 12/5，#153）。#153 規劃的幾段只留「一句話點亮倉庫」；拿下安全帽、拔一路攝影機和日報都拿掉了。先把這套設定跑通（第 6 節）。

場地什麼都不假設（隊長 11/12）：沒有網路、插座可能不夠、桌子可能不大，所以下面的東西都自己帶。

## 1. 要帶的東西

- [ ] 筆電 1 和它的變壓器；筆電 2 和它的變壓器。
- [ ] UGen300 和它的 USB-C 對 USB-C 線。直接插筆電 2 機身的 USB-C 孔，不要經過 hub。
- [ ] 兩台之間的網路線，再帶一條備用。用小交換器的話，交換器和它的電源也要帶。
- [ ] 筆電沒有網孔時用的 USB 轉 RJ45 轉接頭，再帶一個備用。
- [ ] 安全帽 webcam（跟 a1 拿）和一條 USB 延長線，讓鏡頭對得到我們隊員站的位置。一頂真的工地安全帽。
- [ ] 隨身碟（C10，#52），裡面有：
  - 安裝檔和 ASUS 驅動；
  - HEF，包括語言模型和語音的 `models\genai\Qwen2.5-1.5B-Instruct.hef`、`models\genai\Whisper-Small.hef`；
  - `configs\demo.yaml`；
  - `SHA256SUMS.txt`（最後才做）。

  - `data\videos\site\Warehouse_010\Camera_0000.mp4`、`Camera_0005.mp4`、`Camera_0010.mp4`：筆電 2 從自己硬碟播的 3 支 Warehouse_010（c1 準備，#52；不能經過共用機）。
- [ ] 延長線和排插。

## 2. 事先設好（不要留到當天）

**筆電 1**

- [ ] 照 DEMO_LAPTOPS「筆電 1」裝好 camsim。
- [ ] 電源，插電時（隊長 12/2）：螢幕不關、不睡眠、合上蓋子不動作，有線網卡不能為了省電被關掉。
  - 設定 → 系統 → 電源與電池：插電時螢幕和睡眠都選**永不**。控制台 → 電源選項 → 選擇闔上螢幕時的行為：插電時選**不執行任何動作**。
  - 裝置管理員 → 網路介面卡 → 有線網卡 → 電源管理：取消勾選「允許電腦關閉這個裝置以節省電源」。
  - 原因：筆電 1 睡眠或網卡被關掉，筆電 2 就會失去全部 13 支攝影機。
- [ ] 把 Warehouse_009 的 12 段錄影 `Camera_0000.mp4` … `Camera_0011.mp4`（每段 5 分鐘）放進筆電 1 的一個資料夾，例如 `<SAYGUARD_WORK>\videos\site\Warehouse_009\`。
  - 這 12 段用 `python scripts/fetch_smartspaces.py train/Warehouse_009` 和 `python scripts/make_site_streams.py train/Warehouse_009` 做，或拷隊上的那份。
  - 這個資料夾**只放這 12 段影片，不能有別的影片**。多一段影片，webcam 就不是第 13 路了，camsim 會拒絕啟動。`streams.json` 這類不是影片的檔案沒關係。
  - 不要用 Warehouse_010：那是保留的測試場景。
- [ ] 安全帽 webcam 是第 13 路（#138）。插上筆電 1 的 USB-A 孔，然後：
  - Windows 設定 → 隱私權與安全性 → 相機：打開「**相機存取**」和「**讓桌面應用程式存取您的相機**」。
  - 用 camsim 那份 FFmpeg 找它的名稱：`<SAYGUARD_WORK>\tools\ffmpeg\bin\ffmpeg.exe -hide_banner -list_devices true -f dshow -i dummy`。
    - 結尾是 `(video)` 那一行，引號裡的就是名稱。最後出現 `dummy` 的錯誤是正常的。
    - 名稱有中文的話，改用它下一行印的 `Alternative name`，而且 webcam 之後都插同一個 USB 孔。
    - 兩行 `(video)` 的名稱一樣時，先停用筆電 1 的內建鏡頭（裝置管理員 → 相機 → 停用裝置），不然 camsim 可能開到內建的那支。
- [ ] 把 `tools\camsim\camsim.env.cmd.example` 複製成 `tools\camsim\camsim.env.cmd`，在複製出來的檔案改兩樣：
  - webcam 的名稱：`set "CAMSIM_WEBCAM=<名稱>"`；
  - 參數：`set "CAMSIM_ARGS=--channels 13 --codec h264 --names W09-01,W09-02,W09-03,W09-04,W09-05,W09-06,W09-07,W09-08,W09-09,W09-10,W09-11,W09-12,Hardhat --input <那個資料夾> --input webcam"`。

  名字和順序跟 `configs/demo.yaml` 一樣：第 N 路播照檔名排的第 N 段影片，webcam 排最後。雙擊捷徑後沒有出現視窗的話，先查這兩點：資料夾裡剛好 12 段影片、有 `CAMSIM_WEBCAM` 那一行。
- [ ] 雙擊捷徑：**13 / 13** 格都是 LIVE，cam13 Hardhat 是 webcam 的畫面。

**筆電 2**

- [ ] 先核對隨身碟，一般的 PowerShell 就可以（`E:\sayguard` 代表隨身碟上放檔案的那個資料夾）：`powershell -NoProfile -ExecutionPolicy Bypass -File E:\sayguard\provision_laptop2.ps1 -Stick E:\sayguard -Step Verify`。每個檔都要是 `OK`。
  - 少了安裝檔、ASUS 驅動 `.zip` 或三個產品模型時會報錯。
  - **下面這些少了也會過**，每少一個印一行 `WARN  missing ...`，要看這些提醒：`models\genai\` 的兩個檔、`configs\demo.yaml` 和 3 段 Warehouse_010 錄影。
- [ ] 照 DEMO_LAPTOPS「筆電 2」（中文在 LAPTOP_TEST 第 3、4 節）裝安裝檔、接 UGen300、更新韌體。**模型和展示設定要等安裝檔裝好才能放**：`%ProgramData%\SayGuard` 是安裝檔建的。
- [ ] 安裝檔裝好之後，網路線插著、筆電 1 開著（`Network` 那步要有線網路有連線）：開**系統管理員**的 PowerShell，先切到隨身碟上的那個資料夾（例如 `Set-Location E:\sayguard`），再整段貼上下面這段。
  - 哪一步失敗就停在那裡，最後一行會是 `ALL DONE` 或 `STOPPED`。把原因修好再整段貼一次就好，每一步重跑都沒關係。
  ```powershell
  $stick = (Get-Location).Path
  $pv = Join-Path $stick 'provision_laptop2.ps1'
  powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step Models
  if ($LASTEXITCODE -eq 0) { robocopy (Join-Path $stick 'data') "$env:ProgramData\SayGuard" /E /NFL /NDL; if ($LASTEXITCODE -lt 8) { $global:LASTEXITCODE = 0 } }
  if ($LASTEXITCODE -eq 0) { powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step 'Power,Updates,Network' }
  if ($LASTEXITCODE -eq 0) { powershell -NoProfile -ExecutionPolicy Bypass -File $pv -Stick $stick -Step Mode -Mode demo }
  if ($LASTEXITCODE -eq 0) { 'ALL DONE' } else { 'STOPPED: fix the error above, then paste the block again' }
  ```
  依序做的是：
  - 放模型，包括語言模型和語音；
  - 把隨身碟的 `data\` 複製進 `%ProgramData%\SayGuard`，由這個系統管理員 PowerShell 複製，下次安裝才不會把資料夾挪開（不要用檔案總管拖進去）：3 段 Warehouse_010 錄影會放到 `%ProgramData%\SayGuard\videos\site\Warehouse_010\`；
  - 電源和 Windows Update；
  - 固定位址；
  - 展示設定：服務改跑 `configs/demo.yaml`，冷開機之後也一樣。`-Mode product` 換回產品設定。
- [ ] 在筆電 2 本機畫面設 PIN。展示的紀錄、PIN、攝影機和規則都在 `%ProgramData%\SayGuard\state-demo\`。「區網存取」保持關閉。
- [ ] 筆電 2 盡量精簡（隊長 12/2）：只留 SayGuard、ASUS 驅動、展示用的模型和 `configs\demo.yaml`。切到 `-Mode demo` 之後，`-Step Clean -DryRun` 會列出舊模式留下的東西，同一行拿掉 `-DryRun` 就會刪掉（DEMO_LAPTOPS「筆電 2」）。
- [ ] 筆電 2 資料所在的硬碟要留 **10 GB 以上**，不夠時狀態燈會變黃。
- [ ] 要換版本時，**直接執行新的安裝檔，不要先解除安裝**：解除安裝預設會把攝影機和規則一起刪掉。
- [ ] 每次冷開機後、網路線拔插過之後：在筆電 2 跑 `Test-NetConnection 192.0.2.1 -Port 8554`，要是 `True`。是 False 就把網路線兩頭重插再試。

## 3. 當天開場前

1. [ ] 插好排插和兩台的變壓器，接好網路線。webcam 插上筆電 1，鏡頭對著我們隊員要站的位置，不要對著觀眾。
2. [ ] 筆電 1：開機，開 camsim（桌面捷徑），**只按一次**。大約一分鐘後 13 格都顯示 LIVE，cam13 Hardhat 是 webcam 的畫面。
   - camsim 視窗縮小、被蓋住或螢幕關掉，都不會再讓 13 路停掉（#46）。
   - **camsim 開著時不要再按桌面捷徑**：再按會多開一個視窗；之後關掉其中一個，如果另一個正被藏起來，13 路會在 6 秒內全停。視窗縮小了就從工作列叫出來。真的有兩個，先確認原本那個在畫面上、縮圖有在動，再關多出來的那個。
3. [ ] 筆電 2 開機只要三步，不要再加步驟（隊長 12/2）：先插 UGen300、開機、等服務起來（冷開機後要 **3～4 分鐘**）再開 dashboard。要提早開機。**展示前不要臨時重開機。**
4. [ ] 筆電 2 的畫面上只有 dashboard（隊長 12/2）：
   - 用 **Edge**，不要用 Chrome。只開 `http://127.0.0.1:8000` 一個分頁，按 F11 全螢幕，用 PIN 登入。16 格時 dashboard 會用掉瀏覽器連到 SayGuard 的大部分連線；筆電 2 的 Chrome 曾經最後幾格沒畫面、警報收不到新事件（#138）；
   - 上方沒有「警報收不到新事件」的黃條。有的話，關掉其他分頁和瀏覽器視窗，再重新整理頁面；
   - 其他程式都關掉；
   - Windows 開「勿打擾」，Norton 開靜音模式，展示時才不會跳通知。
5. [ ] **先在頁面上按一下**（「點一下啟用警報音」）。沒人點過之前，瀏覽器不會出聲。
6. [ ] dashboard 切成 **EN**（展示講英文）。語音會照 dashboard 的語言聽。
7. [ ] **SayGuard 每次重啟後都要熱身**：在筆電 2 講一句不要的規則，再按取消。這樣會把語音和語言模型載進晶片，第一次載入時整個畫面會停一下。
8. [ ] 狀態燈是綠的；**剛好**列出 W09-01 … W09-12、Hardhat 和 W10-01 … W10-03 這 16 支，而且都在線。
   - 排練時加的攝影機或規則會一直存著：開場前要刪掉。
   - 打開 Hardhat 攝影機：「套用在此攝影機的規則」只能列出「Hard hat required on site」。列出別的規則就刪掉：預演留下、沒講地點的規則會涵蓋每一支攝影機。
9. [ ] 上台前兩台都要看（隊長 12/2）：
   - 筆電 1：camsim 是 **13 / 13 LIVE**。不是的話，按 X 關掉 camsim，再從捷徑開一次；
   - 筆電 2：16 格都有畫面，事件列的舊警報都按確認處理掉。camsim 每停一次，筆電 2 就會多 13 筆「攝影機斷線」，每筆都是 high、會響；不清掉的話，警報聲會一直響，新的警報不容易看出來。
10. [ ] 只投影筆電 2。

## 4. 展示中

下面照主題分段。

**筆電 2 上的警報**

- 警報只在筆電 2 上出現：畫面格的紅框、警報聲和事件列的一筆。筆電 1 只跑 camsim。
- 安全帽警報在複核確認後標成已確認；複核判為誤報的，儀表板用 **False alarm filtered** 標出。
- 警報聲會一直響，直到筆電 2 前面的人按 **Acknowledge**（中文介面是「知道了」；隊長 12/3，不改程式）。按一下，嗶聲就停。主講可以說：「系統會一直提醒，直到有人確認處理。」由誰按，排練時請隊長定。

**安全帽 webcam**（#138）

- webcam 是用來證明 SayGuard 能接真攝影機的即時串流（隊長 12/5，#153）。台上不做拿下安全帽，也不在這支攝影機上證明辨識準不準；準確度用倉庫的結果講。
- 這支攝影機照樣套安全帽規則：畫面裡有人沒戴安全帽超過 2 秒，就會跳安全帽警報，複核有結果後標成已確認（最多約 30 秒）。在筆電 2 按 **Acknowledge** 讓聲音停。
- webcam 鬆掉的話：大約 10 秒後，筆電 2 顯示 Hardhat 離線。插回去，那格會自己恢復。過一分鐘還沒恢復，就在筆電 1 的 camsim 視窗對 cam13 按 Unplug，再按 Reconnect。

**拔網路線**（#53 驗收 3，台上不做）

這套設定沒有本機錄影。網路線拔掉時，筆電 1 的 13 支都離線；W10-01 … W10-03 從筆電 2 的硬碟照常播。

1. 拔掉兩台之間的網路線。大約 10 秒後，筆電 2 顯示攝影機離線並響警報，按確認。
2. **至少等 15 秒**再插回網路線。每支攝影機會自己接回即時串流，通常 10 秒左右，並記一筆恢復上線。
3. 筆電 1 每一路的 Unplug / Reconnect 按鈕，可以示範單一支攝影機的同樣情況：那格離線，其他格照常。

## 5. 絕對不要

- 不要顯示任何晶片數字：幀率、延遲、負載和功耗都不行。`configs/demo.yaml` 已經讓 dashboard、畫面格和狀態頁都不顯示；也不要把 `/api/state`、`/api/events` 投到螢幕上，口頭也不要講。Stage I 的 Model Zoo 估計值也不顯示、不講（lead，#53）。
- 不要把原始 JSON（`/api/events`、`/api/state`）投到螢幕上。
- 攝影機不要取名 `A`、`Day`、`Night`：這種名字會被當成班別而擋下來。
- 活動期間不要重開機、不要解除安裝。
- webcam 不要對著觀眾，只拍我們自己的隊員。
- camsim 開著時，不要在筆電 1 開相機 App 或視訊軟體：webcam 會被搶走。
- camsim 開著時不要再按它的桌面捷徑。

## 6. 只有兩台筆電能驗的

**先跑通**（隊長 12/2）

晶片插在筆電 2 上，b1 和 c1 一起做。

1. [ ] 筆電 1 插好 webcam 和網路線，雙擊桌面捷徑，看到 **13 / 13** LIVE。
2. [ ] c1 貼上第 2 節「筆電 2」那整段，把筆電 2 切到 `configs/demo.yaml`（#52）：它也會從隨身碟複製 3 段 Warehouse_010 錄影，最後跑 `-Step Mode -Mode demo`。筆電 2 先插晶片再開機，等服務起來，在筆電 2 自己的瀏覽器開 `http://127.0.0.1:8000`。PIN 只在筆電 2 上設。
3. [ ] 16 格都有畫面：13 格來自筆電 1，camsim 每一格的接收數都是 1；W10-01 … W10-03 是筆電 2 本機的檔案。倉庫那 15 格只會框安全帽和頭，不會框整個人和機器人，這是正常的。上方的 Site 那一行要整句顯示（`Synthetic warehouse videos: NVIDIA, CC BY 4.0 · Hardhat: live webcam`），而且不壓到 SayGuard：英文和中文介面各截一張。放不下就貼到 #53 討論，不要自己縮字。
4. [ ] Hardhat 那格即時顯示 webcam 的畫面，跟倉庫 15 格一起跑時一直在線。webcam 只要做到這樣（隊長 12/5）。
5. [ ] 16 格的截圖貼在 #138。16 支時畫面或警報有沒有變慢，照實寫。

有格子一直是黑的：在筆電 2 跑 `Test-NetConnection 192.0.2.1 -Port 8554`。結果是 False 就把網路線兩頭重插再試；還是 False，把結果貼到 #138。只有 W10-01 … W10-03 是黑的話，看 `%ProgramData%\SayGuard\videos\site\Warehouse_010\` 裡有沒有 `Camera_0000.mp4`、`Camera_0005.mp4`、`Camera_0010.mp4`；沒有就再貼一次第 2 節那整段。

**接著**

用筆電 2（c1 的筆電）配筆電 1 實際跑，並錄影：

- #138，照隊長 12/5 的決定（#153）：webcam 跟倉庫 15 支一起穩定串進筆電 2；
- #53 驗收 3：拔掉網路線再插回（第 4 節）。

三個例子（#53 驗收 2）和台上的備播錄影，等 lead 說隊長 12/5 的台上流程需要哪些再做。每段錄影都標日期。

## 7. 決賽後

- [ ] 刪掉筆電 2 上排練和 12/19 的警報截圖（拍到我們隊員）：用**系統管理員**的 PowerShell，刪 `%ProgramData%\SayGuard\state-demo\snapshots\` 底下那幾天的資料夾（名稱像 `20261219`）。只刪 `snapshots` 裡的資料夾：`state-demo` 資料夾裡還有 PIN、攝影機和規則。不刪的話，截圖會保留 14 天。
