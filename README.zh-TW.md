[English](README.md) | 繁體中文

# SayGuard

**SayGuard 是一套搭配 ASUS UGen300 USB的即時、輕量工安系統。一個專為中小型倉庫設計的快速導入解決方案。**

**[看 3 分鐘介紹影片](https://youtu.be/eridUM5wwdE)**

![SayGuard 儀表板：一台筆電同時看 16 支攝影機](docs/img/stage2_dashboard_zh.jpg)


---
## 三步驟裝好

1. **插上 UGen300。** 用 USB-C 線直接接電腦本身的孔，不要經過集線器。
2. **執行安裝檔。** 只有 `SayGuard_Setup.exe` 一個檔案，照畫面按下一步。安裝檔會先檢查電腦（Windows 11、硬碟至少 18 GB），再幫你裝好 UGen300 的驅動程式。驅動程式請先從 ASUS 官網下載（授權規定我們不能放進安裝檔），安裝檔會核對是不是正確的檔案。
3. **加入攝影機。** 打開儀表板，先設一組 PIN 碼，再按「新增攝影機」：選品牌（海康、大華、宇視、韓華、晶睿等都有範本），填位址和帳號密碼，看到畫面就完成了。

裝好後已經內建一條規則：「現場要戴安全帽」（辦公室區域除外）。

複核、語音和語言模型的模型檔不在安裝檔裡（一樣是授權規定），要另外放進資料夾。沒放也不影響偵測和警報，只是講規則時會改用內建的簡單解析。狀態頁會告訴你缺哪個檔案、要放在哪裡。

詳細步驟：[安裝說明](docs/INSTALL.zh-TW.md) · [攝影機設定](docs/CAMERAS.zh-TW.md)

## 每天怎麼用

- **上班時，** 打開儀表板。最上排五張卡片告訴你：幾支攝影機在線、啟用了幾條規則、24 小時內確認了幾個警報、複核擋掉幾個誤報、語言模型有沒有連上。
- **有警報時，** 畫面上方跳紅條並響鈴。點開警報卡，可以看到快照、哪支攝影機、哪條規則和複核結果。處理完按「知道了」。
- **要加或改規則時，** 按住麥克風講一句，或直接打字。不需要的規則，在右邊「啟用中規則」關掉或刪除。
- **下班前，** 按「每日安全報告」，看今天哪裡最常出狀況、建議怎麼改善。報告裡的數字都是程式從警報紀錄算出來的，語言模型只負責寫成白話。
- **怕設定被亂改，** 就用 PIN 碼鎖起來。


SayGuard 採用 [GNU AGPL-3.0](LICENSE)。Hard Hats v2 和 NVIDIA PhysicalAI-SmartSpaces 採用 CC BY 4.0。Stage I 的工地展示影片是 Mixkit 的免費素材，不重新散布。Hailo 執行環境與 GenAI 模型須依各自的條款另外取得。[資料與模型授權](docs/LICENSES.zh-TW.md) · [安裝包授權聲明](installer/THIRD_PARTY_NOTICES.txt) · [影片來源](docs/VIDEO_SOURCES.zh-TW.md)

ASUS UGen AI League・Battlefield Lightning・Workplace AI
