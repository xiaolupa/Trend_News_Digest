#!/usr/bin/env python3
"""
台灣事件型／趨勢型投資 — GitHub Actions + Python 自動化新聞漏斗

流程：
1. 抓取精選 RSS / Atom 來源（全球科技與 AI 一手來源 + 台灣供應鏈／法說新聞）
2. 透過 Google Sheets（Watchlist 分頁）或本地 watchlist.csv 載入觀察清單
3. 分批呼叫 Gemini API（含 503/429 多模型自動備援）執行：
   - 雜訊過濾
   - 四大分類（影響人類生活 / 重大事件供需失衡 / 產業景氣週期 / 個別公司優劣勢）
   - 二階效應推論與台美股連動族群
   - 觀察清單語意連動 + 本地關鍵字雙重比對（優先通知）
4. 去重後寫入 Google Sheets（News_Digest 分頁）與本地 output/news_digest.csv
5. 寄送 HTML 摘要至 Gmail（選填）並透過 LINE Messaging API Push 推播早報
"""

from __future__ import annotations

import csv
import html
import json
import logging
import os
import re
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import requests

# 台灣時區 (UTC+8)
TW_TZ = timezone(timedelta(hours=8))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("trend_news_digest")

# === 高訊號 RSS 來源清單（可自由增減） ===
RSS_FEEDS = [
    {
        "name": "TechCrunch",
        "url": "https://techcrunch.com/feed/",
    },
    {
        "name": "The Hacker News (資安)",
        "url": "https://feeds.feedburner.com/TheHackersNews",
    },
    {
        "name": "Ars Technica",
        "url": "https://feeds.arstechnica.com/arstechnica/index",
    },
    {
        "name": "Google News EN (AI/資安/半導體)",
        "url": "https://news.google.com/rss/search?q=(AI+OR+Anthropic+OR+OpenAI+OR+NVIDIA+OR+semiconductor+OR+cybersecurity+OR+HBM+OR+DRAM)+when:1d&hl=en-US&gl=US&ceid=US:en",
    },
    {
        "name": "TechNews 科技新報",
        "url": "https://technews.tw/feed/",
    },
    {
        "name": "Google News TW (供應鏈/法說/趨勢)",
        "url": "https://news.google.com/rss/search?q=(AI伺服器+OR+記憶體+OR+資安+OR+半導體+OR+矽光子+OR+CoWoS+OR+法說會)+when:1d&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    },
]

# === 預設觀察清單（僅在無 watchlist.csv 且無 Watchlist 分頁時使用） ===
DEFAULT_WATCHLIST_ROWS = [
    ["自選股", "2330 台積電", "TSMC, CoWoS, 先進封裝, 2奈米, N2, 晶圓代工", "TRUE"],
    ["自選股", "2317 鴻海", "Foxconn, GB200, GB300, AI伺服器, NVL72", "TRUE"],
    ["自選股", "2408 南亞科", "DRAM, DDR4, DDR5, 記憶體", "TRUE"],
    ["自選股", "NVDA 輝達", "NVIDIA, Blackwell, Rubin, CUDA, GPU", "TRUE"],
    ["自選股", "MU 美光", "Micron, HBM, HBM3E, HBM4, DRAM, NAND", "TRUE"],
    ["追蹤產業", "AI 伺服器與散熱", "液冷, 水冷, AI伺服器, 電源供應器, BBU, CDUs", "TRUE"],
    ["追蹤產業", "記憶體 / HBM", "記憶體, DRAM, NAND, HBM, SK海力士, 三星記憶體", "TRUE"],
    ["追蹤產業", "資安與密碼學", "資安, 後量子密碼, PQC, 密碼學, 加密, cybersecurity, zero-day", "TRUE"],
    ["追蹤產業", "矽光子 / CPO", "矽光子, CPO, 光通訊, silicon photonics, 800G, 1.6T", "TRUE"],
]

CATEGORIES = [
    "影響人類生活（典範轉移）",
    "重大事件造成的供需不平衡",
    "產業景氣週期與競爭格局",
    "個別公司優劣勢",
]

DIGEST_HEADERS = [
    "處理時間",
    "發布時間",
    "優先通知",
    "命中觀察清單",
    "來源",
    "四大分類",
    "影響分數",
    "核心事件摘要",
    "二階效應推論",
    "可能連動族群",
    "原始標題",
    "連結",
]

WATCHLIST_HEADERS = [
    "類型（自選股/追蹤產業）",
    "代碼/名稱",
    "相關關鍵字或供應鏈別名（逗號分隔）",
    "啟用",
]

# === 執行參數 ===
MAX_ITEMS_PER_FEED = int(os.getenv("MAX_ITEMS_PER_FEED", "12"))
MAX_TOTAL_ITEMS = int(os.getenv("MAX_TOTAL_ITEMS", "45"))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "12"))
LOOKBACK_HOURS = int(os.getenv("LOOKBACK_HOURS", "36"))

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
]

