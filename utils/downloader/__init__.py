# 下载器统一入口：内置 libtorrent 与外部 qBittorrent 由配置切换
# 外部未配置时一律回落到内置下载器
import logging

from utils.downloader import config as downloader_config

logger = logging.getLogger(__name__)


def provider_name():
    return downloader_config.active_provider()


def _impl():
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client
    from utils.downloader import builtin
    return builtin


def status():
    config = downloader_config.get_downloader_config()
    try:
        return _impl().status()
    except Exception as e:
        logger.warning(f"[downloader] 获取状态失败: {e}")
        return {
            "provider": provider_name(),
            "name": "qBittorrent" if provider_name() == "qbittorrent" else "内置下载器",
            "version": "",
            "webApiVersion": "",
            "savePath": config["save_path"],
            "listenPort": config["listen_port"],
            "downloadLimit": config["download_limit"],
            "uploadLimit": config["upload_limit"],
            "seedEnabled": config["seed_enabled"],
            "torrentCount": 0,
            "error": str(e),
        }


# ---------- 种子 ----------

def list_torrents():
    return _impl().list_torrents()


def add_torrents(urls, save_path="", paused=False):
    return _impl().add_torrents(urls, save_path=save_path, paused=paused)


def torrent_action(hashes, action, enabled=None):
    return _impl().torrent_action(hashes, action, enabled=enabled)


def remove_torrents(hashes, delete_files=False):
    return _impl().remove_torrents(hashes, delete_files=delete_files)


def set_location(hashes, location):
    return _impl().set_location(hashes, location)


# ---------- RSS ----------

def list_feeds(with_data=True):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.list_feeds(with_data=with_data)
    from utils.downloader import rss_store
    return rss_store.list_feeds(with_data=with_data)


def add_feed(url, name=""):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.add_feed(url, name=name)
    from utils.downloader import rss_fetch, rss_store
    feed = rss_store.add_feed(url, name=name)
    try:
        rss_fetch.refresh_feeds([feed["id"]])
    except Exception as e:
        logger.warning(f"[downloader] 新增订阅后首次抓取失败: {e}")
    return feed


def rename_feed(feed_id, name):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.rename_feed(feed_id, name)
    from utils.downloader import rss_store
    return rss_store.rename_feed(feed_id, name)


def remove_feeds(feed_ids):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.remove_feeds(feed_ids)
    from utils.downloader import rss_store
    return rss_store.remove_feeds(feed_ids)


def refresh_feeds(feed_ids=None):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.refresh_feeds(feed_ids)
    from utils.downloader import rss_fetch
    return rss_fetch.refresh_feeds(feed_ids)


def mark_read(feed_id, article_ids=None):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.mark_read(feed_id, article_ids)
    from utils.downloader import rss_store
    return rss_store.mark_read(feed_id, article_ids)


# ---------- 规则 ----------

def list_rules():
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.list_rules()
    from utils.downloader import rules
    return rules.list_rules()


def save_rule(name, rule):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.save_rule(name, rule)
    from utils.downloader import rules
    return rules.save_rule(name, rule)


def remove_rule(name):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.remove_rule(name)
    from utils.downloader import rules
    return rules.remove_rule(name)


def rule_matches(rule):
    if provider_name() == "qbittorrent":
        from utils.downloader import qb_client
        return qb_client.rule_matches(rule)
    from utils.downloader import rules
    return rules.matches(rule)


# ---------- 生命周期 ----------

def incomplete_paths():
    """未完成文件清单：仅内置下载器需要（qB 用 .!qB 后缀隔离）"""
    if provider_name() != "builtin":
        return set()
    from utils.downloader import builtin
    return builtin.incomplete_paths()


def start_background():
    if provider_name() != "builtin":
        return
    from utils.downloader import builtin, rss_fetch
    builtin.start_background()
    rss_fetch.start_scheduler()


def apply_config():
    """保存下载器配置后调用：让会话与调度器跟随配置切换"""
    from utils.downloader import builtin, qb_client
    if provider_name() == "builtin":
        builtin.start_background()
        builtin.apply_config()
        from utils.downloader import rss_fetch
        rss_fetch.start_scheduler()
    else:
        builtin.shutdown()
        qb_client.reset_session()


def shutdown():
    from utils.downloader import builtin
    builtin.shutdown()
