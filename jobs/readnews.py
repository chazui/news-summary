import feedparser as fp
import html
import json
import os
os.chdir(os.path.dirname(os.path.abspath(__file__)))
import re
import time
import unicodedata
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
import jobs.datalog as datalog

_UNICODE_MAP = str.maketrans({
    '\u2018': "'", '\u2019': "'",
    '\u201c': '"', '\u201d': '"',
    '\u2013': '-',  '\u2014': '--',
    '\u2026': '...', '\u00a0': ' ',
})
_HTML_TAG_RE = re.compile(r'<[^>]+>')

# Bloomberg's canonical pubDate spelling, e.g. 'Sat, 30 May 2026 15:28:48 GMT'.
# Every source is reformatted to this so downstream string handling
# (filterRecentRSSEntries, etc.) sees one date format.
_PUBLISHED_FMT = '%a, %d %b %Y %H:%M:%S GMT'

def _clean_text(text: str) -> str:
    text = html.unescape(text)
    text = _HTML_TAG_RE.sub('', text)
    text = text.translate(_UNICODE_MAP)
    return unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode('ascii')

def _clean_news_data(obj):
    if isinstance(obj, str):
        return _clean_text(obj)
    if isinstance(obj, list):
        return [_clean_news_data(i) for i in obj]
    if isinstance(obj, dict):
        return {k: _clean_news_data(v) for k, v in obj.items()}
    return obj

def _normalize_published(entry):
    """Return the entry's publication date in Bloomberg's canonical RFC-822
    form regardless of source feed.

    feedparser exposes a UTC time.struct_time in `published_parsed`, which
    lets us rewrite NYT's numeric '+0000' offset as Bloomberg's 'GMT' suffix.
    Falls back to the raw string only if no parsed date is available.
    """
    parsed = entry.get('published_parsed')
    if parsed is not None:
        return time.strftime(_PUBLISHED_FMT, parsed)
    return entry.get('published', '')

# Stories older than this are dropped. Sunday and Monday look back 48 hours so
# Friday's and the weekend's stories are still seen; other days look back 14.
_EASTERN = ZoneInfo('America/New_York')
_WINDOW_HOURS_SUN_MON = 48
_WINDOW_HOURS_TUE_SAT = 14

def story_window_hours(now=None):
    """Hours of stories to keep, by the day of the week in US Eastern time."""
    now = now or datetime.now(timezone.utc)
    return _WINDOW_HOURS_SUN_MON if now.astimezone(_EASTERN).weekday() in (6, 0) else _WINDOW_HOURS_TUE_SAT

#pd.set_option('display.width', None)
#pd.set_option('display.max_colwidth', None)
#pd.set_option('display.max_rows', None)

def get_RSS_feed(feed_url, category=None):
    key_list = ['category', 'published', 'title', 'summary']
    rawfeed = fp.parse(feed_url).entries
    cleaned_feed = []
    for entry in rawfeed:
        filtered_entry = {}
        filtered_entry['category'] = category
        filtered_entry['published'] = _normalize_published(entry)
        if 'title' in entry:
            filtered_entry['title'] = entry['title']
        if 'summary' in entry:
            filtered_entry['summary'] = entry['summary']
        elif 'description' in entry:
            filtered_entry['summary'] = entry['description']
        cleaned_feed.append(filtered_entry)
    if not cleaned_feed:
        return pd.DataFrame(columns=key_list)
    feed = pd.DataFrame(cleaned_feed)
    # reindex (vs. feed[key_list]) tolerates a feed missing one of the columns
    # rather than raising KeyError.
    feed = feed.reindex(columns=key_list)
    return feed

def combine_RSS_df(url_dict, now=None):
    frames = [get_RSS_feed(url, category=category)
              for category, urls in url_dict.items()
              for url in urls]
    concat_feed = pd.concat(frames, ignore_index=True)
    concat_feed = concat_feed.fillna('').astype(str).apply(lambda x: x.str.strip())
    final_feed = concat_feed.drop_duplicates(subset=['title'])
    now = now or datetime.now(timezone.utc)
    hours = story_window_hours(now)
    final_feed = final_feed[final_feed.apply(filterRecentRSSEntries, axis=1, hour_amt=hours, now=now)]
    print(f"Kept {len(final_feed)} stories from the last {hours} hours")
    return final_feed

def filterRecentRSSEntries(entry,hour_amt=1,now=None):
    current_datetime = now or datetime.now(timezone.utc)
    entry_datetime = _parse_published(entry)
    td = current_datetime - entry_datetime
    max_entry_age = timedelta(hours=hour_amt)
    if (td > max_entry_age):
        return False
    return True

def _parse_published(entry):
    """Return a timezone-aware UTC datetime for an RSS entry.

    Prefers feedparser's pre-parsed UTC struct_time; otherwise parses the
    `published` string, accepting both the canonical 'GMT' spelling and a
    numeric ('+0000') offset. No reliance on string length / slicing.
    """
    parsed = getattr(entry, 'published_parsed', None)
    if parsed is not None:
        return datetime(*parsed[:6], tzinfo=timezone.utc)
    published = entry.published if hasattr(entry, 'published') else entry['published']
    try:
        return datetime.strptime(published, _PUBLISHED_FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.strptime(published, '%a, %d %b %Y %H:%M:%S %z')

def printRSS(entry):
    print(f"{entry.published}: {entry.title}")
    print(f"Entry Link: {entry.link}")
    print(f"Entry Summary: {entry.summary}\n")

def RSSCompare(feed_url, entry):
    feed = fp.parse(feed_url)
    newentry = feed.entries[0]
    if (newentry.title != entry.title):
        return (True, newentry)
    return (False, entry)

def get_RSS_entry(feed_url,index=0):
    entry = get_RSS_feed(feed_url)[index]
    printRSS(entry)
    return entry

def export_news_json(df_news: pd.DataFrame):
    news_dict = _clean_news_data(df_news.to_dict(orient='records'))
    return json.dumps(news_dict)

# Chosen from a feed review on 17 Dec 2026 (research/rss_feed_research.md):
# more stories that report market moves, fewer from one publisher or subject.
_CNBC = 'https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id='
_DOW_JONES = 'https://feeds.content.dowjones.io/public/rss/'

RSS_feed_urls = {
    'markets': [
        _DOW_JONES + 'RSSMarketsMain',  # WSJ Markets: index moves with figures
        _DOW_JONES + 'mw_topstories',   # MarketWatch Top Stories: large-stock moves
        'https://feeds.bloomberg.com/markets/news.rss',
    ],
    'tech': [
        'https://feeds.bloomberg.com/technology/news.rss',
    ],
    'geopolitics': [
        'https://rss.nytimes.com/services/xml/rss/nyt/World.xml',
    ],
    'trade': [
        _CNBC + '15839135',  # Earnings
        _CNBC + '10000664',  # Finance
    ],
    'economy': [
        'https://feeds.bloomberg.com/economics/news.rss',
        'https://rss.nytimes.com/services/xml/rss/nyt/Economy.xml',
        'https://apps.bea.gov/rss/rss.xml',  # official releases; a few a week
    ],
}


def run(urls=RSS_feed_urls):
    df_news = combine_RSS_df(urls)
    news_json = export_news_json(df_news)
    datalog.log_news(news_json)
    return news_json

if __name__ == '__main__':
    news = run()
    print(news)