#!/usr/bin/env python3
"""
台灣事件型／趨勢型投資 — GitHub Actions + Python 自動化雙引擎早報

每日台灣時間 08:00 自動執行兩大模組，並整合為「單一則 LINE 訊息」推播（節省推播額度，內建 5,000 字防截斷保護）：
- PART 1（前）：🔥 48 小時熱門 Top 5 財經事件（整合 Google News 財經/科技頭條 + Hacker News 熱門討論 + PTT Stock 爆文，經 Gemini 跨源聚類排序）
- PART 2（後）：📊 趨勢投資早報（精選 RSS 四大分類過濾 + 二階效應推論 + 自選股/產業觀察清單優先通知）

同時支援：
- 本地 output/news_digest.csv 自動去重存檔（免接 Google Sheets 即可獨立運作）
- 選填：同步讀寫 Google Sheets（Watchlist 與 News_Digest 分頁）
- 選填：寄送整合版 HTML 摘要至 Gmail（熱門 Top 5 在前、趨勢早報在後）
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

# === 模組 A：趨勢投資早報 RSS 來源清單（可自由增減） ===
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
    {
        "name": "Google News EN (生技醫療/機器人/物理AI/自駕車)",
        "url": "https://news.google.com/rss/search?q=(biotech+OR+FDA+OR+medtech+OR+robotics+OR+%22physical+AI%22+OR+humanoid+OR+robotaxi+OR+%22autonomous+driving%22)+when:1d&hl=en-US&gl=US&ceid=US:en",
    },
    {
        "name": "Google News TW (生技醫療/機器人/物理AI/自駕車)",
        "url": "https://news.google.com/rss/search?q=(生技+OR+新藥+OR+AI醫療+OR+機器人+OR+人形機器人+OR+物理AI+OR+自駕車+OR+自動駕駛)+when:1d&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    },
    # === 新增：台灣前三大免費主流財經媒體 RSS（已實測可連線） ===
    {
        "name": "經濟日報 UDN (台股/產業)",
        "url": "https://money.udn.com/rssfeed/news/1001/5591/5612?ch=money",
    },
    {
        "name": "鉅亨網 cnyes (台股新聞)",
        "url": "https://news.cnyes.com/rss/v1/news/category/tw_stock",
    },
    {
        "name": "中央社 CNA (產經證券)",
        "url": "https://feeds.feedburner.com/rsscna/finance",
    },
    # === 新增：美國前三大免費主流財經媒體 RSS（已實測可連線） ===
    {
        "name": "CNBC Finance",
        "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
    },
    {
        "name": "Investing.com News",
        "url": "https://www.investing.com/rss/news.rss",
    },
    {
        "name": "Seeking Alpha Market Currents",
        "url": "https://seekingalpha.com/market_currents.xml",
    },
    # === 新增：工商時報、WSJ（2026-12-30 於 GitHub Actions 實測 HTTP 200） ===
    {
        # 工商時報官網沒有公開 RSS，且擋程式連線（Cloudflare 驗證頁），改用 Google News 只搜 ctee.com.tw
        "name": "工商時報 CTEE (Google News)",
        "url": "https://news.google.com/rss/search?q=site:ctee.com.tw+when:1d&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    },
    {
        "name": "WSJ Markets",
        "url": "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
    },
    {
        "name": "WSJ Technology",
        "url": "https://feeds.content.dowjones.io/public/rss/RSSWSJD",
    },
]

# === 模組 B：48 小時熱門財經事件頭條 RSS（搭配 Hacker News API 與 PTT 股板） ===
HOT_TOPIC_FEEDS = [
    {
        "name": "Google News TW 財經頭條",
        "url": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    },
    {
        "name": "Google News US Business",
        "url": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
    },
    {
        "name": "Google News US Technology",
        "url": "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en",
    },
    {
        "name": "Google News 全球總經/關稅/政策",
        "url": "https://news.google.com/rss/search?q=(tariff+OR+Fed+OR+inflation+OR+semiconductor+OR+AI+OR+cybersecurity+OR+oil+OR+treasury)+when:2d&hl=en-US&gl=US&ceid=US:en",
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
    ["追蹤產業", "生技與醫療", "生技, 醫療, 新藥, FDA, 臨床試驗, AI醫療, biotech, healthcare, medtech, pharma", "TRUE"],
    ["追蹤產業", "機器人與物理 AI", "機器人, 人形機器人, 物理AI, Physical AI, robotics, humanoid, Optimus, Figure", "TRUE"],
    ["追蹤產業", "自駕車與無人載具", "自駕車, 自動駕駛, Robotaxi, FSD, Waymo, autonomous driving, LiDAR", "TRUE"],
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
LOOKBACK_HOURS = int(os.getenv("LOOKBACK_HOURS", "24"))
HOT_LOOKBACK_HOURS = int(os.getenv("HOT_LOOKBACK_HOURS", "48"))

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
FALLBACK_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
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


def normalize_watchlist_hit(raw: str | None) -> str:
    """移除模型偶爾誤加的「[自選股]」「追蹤產業：」等前綴，避免 CSV 標籤分裂。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"^[\[【\(]?(?:自選股|追蹤產業|觀察項目)[\]】\)]?[:：\-\s]*", "", text)
    return re.sub(r"\s+", " ", text).strip()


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


