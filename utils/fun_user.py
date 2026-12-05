# 用户数据：按用户名分目录存储，落盘 data/users/<username>/{history,settings}.json
import logging
import os
import re
import threading
from datetime import datetime

from utils.config_manager import get_base_path, load_json_safe, save_json_safe
from utils.fun_scan import find_episode_by_file_id

logger = logging.getLogger(__name__)

_DATA_DIR_NAME = "data"
_USERS_DIR_NAME = "users"
# 旧版单文件用户数据（data/users.json），首次运行自动拆分到用户目录
_LEGACY_FILE_NAME = "users.json"
# 用户注册表：记录管理员与用户创建顺序（data/user_roles.json）
_ROLES_FILE_NAME = "user_roles.json"

# 目录名里不允许出现的字符（Windows 限制与控制字符），统一替换为下划线
_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# 历史文件是「读-改-写」整份文件，两个客户端同时保存时会互相覆盖（后写者丢掉前者的记录），
# 因此按用户在进程内串行；后端目前是 Flask 自带服务器的多线程单进程模型，进程内锁足够
_history_locks = {}
_history_locks_guard = threading.Lock()

# 用户注册表同样是读-改-写，需串行保护
_roles_lock = threading.RLock()


def _history_lock(name):
    """取某个用户历史文件的互斥锁"""
    with _history_locks_guard:
        lock = _history_locks.get(name)
        if lock is None:
            lock = threading.Lock()
            _history_locks[name] = lock
        return lock


def _read_history_file(name):
    """读取用户历史；文件存在但内容解析不出来时先备份再返回空

    否则会把一份（可能还能抢救的）历史直接当成空历史覆盖掉。
    """
    path = get_user_file(name, "history.json")
    try:
        history = _load_json(name, "history.json")
    except Exception as e:
        logger.error(f"[history] 读取历史失败: {e}")
        history = None
    if history is None:
        if os.path.isfile(path):
            backup = f"{path}.corrupt-{datetime.now().strftime('%Y%m%d%H%M%S')}"
            try:
                os.replace(path, backup)
                logger.warning(f"[history] 历史文件无法解析，已备份到 {backup}")
            except OSError as e:
                logger.error(f"[history] 备份损坏的历史文件失败: {e}")
        return {}
    return history if isinstance(history, dict) else {}


def get_users_dir():
    """用户数据根目录：data/users"""
    return os.path.join(get_base_path(), _DATA_DIR_NAME, _USERS_DIR_NAME)


def _dir_name(username):
    """用户名 -> 目录名：去掉首尾空白与非法文件名字符，避免建目录失败"""
    name = re.sub(r"\s+", " ", str(username or "").strip())
    return _ILLEGAL_CHARS.sub("_", name).strip(" .")


def get_user_dir(username):
    """某个用户的数据目录：data/users/<username>"""
    return os.path.join(get_users_dir(), _dir_name(username))


def get_user_file(username, filename):
    """某个用户的数据文件路径，如 history.json / settings.json / conversations.json

    供其他模块（如 AI 对话）复用同一套按账号分目录的存储结构。
    """
    return os.path.join(get_user_dir(username), filename)


def _normalize_username(username):
    return str(username or "").strip()


def _load_json(username, filename):
    """读取用户目录下的 json，不存在返回 None"""
    return load_json_safe(get_user_file(username, filename))


def _save_json(username, filename, data):
    return save_json_safe(get_user_file(username, filename), data)


def _legacy_users_path():
    return os.path.join(get_base_path(), _DATA_DIR_NAME, _LEGACY_FILE_NAME)


def primary_username():
    """主账号名：旧数据里的第一个用户

    用于把历史遗留的全局数据（如 AI 对话）归属到主账号。
    """
    for path in (_legacy_users_path(), _legacy_users_path() + ".migrated"):
        if not os.path.isfile(path):
            continue
        data = load_json_safe(path)
        if isinstance(data, dict):
            for name in data.keys():
                return str(name)
    return ""


def _roles_path():
    return os.path.join(get_base_path(), _DATA_DIR_NAME, _ROLES_FILE_NAME)


def _load_roles():
    """读取用户注册表，结构 {admin: 用户名, users: {用户名: {created_at}}}"""
    path = _roles_path()
    data = load_json_safe(path) if os.path.isfile(path) else None
    if not isinstance(data, dict):
        data = {}
    users = data.get("users")
    if not isinstance(users, dict):
        users = {}
    return {"admin": str(data.get("admin") or ""), "users": users}


def _save_roles(data):
    return save_json_safe(_roles_path(), data)


def _user_dir_names():
    """已有用户目录名，按创建时间升序（Windows 的 getctime 即创建时间）"""
    root = get_users_dir()
    try:
        names = [name for name in os.listdir(root) if os.path.isdir(os.path.join(root, name))]
    except OSError:
        return []

    def _created(name):
        try:
            return os.path.getctime(os.path.join(root, name))
        except OSError:
            return float("inf")

    return sorted(names, key=_created)


def _guess_admin():
    """首次升级到角色体系时推断管理员：优先旧版主账号，其次最早创建的用户目录"""
    legacy = _dir_name(primary_username())
    if legacy:
        return legacy
    names = _user_dir_names()
    return names[0] if names else ""


def _ensure_roles():
    """确保注册表存在；仅首次创建或缺少管理员时扫描已有用户目录"""
    exists = os.path.isfile(_roles_path())
    data = _load_roles()
    changed = not exists
    if not exists:
        # 升级到角色体系：把已有用户目录登记进来，并推断管理员
        for name in _user_dir_names():
            data["users"][name] = {}
    if not data["admin"]:
        admin = _guess_admin()
        if admin:
            data["admin"] = admin
            changed = True
            logger.info(f"[user] 已将 {admin} 识别为管理员")
    if changed:
        _save_roles(data)
    return data


