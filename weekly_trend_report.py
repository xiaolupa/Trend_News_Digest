#!/usr/bin/env python3
"""
每週投資趨勢精華週報產生器（每週日台灣時間 17:00 自動執行）

功能：
1. 唯讀讀取 output/news_digest.csv，篩選過去 7 天內的高分趨勢新聞。
2. 依「影響分數（高→低）→ 優先通知（🚨 優先）→ 發布時間（新→舊）」排序，
   並進行同主題去重，確保同一個事件主題最多只佔 Top 5 中的 1 席。
3. 產出 3 頁以內、10 分鐘內可讀完的 Markdown 週報（含標題、新聞簡介、可能影響、二階傳導），
   存檔至 output/weekly/weekly_report_YYYY-MM-DD.md。
4. 同步寄送至 Gmail（不推播 LINE）；若未設定 Gmail 密碼或寄信失敗，
   仍確保 Markdown 週報已存檔，並清楚回報未寄出原因而不當機。
"""

from __future__ import annotations

import csv
import html
import logging
import os
import re
import smtplib
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

TW_TZ = timezone(timedelta(hours=8))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("weekly_trend_report")

INPUT_CSV = Path(os.getenv("DIGEST_CSV_PATH", "output/news_digest.csv"))
WEEKLY_OUTPUT_DIR = Path(os.getenv("WEEKLY_OUTPUT_DIR", "output/weekly"))
LOOKBACK_DAYS = int(os.getenv("WEEKLY_LOOKBACK_DAYS", "7"))
TOP_N = int(os.getenv("WEEKLY_TOP_N", "5"))

# 英文常見停用詞（用於同主題去重比對）
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "over",
    "after", "about", "what", "will", "have", "has", "are", "was", "were",
    "says", "said", "news", "report", "stock", "stocks", "market", "markets",
}


def parse_tw_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=TW_TZ)
        except ValueError:
            continue
    return None


def parse_score(raw: str | None) -> int:
    try:
        return int(float(str(raw or "0").strip()))
    except ValueError:
        return 0


def extract_topic_tokens(text: str) -> set[str]:
    """抽取中英文關鍵詞片段（英文單詞 + 中文 2-gram），供同主題去重判斷。"""
    cleaned = re.sub(r"https?://\S+", " ", text or "").lower()
    en_tokens = {
        w for w in re.findall(r"[a-z0-9]{3,}", cleaned)
        if w not in STOPWORDS
    }
    zh_chunks = re.findall(r"[\u4e00-\u9fff]{2,}", cleaned)
    zh_bigrams: set[str] = set()
    for chunk in zh_chunks:
        if len(chunk) == 2:
            zh_bigrams.add(chunk)
        else:
            for i in range(len(chunk) - 1):
                zh_bigrams.add(chunk[i : i + 2])
    return en_tokens | zh_bigrams


def is_same_topic(item_a: dict[str, Any], item_b: dict[str, Any]) -> bool:
    """判斷兩則新聞是否屬於同一個事件主題，避免洗版 Top 5。"""
    if item_a["link"] and item_a["link"] == item_b["link"]:
        return True

    title_sim = SequenceMatcher(
        None, item_a["title"].lower(), item_b["title"].lower()
    ).ratio()
    summary_sim = SequenceMatcher(
        None, item_a["summary"].lower(), item_b["summary"].lower()
    ).ratio()
    if title_sim >= 0.55 or summary_sim >= 0.50:
        return True

    tokens_a = item_a["topic_tokens"]
    tokens_b = item_b["topic_tokens"]
    if tokens_a and tokens_b:
        overlap = len(tokens_a & tokens_b)
        min_len = min(len(tokens_a), len(tokens_b))
        if min_len > 0 and (overlap / min_len) >= 0.45 and overlap >= 3:
            return True

    return False


