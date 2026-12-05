# RSS 订阅存储：订阅源树、文章列表与已读状态（config/rss_feeds.json）
import hashlib
import threading
import time

from utils.config_manager import get_config_path, load_json_safe, save_json_safe

_FEEDS_PATH = get_config_path("rss_feeds.json")

# 每个订阅源最多保留的文章数，避免长期运行后配置文件膨胀
MAX_ARTICLES = 300

_lock = threading.RLock()
_cache = None


def _load():
    global _cache
    if _cache is None:
        data = load_json_safe(_FEEDS_PATH) or {}
        feeds = data.get("feeds")
        _cache = feeds if isinstance(feeds, list) else []
    return _cache


def _save():
    save_json_safe(_FEEDS_PATH, {"feeds": _cache})


def make_feed_id(url):
    return hashlib.md5(str(url).encode("utf-8")).hexdigest()[:12]


def find_feed(feed_id):
    for feed in _load():
        if feed.get("id") == feed_id:
            return feed
    return None


def list_feeds(with_data=True):
    """订阅源列表；with_data=False 时只返回摘要（不含文章）"""
    result = []
    with _lock:
        for feed in _load():
            item = {
                "id": feed.get("id"),
                "name": feed.get("name") or feed.get("url") or "",
                "url": feed.get("url") or "",
                "addedAt": int(feed.get("addedAt") or 0),
                "lastFetchAt": int(feed.get("lastFetchAt") or 0),
                "error": feed.get("error") or "",
                "unread": sum(1 for a in feed.get("articles") or [] if not a.get("read")),
            }
            if with_data:
                item["articles"] = [dict(article) for article in feed.get("articles") or []]
            result.append(item)
    return result


def add_feed(url, name=""):
    url = str(url or "").strip()
    if not url:
        raise ValueError("订阅链接不能为空")
    feed_id = make_feed_id(url)
    with _lock:
        feeds = _load()
        if any(feed.get("id") == feed_id or feed.get("url") == url for feed in feeds):
            raise ValueError("该订阅已存在")
        feed = {
            "id": feed_id,
            "name": str(name or "").strip() or url,
            "url": url,
            "addedAt": int(time.time()),
            "lastFetchAt": 0,
            "error": "",
            "articles": [],
        }
        feeds.append(feed)
        _save()
    return feed


def rename_feed(feed_id, name):
    name = str(name or "").strip()
    if not name:
        raise ValueError("名称不能为空")
    with _lock:
        feed = find_feed(feed_id)
        if feed is None:
            raise ValueError("订阅不存在")
        feed["name"] = name
        _save()
    return feed


def remove_feeds(feed_ids):
    ids = set(feed_ids or [])
    with _lock:
        feeds = _load()
        removed = [feed for feed in feeds if feed.get("id") in ids]
        if not removed:
            return 0
        _cache[:] = [feed for feed in feeds if feed.get("id") not in ids]
        _save()
    return len(removed)


def mark_read(feed_id, article_ids=None):
    """标记已读：article_ids 为空表示整个订阅全部已读"""
    ids = set(article_ids or [])
    affected = 0
    with _lock:
        feed = find_feed(feed_id)
        if feed is None:
            raise ValueError("订阅不存在")
        for article in feed.get("articles") or []:
            if ids and article.get("id") not in ids:
                continue
            if not article.get("read"):
                article["read"] = True
                affected += 1
        _save()
    return affected


def update_articles(feed_id, articles, feed_name=""):
    """合并抓取结果并返回新增文章（按 id 去重）"""
    with _lock:
        feed = find_feed(feed_id)
        if feed is None:
            raise ValueError("订阅不存在")
        existing = {article.get("id"): article for article in feed.get("articles") or []}
        new_articles = []
        for article in articles:
            old = existing.get(article["id"])
            if old is not None:
                # 保留已读状态
                article["read"] = bool(old.get("read"))
            else:
                new_articles.append(article)
            existing[article["id"]] = article

        merged = sorted(
            existing.values(),
            key=lambda item: (item.get("publishedAt") or 0, item.get("id") or ""),
            reverse=True,
        )[:MAX_ARTICLES]
        feed["articles"] = merged
        feed["lastFetchAt"] = int(time.time())
        feed["error"] = ""
        if feed_name and (not feed.get("name") or feed.get("name") == feed.get("url")):
            feed["name"] = feed_name
        _save()
    return new_articles


def set_error(feed_id, message):
    with _lock:
        feed = find_feed(feed_id)
        if feed is None:
            return
        feed["lastFetchAt"] = int(time.time())
        feed["error"] = str(message or "抓取失败")
        _save()