# =====================================================================
# 共用 Gemini JSON 呼叫（含 503/429 多模型自動備援）
# =====================================================================
def call_gemini_json_with_fallback(
    system_prompt: str,
    user_text: str,
    api_key: str,
    model_queue: list[str],
) -> Any:
    last_err: Exception | None = None
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }

    for model in model_queue:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            logger.info("呼叫 Gemini 模型：%s", model)
            resp = requests.post(
                endpoint,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=90,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:220]}")
            data = resp.json()
            raw_text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "[]")
            )
            return json.loads(raw_text)
        except Exception as exc:
            last_err = exc
            logger.warning("模型 %s 失敗，切換下一個備援：%s", model, exc)
            time.sleep(2)
    raise last_err or RuntimeError("所有 Gemini 備援模型均失敗")


# =====================================================================
# 模組 B：48 小時熱門 Top 5 財經事件
# =====================================================================
def fetch_hacker_news_48h(limit: int = 20) -> list[dict[str, Any]]:
    """抓取 Hacker News 近 48 小時高熱度科技／財經討論（免費 Algolia API）。"""
    cutoff_ts = int((datetime.now(timezone.utc) - timedelta(hours=HOT_LOOKBACK_HOURS)).timestamp())
    url = "https://hn.algolia.com/api/v1/search"
    params = {
        "tags": "story",
        "numericFilters": f"created_at_i>{cutoff_ts}",
        "hitsPerPage": limit,
    }
    try:
        resp = requests.get(url, params=params, timeout=20)
        if resp.status_code != 200:
            logger.warning("Hacker News API HTTP %s", resp.status_code)
            return []
        hits = resp.json().get("hits", [])
        results: list[dict[str, Any]] = []
        for h in hits:
            title = clean_text(h.get("title"))
            points = int(h.get("points") or 0)
            comments = int(h.get("num_comments") or 0)
            link = h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID', '')}"
            if title and (points >= 80 or comments >= 50):
                results.append(
                    {
                        "source": "Hacker News",
                        "title": title,
                        "heat": f"{points} points / {comments} comments",
                        "link": link,
                    }
                )
        logger.info("Hacker News 48h 高熱度候選：%d 則", len(results))
        return results
    except Exception as exc:
        logger.warning("抓取 Hacker News 失敗：%s", exc)
        return []


