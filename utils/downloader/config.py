# 下载器配置：内置 libtorrent 与外部 qBittorrent 二选一
# 未绑定外部 qBittorrent 时默认使用内置下载器
import os

from utils.config_manager import get_base_path, get_config_path, load_json_safe, save_json_safe

_DOWNLOADER_CONFIG_PATH = get_config_path("downloader_config.json")
_URL_CONFIG_PATH = get_config_path("url_config.json")

PROVIDER_BUILTIN = "builtin"
PROVIDER_QBITTORRENT = "qbittorrent"

# 下载器代理模式：none 直连（默认）、system 使用系统代理、software 使用软件自身代理
MODE_NONE = "none"
MODE_SYSTEM = "system"
MODE_SOFTWARE = "software"
PROXY_MODES = (MODE_NONE, MODE_SYSTEM, MODE_SOFTWARE)

DEFAULT_EXTERNAL = {
    "host": "",
    "port": 8080,
    "username": "",
    "password": "",
}

DEFAULT_DOWNLOADER_CONFIG = {
    "provider": PROVIDER_BUILTIN,
    "save_path": "",
    "listen_port": 6881,
    "download_limit": 0,  # KB/s，0 表示不限速
    "upload_limit": 0,
    "seed_enabled": True,
    "rss_refresh_minutes": 15,
    "proxy_mode": MODE_NONE,
    "external": dict(DEFAULT_EXTERNAL),
}


def _default_save_path():
    return os.path.join(get_base_path(), "downloads")


def _migrate_from_url_config():
    """首次创建配置时，把旧版 url_config.json 里的 qBittorrent 绑定信息迁过来"""
    legacy = load_json_safe(_URL_CONFIG_PATH) or {}
    if not legacy.get("qBittorrent_enabled"):
        return None
    host = str(legacy.get("qBittorrent_host") or "").strip()
    if not host:
        return None
    config = dict(DEFAULT_DOWNLOADER_CONFIG)
    config["provider"] = PROVIDER_QBITTORRENT
    config["external"] = {
        "host": host,
        "port": int(legacy.get("qBittorrent_port") or 8080),
        "username": str(legacy.get("qBittorrent_username") or ""),
        "password": str(legacy.get("qBittorrent_password") or ""),
    }
    return config


def _normalize(config):
    """补全缺失字段并纠正非法值"""
    result = dict(DEFAULT_DOWNLOADER_CONFIG)
    result.update(config or {})

    external = dict(DEFAULT_EXTERNAL)
    external.update(result.get("external") or {})
    try:
        external["port"] = int(external.get("port") or 8080)
    except (TypeError, ValueError):
        external["port"] = 8080
    result["external"] = external

    if result.get("provider") not in (PROVIDER_BUILTIN, PROVIDER_QBITTORRENT):
        result["provider"] = PROVIDER_BUILTIN
    if not str(result.get("save_path") or "").strip():
        result["save_path"] = _default_save_path()

    for key, default in (("listen_port", 6881), ("download_limit", 0),
                         ("upload_limit", 0), ("rss_refresh_minutes", 15)):
        try:
            result[key] = int(result.get(key))
        except (TypeError, ValueError):
            result[key] = default
    result["listen_port"] = max(1024, min(65535, result["listen_port"]))
    result["download_limit"] = max(0, result["download_limit"])
    result["upload_limit"] = max(0, result["upload_limit"])
    result["rss_refresh_minutes"] = max(1, result["rss_refresh_minutes"])
    result["seed_enabled"] = bool(result.get("seed_enabled", True))
    if result.get("proxy_mode") not in PROXY_MODES:
        result["proxy_mode"] = MODE_NONE
    return result


def get_downloader_config():
    """读取配置；文件不存在时创建（并尝试从旧 qBittorrent 配置迁移）"""
    if not os.path.exists(_DOWNLOADER_CONFIG_PATH):
        migrated = _migrate_from_url_config()
        config = _normalize(migrated or DEFAULT_DOWNLOADER_CONFIG)
        save_json_safe(_DOWNLOADER_CONFIG_PATH, config)
        return config

    raw = load_json_safe(_DOWNLOADER_CONFIG_PATH) or {}
    config = _normalize(raw)
    if config != raw:
        save_json_safe(_DOWNLOADER_CONFIG_PATH, config)
    return config


def save_downloader_config(data):
    """保存配置：未提交的字段沿用旧值"""
    current = get_downloader_config()
    merged = dict(current)
    for key in ("provider", "save_path", "listen_port", "download_limit",
                "upload_limit", "seed_enabled", "rss_refresh_minutes", "proxy_mode"):
        if key in data:
            merged[key] = data[key]
    if isinstance(data.get("external"), dict):
        external = dict(current["external"])
        external.update(data["external"])
        merged["external"] = external

    config = _normalize(merged)
    save_json_safe(_DOWNLOADER_CONFIG_PATH, config)
    return config


def active_provider():
    """当前实际生效的下载器：外部 qBittorrent 配置完整时才使用它，否则用内置"""
    config = get_downloader_config()
    external = config.get("external") or {}
    if (
        config.get("provider") == PROVIDER_QBITTORRENT
        and str(external.get("host") or "").strip()
        and external.get("port")
    ):
        return PROVIDER_QBITTORRENT
    return PROVIDER_BUILTIN


def external_base_url():
    external = get_downloader_config().get("external") or {}
    return f"http://{external.get('host')}:{external.get('port')}/api/v2/"
