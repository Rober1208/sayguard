# Device records (ASUS UGen300)

Raw records of runs on a UGen300 USB (Hailo-10H, HailoRT 5.3.2). The summary and the conditions of each run are in
[JUDGES.md](../../JUDGES.md) ([中文](../../JUDGES.zh-TW.md)).

| File | Run | What is in it |
|---|---|---|
| `load_test_20261122-133728.json` | 2026-11-22, lab PC, 4 / 8 / 12 / 16 cameras at up to 10 frames per second each | Per run: frames per second for every camera, alert and double-check latency, alerts and verdicts, CPU, every 1-second sample. Written by `scripts/load_test.py` (commit `363a8d8`, re-summarised with `0ebd337`) |
| `load_test_20261122-135559.json` | 2026-11-22, same setup, 12 cameras at up to 8 frames per second each | Same fields |
| `sensevoice_chip_20261205.jsonl` | 2026-12-05, demo laptop with 16-camera detection running | One line per spoken clip: what the chip transcribed, the language hint and the time per request |
| `recompute_sensevoice_cer.py` | | Recomputes the character error rates from the record and `hailo/sensevoice_sentences.json`: `python docs/results/device/recompute_sensevoice_cer.py` (standard library only) |

Model file paths on the lab PC are shown as `<redacted>/`; nothing else was changed.

---

# 晶片實測原始紀錄（ASUS UGen300）

在 UGen300 USB（Hailo-10H，HailoRT 5.3.2）上實際跑出來的原始紀錄。每次測試的條件和結果整理在
[JUDGES.zh-TW.md](../../JUDGES.zh-TW.md)（[English](../../JUDGES.md)）。

| 檔案 | 測試 | 內容 |
|---|---|---|
| `load_test_20261122-133728.json` | 2026-11-22，實驗室電腦，4／8／12／16 路，每路最多每秒 10 張 | 每次的每路每秒張數、警報與複查延遲、警報和判定、CPU，以及每秒一筆的取樣。由 `scripts/load_test.py` 產生（commit `363a8d8`，用 `0ebd337` 重新彙整） |
| `load_test_20261122-135559.json` | 2026-11-22，同樣設定，12 路，每路最多每秒 8 張 | 欄位同上 |
| `sensevoice_chip_20261205.jsonl` | 2026-12-05，展示筆電，16 路偵測同時在跑 | 每段語音一行：晶片轉出的文字、語言提示、每次請求的時間 |
| `recompute_sensevoice_cer.py` | | 從紀錄和 `hailo/sensevoice_sentences.json` 重算錯字率：`python docs/results/device/recompute_sensevoice_cer.py`（只用標準函式庫） |

實驗室電腦上的模型檔路徑改成 `<redacted>/`，其他內容沒有改動。
