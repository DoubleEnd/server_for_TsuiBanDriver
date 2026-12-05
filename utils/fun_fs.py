# 文件系统浏览：供管理员在部署机上选择保存目录
import logging
import os
import re
import shutil
import stat
import string

logger = logging.getLogger(__name__)

# Windows 目录名非法字符
_ILLEGAL_NAME_CHARS = set('<>:"/\\|?*')


def _disk_usage(path):
    """返回指定路径所在磁盘的容量信息（字节）"""
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    total = int(usage.total)
    used = int(usage.used)
    free = int(usage.free)
    percent = round(used / total * 100, 1) if total else 0
    return {"total": total, "used": used, "free": free, "percent": percent}


def list_roots():
    """列出所有磁盘/挂载点及其容量"""
    roots = []
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            path = f"{letter}:\\"
            if os.path.isdir(path):
                roots.append({
                    "name": f"{letter}:",
                    "path": path,
                    "disk": _disk_usage(path),
                })
        return roots

    # 非 Windows：根目录 + 常见挂载点
    candidates = ["/"]
    for base in ("/mnt", "/media", "/Volumes"):
        try:
            for name in os.listdir(base):
                candidates.append(os.path.join(base, name))
        except OSError:
            continue
    seen = set()
    for path in candidates:
        if path in seen or not os.path.isdir(path):
            continue
        seen.add(path)
        roots.append({
            "name": os.path.basename(path) or path,
            "path": path,
            "disk": _disk_usage(path),
        })
    return roots


def _drive_root(path):
    """路径所在磁盘的根，用于统计容量"""
    if os.name == "nt":
        drive = os.path.splitdrive(path)[0]
        return (drive + "\\") if drive else "\\"
    return "/"


def _normalize(path):
    text = str(path or "").strip()
    # 只输入盘符时补上根路径（D: -> D:\），否则会解析成该盘的当前目录
    if os.name == "nt" and re.fullmatch(r"[A-Za-z]:", text):
        text += "\\"
    return os.path.abspath(os.path.expanduser(os.path.expandvars(text)))


def _is_system_entry(entry):
    """判断是否为系统/隐藏目录（Windows 隐藏或系统属性，POSIX 点开头）"""
    try:
        if os.name == "nt":
            attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
            mask = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
            return bool(attrs & mask)
        return entry.name.startswith(".")
    except OSError:
        return False


# 可选列出文件时的数量上限，避免大目录撑爆响应
_MAX_LIST_FILES = 200


def list_dir(path, include_files=False):
    """列出目录下的子文件夹（可选包含文件）与所在磁盘容量"""
    target = _normalize(path)
    if not os.path.isdir(target):
        raise FileNotFoundError(target)

    dirs = []
    files = []
    files_truncated = False
    with os.scandir(target) as entries:
        for entry in entries:
            try:
                # 隐藏系统/隐藏目录与文件
                if _is_system_entry(entry):
                    continue
                if entry.is_dir():
                    dirs.append({"name": entry.name, "path": entry.path})
                elif include_files:
                    if len(files) >= _MAX_LIST_FILES:
                        files_truncated = True
                        continue
                    try:
                        size = entry.stat().st_size
                    except OSError:
                        size = 0
                    files.append({"name": entry.name, "size": size})
            except OSError:
                continue
    dirs.sort(key=lambda item: item["name"].lower())
    files.sort(key=lambda item: item["name"].lower())

    parent = os.path.dirname(target)
    if os.path.normcase(parent) == os.path.normcase(target):
        parent = None

    result = {
        "path": target,
        "parent": parent,
        "dirs": dirs,
        "disk": _disk_usage(_drive_root(target)),
    }
    if include_files:
        result["files"] = files
        result["filesTruncated"] = files_truncated
    return result


def create_dir(parent, name):
    """在指定目录下新建文件夹"""
    parent_path = _normalize(parent)
    if not os.path.isdir(parent_path):
        raise FileNotFoundError(parent_path)

    folder = str(name or "").strip().rstrip(" .")
    if not folder or folder in (".", ".."):
        raise ValueError("文件夹名称不能为空")
    if any(ch in _ILLEGAL_NAME_CHARS for ch in folder):
        raise ValueError("文件夹名称包含非法字符")

    target = os.path.join(parent_path, folder)
    os.mkdir(target)
    return {"name": folder, "path": target}
