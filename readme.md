# 趨勢新聞自動化漏斗（GitHub Actions + Python）

每天台灣時間 **08:00**（UTC `00:00`）自動抓取精選科技／資安／台美股供應鏈 RSS，透過 Gemini API（含多模型自動備援）濾除雜訊、分類成四大框架並推論二階效應，比對觀察清單標記優先通知，同時寫入 CSV／Google Sheets 並推播到 LINE 與 Gmail。

## Repo 檔案結構

```text
.
├── .github/
│   └── workflows/
│       └── daily_news_digest.yml   # GitHub Actions 每日 08:00 排程
├── output/
│   └── news_digest.csv             # 執行後自動產生並更新（去重與歷史紀錄）
├── trend_news_digest.py            # 主程式
├── watchlist.csv                   # 本地觀察清單（未接 Google Sheets 時使用）
└── requirements.txt                # Python 依賴套件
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
| `GEMINI_MODEL` | 預設為 `gemini-3.5-flash-lite`（遇 503/429 會自動切換備援模型） |
| `GOOGLE_SHEET_ID` | Google 試算表網址中 `/d/` 到 `/edit` 之間的那串 ID |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Google Cloud Service Account 金鑰整份 JSON（記得將該服務帳號 Email 加為試算表**編輯者**） |
| `GMAIL_USER` | 寄件 Gmail 信箱 |
| `GMAIL_APP_PASSWORD` | Google 帳號兩步驟驗證後申請的 16 碼「應用程式密碼」 |
| `RECIPIENT_EMAIL` | 收件信箱（留空則預設寄給 `GMAIL_USER`） |

## 快速測試與執行

1. 上傳檔案後，確認 `daily_news_digest.yml` 放在 `.github/workflows/daily_news_digest.yml`。
2. 到 Repo 上方 **Actions** 分頁 → 左側選 **Daily Trend News Digest** → **Run workflow** 手動跑一次測試。
3. 確認收到 LINE 推播（以及試算表／Gmail／`output/news_digest.csv` 更新）即完成部署。