def load_recent_news(
    csv_path: Path,
    now_tw: datetime,
    lookback_days: int = LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """唯讀讀取 news_digest.csv，回傳過去 lookback_days 天內的新聞清單。"""
    if not csv_path.exists():
        logger.warning("找不到資料檔：%s", csv_path)
        return []

    cutoff = now_tw - timedelta(days=lookback_days)
    records: list[dict[str, Any]] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            dt = parse_tw_datetime(row.get("發布時間")) or parse_tw_datetime(row.get("處理時間"))
            if dt is None or dt < cutoff:
                continue

            title = (row.get("原始標題") or "").strip()
            summary = (row.get("核心事件摘要") or "").strip()
            second_order = (row.get("二階效應推論") or "").strip()
            if not title and not summary:
                continue

            priority_raw = (row.get("優先通知") or "").strip()
            is_priority = ("優先" in priority_raw) or ("🚨" in priority_raw)

            records.append(
                {
                    "dt": dt,
                    "pub_time": dt.strftime("%Y-%m-%d %H:%M"),
                    "is_priority": is_priority,
                    "watchlist_hits": (row.get("命中觀察清單") or "").strip(),
                    "source": (row.get("來源") or "未知來源").strip(),
                    "category": (row.get("四大分類") or "未分類").strip(),
                    "score": parse_score(row.get("影響分數")),
                    "summary": summary or title,
                    "second_order": second_order or "（暫無二階傳導推論）",
                    "sectors": (row.get("可能連動族群") or "無").strip(),
                    "title": title or summary,
                    "link": (row.get("連結") or "").strip(),
                    "topic_tokens": extract_topic_tokens(f"{title} {summary}"),
                }
            )

    return records


def select_top_unique_topics(records: list[dict[str, Any]], top_n: int = TOP_N) -> list[dict[str, Any]]:
    """依影響分數、優先標記與發布時間排序，並確保同主題最多只佔 1 席。"""
    sorted_items = sorted(
        records,
        key=lambda x: (x["score"], 1 if x["is_priority"] else 0, x["dt"]),
        reverse=True,
    )

    selected: list[dict[str, Any]] = []
    for cand in sorted_items:
        if any(is_same_topic(cand, chosen) for chosen in selected):
            continue
        selected.append(cand)
        if len(selected) >= top_n:
            break

    return selected


def build_weekly_markdown(
    top_items: list[dict[str, Any]],
    total_candidates: int,
    now_tw: datetime,
    lookback_days: int = LOOKBACK_DAYS,
) -> str:
    """產出 3 頁以內、10 分鐘可讀完的每週投資趨勢精華週報（Markdown）。"""
    start_str = (now_tw - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    end_str = now_tw.strftime("%Y-%m-%d")

    lines = [
        f"# 📈 每週投資趨勢精華週報（{start_str} ～ {end_str}）",
        "",
        f"> 統計區間：過去 {lookback_days} 天 ｜ 候選新聞數：{total_candidates} 則 ｜ 精選不重複主題：Top {len(top_items)} ｜ 預計閱讀時間：5–10 分鐘",
        "",
        "---",
        "",
    ]

    if not top_items:
        lines.extend(
            [
                "## 📭 本週無符合條件之高分趨勢新聞",
                "",
                f"過去 {lookback_days} 天內於 `{INPUT_CSV}` 中未找到有效新聞紀錄。",
                "",
            ]
        )
        return "\n".join(lines)

    for idx, item in enumerate(top_items, start=1):
        priority_badge = " 🚨 觀察清單優先" if item["is_priority"] else ""
        title_display = f"[{item['title']}]({item['link']})" if item["link"] else item["title"]
        hits_text = item["watchlist_hits"] if item["watchlist_hits"] else "無直接命中"

        lines.extend(
            [
                f"## {idx}. {title_display}",
                f"- **基本資訊**：影響分數 `{item['score']}/5`{priority_badge} ｜ 分類：{item['category']} ｜ 來源：{item['source']}（{item['pub_time']}）",
                f"- **📰 新聞簡介**：{item['summary']}",
                f"- **⚡ 可能影響**：可能連動族群【{item['sectors']}】；命中觀察清單【{hits_text}】。",
                f"- **🔗 二階傳導**：{item['second_order']}",
                "",
            ]
        )

    lines.extend(
        [
            "---",
            f"*本週報由 `weekly_trend_report.py` 於台灣時間 {now_tw.strftime('%Y-%m-%d %H:%M')} 自動生成（同主題去重，限佔 1 席）。*",
            "",
        ]
    )
    return "\n".join(lines)


def build_weekly_html(
    top_items: list[dict[str, Any]],
    total_candidates: int,
    now_tw: datetime,
    lookback_days: int = LOOKBACK_DAYS,
) -> str:
    """產出乾淨易讀的 Gmail HTML 信件內容。"""
    start_str = (now_tw - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    end_str = now_tw.strftime("%Y-%m-%d")

    cards: list[str] = []
    if not top_items:
        cards.append(
            f"<p style='color:#555;'>過去 {lookback_days} 天內無符合條件之高分趨勢新聞。</p>"
        )
    else:
        for idx, item in enumerate(top_items, start=1):
            title_esc = html.escape(item["title"])
            title_html = (
                f"<a href='{html.escape(item['link'])}' style='color:#1a56db;text-decoration:none;'>{title_esc}</a>"
                if item["link"]
                else title_esc
            )
            badge = " 🚨 觀察清單優先" if item["is_priority"] else ""
            hits = html.escape(item["watchlist_hits"] or "無直接命中")
            cards.append(
                f"""
                <div style="border:1px solid #e5e7eb;border-radius:8px;padding:14px 16px;margin-bottom:14px;background:#ffffff;">
                  <div style="font-size:16px;font-weight:700;margin-bottom:6px;">{idx}. {title_html}</div>
                  <div style="font-size:12px;color:#6b7280;margin-bottom:10px;">
                    影響分數 <b>{item['score']}/5</b>{badge} ｜ {html.escape(item['category'])} ｜ {html.escape(item['source'])}（{html.escape(item['pub_time'])}）
                  </div>
                  <p style="margin:6px 0;"><b>📰 新聞簡介：</b>{html.escape(item['summary'])}</p>
                  <p style="margin:6px 0;"><b>⚡ 可能影響：</b>連動族群【{html.escape(item['sectors'])}】；命中觀察清單【{hits}】</p>
                  <p style="margin:6px 0;"><b>🔗 二階傳導：</b>{html.escape(item['second_order'])}</p>
                </div>
                """
            )

    return f"""
    <html>
      <body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;line-height:1.6;color:#111827;max-width:760px;margin:0 auto;padding:16px;background:#f9fafb;">
        <h2 style="margin-bottom:4px;">📈 每週投資趨勢精華週報（{start_str} ～ {end_str}）</h2>
        <p style="font-size:13px;color:#4b5563;margin-top:0;">
          過去 {lookback_days} 天共 {total_candidates} 則候選新聞，經同主題去重精選 Top {len(top_items)}（預計閱讀 5–10 分鐘）。
        </p>
        {''.join(cards)}
        <p style="font-size:12px;color:#9ca3af;margin-top:20px;">
          由 Trend_News_Digest weekly_trend_report.py 自動生成（只寄 Gmail、不推 LINE）。
        </p>
      </body>
    </html>
    """


def send_gmail_report(subject: str, md_text: str, html_text: str) -> tuple[bool, str]:
    """寄送週報至 Gmail；若無憑證或寄信失敗，回傳 (False, 原因) 不拋出致命例外。"""
    gmail_user = os.getenv("GMAIL_USER", "").strip()
    gmail_app_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    recipient = os.getenv("RECIPIENT_EMAIL", "").strip() or gmail_user

    if not gmail_user or not gmail_app_password:
        reason = "未設定 GMAIL_USER 或 GMAIL_APP_PASSWORD，已略過寄信（Markdown 週報已妥善存檔）。"
        logger.warning(reason)
        return False, reason

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = gmail_user
    msg["To"] = recipient
    msg.attach(MIMEText(md_text, "plain", "utf-8"))
    msg.attach(MIMEText(html_text, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
            server.login(gmail_user, gmail_app_password)
            server.sendmail(gmail_user, [recipient], msg.as_string())
        logger.info("已成功寄送每週趨勢週報至 Gmail：%s", recipient)
        return True, f"已成功寄送至 {recipient}"
    except Exception as exc:
        reason = f"Gmail 寄送失敗（{type(exc).__name__}: {exc}），Markdown 週報仍已妥善存檔。"
        logger.warning(reason)
        return False, reason


def run_weekly_report(
    csv_path: Path = INPUT_CSV,
    output_dir: Path = WEEKLY_OUTPUT_DIR,
    now_tw: datetime | None = None,
    lookback_days: int = LOOKBACK_DAYS,
    top_n: int = TOP_N,
) -> dict[str, Any]:
    now = now_tw or datetime.now(TW_TZ)
    records = load_recent_news(csv_path, now_tw=now, lookback_days=lookback_days)
    top_items = select_top_unique_topics(records, top_n=top_n)

    md_text = build_weekly_markdown(top_items, len(records), now, lookback_days=lookback_days)
    html_text = build_weekly_html(top_items, len(records), now, lookback_days=lookback_days)

    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / f"weekly_report_{now.strftime('%Y-%m-%d')}.md"
    report_path.write_text(md_text, encoding="utf-8")
    logger.info("已儲存每週趨勢週報：%s（共 %d 則）", report_path, len(top_items))

    subject = f"📈 每週投資趨勢精華週報（{now.strftime('%Y-%m-%d')} Top {len(top_items)}）"
    emailed, email_status = send_gmail_report(subject, md_text, html_text)

    return {
        "report_path": report_path,
        "total_candidates": len(records),
        "selected_count": len(top_items),
        "emailed": emailed,
        "email_status": email_status,
        "markdown": md_text,
    }


if __name__ == "__main__":
    result = run_weekly_report()
    print(f"[DONE] 週報檔案：{result['report_path']}")
    print(f"[DONE] 過去 {LOOKBACK_DAYS} 天候選：{result['total_candidates']} 則 → 精選不重複 Top {result['selected_count']}")
    print(f"[MAIL] {result['email_status']}")
