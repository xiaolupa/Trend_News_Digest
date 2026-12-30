# 趨勢新聞自動化漏斗（GitHub Actions + Python）

本專案包含兩套自動化引擎：
- **每日早報（`trend_news_digest.py`）**：抓取過去 **24 小時** 精選科技／資安／生技醫療／機器人與物理 AI／自駕車及 **6 大台美主流免費財經 RSS**（經濟日報 UDN、鉅亨網、中央社、CNBC Finance、Investing.com、Seeking Alpha），透過 Gemini API（預設 `gemini-3.8-flash`，含多模型自動備援與觀察清單髒標籤清洗）濾除雜訊、分類成四大框架並推論二階效應，寫入 CSV／Google Sheets 並推播到 LINE 與 Gmail。
- **每週精華週報（`weekly_trend_report.py`）**：每週日台灣時間 **17:00**（UTC `09:00`）唯讀 `output/news_digest.csv`，經**同主題去重（限佔 1 席）**精選過去 7 天高分 Top 5 趨勢事件（≤ 3 頁、10 分鐘內看完），存檔至 `output/weekly/` 並**只寄送 Gmail（不推播 LINE）**。

## Repo 檔案結構

```text
.
├── .github/
│   └── workflows/
│       ├── daily_news_digest.yml     # 每日早報 workflow（由 GAS 或手動觸發）
│       └── weekly_trend_report.yml   # 每週日 17:00 投資趨勢精華週報排程
├── output/
│   ├── news_digest.csv               # 每日執行後自動附加的歷史新聞紀錄檔
│   └── weekly/                       # 每週自動產出的 Markdown 精華週報
├── AGENTS.md                         # 專案永久規則與協作守則
├── trend_news_digest.py              # 每日早報主程式
├── weekly_trend_report.py            # 每週投資趨勢精華週報主程式
├── watchlist.csv                     # 本地觀察清單（自選股與追蹤產業）
└── requirements.txt                  # Python 依賴套件
```

## GitHub Repository Secrets 設定

前往 Repo → **Settings → Secrets and variables → Actions → New repository secret**：

### 必填
| Secret 名稱 | 說明 |
| :--- | :--- |
| `GEMINI_API_KEY` | Google AI Studio 取得的免費 Gemini API Key |
| `LINE_CHANNEL_TOKEN` | LINE Messaging API 的 Channel access token |
| `LINE_USER_ID` | 你的 LINE User ID |

### 選填
| Secret 名稱 | 說明 |
| :--- | :--- |
| `GEMINI_MODEL` | 預設為 `gemini-3.8-flash`（遇 503/429 會自動依序切換 `3.6-flash` → `3.5-flash-lite` → `3.1-flash-lite`） |
| `GOOGLE_SHEET_ID` | Google 試算表網址中 `/d/` 到 `/edit` 之間的那串 ID |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Google Cloud Service Account 金鑰整份 JSON（記得將該服務帳號 Email 加為試算表**編輯者**） |
| `GMAIL_USER` | 寄件 Gmail 信箱（每日早報與每週週報共用） |
| `GMAIL_APP_PASSWORD` | Google 帳號兩步驟驗證後申請的 16 碼「應用程式密碼」 |
| `RECIPIENT_EMAIL` | 收件信箱（留空則預設寄給 `GMAIL_USER`） |

## 快速測試與執行

1. 確認 `.github/workflows/` 下已包含 `daily_news_digest.yml` 與 `weekly_trend_report.yml`。
2. **測試每日早報**：到 Repo 上方 **Actions** → **Daily Trend News Digest** → **Run workflow**，確認收到 LINE／Gmail 並更新 `output/news_digest.csv`。
3. **測試每週週報**：到 **Actions** → **Weekly Trend News Report** → **Run workflow**，確認 `output/weekly/` 產出 Markdown 並寄達 Gmail（不推 LINE）。
