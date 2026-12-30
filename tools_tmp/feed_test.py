import sys, collections
sys.path.insert(0, ".")
import trend_news_digest as t
c = t.fetch_all_feeds(t.load_existing_urls(None))
print("== total", len(c), "cap", t.MAX_TOTAL_ITEMS)
cnt = collections.Counter(i["source"] for i in c)
for f in t.RSS_FEEDS:
    print("==", f["name"], cnt.get(f["name"], 0))