def fetch_ptt_stock_hot_48h(max_pages: int = 4, min_push: int = 30) -> list[dict[str, Any]]:
    """抓取 PTT Stock 板近 48 小時高推文／爆文（不需額外套件）。"""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TrendDigestPy/1.0)"}
    cookies = {"over18": "1"}
    url = "https://www.ptt.cc/bbs/Stock/index.html"
    results: list[dict[str, Any]] = []
    seen_links: set[str] = set()

    # 接受近 3 個日曆日（覆蓋 48 小時跨日邊界）
    now_tw = datetime.now(TW_TZ)
    valid_dates = {
        f"{(now_tw - timedelta(days=d)).month}/{(now_tw - timedelta(days=d)).day:02d}"
        for d in range(3)
    }

    block_re = re.compile(r'<div class="r-ent">(.*?)<div class="mark">', re.S)
    push_re = re.compile(r'<div class="nrec"><span[^>]*>([^<]+)</span></div>')
    link_re = re.compile(r'<a href="(/bbs/Stock/[^"]+)">([^<]+)</a>')
    date_re = re.compile(r'<div class="date">\s*([^<]+?)\s*</div>')
    prev_re = re.compile(r'<a class="btn wide" href="(/bbs/Stock/index\d+\.html)">&lsaquo; 上頁</a>')

    for _ in range(max_pages):
        try:
            resp = requests.get(url, headers=headers, cookies=cookies, timeout=15)
            if resp.status_code != 200:
                break
            page_html = resp.text
            for block in block_re.findall(page_html):
                m_link = link_re.search(block)
                if not m_link:
                    continue
                href, raw_title = m_link.group(1), clean_text(m_link.group(2))
                if raw_title.startswith("[公告]") or raw_title.startswith("Re:") or "閒聊" in raw_title:
                    continue

                m_date = date_re.search(block)
                date_str = m_date.group(1).strip() if m_date else ""
                if date_str and date_str not in valid_dates:
                    continue

                m_push = push_re.search(block)
                push_raw = m_push.group(1).strip() if m_push else "0"
                is_boom = push_raw == "爆"
                push_num = 100 if is_boom else (int(push_raw) if push_raw.isdigit() else 0)
                if push_num < min_push:
                    continue

                full_link = f"https://www.ptt.cc{href}"
                if full_link in seen_links:
                    continue
                seen_links.add(full_link)
                results.append(
                    {
                        "source": "PTT Stock",
                        "title": raw_title,
                        "heat": "推文爆" if is_boom else f"{push_num} 推",
                        "link": full_link,
                    }
                )

            m_prev = prev_re.search(page_html)
            if not m_prev:
                break
            url = f"https://www.ptt.cc{m_prev.group(1)}"
        except Exception as exc:
            logger.warning("抓取 PTT Stock 失敗：%s", exc)
            break

    logger.info("PTT Stock 48h 熱門候選：%d 則", len(results))
    return results[:20]


def fetch_hot_media_rss_48h(max_per_feed: int = 12) -> list[dict[str, Any]]:
    """抓取全球與台灣財經/科技頭條 RSS，用於衡量跨媒體報導密度。"""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=HOT_LOOKBACK_HOURS)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TrendDigestPy/1.0)"}
    results: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    for feed in HOT_TOPIC_FEEDS:
        try:
            resp = requests.get(feed["url"], headers=headers, timeout=20)
            if resp.status_code != 200:
                continue
            entries = parse_feed_xml(resp.text, feed["name"])
            count = 0
            for entry in entries:
                if count >= max_per_feed:
                    break
                if entry["pub_dt"] and entry["pub_dt"] < cutoff:
                    continue
                title_key = entry["title"].lower()
                if not title_key or title_key in seen_titles:
                    continue
                seen_titles.add(title_key)
                results.append(
                    {
                        "source": feed["name"],
                        "title": entry["title"],
                        "heat": "主流媒體頭條",
                        "link": entry["link"],
                    }
                )
                count += 1
        except Exception as exc:
            logger.warning("抓取熱門頭條 %s 失敗：%s", feed["name"], exc)

    logger.info("主流財經媒體 48h 頭條候選：%d 則", len(results))
    return results


