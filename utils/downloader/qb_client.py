# 外部 qBittorrent 适配：把 qB WebUI API 映射成与内置下载器一致的 DTO
import hashlib
import json
import logging
import threading
from datetime import datetime
from email.utils import parsedate_to_datetime

from utils.downloader import proxy as proxy_helper
from utils.downloader.config import external_base_url, get_downloader_config
from utils.fun_request import get_request_config

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cookie_ready = False

_STATE_MAP = {
    "downloading": "downloading",
    "forcedDL": "downloading",
    "stalledDL": "downloading",
    "metaDL": "metadata",
    "forcedMetaDL": "metadata",
    "uploading": "seeding",
    "forcedUP": "seeding",
    "stalledUP": "seeding",
    "pausedDL": "paused",
    "pausedUP": "paused",
    "stoppedDL": "paused",
    "stoppedUP": "paused",
    "queuedDL": "queued",
    "queuedUP": "queued",
    "checkingDL": "checking",
    "checkingUP": "checking",
    "checkingResumeData": "checking",
    "allocating": "allocating",
    "moving": "moving",
    "error": "error",
    "missingFiles": "error",
    "unknown": "unknown",
}

_PAUSED_STATES = ("pausedDL", "pausedUP", "stoppedDL", "stoppedUP")


def reset_session():
    """配置变更后清掉登录状态"""
    global _cookie_ready
    with _lock:
        _cookie_ready = False
        _session.cookies.clear()


# 外部 qBittorrent 一般部署在局域网内，管理接口始终直连，不读取系统代理
_session = proxy_helper.new_session()


def _headers():
    return dict(get_request_config(use_proxy=False).get("headers") or {})


def _do_login(session, base_url, username, password):
    """登录并校验：qBittorrent 5.x 的成功与失败都可能返回 204，需用受保护接口确认"""
    response = session.post(
        base_url + "auth/login",
        data={"username": username or "", "password": password or ""},
        headers=_headers(),
        timeout=15,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"qBittorrent 登录被拒绝 ({response.status_code})")
    # 旧版本用 200 + "Fails." 表示失败
    if response.status_code == 200 and response.text.strip() == "Fails.":
        raise RuntimeError("qBittorrent 用户名或密码错误")
    # 5.x 无论成败都可能返回 204，用需要鉴权的接口确认（app/version 是公开接口，不能用来校验）
    check = session.get(base_url + "transfer/info", headers=_headers(), timeout=15)
    if check.status_code == 403:
        raise RuntimeError("qBittorrent 用户名或密码错误")
    if check.status_code != 200:
        raise RuntimeError(f"qBittorrent 登录校验失败 ({check.status_code})")


def _login():
    global _cookie_ready
    if _cookie_ready:
        return
    external = get_downloader_config()["external"]
    _do_login(_session, external_base_url(), external.get("username"), external.get("password"))
    _cookie_ready = True


def _request(method, path, params=None, data=None):
    _login()
    response = _session.request(
        method,
        external_base_url() + path,
        params=params,
        data=data,
        headers=_headers(),
        timeout=20,
    )
    if response.status_code in (401, 403):
        reset_session()
        _login()
        response = _session.request(
            method,
            external_base_url() + path,
            params=params,
            data=data,
            headers=_headers(),
            timeout=20,
        )
    if response.status_code >= 400:
        raise RuntimeError(f"qBittorrent 请求失败 ({response.status_code}): {response.text[:200]}")
    return response


def test_connection(host, port, username, password):
    """测试外部 qBittorrent 连接（独立会话，不影响已缓存的登录状态）"""
    base_url = f"http://{str(host or '').strip()}:{port}/api/v2/"
    _do_login(proxy_helper.new_session(), base_url, username, password)


def feed_id(url, name=""):
    return hashlib.md5(str(url or name).encode("utf-8")).hexdigest()[:12]


def status():
    version = _request("GET", "app/version").text
    webapi = _request("GET", "app/webapiVersion").text
    config = get_downloader_config()
    torrents = _request("GET", "torrents/info").json()
    return {
        "provider": "qbittorrent",
        "name": "qBittorrent",
        "version": version,
        "webApiVersion": webapi,
        "savePath": config["save_path"],
        "listenPort": config["external"].get("port"),
        "downloadLimit": config["download_limit"],
        "uploadLimit": config["upload_limit"],
        "seedEnabled": config["seed_enabled"],
        "torrentCount": len(torrents or []),
    }