OUTPUT_DIR = Path("output")
LOCAL_DIGEST_CSV = OUTPUT_DIR / "news_digest.csv"
LOCAL_WATCHLIST_CSV = Path("watchlist.csv")
NEWS_SHEET_NAME = "News_Digest"
WATCHLIST_SHEET_NAME = "Watchlist"


def clean_text(raw: str | None) -> str:
    if not raw:
        return ""
    text = re.sub(r"<[^>]*>", " ", str(raw))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def merge_unique_strings(*groups: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for group in groups:
        for item in group or []:
            val = str(item or "").strip()
            if val and val not in seen:
                seen.add(val)
                out.append(val)
    return out


def parse_pub_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        pass
    try:
        iso = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()


def parse_feed_xml(xml_text: str, source_name: str) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    root = ET.fromstring(xml_text)
    root_name = local_tag(root.tag)

    if root_name == "rss":
        items = [el for el in root.iter() if local_tag(el.tag) == "item"]
        for el in items:
            fields: dict[str, str] = {}
            for child in el:
                fields[local_tag(child.tag)] = child.text or ""
            dt = parse_pub_date(fields.get("pubdate"))
            results.append(
                {
                    "source": source_name,
                    "title": clean_text(fields.get("title")),
                    "link": clean_text(fields.get("link")),
                    "description": clean_text(fields.get("description"))[:400],
                    "pub_dt": dt,
                    "pub_date_str": dt.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M") if dt else "",
                }
            )
    elif root_name == "feed":
        entries = [el for el in root.iter() if local_tag(el.tag) == "entry"]
        for el in entries:
            title = ""
            link = ""
            summary = ""
            raw_date = ""
            for child in el:
                name = local_tag(child.tag)
                if name == "title":
                    title = child.text or ""
                elif name == "link":
                    href = child.attrib.get("href", "")
                    if href and not link:
                        link = href
                    elif not link and (child.text or "").strip():
                        link = (child.text or "").strip()
                elif name in ("summary", "content") and not summary:
                    summary = child.text or ""
                elif name in ("published", "updated") and not raw_date:
                    raw_date = child.text or ""
            dt = parse_pub_date(raw_date)
            results.append(
                {
                    "source": source_name,
                    "title": clean_text(title),
                    "link": clean_text(link),
                    "description": clean_text(summary)[:400],
                    "pub_dt": dt,
                    "pub_date_str": dt.astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M") if dt else "",
                }
            )
    return results


def fetch_all_feeds(existing_urls: set[str]) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=LOOKBACK_HOURS)
    seen_in_run: set[str] = set()
    candidates: list[dict[str, Any]] = []
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TrendDigestPy/1.0)"}

    for feed in RSS_FEEDS:
        name = feed["name"]
        url = feed["url"]
        try:
            resp = requests.get(url, headers=headers, timeout=20)
            if resp.status_code != 200:
                logger.warning("略過 %s，HTTP %s", name, resp.status_code)
                continue
            parsed = parse_feed_xml(resp.text, name)
            added_for_feed = 0
            for entry in parsed:
                if added_for_feed >= MAX_ITEMS_PER_FEED:
                    break
                link = entry["link"]
                if not link or link in existing_urls or link in seen_in_run:
                    continue
                if entry["pub_dt"] and entry["pub_dt"] < cutoff:
                    continue
                seen_in_run.add(link)
                candidates.append(entry)
                added_for_feed += 1
                if len(candidates) >= MAX_TOTAL_ITEMS:
                    return candidates
        except Exception as exc:
            logger.warning("抓取 %s 發生錯誤：%s", name, exc)
    return candidates