def build_hot_finance_top5(api_key: str, model_queue: list[str]) -> list[dict[str, Any]]:
    """彙整三大熱度訊號，由 Gemini 聚類去重並選出近 48 小時最受關注 Top 5 財經事件。"""
    candidates = (
        fetch_hot_media_rss_48h(max_per_feed=12)
        + fetch_hacker_news_48h(limit=20)
        + fetch_ptt_stock_hot_48h(max_pages=4, min_push=30)
    )
    if not candidates:
        logger.warning("未抓到任何 48 小時熱門候選新聞。")
        return []

    indexed = [
        {
            "id": idx,
            "source": c["source"],
            "heat": c["heat"],
            "title": c["title"],
        }
        for idx, c in enumerate(candidates[:85])
    ]

    system_prompt = "\n".join(
        [
            "你是一位專注於全球總經、科技外溢與台美股趨勢的資深財經主編。",
            "請從輸入的過去 48 小時多來源新聞與社群熱議清單中，選出「最多人討論、最受全球與台灣市場關注的 Top 5 財經／科技大事件」。",
            "",
            "【嚴格規則】",
            "1. 必須先「事件聚類」：如果多篇媒體標題或社群貼文都在討論同一件事（例如對等關稅、聯準會利率、AI Agent、AI 密碼學危機、特定大廠財報或禁令），請合併成「單一事件」，絕對不要讓 Top 5 出現重複主題。",
            "2. 排序依據：優先挑選跨來源重複出現次數最多、社群討論熱度最高（Hacker News 高分／PTT 爆文）、且對全球金融市場或台美股產業有顯著影響的大事件；剔除純娛樂、瑣碎個股雜訊或無關投資的八卦。",
            "3. 輸出恰好 5 則（若有效事件不足 5 則則輸出實際數量），全數使用繁體中文。",
            "4. repId 請填入最能代表該事件的那筆候選新聞 id，系統會用它自動帶出原文連結。",
            "",
            "輸出 JSON 陣列格式：",
            '[{"rank":1,"topic":"15字內事件主標題","whyHot":"1-2句說明這兩天為何引發高度討論","marketFocus":"1句市場關注焦點與潛在影響","sectors":["受惠或受衝擊族群A","族群B"],"repId":0}]',
        ]
    )

    try:
        parsed = call_gemini_json_with_fallback(
            system_prompt=system_prompt,
            user_text="以下是過去 48 小時的跨來源候選清單：\n" + json.dumps(indexed, ensure_ascii=False),
            api_key=api_key,
            model_queue=model_queue,
        )
    except Exception as exc:
        logger.error("產出 48 小時熱門 Top 5 失敗：%s", exc)
        return []

    top5: list[dict[str, Any]] = []
    if not isinstance(parsed, list):
        return top5

    for i, item in enumerate(parsed[:5], start=1):
        rep_id = item.get("repId")
        link = ""
        if isinstance(rep_id, int) and 0 <= rep_id < len(candidates):
            link = candidates[rep_id]["link"]
        top5.append(
            {
                "rank": int(item.get("rank") or i),
                "topic": str(item.get("topic") or "未命名事件").strip(),
                "why_hot": str(item.get("whyHot") or "").strip(),
                "market_focus": str(item.get("marketFocus") or "").strip(),
                "sectors": [str(s) for s in (item.get("sectors") or [])],
                "link": link,
            }
        )

    logger.info("已產出 48 小時熱門財經 Top %d 事件。", len(top5))
    return top5