def register_user(username):
    """登记用户；第一个创建的用户自动成为管理员，返回当前管理员名"""
    name = _dir_name(username)
    if not name:
        return ""
    with _roles_lock:
        data = _ensure_roles()
        if name not in data["users"]:
            data["users"][name] = {
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            if not data["admin"]:
                data["admin"] = name
                logger.info(f"[user] 第一个用户 {name} 已设为管理员")
            _save_roles(data)
        return data["admin"]


def get_admin_username():
    """当前管理员用户名（未创建任何用户时为空串）"""
    with _roles_lock:
        return _ensure_roles()["admin"]


def is_admin(username):
    """判断指定用户名是否为管理员"""
    name = _dir_name(username)
    if not name:
        return False
    return get_admin_username() == name


def migrate_legacy_users():
    """把旧版单文件用户数据（data/users.json）拆分到 data/users/<username>/

    已存在的新文件不覆盖；迁移完成后把旧文件改名为 users.json.migrated，避免重复执行。
    """
    legacy = _legacy_users_path()
    if not os.path.isfile(legacy):
        return
    data = load_json_safe(legacy)
    if isinstance(data, dict):
        for name, user in data.items():
            if not isinstance(user, dict):
                continue
            history = user.get("history") or {}
            settings = user.get("settings") or {}
            if history and not os.path.isfile(get_user_file(name, "history.json")):
                _save_json(name, "history.json", history)
            if settings and not os.path.isfile(get_user_file(name, "settings.json")):
                _save_json(name, "settings.json", settings)
    try:
        os.replace(legacy, legacy + ".migrated")
    except OSError as e:
        logger.warning(f"[user] 旧用户数据改名失败: {e}")
    logger.info("[user] 已将旧用户数据（data/users.json）拆分到 data/users/<username>/")


def get_user_data(username):
    """返回指定用户的完整数据（history/settings），用户不存在时返回空结构"""
    name = _normalize_username(username)
    if not name:
        return {"username": "", "history": {}, "settings": {}}
    # 用户第一次带着用户名访问即视为创建，第一个用户成为管理员
    register_user(name)
    history = _load_json(name, "history.json")
    settings = _load_json(name, "settings.json")
    return {
        "username": name,
        "history": history if isinstance(history, dict) else {},
        "settings": settings if isinstance(settings, dict) else {},
    }


def get_history(username, video_id=None):
    """观看历史：结构为 {animeId: {集数: {position, duration, updatedAt}}}

    video_id 传入时只返回该视频文件对应剧集的记录（用于续播）；否则返回整份历史。
    """
    history = get_user_data(username)["history"]
    if not video_id:
        return history
    return get_record_by_video_id(username, video_id)


def get_record_by_video_id(username, video_id):
    """按视频文件 ID 定位所属番剧与集数，返回该集的观看记录（不存在返回空字典）"""
    episode = find_episode_by_file_id(video_id)
    if not episode or not episode.get("AnimeId"):
        return {}
    history = get_user_data(username)["history"]
    return (history.get(str(episode["AnimeId"])) or {}).get(str(episode["EpisodeKey"])) or {}


def record_history(username, video_id, position=0, duration=0):
    """记录观看历史：只保存 animeId → 集数 → 播放进度 / 观看时间

    打开播放页即视为已观看（存在记录即视为看过），不保存文件名等无关数据。
    视频文件 ID 仅用于内部定位所属番剧与集数，不会被写入历史。
    """
    name = _normalize_username(username)
    if not name or not video_id:
        return None
    register_user(name)

    episode = find_episode_by_file_id(video_id)
    if not episode or not episode.get("AnimeId"):
        # 不在本地番剧库中的文件不记录
        return None

    def _to_seconds(value):
        try:
            return max(0.0, float(value or 0))
        except (TypeError, ValueError):
            return 0.0

    anime_id = str(episode["AnimeId"])
    episode_key = str(episode["EpisodeKey"])

    record = {
        "position": _to_seconds(position),
        "duration": _to_seconds(duration),
        "updatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    # 读-改-写放在同一把锁里，避免两个客户端同时保存时后写的人丢掉前者的记录
    with _history_lock(_dir_name(name)):
        history = _read_history_file(name)
        history.setdefault(anime_id, {})[episode_key] = record
        _save_json(name, "history.json", history)
    return {"animeId": anime_id, "episodeKey": episode_key, **record}


def save_user_settings(username, settings):
    """保存该用户的个性化设置（lang/弹幕/时间表等，值为浏览器里的原始字符串）"""
    name = _normalize_username(username)
    if not name:
        return False
    register_user(name)
    if not isinstance(settings, dict):
        return False
    return _save_json(name, "settings.json", {str(k): str(v) for k, v in settings.items()})


def get_read_marks(username):
    """首页卡片的「新」标签已读记录：{animeId: 已读时间}

    与观看历史分开存放（read_marks.json），避免把「打开过番剧」和「看过哪一集」混在一起。
    """
    name = _normalize_username(username)
    if not name:
        return {}
    marks = _load_json(name, "read_marks.json")
    return marks if isinstance(marks, dict) else {}


def mark_anime_read(username, anime_id):
    """把某部番剧标记为已读（首页卡片的「新」标签随之消失）"""
    name = _normalize_username(username)
    anime_id = str(anime_id or "").strip()
    if not name or not anime_id:
        return None
    register_user(name)
    read_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 与历史记录共用同一把用户锁：同样是读-改-写整份文件
    with _history_lock(_dir_name(name)):
        marks = get_read_marks(name)
        marks[anime_id] = read_at
        _save_json(name, "read_marks.json", marks)
    return {"animeId": anime_id, "readAt": read_at}


migrate_legacy_users()
