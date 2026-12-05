# 下载器路由：内置 libtorrent / 外部 qBittorrent 的统一接口
# 接口按领域拆分，不再提供 /everything 这类通用透传
import logging

from flask import Blueprint, request

from utils import downloader as fun_downloader
from utils.downloader import config as downloader_config
from utils.downloader import qb_client
from utils.fun_config import get_app_info
from utils.fun_response import success, error

logger = logging.getLogger(__name__)
downloader_bp = Blueprint("downloader", __name__)


def _json_body():
    return request.json or {}


def _hashes(data):
    hashes = data.get("hashes") or []
    if isinstance(hashes, str):
        hashes = [item for item in hashes.split("|") if item]
    return [str(item) for item in hashes if item]


# ============ 下载器状态与配置 ============

@downloader_bp.route("/downloader/status", methods=["GET"])
def get_status():
    try:
        return success(fun_downloader.status())
    except Exception as e:
        logger.error(f"[downloader/status] 异常: {e}", exc_info=True)
        return error("获取下载器状态失败", 500, msg=str(e))


@downloader_bp.route("/downloader/config", methods=["GET"])
def get_config():
    return success(downloader_config.get_downloader_config())


@downloader_bp.route("/downloader/config", methods=["POST"])
def save_config():
    try:
        config = downloader_config.save_downloader_config(_json_body())
        fun_downloader.apply_config()
        logger.info(f"[downloader/config] 已保存，当前下载器: {config['provider']}")
        return success(config)
    except Exception as e:
        logger.error(f"[downloader/config] 异常: {e}", exc_info=True)
        return error("保存下载器配置失败", 500, msg=str(e))


@downloader_bp.route("/downloader/test", methods=["POST"])
def test_connection():
    data = _json_body()
    host = str(data.get("host") or "").strip()
    port = str(data.get("port") or "").strip()
    if not host or not port:
        return error("缺少必要参数", 400, msg="主机和端口不能为空")
    try:
        qb_client.test_connection(host, port, data.get("username"), data.get("password"))
        return success(None, msg="连接成功")
    except Exception as e:
        return error("qBittorrent 连接失败", 500, msg=str(e))


# ============ 种子 ============

@downloader_bp.route("/torrents", methods=["GET"])
def get_torrents():
    try:
        return success(fun_downloader.list_torrents())
    except Exception as e:
        logger.error(f"[torrents] 获取列表失败: {e}", exc_info=True)
        return error("获取下载任务失败", 500, msg=str(e))


@downloader_bp.route("/torrents", methods=["POST"])
def add_torrents():
    data = _json_body()
    urls = data.get("urls") or []
    if isinstance(urls, str):
        urls = [item for item in urls.split("\n") if item.strip()]
    urls = [str(item).strip() for item in urls if str(item).strip()]
    if not urls:
        return error("缺少必要参数", 400, msg="下载链接不能为空")
    try:
        result = fun_downloader.add_torrents(
            urls,
            save_path=str(data.get("savePath") or "").strip(),
            paused=bool(data.get("paused")),
        )
        return success(result)
    except Exception as e:
        logger.error(f"[torrents] 添加任务失败: {e}", exc_info=True)
        return error("添加下载任务失败", 500, msg=str(e))


@downloader_bp.route("/torrents/action", methods=["POST"])
def torrent_action():
    data = _json_body()
    hashes = _hashes(data)
    action = str(data.get("action") or "")
    if not hashes or not action:
        return error("缺少必要参数", 400, msg="hashes 与 action 不能为空")
    try:
        affected = fun_downloader.torrent_action(hashes, action, enabled=data.get("enabled"))
        if not affected:
            return error("没有可操作的任务", 404, msg="种子不存在")
        return success({"affected": affected})
    except Exception as e:
        logger.error(f"[torrents/action] 操作失败: {e}", exc_info=True)
        return error("操作下载任务失败", 500, msg=str(e))


@downloader_bp.route("/torrents/remove", methods=["POST"])
def remove_torrents():
    data = _json_body()
    hashes = _hashes(data)
    if not hashes:
        return error("缺少必要参数", 400, msg="hashes 不能为空")
    try:
        affected = fun_downloader.remove_torrents(hashes, delete_files=bool(data.get("deleteFiles")))
        return success({"affected": affected})
    except Exception as e:
        logger.error(f"[torrents/remove] 删除失败: {e}", exc_info=True)
        return error("删除下载任务失败", 500, msg=str(e))


@downloader_bp.route("/torrents/location", methods=["POST"])
def set_location():
    data = _json_body()
    hashes = _hashes(data)
    location = str(data.get("location") or "").strip()
    if not hashes or not location:
        return error("缺少必要参数", 400, msg="hashes 与 location 不能为空")
    try:
        return success({"affected": fun_downloader.set_location(hashes, location)})
    except Exception as e:
        logger.error(f"[torrents/location] 移动失败: {e}", exc_info=True)
        return error("移动保存位置失败", 500, msg=str(e))


# ============ RSS 订阅 ============

@downloader_bp.route("/rss/feeds", methods=["GET"])
def get_feeds():
    with_data = str(request.args.get("withData", "true")).lower() not in ("false", "0")
    try:
        return success(fun_downloader.list_feeds(with_data=with_data))
    except Exception as e:
        logger.error(f"[rss/feeds] 获取失败: {e}", exc_info=True)
        return error("获取订阅失败", 500, msg=str(e))


