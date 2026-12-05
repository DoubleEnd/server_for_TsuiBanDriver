# RSS 自动下载规则：关键字/正则匹配、集数过滤、按订阅源限定
# 规则不再是 qBittorrent 的 ruleDef，字段与前端表单一一对应
import logging
import os
import re
import threading

from utils.config_manager import get_config_path, load_json_safe, save_json_safe
from utils.downloader import rss_store
from utils.downloader.config import get_downloader_config

logger = logging.getLogger(__name__)

_RULES_PATH = get_config_path("rss_rules.json")
_lock = threading.RLock()

# 内部字段（记录已下载文章，避免重复下载）不出现在接口返回中
_INTERNAL_KEYS = ("_matched",)

DEFAULT_RULE = {
    "enabled": True,
    "mustContain": "",
    "mustNotContain": "",
    "useRegex": False,
    "episodes": "",
    "feedIds": [],
    "savePath": "",
    "addPaused": False,
}

_EPISODE_PATTERNS = (
    r"第\s*(\d{1,4}(?:\.\d+)?)\s*[集话話]",
    r"[\[\(【]\s*(\d{1,4}(?:\.\d+)?)(?:v\d)?\s*[\]\)】]",
    r"(?:^|[\s\-_])(\d{1,4}(?:\.\d+)?)(?:v\d)?(?=[\s\[\]\(\)【】]|$)",
)


def _load():
    data = load_json_safe(_RULES_PATH) or {}
    rules = data.get("rules")
    return rules if isinstance(rules, dict) else {}


_INVALID_FOLDER_CHARS = re.compile(r'[<>:"/\\|?*]')


def _default_save_path(name):
    """规则默认保存位置：下载位置/规则名称"""
    base = str(get_downloader_config().get("save_path") or "").strip()
    if not base:
        return ""
    folder = _INVALID_FOLDER_CHARS.sub("_", str(name or "")).strip().rstrip(". ")
    return os.path.join(base, folder or "未命名规则")


def _ensure_dir(path):
    if not path:
        return
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        logger.warning(f"[rss] 创建规则保存文件夹失败 {path}: {e}")


def _save(rules):
    save_json_safe(_RULES_PATH, {"rules": rules})


def _normalize(rule, previous=None):
    result = dict(DEFAULT_RULE)
    result.update(previous or {})
    for key in DEFAULT_RULE:
        if key in (rule or {}):
            result[key] = rule[key]
    result["enabled"] = bool(result["enabled"])
    result["useRegex"] = bool(result["useRegex"])
    result["addPaused"] = bool(result["addPaused"])
    result["mustContain"] = str(result["mustContain"] or "").strip()
    result["mustNotContain"] = str(result["mustNotContain"] or "").strip()
    result["episodes"] = str(result["episodes"] or "").strip()
    result["savePath"] = str(result["savePath"] or "").strip()
    result["feedIds"] = [str(item) for item in (result.get("feedIds") or [])]
    # 仅新规则（previous 为空）时也保留调用方传入的已匹配记录，供增量匹配使用
    result["_matched"] = list((previous or rule or {}).get("_matched") or [])
    return result


def list_rules():
    rules = _load()
    return [
        {"name": name, **_public(rule)}
        for name, rule in rules.items()
    ]


def _public(rule):
    return {key: value for key, value in rule.items() if key not in _INTERNAL_KEYS}


def get_rule(name):
    rule = _load().get(name)
    return None if rule is None else {"name": name, **_public(rule)}


def save_rule(name, rule):
    name = str(name or "").strip()
    if not name:
        raise ValueError("规则名称不能为空")
    with _lock:
        rules = _load()
        normalized = _normalize(rule, rules.get(name))
        # 未指定保存位置时，默认使用「下载位置/规则名称」
        if not normalized["savePath"]:
            normalized["savePath"] = _default_save_path(name)
        rules[name] = normalized
        _save(rules)
    _ensure_dir(normalized["savePath"])
    return get_rule(name)


def remove_rule(name):
    with _lock:
        rules = _load()
        if name not in rules:
            raise ValueError("规则不存在")
        rules.pop(name)
        _save(rules)


# ---------- 匹配 ----------

def _title_matches(rule, title):
    if rule["useRegex"]:
        try:
            if rule["mustContain"] and not re.search(rule["mustContain"], title, re.IGNORECASE):
                return False
            if rule["mustNotContain"] and re.search(rule["mustNotContain"], title, re.IGNORECASE):
                return False
        except re.error:
            return False
        return True

    lowered = title.lower()
    for token in rule["mustContain"].split():
        if token.lower() not in lowered:
            return False
    for token in rule["mustNotContain"].split():
        if token.lower() in lowered:
            return False
    return True