def _to_dto(torrent):
    state = torrent.get("state") or "unknown"
    progress = round(float(torrent.get("progress") or 0) * 100, 2)
    eta = int(torrent.get("eta") or -1)
    if eta >= 8640000:
        eta = -1
    return {
        "hash": torrent.get("infohash_v1") or torrent.get("hash") or "",
        "name": torrent.get("name") or "",
        "state": _STATE_MAP.get(state, "unknown"),
        "progress": progress,
        "size": int(torrent.get("size") or 0),
        "downloaded": int(torrent.get("downloaded") or 0),
        "uploaded": int(torrent.get("uploaded") or 0),
        "downloadSpeed": int(torrent.get("dlspeed") or 0),
        "uploadSpeed": int(torrent.get("upspeed") or 0),
        "eta": eta,
        "seeds": int(torrent.get("num_seeds") or 0),
        "peers": int(torrent.get("num_leechs") or 0),
        "seedsTotal": int(torrent.get("num_complete") or 0),
        "savePath": torrent.get("save_path") or "",
        "addedAt": int(torrent.get("added_on") or 0),
        "completedAt": int(torrent.get("completion_on") or 0),
        "paused": state in _PAUSED_STATES,
        "forced": state.startswith("forced"),
        "error": torrent.get("state") if state in ("error", "missingFiles") else "",
    }


def list_torrents():
    torrents = _request("GET", "torrents/info").json() or []
    return [_to_dto(item) for item in torrents]


def add_torrents(urls, save_path="", paused=False):
    added, skipped, errors = 0, 0, []
    for url in urls or []:
        try:
            data = {"urls": url}
            if save_path:
                data["savepath"] = save_path
            if paused:
                data["paused"] = "true"
            response = _request("POST", "torrents/add", data=data)
            if response.text.strip() in ("", "Ok."):
                added += 1
            else:
                skipped += 1
        except Exception as e:
            errors.append(f"{url}: {e}")
    return {"added": added, "skipped": skipped, "errors": errors}


_ACTION_PATHS = {
    "pause": ("torrents/pause", "torrents/stop"),
    "resume": ("torrents/resume", "torrents/start"),
    "forceStart": ("torrents/setForceStart",),
    "recheck": ("torrents/recheck",),
    "reannounce": ("torrents/reannounce",),
}


def torrent_action(hashes, action, enabled=None):
    paths = _ACTION_PATHS.get(action)
    if not paths:
        return 0
    data = {"hashes": "|".join(hashes or [])}
    if action == "forceStart":
        data["value"] = "true" if (enabled is None or enabled) else "false"
    affected = 0
    for path in paths:
        try:
            _request("POST", path, data=data)
            affected = len(hashes or [])
            break
        except RuntimeError as e:
            # 404 说明该版本没有这个接口名（5.0 起 pause/resume 改名），尝试下一个
            if "404" in str(e):
                continue
            raise
    return affected


def remove_torrents(hashes, delete_files=False):
    _request("POST", "torrents/delete", data={
        "hashes": "|".join(hashes or []),
        "deleteFiles": "true" if delete_files else "false",
    })
    return len(hashes or [])


def set_location(hashes, location):
    _request("POST", "torrents/setLocation", data={
        "hashes": "|".join(hashes or []),
        "location": location,
    })
    return len(hashes or [])


# ---------- RSS ----------

def _to_timestamp(value):
    """qB 返回的时间可能是时间戳或 RFC2822/ISO 字符串，统一转成秒级时间戳"""
    if value is None or value == "":
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    try:
        return int(parsedate_to_datetime(text).timestamp())
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _feed_from_qb(name, feed):
    articles = []
    for article in feed.get("articles") or []:
        title = article.get("title") or ""
        download_url = article.get("torrentURL") or article.get("link") or ""
        articles.append({
            "id": article.get("id") or hashlib.md5(
                f"{title}|{download_url}".encode("utf-8")).hexdigest()[:16],
            "title": title,
            "downloadUrl": download_url,
            "publishedAt": _to_timestamp(article.get("pubDate")),
            "read": bool(article.get("isRead")),
        })
    articles.sort(key=lambda item: item["publishedAt"], reverse=True)
    return {
        "id": feed_id(feed.get("url") or name, name),
        "name": name,
        "url": feed.get("url") or "",
        "addedAt": 0,
        "lastFetchAt": _to_timestamp(feed.get("lastBuildDate")),
        "error": "抓取失败" if feed.get("hasError") else "",
        "unread": sum(1 for article in articles if not article["read"]),
        "articles": articles,
    }