@downloader_bp.route("/rss/feeds", methods=["POST"])
def add_feed():
    data = _json_body()
    url = str(data.get("url") or "").strip()
    if not url:
        return error("缺少必要参数", 400, msg="订阅链接不能为空")
    try:
        feed = fun_downloader.add_feed(url, name=str(data.get("name") or "").strip())
        return success(feed)
    except ValueError as e:
        return error("添加订阅失败", 400, msg=str(e))
    except Exception as e:
        logger.error(f"[rss/feeds] 添加失败: {e}", exc_info=True)
        return error("添加订阅失败", 500, msg=str(e))


@downloader_bp.route("/rss/feeds/rename", methods=["POST"])
def rename_feed():
    data = _json_body()
    feed_id = str(data.get("id") or "").strip()
    name = str(data.get("name") or "").strip()
    if not feed_id or not name:
        return error("缺少必要参数", 400, msg="id 与 name 不能为空")
    try:
        return success(fun_downloader.rename_feed(feed_id, name))
    except ValueError as e:
        return error("重命名订阅失败", 400, msg=str(e))
    except Exception as e:
        logger.error(f"[rss/feeds/rename] 失败: {e}", exc_info=True)
        return error("重命名订阅失败", 500, msg=str(e))


@downloader_bp.route("/rss/feeds/remove", methods=["POST"])
def remove_feeds():
    ids = _json_body().get("ids") or []
    if not ids:
        return error("缺少必要参数", 400, msg="ids 不能为空")
    try:
        return success({"removed": fun_downloader.remove_feeds(ids)})
    except Exception as e:
        logger.error(f"[rss/feeds/remove] 失败: {e}", exc_info=True)
        return error("删除订阅失败", 500, msg=str(e))


@downloader_bp.route("/rss/feeds/refresh", methods=["POST"])
def refresh_feeds():
    ids = _json_body().get("ids") or None
    try:
        return success(fun_downloader.refresh_feeds(ids))
    except Exception as e:
        logger.error(f"[rss/feeds/refresh] 失败: {e}", exc_info=True)
        return error("刷新订阅失败", 500, msg=str(e))


@downloader_bp.route("/rss/articles/read", methods=["POST"])
def mark_articles_read():
    data = _json_body()
    feed_id = str(data.get("feedId") or "").strip()
    if not feed_id:
        return error("缺少必要参数", 400, msg="feedId 不能为空")
    try:
        affected = fun_downloader.mark_read(feed_id, data.get("articleIds") or None)
        return success({"affected": affected})
    except ValueError as e:
        return error("标记已读失败", 400, msg=str(e))
    except Exception as e:
        logger.error(f"[rss/articles/read] 失败: {e}", exc_info=True)
        return error("标记已读失败", 500, msg=str(e))


# ============ RSS 自动下载规则 ============

@downloader_bp.route("/rss/rules", methods=["GET"])
def get_rules():
    try:
        return success(fun_downloader.list_rules())
    except Exception as e:
        logger.error(f"[rss/rules] 获取失败: {e}", exc_info=True)
        return error("获取下载规则失败", 500, msg=str(e))


@downloader_bp.route("/rss/rules", methods=["POST"])
def save_rule():
    data = _json_body()
    name = str(data.get("name") or "").strip()
    if not name:
        return error("缺少必要参数", 400, msg="规则名称不能为空")
    try:
        return success(fun_downloader.save_rule(name, data.get("rule") or {}))
    except ValueError as e:
        return error("保存下载规则失败", 400, msg=str(e))
    except Exception as e:
        logger.error(f"[rss/rules] 保存失败: {e}", exc_info=True)
        return error("保存下载规则失败", 500, msg=str(e))


@downloader_bp.route("/rss/rules/remove", methods=["POST"])
def remove_rule():
    name = str(_json_body().get("name") or "").strip()
    if not name:
        return error("缺少必要参数", 400, msg="规则名称不能为空")
    try:
        fun_downloader.remove_rule(name)
        return success()
    except ValueError as e:
        return error("删除下载规则失败", 404, msg=str(e))
    except Exception as e:
        logger.error(f"[rss/rules/remove] 失败: {e}", exc_info=True)
        return error("删除下载规则失败", 500, msg=str(e))


@downloader_bp.route("/rss/rules/matches", methods=["POST"])
def rule_matches():
    rule = _json_body().get("rule") or {}
    try:
        return success(fun_downloader.rule_matches(rule))
    except Exception as e:
        logger.error(f"[rss/rules/matches] 失败: {e}", exc_info=True)
        return error("获取匹配种子失败", 500, msg=str(e))


# ============ 版本信息 ============

@downloader_bp.route("/allVersion", methods=["GET"])
def all_version():
    app_info = get_app_info()
    try:
        info = fun_downloader.status()
        version, api_version = info.get("version") or "", info.get("webApiVersion") or ""
    except Exception:
        version, api_version = "", ""
    for item in app_info:
        if item["name"] == "下载器版本":
            item["value"] = version
        if item["name"] == "下载器接口版本":
            item["value"] = api_version
    return success({"app_info": app_info})