def _episode_of(title):
    """从标题中提取集数，取所有命中中最靠后的一个"""
    found = []
    for pattern in _EPISODE_PATTERNS:
        for match in re.finditer(pattern, title, re.IGNORECASE):
            try:
                found.append(float(match.group(1)))
            except ValueError:
                continue
    return max(found) if found else None


def _parse_episode_filter(spec):
    """解析 1-12,13 / 1x2-4 这样的集数区间"""
    ranges = []
    for part in re.split(r"[,，\s]+", str(spec or "").strip()):
        if not part:
            continue
        part = part.replace("x", "-").replace("X", "-")
        if "-" in part:
            left, _, right = part.partition("-")
            try:
                ranges.append((float(left), float(right)))
            except ValueError:
                continue
        else:
            try:
                value = float(part)
                ranges.append((value, value))
            except ValueError:
                continue
    return ranges


def _episode_matches(rule, title):
    spec = rule["episodes"].strip()
    if not spec:
        return True
    ranges = _parse_episode_filter(spec)
    if not ranges:
        return True
    episode = _episode_of(title)
    if episode is None:
        return False
    return any(low <= episode <= high for low, high in ranges)


def match_articles(rule, feeds):
    """在给定订阅文章列表中执行规则匹配，返回文章列表（不产生下载副作用）"""
    rule = _normalize(rule)
    result = []
    for feed in feeds:
        if rule["feedIds"] and feed["id"] not in rule["feedIds"]:
            continue
        for article in feed.get("articles") or []:
            title = article.get("title") or ""
            if not _title_matches(rule, title):
                continue
            if not _episode_matches(rule, title):
                continue
            result.append({
                "id": article.get("id"),
                "title": title,
                "downloadUrl": article.get("downloadUrl") or "",
                "feedId": feed["id"],
                "feedName": feed.get("name") or "",
                "publishedAt": int(article.get("publishedAt") or 0),
            })
    result.sort(key=lambda item: item["publishedAt"], reverse=True)
    return result


def matches(rule, only_new=False):
    """按规则逐条匹配订阅文章，返回文章列表（不产生下载副作用）"""
    rule = _normalize(rule)
    matched_ids = set(rule.get("_matched") or [])
    result = match_articles(rule, rss_store.list_feeds(with_data=True))
    if only_new:
        result = [item for item in result if item.get("id") not in matched_ids]
    return result


def _mark_read(items):
    """规则下载成功后把对应文章标记为已读（下载了视为已读）"""
    grouped = {}
    for item in items:
        grouped.setdefault(item.get("feedId"), []).append(item.get("id"))
    for feed_id, ids in grouped.items():
        try:
            rss_store.mark_read(feed_id, ids)
        except Exception as e:
            logger.warning(f"[rss] 标记已读失败 {feed_id}: {e}")


def run_rules(feed_ids=None):
    """对启用规则执行自动下载，返回本次新增的下载任务数"""
    from utils.downloader import builtin

    downloaded = 0
    with _lock:
        rules = _load()
        for name, rule in rules.items():
            if not rule.get("enabled"):
                continue
            if feed_ids and rule.get("feedIds"):
                if not set(feed_ids) & set(rule["feedIds"]):
                    continue
            candidates = matches(rule, only_new=True)
            if not candidates:
                continue
            selected = candidates[:20]
            urls = [item["downloadUrl"] for item in selected]
            save_path = rule.get("savePath") or _default_save_path(name)
            if save_path and not rule.get("savePath"):
                rule["savePath"] = save_path
            try:
                result = builtin.add_torrents(
                    urls,
                    save_path=save_path,
                    paused=bool(rule.get("addPaused")),
                )
                downloaded += result["added"]
            except Exception as e:
                logger.warning(f"[rss] 规则 {name} 自动下载失败: {e}")
                continue
            matched = list(rule.get("_matched") or [])
            matched.extend(item["id"] for item in selected)
            rule["_matched"] = matched[-500:]
            # 已自动下载的文章在订阅列表中显示为已读
            _mark_read(selected)
            logger.info(f"[rss] 规则 {name} 命中 {len(candidates)} 条，下载 {result['added']} 条")
        _save(rules)
    return downloaded