# =====================================================================
# 模組 A：趨勢投資早報（RSS 四分類 + 觀察清單優先通知）
# =====================================================================
def fetch_all_feeds(existing_urls: set[str]) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=LOOKBACK_HOURS)
    seen_in_run: set[str] = set()
    candidates: list[dict[str, Any]] = []
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TrendDigestPy/1.0)"}

    # 先把每個來源可用的新聞各自收好，再輪流各取 1 則，讓 MAX_TOTAL_ITEMS 平均分給所有來源；
    # 某家則數不足時，剩下的名額自然由其他家補上。
    per_feed: list[list[dict[str, Any]]] = []
    for feed in RSS_FEEDS:
        name = feed["name"]
        url = feed["url"]
        feed_items: list[dict[str, Any]] = []
        try:
            resp = requests.get(url, headers=headers, timeout=20)
            if resp.status_code != 200:
                logger.warning("略過 %s，HTTP %s", name, resp.status_code)
                continue
            parsed = parse_feed_xml(resp.text, name)
            for entry in parsed:
                if len(feed_items) >= MAX_ITEMS_PER_FEED:
                    break
                link = entry["link"]
                if not link or link in existing_urls or link in seen_in_run:
                    continue
                if entry["pub_dt"] and entry["pub_dt"] < cutoff:
                    continue
                seen_in_run.add(link)
                feed_items.append(entry)
        except Exception as exc:
            logger.warning("抓取 %s 發生錯誤：%s", name, exc)
        if feed_items:
            per_feed.append(feed_items)

    round_idx = 0
    while len(candidates) < MAX_TOTAL_ITEMS:
        took_any = False
        for feed_items in per_feed:
            if round_idx < len(feed_items):
                candidates.append(feed_items[round_idx])
                took_any = True
                if len(candidates) >= MAX_TOTAL_ITEMS:
                    break
        if not took_any:
            break
        round_idx += 1

    counts: dict[str, int] = {}
    for item in candidates:
        counts[item["source"]] = counts.get(item["source"], 0) + 1
    logger.info("各來源入選則數：%s", "、".join(f"{k} {v}" for k, v in counts.items()))
    return candidates


def connect_google_sheet() -> tuple[Any | None, str]:
    """若有設定 Service Account JSON 與試算表 ID，連線至 Google Sheets（選填）。"""
    sheet_id = os.getenv("GOOGLE_SHEET_ID", "").strip()
    sa_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not sheet_id or not sa_json:
        logger.info("未設定 Google Sheets 金鑰，使用純 GitHub CSV 模式運作。")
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
        logger.error("連線 Google Sheets 失敗，降級改用本地 CSV：%s", exc)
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

    if LOCAL_WATCHLIST_CSV.exists():
        with LOCAL_WATCHLIST_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            all_rows = list(csv.reader(f))
            rows = all_rows[1:] if len(all_rows) > 1 else []
            parsed = parse_watchlist_rows(rows)
            if parsed:
                return parsed

    return parse_watchlist_rows(DEFAULT_WATCHLIST_ROWS)


def load_existing_urls(spreadsheet: Any | None) -> set[str]:
    urls: set[str] = set()

    if LOCAL_DIGEST_CSV.exists():
        with LOCAL_DIGEST_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                link = (row.get("連結") or "").strip()
                if link:
                    urls.add(link)

    if spreadsheet is not None:
        try:
            worksheets = {ws.title: ws for ws in spreadsheet.worksheets()}
            if NEWS_SHEET_NAME in worksheets:
                values = worksheets[NEWS_SHEET_NAME].get_all_values()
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


def classify_trend_batch(
    batch: list[dict[str, Any]],
    watchlist: list[dict[str, Any]],
    api_key: str,
    model_queue: list[str],
) -> list[dict[str, Any]]:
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

    parsed_array = call_gemini_json_with_fallback(
        system_prompt=system_prompt,
        user_text="請分析以下新聞：\n" + json.dumps(news_payload, ensure_ascii=False),
        api_key=api_key,
        model_queue=model_queue,
    )

    mapped: list[dict[str, Any]] = []
    if not isinstance(parsed_array, list):
        return mapped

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
                "watchlist_hits": merge_unique_strings(
                    [normalize_watchlist_hit(x) for x in (r.get("watchlistHits") or [])]
                ),
                "category": str(r.get("category") or "未分類"),
                "score": int(r.get("score") or 0),
                "summary": str(r.get("summary") or src["title"]),
                "second_order": str(r.get("secondOrder") or ""),
                "sectors": [str(x) for x in (r.get("sectors") or [])],
            }
        )
    return mapped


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


