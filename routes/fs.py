# 文件系统浏览：管理员在部署机上选择文件夹
import logging

from flask import Blueprint, request

from utils import fun_fs, fun_user
from utils.fun_response import success, error

logger = logging.getLogger(__name__)
fs_bp = Blueprint('fs', __name__)


def _require_admin():
    """仅允许管理员访问；不通过时返回错误响应"""
    username = request.args.get("username", "")
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        username = username or payload.get("username", "")
    if not fun_user.is_admin(username):
        return error("仅管理员可访问", 403)
    return None


@fs_bp.route("/fs/roots", methods=["GET"])
def fs_roots():
    """列出部署机的磁盘/挂载点及容量"""
    denied = _require_admin()
    if denied:
        return denied
    try:
        return success({"roots": fun_fs.list_roots()})
    except Exception as e:
        logger.error(f"[fs] 读取磁盘列表失败: {e}", exc_info=True)
        return error("读取磁盘列表失败", 500, msg=str(e))


@fs_bp.route("/fs/list", methods=["GET"])
def fs_list():
    """列出指定目录下的子文件夹与磁盘容量"""
    denied = _require_admin()
    if denied:
        return denied
    path = request.args.get("path", "")
    try:
        return success(fun_fs.list_dir(path))
    except FileNotFoundError:
        return error("目录不存在", 404)
    except PermissionError:
        return error("没有访问权限", 403)
    except OSError as e:
        logger.error(f"[fs] 读取目录失败: {e}", exc_info=True)
        return error("读取目录失败", 500, msg=str(e))


@fs_bp.route("/fs/mkdir", methods=["POST"])
def fs_mkdir():
    """在指定目录下新建文件夹"""
    denied = _require_admin()
    if denied:
        return denied
    data = request.json or {}
    try:
        return success(fun_fs.create_dir(data.get("path"), data.get("name")))
    except FileExistsError:
        return error("文件夹已存在", 400)
    except ValueError as e:
        return error(str(e), 400)
    except FileNotFoundError:
        return error("目录不存在", 404)
    except PermissionError:
        return error("没有访问权限", 403)
    except OSError as e:
        logger.error(f"[fs] 新建文件夹失败: {e}", exc_info=True)
        return error("新建文件夹失败", 500, msg=str(e))
