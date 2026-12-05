# 全局代理配置：统一管理除 BT 上传/下载以外的请求代理开关与路由
# 存储于 config/proxy_config.json；BT 是否走代理也在本配置中单独开关
import os
import threading

from utils.config_manager import get_config_path, load_json_safe, save_json_safe

_PROXY_CONFIG_PATH = get_config_path("proxy_config.json")

# 可按功能单独关闭代理的请求路由
DEFAULT_ROUTES = {
    "search": True,  # 搜索 / 番剧信息
    "ai": True,      # AI 对话
}

DEFAULT_PROXY_CONFIG = {
    "enabled": False,
    "protocol": "http",
    "host": "",
    "port": "",
    "routes": dict(DEFAULT_ROUTES),
    "torrent": False,  # 内置下载器 BT 上传/下载是否走代理
}

_lock = threading.RLock()


def _migrate_from_legacy():
    """首次启用时从旧的搜索配置 / 下载器配置迁移"""
    search = load_json_safe(get_config_path("search_config.json")) or {}
    downloader = load_json_safe(get_config_path("downloader_config.json")) or {}
    return {
        "enabled": bool(search.get("proxy_enabled")),
        "protocol": str(search.get("proxy_protocol") or "http").lower(),
        "host": str(search.get("proxy_host") or "").strip(),
        "port": str(search.get("proxy_port") or "").strip(),
        "routes": dict(DEFAULT_ROUTES),
        # 旧版下载器代理选择「系统/软件」时视为开启 BT 代理
        "torrent": downloader.get("proxy_mode") in ("system", "software"),
    }


def _normalize(data):
    result = dict(DEFAULT_PROXY_CONFIG)
    result.update(data or {})

    routes = dict(DEFAULT_ROUTES)
    routes.update(result.get("routes") or {})
    result["routes"] = {key: bool(routes.get(key, True)) for key in DEFAULT_ROUTES}

    result["enabled"] = bool(result.get("enabled"))
    result["torrent"] = bool(result.get("torrent"))
    protocol = str(result.get("protocol") or "http").lower()
    result["protocol"] = protocol if protocol in ("http", "socks5") else "http"
    result["host"] = str(result.get("host") or "").strip()
    result["port"] = str(result.get("port") or "").strip()
    return result


def get_proxy_config():
    with _lock:
        raw = load_json_safe(_PROXY_CONFIG_PATH) if os.path.exists(_PROXY_CONFIG_PATH) else None
        if not isinstance(raw, dict) or not raw:
            raw = _normalize(_migrate_from_legacy())
            save_json_safe(_PROXY_CONFIG_PATH, raw)
            return raw
        config = _normalize(raw)
        if config != raw:
            save_json_safe(_PROXY_CONFIG_PATH, config)
        return config


def save_proxy_config(data):
    """保存代理配置：未提交的字段沿用旧值"""
    with _lock:
        current = get_proxy_config()
        merged = dict(current)
        data = data or {}
        for key in ("enabled", "protocol", "host", "port", "torrent"):
            if key in data:
                merged[key] = data[key]
        if isinstance(data.get("routes"), dict):
            routes = dict(current["routes"])
            routes.update(data["routes"])
            merged["routes"] = routes
        config = _normalize(merged)
        save_json_safe(_PROXY_CONFIG_PATH, config)
        return config


def proxy_url():
    """当前代理地址；未启用或地址不完整时返回空字符串"""
    config = get_proxy_config()
    host = config["host"]
    port = config["port"]
    if not config["enabled"] or not host or not port:
        return ""
    if config["protocol"] == "socks5":
        return f"socks5h://{host}:{port}"
    return f"http://{host}:{port}"


def request_proxies(route=None):
    """requests 的 proxies 参数

    route 为 None 表示不受功能路由限制（RSS、种子文件下载）；
    否则需同时满足全局开关与该路由开关。显式空值可屏蔽系统环境代理。
    """
    config = get_proxy_config()
    if config["enabled"] and route and not config["routes"].get(route, True):
        return {"http": None, "https": None}
    url = proxy_url()
    if not url:
        return {"http": None, "https": None}
    return {"http": url, "https": url}


def torrent_proxy_url():
    """BT 上传/下载使用的代理地址；未开启时为空"""
    if not get_proxy_config().get("torrent"):
        return ""
    return proxy_url()