# =====================================================================
# 輸出層：單則整合 LINE 推播（PART 1 熱門 Top 5 在前、PART 2 趨勢早報在後） & Gmail HTML
# =====================================================================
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


def build_combined_line_text(
    hot_top5: list[dict[str, Any]],
    trend_items: list[dict[str, Any]],
    priority_count: int,
    now_str: str,
    sheet_url: str,
    max_chars: int = 4900,
) -> str:
    """
    將「PART 1 48小時熱門 Top 5」與「PART 2 趨勢投資早報」合併為單一則 LINE 文字訊息，
    使用明確分隔線與區塊標題，並動態控制字數在 5,000 字上限內，確保不截斷網址或句子。
    """
    date_str = now_str[:10]
    divider = "━━━━━━━━━━━━━━━━━━"

    # === 頂部總標題 + PART 1：48 小時熱門 Top 5 ===
    lines: list[str] = [
        f"📅 每日投資早報｜{date_str}",
        "",
        divider,
        "🔥 PART 1｜48小時熱門 Top 5 財經事件",
        divider,
    ]

    if not hot_top5:
        lines.append("今日暫無彙整出 48 小時熱門事件。")
    else:
        for idx, item in enumerate(hot_top5, start=1):
            lines.append("")
            lines.append(f"{idx}. {item['topic']}")
            if item["why_hot"]:
                lines.append(f"• 熱議：{item['why_hot']}")
            if item["market_focus"]:
                lines.append(f"• 焦點：{item['market_focus']}")
            if item["sectors"]:
                lines.append(f"• 連動：{'、'.join(item['sectors'])}")
            # PART 1 不附新聞連結，讓畫面乾淨（連結仍保留在 Gmail 與 CSV）

    # === PART 2：趨勢投資早報 ===
    lines.extend(
        [
            "",
            divider,
            "📊 PART 2｜趨勢投資早報（四大分類）",
            divider,
        ]
    )

    footer_lines: list[str] = []
    if sheet_url:
        footer_lines.append(f"📎 完整試算表：{sheet_url}")

    if not trend_items:
        lines.append("今日 RSS 來源中無新增符合趨勢門檻的訊號。")
        if footer_lines:
            lines.append("")
            lines.extend(footer_lines)
        return "\n".join(lines)[:max_chars]

    # PART 2 只列分數達門檻（5 分以上）的訊號，其餘請見 CSV
    min_score = 5
    shown_items = [x for x in trend_items if x["score"] >= min_score]

    if priority_count > 0:
        lines.append(f"🚨 命中觀察清單 {priority_count} 則（共 {len(trend_items)} 則訊號），以下只列 {min_score} 分以上")
    else:
        lines.append(f"共篩選出 {len(trend_items)} 則趨勢訊號，以下只列 {min_score} 分以上")
    if not shown_items:
        lines.append("")
        lines.append(f"今日無 {min_score} 分以上的訊號。")

    # 預留底部提示與試算表連結的字元空間
    reserve_len = 80 + sum(len(x) + 1 for x in footer_lines)
    base_text = "\n".join(lines)
    shown_count = 0

    for item in shown_items[:8]:
        block_lines = [""]
        prefix = "🚨優先｜" if item["is_priority"] else ""
        block_lines.append(f"[{prefix}{item['score']}分｜{short_category(item['category'])}]")
        if item["watchlist_hits"]:
            block_lines.append(f"• 命中：{'、'.join(item['watchlist_hits'])}")
        block_lines.append(f"• {item['summary']}")
        if item["sectors"]:
            block_lines.append(f"• 連動：{'、'.join(item['sectors'])}")
        if item["link"]:
            block_lines.append(item["link"])

        block_text = "\n".join(block_lines)
        if len(base_text) + 1 + len(block_text) + reserve_len > max_chars:
            break
        base_text += "\n" + block_text
        shown_count += 1

    remaining = len(trend_items) - shown_count
    if remaining > 0:
        base_text += f"\n\n⋯ 其餘 {remaining} 則請見 Repo 的 output/news_digest.csv"

    if footer_lines:
        base_text += "\n\n" + "\n".join(footer_lines)

    return base_text[:max_chars]


