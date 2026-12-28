# AGENTS.md — Trend_News_Digest 專案守則

## 1. 語言與協作規範
- **一律使用繁體中文**回覆與撰寫註解、摘要與報告。
- **先想再做（Plan Mode）**：凡涉及大幅變更原始程式檔、CSV 結構或新增跨檔案功能，必須先進入唯讀規劃模式提出計畫書，經使用者明確核准後才可修改檔案。
- **未經明確要求，不得自動 `git push`**；小改動一律採局部修改，不可整份重寫。

## 2. 專案核心地圖
- `trend_news_digest.py`：每日早報主程式（RSS/社群抓取 → Gemini 趨勢分析與二階傳導 → 寫入 CSV/Sheets → 推播 LINE 與 Gmail）。
- `weekly_trend_report.py`：每週投資趨勢精華週報（唯讀 `output/news_digest.csv`，同主題去重取 Top 5，存檔至 `output/weekly/`）。
- `watchlist.csv`：自選股與追蹤產業觀察清單。
- `output/news_digest.csv`：歷史新聞紀錄檔（僅供程式附加或唯讀分析）。
- `.github/workflows/`：`daily_news_digest.yml`（每日早報）、`weekly_trend_report.yml`（每週日 17:00 台灣時間週報）。

## 3. 不可違背的紅線與設計決策
- **絕不手動或測試修改歷史 `output/news_digest.csv`**。
- **每週週報（`weekly_trend_report.py`）只寄送 Gmail、絕不推播 LINE**；同主題限佔 Top 5 中 1 席；無 Gmail 憑證或寄信失敗時須優雅降級（照常存檔 Markdown 並回報原因，不可當機）。
- **嚴禁捏造數據或 RSS 網址**：新增外部來源必先實測 HTTP 200；統計數據一律用 Python 腳本計算，絕不心算。
- **機密安全**：API Key 與密碼一律走環境變數／GitHub Secrets，絕不寫死在程式碼中。

## 4. 修改後必跑驗收指令（Verification）
- 更改任何 `.py` 檔案後，必跑語法檢查（Linux/Mac 用 `python3 -m py_compile <檔名>`；Windows 用 `py -m py_compile <檔名>`）與對應單元測試，確認零錯誤並清理 `__pycache__`。
- 交付前必須印出 `git status` 與 `git diff` 供使用者確認變更範圍。
