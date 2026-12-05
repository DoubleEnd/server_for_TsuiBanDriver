# 单实例保护：同一个部署目录只允许运行一个后端进程
# 通过锁文件 + 操作系统文件锁实现，进程异常退出时锁会自动释放
import atexit
import logging
import os
import sys

from utils.config_manager import get_config_path

logger = logging.getLogger(__name__)

_LOCK_PATH = get_config_path("server.lock")
_lock_handle = None


def _try_lock(handle):
    """尝试对锁文件加非阻塞独占锁"""
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def acquire():
    """获取单实例锁；已有实例在运行时返回 False"""
    global _lock_handle
    if _lock_handle is not None:
        return True

    try:
        os.makedirs(os.path.dirname(_LOCK_PATH), exist_ok=True)
        handle = open(_LOCK_PATH, "a+")
    except OSError as e:
        # 锁文件不可创建时不阻止启动，避免只读目录导致服务完全起不来
        logger.warning(f"[instance] 无法创建锁文件 {_LOCK_PATH}: {e}")
        return True

    if not _try_lock(handle):
        handle.close()
        return False

    # 写入当前 PID，便于排查；锁已持有，不会与其他进程交叉写
    try:
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
    except OSError:
        pass

    _lock_handle = handle
    atexit.register(release)
    logger.info(f"[instance] 已获取单实例锁 {_LOCK_PATH} (PID {os.getpid()})")
    return True


def release():
    """释放单实例锁（重启前需要显式调用，因为 os._exit 不触发 atexit）"""
    global _lock_handle
    handle = _lock_handle
    if handle is None:
        return
    _lock_handle = None
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        handle.close()
    except OSError:
        pass
    logger.info("[instance] 已释放单实例锁")


def notify_already_running():
    """提示用户已有实例在运行（Windows 下弹窗，便于双击启动时看到）"""
    message = "检测到另一个后端实例正在运行，本进程将退出。"
    logger.error(f"[instance] {message}")
    print(message, file=sys.stderr)
    if os.name == "nt":
        try:
            import ctypes

            # MB_OK | MB_ICONINFORMATION
            ctypes.windll.user32.MessageBoxW(0, message, "TsuiBanDriver", 0x40)
        except Exception:
            pass