def send_line_single_digest(
    hot_top5: list[dict[str, Any]],
    trend_items: list[dict[str, Any]],
    priority_count: int,
    now_str: str,
    sheet_url: str,
) -> None:
    """
    透過 LINE Messaging API 單次 Push 發送「1 則」整合文字訊息（極省額度）：
    - 上半部：🔥 PART 1｜48小時熱門 Top 5 財經事件
    - 下半部：📊 PART 2｜趨勢投資早報（四大分類）
    """
    token = os.getenv("LINE_CHANNEL_TOKEN", "").strip()
    user_id = os.getenv("LINE_USER_ID", "").strip()
    if not token or not user_id:
        logger.info("未設定 LINE_CHANNEL_TOKEN 或 LINE_USER_ID，略過 LINE 推播。")
        return

    combined_text = build_combined_line_text(
        hot_top5=hot_top5,
        trend_items=trend_items,
        priority_count=priority_count,
        now_str=now_str,
        sheet_url=sheet_url,
    )

    resp = requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={
            "to": user_id,
            "messages": [{"type": "text", "text": combined_text}],
        },
        timeout=30,
    )
    if resp.status_code != 200:
        logger.error("LINE 推播失敗 HTTP %s: %s", resp.status_code, resp.text)
    else:
        logger.info("已成功發送單則整合 LINE 推播（字數：%d）。", len(combined_text))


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
    hot_top5: list[dict[str, Any]],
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
    subject = f"{prefix}[熱門Top5 + 趨勢早報] {date_str}（精選 {len(items)} 則趨勢訊號）"

    link_html = f' <a href="{html.escape(sheet_url)}">開啟 Google 試算表</a>' if sheet_url else ""
    parts = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'Noto Sans TC\',sans-serif;color:#202124;max-width:720px;line-height:1.6;">',
        f'<h2 style="margin-bottom:4px;">每日財經雙早報（{date_str}）</h2>',
        f'<p style="color:#5f6368;margin-top:0;">上半部為過去 48 小時最受關注 Top 5 財經事件；下半部掃描 {total_scanned} 則新聞，篩選出 <b>{len(items)}</b> 則趨勢訊號（含 <b style="color:#c5221f;">{priority_count}</b> 則優先通知）。{link_html}</p>',
    ]

    # 上半部：🔥 48 小時熱門 Top 5 財經事件
    parts.append('<h3 style="border-left:4px solid #e37400;padding-left:10px;color:#b06000;margin-top:20px;">🔥 48 小時熱門 Top 5 財經事件</h3>')
    if not hot_top5:
        parts.append("<p>今日暫無彙整出 48 小時熱門事件。</p>")
    else:
        for idx, h_item in enumerate(hot_top5, start=1):
            title_html = (
                f'<a href="{html.escape(h_item["link"])}" style="color:#b06000;text-decoration:none;">{idx}. {html.escape(h_item["topic"])}</a>'
                if h_item["link"]
                else f'{idx}. {html.escape(h_item["topic"])}'
            )
            sec_html = (
                f'<div style="font-size:13px;color:#137333;margin-top:4px;"><b>連動族群：</b>{html.escape("、".join(h_item["sectors"]))}</div>'
                if h_item["sectors"]
                else ""
            )
            parts.append(
                '<div style="border:1px solid #fbbc04;background:#fef9e7;border-radius:8px;padding:12px 14px;margin-bottom:10px;">'
                f'<div style="font-weight:700;font-size:15px;margin-bottom:4px;">{title_html}</div>'
                f'<div style="font-size:13px;color:#3c4043;"><b>熱議原因：</b>{html.escape(h_item["why_hot"])}</div>'
                f'<div style="font-size:13px;color:#3c4043;"><b>市場焦點：</b>{html.escape(h_item["market_focus"])}</div>'
                f"{sec_html}"
                "</div>"
            )

    # 下半部：📊 趨勢投資早報
    parts.append('<h3 style="margin-top:28px;border-bottom:2px solid #e8eaed;padding-bottom:6px;">📊 趨勢投資早報（四大分類與觀察清單）</h3>')
    if not items:
        parts.append("<p>今日 RSS 來源中沒有新增符合趨勢門檻的事件。</p>")
    else:
        priority_items = [i for i in items if i["is_priority"]]
        if priority_items:
            parts.append(
                f'<h4 style="border-left:4px solid #d93025;padding-left:10px;color:#b31412;margin-top:16px;">🚨 優先通知｜命中觀察清單（{len(priority_items)}）</h4>'
            )
            for item in priority_items:
                parts.append(render_news_card_html(item, True))

        other_items = [i for i in items if not i["is_priority"]]
        for cat in CATEGORIES:
            group = [i for i in other_items if i["category"] == cat]
            if not group:
                continue
            parts.append(
                f'<h4 style="border-left:4px solid #1a73e8;padding-left:10px;margin-top:18px;">{html.escape(cat)}（{len(group)}）</h4>'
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
        logger.info("已寄送 Gmail 整合摘要信至 %s", recipient)
    except Exception as exc:
        logger.error("寄送 Gmail 失敗：%s", exc)


def main() -> None:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("錯誤：請在 GitHub Secrets 設定 GEMINI_API_KEY")

    model_queue = merge_unique_strings([DEFAULT_MODEL], FALLBACK_MODELS)
    now_str = datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M")

    # 1. 先產出：🔥 48 小時熱門 Top 5 財經事件
    hot_top5 = build_hot_finance_top5(api_key, model_queue)

    # 2. 再產出：📊 趨勢投資早報（四大分類 + 觀察清單優先通知）
    spreadsheet, sheet_url = connect_google_sheet()
    watchlist = load_watchlist(spreadsheet)
    logger.info("已載入啟用中的觀察清單：%d 筆", len(watchlist))

    existing_urls = load_existing_urls(spreadsheet)
    candidates = fetch_all_feeds(existing_urls)
    logger.info("抓取到未處理的趨勢候選新聞：%d 則", len(candidates))

    kept_results: list[dict[str, Any]] = []
    if candidates:
        succeeded_batches = 0
        for i in range(0, len(candidates), BATCH_SIZE):
            batch = candidates[i : i + BATCH_SIZE]
            try:
                analyzed = classify_trend_batch(batch, watchlist, api_key, model_queue)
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

        if succeeded_batches == 0 and not hot_top5:
            raise RuntimeError("今日所有 Gemini 備援模型皆無法回應（503/429/逾時）。")

    kept_results.sort(key=lambda x: (not x["is_priority"], -x["score"]))
    priority_count = sum(1 for x in kept_results if x["is_priority"])
    logger.info("篩選保留的高價值趨勢新聞：%d 則（其中優先通知 %d 則）", len(kept_results), priority_count)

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

    # 3. 發送整合早報：熱門 Top 5 在前、趨勢早報在後
    send_gmail_digest(hot_top5, kept_results, len(candidates), priority_count, now_str, sheet_url)
    send_line_single_digest(hot_top5, kept_results, priority_count, now_str, sheet_url)


if __name__ == "__main__":
    main()