def list_feeds(with_data=True):
    items = _request("GET", "rss/items", params={"withData": "true" if with_data else "false"}).json() or {}
    result = []
    for name, feed in items.items():
        data = _feed_from_qb(name, feed or {})
        if not with_data:
            data.pop("articles", None)
        result.append(data)
    result.sort(key=lambda item: item["name"])
    return result


def _find_feed_name(feed_id):
    for feed in list_feeds(with_data=False):
        if feed["id"] == feed_id:
            return feed["name"]
    raise ValueError("订阅不存在")


def add_feed(url, name=""):
    _request("POST", "rss/addFeed", data={"url": url, "path": name or ""})
    return {"url": url, "name": name or url}


def rename_feed(feed_id, name):
    _request("POST", "rss/moveItem", data={
        "itemPath": _find_feed_name(feed_id),
        "destPath": name,
    })
    return {"id": feed_id, "name": name}


def remove_feeds(feed_ids):
    removed = 0
    for fid in feed_ids or []:
        _request("POST", "rss/removeItem", data={"path": _find_feed_name(fid)})
        removed += 1
    return removed


def refresh_feeds(feed_ids=None):
    feeds = list_feeds(with_data=False)
    if feed_ids:
        ids = set(feed_ids)
        feeds = [feed for feed in feeds if feed["id"] in ids]
    for feed in feeds:
        _request("POST", "rss/refreshItem", data={"itemPath": feed["name"]})
    return {"refreshed": len(feeds), "newArticles": 0, "downloaded": 0, "errors": []}


def mark_read(feed_id, article_ids=None):
    name = _find_feed_name(feed_id)
    if not article_ids:
        _request("POST", "rss/markAsRead", data={"itemPath": name})
        return 0
    for article_id in article_ids:
        _request("POST", "rss/markAsRead", data={"itemPath": name, "articleId": article_id})
    return len(article_ids)


def _rule_from_qb(name, rule):
    torrent_params = rule.get("torrentParams") or {}
    affected = rule.get("affectedFeeds") or []
    if isinstance(affected, str):
        affected = [affected]
    return {
        "name": name,
        "enabled": bool(rule.get("enabled")),
        "mustContain": rule.get("mustContain") or "",
        "mustNotContain": rule.get("mustNotContain") or "",
        "useRegex": bool(rule.get("useRegex")),
        "episodes": rule.get("episodeFilter") or "",
        "feedIds": [feed_id(url, url) for url in affected],
        "savePath": torrent_params.get("save_path") or "",
        "addPaused": bool(rule.get("addPaused")),
    }


def _rule_to_qb(rule):
    feeds = [
        feed["url"]
        for feed in list_feeds(with_data=False)
        if feed["id"] in set(rule.get("feedIds") or [])
    ]
    return {
        "enabled": bool(rule.get("enabled")),
        "mustContain": rule.get("mustContain") or "",
        "mustNotContain": rule.get("mustNotContain") or "",
        "useRegex": bool(rule.get("useRegex")),
        "episodeFilter": rule.get("episodes") or "",
        "smartFilter": False,
        "previouslyMatchedEpisodes": [],
        "affectedFeeds": feeds,
        "ignoreDays": 0,
        "lastMatch": "",
        "addPaused": bool(rule.get("addPaused")),
        "assignedCategory": "",
        "torrentParams": {"save_path": rule.get("savePath") or ""},
    }


def list_rules():
    rules = _request("GET", "rss/rules").json() or {}
    return [_rule_from_qb(name, rule or {}) for name, rule in rules.items()]


def save_rule(name, rule):
    _request("POST", "rss/setRule", data={
        "ruleName": name,
        "ruleDef": json.dumps(_rule_to_qb(rule), ensure_ascii=False),
    })
    return {"name": name, **rule}


def remove_rule(name):
    _request("POST", "rss/removeRule", data={"ruleName": name})


def rule_matches(rule):
    """用与内置下载器相同的规则引擎匹配 qB 订阅文章

    qB 的 rss/matchingArticles 只返回标题且依赖已保存的规则，无法反映表单中
    尚未保存的条件，也没有可下载地址；这里直接对 qB 返回的订阅文章做本地匹配。
    """
    from utils.downloader import rules as rules_engine

    try:
        feeds = list_feeds(with_data=True)
    except Exception as e:
        logger.warning(f"[qb] 获取订阅文章失败: {e}")
        return []
    return rules_engine.match_articles(rule, feeds)