def connect_google_sheet() -> tuple[Any | None, str]:
    """若有設定 Service Account JSON 與試算表 ID，連線至 Google Sheets。"""
    sheet_id = os.getenv("GOOGLE_SHEET_ID", "").strip()
    sa_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not sheet_id or not sa_json:
        logger.info("未設定 GOOGLE_SHEET_ID 或 GOOGLE_SERVICE_ACCOUNT_JSON，將使用本地 CSV 儲存與讀取觀察清單。")
        return None, ""

    try:
        import gspread
        from google.oauth2.service_account import Credentials

        creds_info = json.loads(sa_json)
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_info(creds_info, scopes=scopes)
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(sheet_id)
        return spreadsheet, f"https://docs.google.com/spreadsheets/d/{sheet_id}"
    except Exception as exc:
        logger.error("連線 Google Sheets 失敗，將降級改用本地 CSV：%s", exc)
        return None, ""


def parse_watchlist_rows(rows: list[list[str]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows:
        if len(row) < 2:
            continue
        w_type = str(row[0] or "").strip() or "觀察項目"
        name = str(row[1] or "").strip()
        raw_kw = str(row[2] if len(row) > 2 else "").strip()
        enabled_raw = str(row[3] if len(row) > 3 else "TRUE").strip().upper()
        enabled = enabled_raw in ("TRUE", "1", "YES", "Y", "是")
        if not name or not enabled:
            continue
        keywords = [s.strip() for s in re.split(r"[,，、;；]", raw_kw) if s.strip()]
        name_tokens = [t for t in name.split() if len(t) >= 2]
        result.append(
            {
                "type": w_type,
                "name": name,
                "keywords": keywords,
                "match_terms": merge_unique_strings(name_tokens, keywords),
            }
        )
    return result


def load_watchlist(spreadsheet: Any | None) -> list[dict[str, Any]]:
    # 優先從 Google Sheets Watchlist 分頁讀取
    if spreadsheet is not None:
        try:
            worksheets = {ws.title: ws for ws in spreadsheet.worksheets()}
            if WATCHLIST_SHEET_NAME not in worksheets:
                ws = spreadsheet.add_worksheet(title=WATCHLIST_SHEET_NAME, rows=100, cols=4)
                ws.append_row(WATCHLIST_HEADERS)
                ws.append_rows(DEFAULT_WATCHLIST_ROWS)
                rows = DEFAULT_WATCHLIST_ROWS
            else:
                ws = worksheets[WATCHLIST_SHEET_NAME]
                all_vals = ws.get_all_values()
                rows = all_vals[1:] if len(all_vals) > 1 else []
            parsed = parse_watchlist_rows(rows)
            if parsed:
                return parsed
        except Exception as exc:
            logger.warning("讀取 Google Sheets Watchlist 失敗，改讀本地檔案：%s", exc)

    # 備援：從本地 watchlist.csv 讀取
    if LOCAL_WATCHLIST_CSV.exists():
        with LOCAL_WATCHLIST_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            all_rows = list(reader)
            rows = all_rows[1:] if len(all_rows) > 1 else []
            parsed = parse_watchlist_rows(rows)
            if parsed:
                return parsed

    return parse_watchlist_rows(DEFAULT_WATCHLIST_ROWS)


def load_existing_urls(spreadsheet: Any | None) -> set[str]:
    urls: set[str] = set()

    # 從本地 CSV 載入
    if LOCAL_DIGEST_CSV.exists():
        with LOCAL_DIGEST_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                link = (row.get("連結") or "").strip()
                if link:
                    urls.add(link)

    # 從 Google Sheets 載入
    if spreadsheet is not None:
        try:
            worksheets = {ws.title: ws for ws in spreadsheet.worksheets()}
            if NEWS_SHEET_NAME in worksheets:
                ws = worksheets[NEWS_SHEET_NAME]
                values = ws.get_all_values()
                if len(values) > 1:
                    header = values[0]
                    link_idx = header.index("連結") if "連結" in header else len(DIGEST_HEADERS) - 1
                    for row in values[1:]:
                        if link_idx < len(row) and row[link_idx].strip():
                            urls.add(row[link_idx].strip())
        except Exception as exc:
            logger.warning("讀取 Google Sheets 既有連結失敗：%s", exc)

    return urls


def match_watchlist_locally(item: dict[str, Any], watchlist: list[dict[str, Any]]) -> list[str]:
    if not watchlist:
        return []
    haystack = " ".join(
        [
            item.get("title", ""),
            item.get("description", ""),
            item.get("summary", ""),
            item.get("second_order", ""),
            " ".join(item.get("sectors", [])),
        ]
    ).lower()

    hits: list[str] = []
    for w in watchlist:
        for term in w["match_terms"]:
            if len(term) >= 2 and term.lower() in haystack:
                hits.append(w["name"])
                break
    return hits


def call_gemini_model(
    batch: list[dict[str, Any]],
    watchlist: list[dict[str, Any]],
    api_key: str,
    model: str,
) -> list[dict[str, Any]]:
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    news_payload = [
        {
            "id": idx,
            "source": item["source"],
            "title": item["title"],
            "summary": item["description"],
        }
        for idx, item in enumerate(batch)
    ]

    if watchlist:
        watchlist_text = "\n".join(
            f"- [{w['type']}] {w['name']}（別名/關鍵字：{'、'.join(w['keywords']) or '無'}）"
            for w in watchlist
        )
    else:
        watchlist_text = "（目前未設定觀察清單）"

    system_prompt = "\n".join(
        [
            "你是一位專注於「事件型與趨勢性交易」的台美股資深產業分析師。",
            "請閱讀輸入的新聞陣列，逐則判斷是否值得長期趨勢投資者關注，並嚴格回傳 JSON 陣列。",
            "",
            "【投資人的觀察清單（自選股與追蹤產業）】",
            watchlist_text,
            "",
            "【1. 價值過濾規則】",
            "若屬於：單純盤後漲跌評論、大盤點位預測、分析師目標價微調、無實質技術或訂單數據的公關稿、一般消費娛樂新聞、或無產業外溢影響的瑣事，請將 keep 設為 false。",
            "只有會影響未來 3 個月～3 年供需、技術典範、資本支出、法規/資安風險或企業護城河的事件，才將 keep 設為 true。",
            "（例外：若新聞直接或透過供應鏈/二階效應明顯連動到上述觀察清單中的項目，請將 keep 設為 true。）",
            "",
            "【2. 四大分類（category 欄位只選以下四者之一）】",
            "- 影響人類生活（典範轉移）",
            "- 重大事件造成的供需不平衡",
            "- 產業景氣週期與競爭格局",
            "- 個別公司優劣勢",
            "",
            "【3. 二階效應與觀察清單連動推論（最重要）】",
            "即使標題不是財經新聞（例如 AI 實驗室警示密碼學安全風險、能源政策改變、新技術突破），請強制推演：",
            "若此事件成真，哪個「原本沒被標題點名」的產業、基礎設施或防禦性需求會被迫增加支出？",
            "同時比對「投資人的觀察清單」：若有直接或明確間接連動（如上中下游供應鏈、關鍵客戶、競爭對手、替代技術），請將命中的清單項目名稱（完全照抄「代碼/名稱」）填入 watchlistHits 陣列，並將 isPriority 設為 true。",
            "",
            "輸出 JSON 陣列格式（必須與輸入的 id 對應）：",
            '[{"id":0,"keep":true,"category":"...","score":4,"isPriority":true,"watchlistHits":["2330 台積電"],"summary":"1句繁體中文摘要","secondOrder":"1-2句二階效應推論","sectors":["族群A","族群B"]}]',
            "其中 score 為 1～5 的整數，代表趨勢潛力與影響規模（5 為最高）。",
        ]
    )

    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [
            {
                "role": "user",
                "parts": [{"text": "請分析以下新聞：\n" + json.dumps(news_payload, ensure_ascii=False)}],
            }
        ],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }

    resp = requests.post(
        endpoint,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json=payload,
        timeout=90,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {resp.text[:250]}")

    data = resp.json()
    raw_text = (
        data.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "[]")
    )
    parsed_array = json.loads(raw_text)

    mapped: list[dict[str, Any]] = []
    for r in parsed_array:
        idx = r.get("id")
        if not isinstance(idx, int) or idx < 0 or idx >= len(batch):
            continue
        src = batch[idx]
        mapped.append(
            {
                **src,
                "keep": bool(r.get("keep")),
                "is_priority": bool(r.get("isPriority")),
                "watchlist_hits": [str(x) for x in (r.get("watchlistHits") or [])],
                "category": str(r.get("category") or "未分類"),
                "score": int(r.get("score") or 0),
                "summary": str(r.get("summary") or src["title"]),
                "second_order": str(r.get("secondOrder") or ""),
                "sectors": [str(x) for x in (r.get("sectors") or [])],
            }
        )
    return mapped


def classify_batch_with_fallback(
    batch: list[dict[str, Any]],
    watchlist: list[dict[str, Any]],
    api_key: str,
    model_queue: list[str],
) -> list[dict[str, Any]]:
    last_err: Exception | None = None
    for model in model_queue:
        try:
            logger.info("嘗試使用模型：%s（%d 則）", model, len(batch))
            return call_gemini_model(batch, watchlist, api_key, model)
        except Exception as exc:
            last_err = exc
            logger.warning("模型 %s 失敗，切換備援：%s", model, exc)
            time.sleep(2)
    raise last_err or RuntimeError("所有 Gemini 備援模型均失敗")


def append_to_local_csv(rows: list[list[Any]]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    file_exists = LOCAL_DIGEST_CSV.exists()
    with LOCAL_DIGEST_CSV.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(DIGEST_HEADERS)
        writer.writerows(rows)
    logger.info("已寫入 %d 筆至本地 %s", len(rows), LOCAL_DIGEST_CSV)


def append_to_google_sheet(spreadsheet: Any | None, rows: list[list[Any]]) -> None:
    if spreadsheet is None or not rows:
        return
    try:
        worksheets = {ws.title: ws for ws in spreadsheet.worksheets()}
        if NEWS_SHEET_NAME not in worksheets:
            ws = spreadsheet.add_worksheet(title=NEWS_SHEET_NAME, rows=500, cols=len(DIGEST_HEADERS))
            ws.append_row(DIGEST_HEADERS)
        else:
            ws = worksheets[NEWS_SHEET_NAME]
            if not ws.get_all_values():
                ws.append_row(DIGEST_HEADERS)
        ws.append_rows(rows, value_input_option="USER_ENTERED")
        logger.info("已寫入 %d 筆至 Google Sheets (%s)", len(rows), NEWS_SHEET_NAME)
    except Exception as exc:
        logger.error("寫入 Google Sheets 失敗：%s", exc)


def render_news_card_html(item: dict[str, Any], is_priority_style: bool) -> str:
    stars = "★" * min(5, max(1, item["score"]))
    border = "#f28b82" if is_priority_style else "#dadce0"
    bg = "#fef7f6" if is_priority_style else "#ffffff"
    hits_html = ""
    if item["watchlist_hits"]:
        hits_str = html.escape("、".join(item["watchlist_hits"]))
        hits_html = f'<div style="font-size:12px;color:#b31412;font-weight:600;margin-top:2px;">命中清單：{hits_str}</div>'
    sectors_html = ""
    if item["sectors"]:
        sec_str = html.escape("、".join(item["sectors"]))
        sectors_html = f'<div style="font-size:13px;color:#137333;margin-top:4px;"><b>連動族群：</b>{sec_str}</div>'

    return (
        f'<div style="border:1px solid {border};background:{bg};border-radius:8px;padding:12px 14px;margin-bottom:10px;">'
        f'<div style="font-size:12px;color:#5f6368;">{stars}（{item["score"]}/5）｜{html.escape(item["category"])}｜{html.escape(item["source"])}</div>'
        f"{hits_html}"
        f'<div style="font-weight:600;font-size:15px;margin:4px 0;"><a href="{html.escape(item["link"])}" style="color:#1967d2;text-decoration:none;">{html.escape(item["summary"])}</a></div>'
        f'<div style="font-size:13px;color:#3c4043;"><b>二階效應：</b>{html.escape(item["second_order"])}</div>'
        f"{sectors_html}"
        f"</div>"
    )


def send_gmail_digest(
    items: list[dict[str, Any]],
    total_scanned: int,
    priority_count: int,
    now_str: str,
    sheet_url: str,
) -> None:
    gmail_user = os.getenv("GMAIL_USER", "").strip()
    gmail_app_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    recipient = os.getenv("RECIPIENT_EMAIL", "").strip() or gmail_user

    if not gmail_user or not gmail_app_password:
        logger.info("未設定 GMAIL_USER 或 GMAIL_APP_PASSWORD，略過 Gmail 寄信。")
        return

    date_str = now_str[:10]
    prefix = f"[優先{priority_count}則] " if priority_count > 0 else ""
    subject = f"{prefix}[趨勢投資早報] {date_str} 精選 {len(items)} 則訊號"

    link_html = f' <a href="{html.escape(sheet_url)}">開啟 Google 試算表</a>' if sheet_url else ""
    parts = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'Noto Sans TC\',sans-serif;color:#202124;max-width:720px;line-height:1.6;">',
        f'<h2 style="margin-bottom:4px;">趨勢投資早報（{date_str}）</h2>',
        f'<p style="color:#5f6368;margin-top:0;">本日掃描 {total_scanned} 則新文章，篩選出 <b>{len(items)}</b> 則訊號（含 <b style="color:#c5221f;">{priority_count}</b> 則觀察清單優先通知）。{link_html}</p>',
    ]

    if not items:
        parts.append("<p>今日 RSS 來源中沒有符合趨勢門檻的新事件。</p>")
    else:
        priority_items = [i for i in items if i["is_priority"]]
        if priority_items:
            parts.append(
                f'<h3 style="border-left:4px solid #d93025;padding-left:10px;color:#b31412;margin-top:20px;">🚨 優先通知｜命中觀察清單（{len(priority_items)}）</h3>'
            )
            for item in priority_items:
                parts.append(render_news_card_html(item, True))

        other_items = [i for i in items if not i["is_priority"]]
        for cat in CATEGORIES:
            group = [i for i in other_items if i["category"] == cat]
            if not group:
                continue
            parts.append(
                f'<h3 style="border-left:4px solid #1a73e8;padding-left:10px;margin-top:22px;">{html.escape(cat)}（{len(group)}）</h3>'
            )
            for item in group:
                parts.append(render_news_card_html(item, False))

    parts.append("</div>")
    html_body = "\n".join(parts)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = gmail_user
    msg["To"] = recipient
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
            server.login(gmail_user, gmail_app_password)
            server.sendmail(gmail_user, [recipient], msg.as_string())
        logger.info("已寄送 Gmail 摘要信至 %s", recipient)
    except Exception as exc:
        logger.error("寄送 Gmail 失敗：%s", exc)


def short_category(cat: str) -> str:
    if "影響人類" in cat:
        return "典範轉移"
    if "供需" in cat:
        return "供需失衡"
    if "週期" in cat:
        return "景氣週期"
    if "公司" in cat:
        return "公司優勢"
    return cat


def send_line_digest(
    items: list[dict[str, Any]],
    priority_count: int,
    now_str: str,
    sheet_url: str,
) -> None:
    token = os.getenv("LINE_CHANNEL_TOKEN", "").strip()
    user_id = os.getenv("LINE_USER_ID", "").strip()
    if not token or not user_id:
        logger.info("未設定 LINE_CHANNEL_TOKEN 或 LINE_USER_ID，略過 LINE 推播。")
        return

    top_items = items[:8]
    lines = [f"【趨勢投資早報 {now_str[:10]}】"]

    if not top_items:
        lines.append("今日無符合趨勢門檻的新事件。")
    else:
        if priority_count > 0:
            lines.append(f"🚨 命中觀察清單 {priority_count} 則（共 {len(items)} 則訊號）")
        else:
            lines.append(f"共篩選出 {len(items)} 則，重點如下：")

        for item in top_items:
            lines.append("")
            prefix = "🚨優先｜" if item["is_priority"] else ""
            lines.append(f"[{prefix}{item['score']}分｜{short_category(item['category'])}]")
            if item["watchlist_hits"]:
                lines.append(f"命中：{'、'.join(item['watchlist_hits'])}")
            lines.append(item["summary"])
            if item["sectors"]:
                lines.append(f"連動：{'、'.join(item['sectors'])}")
            lines.append(item["link"])

    if sheet_url:
        lines.append("")
        lines.append(f"完整報表：{sheet_url}")

    message_text = "\n".join(lines)[:4900]
    resp = requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"to": user_id, "messages": [{"type": "text", "text": message_text}]},
        timeout=30,
    )
    if resp.status_code != 200:
        logger.error("LINE 推播失敗 HTTP %s: %s", resp.status_code, resp.text)
    else:
        logger.info("已成功發送 LINE 推播。")


