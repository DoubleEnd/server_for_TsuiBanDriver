# RSS 抓取与解析：支持 RSS 2.0 / RDF / Atom，自动识别编码，代理跟随下载器设置
import email.utils
import hashlib
import logging
import threading
import time
from datetime import datetime

import xmltodict

from utils.downloader import proxy as proxy_helper
from utils.downloader import rss_store
from utils.downloader.config import active_provider, get_downloader_config
from utils.fun_request import get_request_config

logger = logging.getLogger(__name__)

_scheduler_thread = None
_scheduler_stop = threading.Event()
_SCHEDULER_TICK = 30
# 上一次执行 RSS 下载规则判定的时间，与抓取间隔独立计时
_last_rule_check = 0


def _as_list(node):
    if node is None:
        return []
    return node if isinstance(node, list) else [node]


def _text(node):
    if node is None:
        return ""
    if isinstance(node, dict):
        return str(node.get("#text") or "")
    return str(node).strip()


def _parse_timestamp(text):
    """RFC822 / ISO 时间转时间戳，失败返回 0"""
    text = str(text or "").strip()
    if not text:
        return 0
    try:
        return int(email.utils.parsedate_to_datetime(text).timestamp())
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _enclosure_url(item):
    for enclosure in _as_list(item.get("enclosure")):
        if not isinstance(enclosure, dict):
            continue
        for key in ("@url", "@href", "@rdf:resource", "url"):
            if enclosure.get(key):
                return str(enclosure[key])
    for link in _as_list(item.get("link")):
        if isinstance(link, dict):
            href = link.get("@href") or ""
            link_type = str(link.get("@type") or "")
            if href and ("torrent" in link_type or link.get("@rel") == "enclosure"):
                return str(href)
        elif isinstance(link, str) and link.rstrip("/").endswith(".torrent"):
            return link
    return ""


def _article_id(item, title, download_url):
    guid = item.get("guid") or item.get("id")
    if isinstance(guid, dict):
        guid = guid.get("#text")
    guid = str(guid or "").strip()
    if guid:
        return hashlib.md5(guid.encode("utf-8")).hexdigest()[:16]
    return hashlib.md5(f"{title}|{download_url}".encode("utf-8")).hexdigest()[:16]


def parse_feed(text):
    """解析 RSS 文本，返回 (频道名称, 文章列表)"""
    data = xmltodict.parse(text)
    channel_title = ""
    items = []

    if isinstance(data.get("rss"), dict):
        channel = data["rss"].get("channel") or {}
        channel_title = _text(channel.get("title"))
        items = _as_list(channel.get("item"))
    elif isinstance(data.get("rdf:RDF"), dict):
        root = data["rdf:RDF"]
        channel = root.get("channel") or {}
        channel_title = _text(channel.get("title"))
        items = _as_list(root.get("item"))
    elif isinstance(data.get("feed"), dict):
        feed = data["feed"]
        channel_title = _text(feed.get("title"))
        items = _as_list(feed.get("entry"))
    else:
        raise ValueError("无法识别的 RSS 格式")

    articles = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _text(item.get("title"))
        download_url = _enclosure_url(item)
        if not title or not download_url:
            continue
        published = (
            item.get("pubDate")
            or item.get("published")
            or item.get("updated")
            or item.get("dc:date")
        )
        articles.append({
            "id": _article_id(item, title, download_url),
            "title": title,
            "downloadUrl": download_url,
            "publishedAt": _parse_timestamp(published),
            "read": False,
        })

    articles.sort(key=lambda item: item["publishedAt"], reverse=True)
    return channel_title, articles


def fetch_feed(url):
    # RSS 抓取属于 HTTP 请求，跟随全局代理设置（不受 BT 代理开关影响）
    config = get_request_config(use_proxy=False)
    proxies = proxy_helper.request_proxies()
    verify = not (proxies.get("https") and url.startswith("https://"))
    response = proxy_helper.new_session().get(
        url,
        headers=config.get("headers"),
        proxies=proxies,
        timeout=30,
        verify=verify,
    )
    response.raise_for_status()
    encoding = response.encoding
    if not encoding or encoding.lower() == "iso-8859-1":
        encoding = response.apparent_encoding or "utf-8"
    text = response.content.decode(encoding, errors="replace")
    return parse_feed(text)


def refresh_feed(feed_id):
    feed = rss_store.find_feed(feed_id)
    if feed is None:
        raise ValueError("订阅不存在")
    try:
        channel_title, articles = fetch_feed(feed["url"])
        new_articles = rss_store.update_articles(feed_id, articles, feed_name=channel_title)
        logger.info(f"[rss] 刷新 {feed.get('name')}：{len(articles)} 条，新增 {len(new_articles)} 条")
        return {"new": len(new_articles), "total": len(articles)}
    except Exception as e:
        rss_store.set_error(feed_id, str(e))
        logger.warning(f"[rss] 刷新失败 {feed.get('url')}: {e}")
        raise


def refresh_feeds(feed_ids=None, run_rules_after=False):
    """刷新指定订阅（为空表示全部）

    run_rules_after 默认关闭：RSS 下载规则由调度器按刷新间隔统一判定，
    手动/前端触发的刷新只更新文章缓存，不影响自动下载规则的判定时间。
    """
    feeds = rss_store.list_feeds(with_data=False)
    if feed_ids:
        ids = set(feed_ids)
        feeds = [feed for feed in feeds if feed.get("id") in ids]

    refreshed, new_count, errors = 0, 0, []
    for feed in feeds:
        try:
            result = refresh_feed(feed["id"])
            refreshed += 1
            new_count += result["new"]
        except Exception as e:
            errors.append(f"{feed.get('name')}: {e}")

    downloaded = 0
    if run_rules_after and refreshed and active_provider() == "builtin":
        from utils.downloader import rules as rule_engine
        downloaded = rule_engine.run_rules([feed["id"] for feed in feeds])

    return {
        "refreshed": refreshed,
        "newArticles": new_count,
        "downloaded": downloaded,
        "errors": errors,
    }


def _auto_loop():
    """周期任务：按配置间隔抓取到期订阅，并按同一间隔判定 RSS 下载规则"""
    global _last_rule_check
    while not _scheduler_stop.wait(_SCHEDULER_TICK):
        try:
            if active_provider() != "builtin":
                continue
            interval = get_downloader_config()["rss_refresh_minutes"] * 60
            now = time.time()
            due = [
                feed["id"]
                for feed in rss_store.list_feeds(with_data=False)
                if now - int(feed.get("lastFetchAt") or 0) >= interval
            ]
            if due:
                logger.info(f"[rss] 周期刷新 {len(due)} 个订阅")
                # 抓取与规则判定分离：这里只更新文章缓存
                refresh_feeds(due, run_rules_after=False)
            # 规则判定同样由刷新间隔控制，不受前端刷新影响
            if now - _last_rule_check >= interval:
                _last_rule_check = now
                from utils.downloader import rules as rule_engine
                rule_engine.run_rules()
        except Exception as e:
            logger.error(f"[rss] 周期刷新异常: {e}", exc_info=True)


def start_scheduler():
    global _scheduler_thread, _last_rule_check
    if _scheduler_thread and _scheduler_thread.is_alive():
        return _scheduler_thread
    _scheduler_stop.clear()
    _last_rule_check = time.time()
    _scheduler_thread = threading.Thread(target=_auto_loop, name="rss-scheduler", daemon=True)
    _scheduler_thread.start()
    logger.info("[rss] 订阅刷新调度器已启动")
    return _scheduler_thread