def main() -> None:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("錯誤：請在 GitHub Secrets 設定 GEMINI_API_KEY")

    model_queue = merge_unique_strings([DEFAULT_MODEL], FALLBACK_MODELS)
    spreadsheet, sheet_url = connect_google_sheet()

    watchlist = load_watchlist(spreadsheet)
    logger.info("已載入啟用中的觀察清單：%d 筆", len(watchlist))

    existing_urls = load_existing_urls(spreadsheet)
    candidates = fetch_all_feeds(existing_urls)
    logger.info("抓取到未處理的新候選新聞：%d 則", len(candidates))

    if not candidates:
        logger.info("今日無新增候選新聞，結束執行。")
        return

    kept_results: list[dict[str, Any]] = []
    succeeded_batches = 0

    for i in range(0, len(candidates), BATCH_SIZE):
        batch = candidates[i : i + BATCH_SIZE]
        try:
            analyzed = classify_batch_with_fallback(batch, watchlist, api_key, model_queue)
            succeeded_batches += 1
            for item in analyzed:
                local_hits = match_watchlist_locally(item, watchlist)
                merged_hits = merge_unique_strings(item["watchlist_hits"], local_hits)
                item["watchlist_hits"] = merged_hits
                item["is_priority"] = bool(item["is_priority"]) or len(merged_hits) > 0
                if item["keep"] or item["is_priority"]:
                    kept_results.append(item)
        except Exception as exc:
            logger.error("批次 %d~%d 所有模型皆失敗：%s", i, i + len(batch), exc)

        if i + BATCH_SIZE < len(candidates):
            time.sleep(2)

    if succeeded_batches == 0:
        raise RuntimeError("今日所有 Gemini 備援模型皆無法回應（503/429/逾時）。")

    kept_results.sort(key=lambda x: (not x["is_priority"], -x["score"]))
    priority_count = sum(1 for x in kept_results if x["is_priority"])
    logger.info("篩選保留的高價值新聞：%d 則（其中優先通知 %d 則）", len(kept_results), priority_count)

    now_str = datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M")
    rows = [
        [
            now_str,
            item["pub_date_str"],
            "🚨 優先" if item["is_priority"] else "",
            "、".join(item["watchlist_hits"]),
            item["source"],
            item["category"],
            item["score"],
            item["summary"],
            item["second_order"],
            "、".join(item["sectors"]),
            item["title"],
            item["link"],
        ]
        for item in kept_results
    ]

    if rows:
        append_to_local_csv(rows)
        append_to_google_sheet(spreadsheet, rows)

    send_gmail_digest(kept_results, len(candidates), priority_count, now_str, sheet_url)
    send_line_digest(kept_results, priority_count, now_str, sheet_url)


if __name__ == "__main__":
    main()