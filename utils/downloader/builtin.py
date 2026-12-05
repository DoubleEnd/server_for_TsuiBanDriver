# 内置下载器：libtorrent 会话、种子生命周期、未完成文件清单
# 说明：libtorrent 直接按最终文件名稀疏落盘，没有 qBittorrent 的 .!qB 后缀，
#      因此媒体库扫描需要按「未完成种子包含的文件路径」精确跳过。
import logging
import os
import threading
import time

from utils.config_manager import get_base_path, load_json_safe, save_json_safe
from utils.downloader import proxy as proxy_helper
from utils.downloader.config import get_downloader_config

try:
    import libtorrent as lt
except ImportError:  # 源码环境未安装时给出明确提示，不影响其他功能
    lt = None

logger = logging.getLogger(__name__)

_lock = threading.RLock()
_session = None
_alert_thread = None
_stop = threading.Event()
_handles = {}          # infohash -> torrent_handle
_moving = set()        # 正在移动存储的 infohash
_store = {"torrents": {}}  # infohash -> 元信息（保存路径、添加时间、暂停状态等）

_RESUME_INTERVAL = 120  # 周期性保存续传数据的间隔（秒）


# ---------- 路径与持久化 ----------

def _data_dir():
    return os.path.join(get_base_path(), "data", "downloader")


def _store_path():
    return os.path.join(_data_dir(), "torrents.json")


def _resume_dir():
    return os.path.join(_data_dir(), "resume")


def _torrent_dir():
    return os.path.join(_data_dir(), "torrents")


def _ensure_dirs():
    for path in (_data_dir(), _resume_dir(), _torrent_dir()):
        os.makedirs(path, exist_ok=True)


def _load_store():
    data = load_json_safe(_store_path()) or {}
    torrents = data.get("torrents")
    _store["torrents"] = torrents if isinstance(torrents, dict) else {}


def _save_store():
    save_json_safe(_store_path(), _store)


def _resume_path(infohash):
    return os.path.join(_resume_dir(), f"{infohash}.fastresume")


def _torrent_path(infohash):
    return os.path.join(_torrent_dir(), f"{infohash}.torrent")


# ---------- 会话 ----------

def _session_settings(config):
    settings = {
        "listen_interfaces": f"0.0.0.0:{config['listen_port']}",
        "download_rate_limit": int(config["download_limit"]) * 1024,
        "upload_rate_limit": int(config["upload_limit"]) * 1024,
        "enable_dht": True,
        "enable_lsd": True,
        "enable_upnp": True,
        "enable_natpmp": True,
        "announce_to_all_tiers": True,
        "announce_to_all_trackers": True,
        "alert_mask": (
            lt.alert.category_t.status_notification
            | lt.alert.category_t.storage_notification
            | lt.alert.category_t.error_notification
        ),
    }
    # 代理设置：默认直连，确保上传/下载不经过系统代理
    settings.update(proxy_helper.libtorrent_settings())
    return settings


def _alert_loop():
    """消费 libtorrent 告警：续传数据落盘、元数据到达后补名称、移动完成等"""
    last_resume = time.time()
    while not _stop.is_set():
        try:
            # 持有局部引用：shutdown() 会把全局 _session 置空
            session = _session
            if session is None:
                return
            if session.wait_for_alert(1000) is not None:
                _handle_alerts(session.pop_alerts())
            if time.time() - last_resume > _RESUME_INTERVAL:
                last_resume = time.time()
                with _lock:
                    for handle in list(_handles.values()):
                        try:
                            handle.save_resume_data()
                        except Exception:
                            pass
        except Exception as e:
            logger.warning(f"[downloader] 告警线程异常: {e}")
            time.sleep(1)


def _handle_alerts(alerts):
    for alert in alerts or []:
        try:
            if isinstance(alert, lt.save_resume_data_alert):
                infohash = str(alert.handle.info_hash())
                with open(_resume_path(infohash), "wb") as f:
                    f.write(lt.write_resume_data_buf(alert.params))
            elif isinstance(alert, lt.metadata_received_alert):
                _refresh_name(alert.handle)
            elif isinstance(alert, lt.torrent_finished_alert):
                infohash = str(alert.handle.info_hash())
                with _lock:
                    meta = _store["torrents"].get(infohash)
                    if meta is not None:
                        meta["completed_at"] = int(time.time())
                        # 关闭做种时，下载完成后立即暂停，避免继续占用上传带宽
                        if not get_downloader_config()["seed_enabled"]:
                            try:
                                alert.handle.pause()
                                meta["paused"] = True
                            except Exception:
                                pass
                        _save_store()
            elif isinstance(alert, lt.storage_moved_alert):
                _moving.discard(str(alert.handle.info_hash()))
            elif isinstance(alert, lt.storage_moved_failed_alert):
                infohash = str(alert.handle.info_hash())
                _moving.discard(infohash)
                with _lock:
                    meta = _store["torrents"].get(infohash)
                    if meta is not None:
                        meta["error"] = alert.message()
                        _save_store()
            elif isinstance(alert, lt.torrent_error_alert):
                infohash = str(alert.handle.info_hash())
                with _lock:
                    meta = _store["torrents"].get(infohash)
                    if meta is not None:
                        meta["error"] = alert.message()
                        _save_store()
        except Exception as e:
            logger.debug(f"[downloader] 处理告警失败: {e}")


def _refresh_name(handle):
    """元数据到达后把种子真实名称写回元信息"""
    infohash = str(handle.info_hash())
    torrent_info = handle.torrent_file()
    if torrent_info is None:
        return
    with _lock:
        meta = _store["torrents"].get(infohash)
        if meta is not None:
            meta["name"] = torrent_info.name()
            _save_store()


def _ensure_session():
    """懒加载会话；进程内单例"""
    global _session, _alert_thread
    with _lock:
        if _session is not None:
            return _session
        if lt is None:
            raise RuntimeError("未安装 libtorrent，内置下载器不可用")

        config = get_downloader_config()
        _ensure_dirs()
        _load_store()
        _session = lt.session(_session_settings(config))

        # 恢复上次未完成的种子：优先续传数据，其次种子文件，最后磁力链接
        for infohash, meta in list(_store["torrents"].items()):
            try:
                params = _restore_params(infohash, meta)
                if params is None:
                    continue
                params.save_path = meta.get("save_path") or config["save_path"]
                # 关闭做种时，已完成任务恢复后保持暂停
                paused = meta.get("paused") or (
                    not config["seed_enabled"] and meta.get("completed_at")
                )
                if paused:
                    params.flags |= lt.torrent_flags.paused
                    meta["paused"] = True
                else:
                    params.flags &= ~lt.torrent_flags.paused
                if meta.get("forced"):
                    params.flags &= ~lt.torrent_flags.auto_managed
                handle = _session.add_torrent(params)
                _handles[infohash] = handle
            except Exception as e:
                logger.warning(f"[downloader] 恢复种子失败 {infohash}: {e}")

        _stop.clear()
        _alert_thread = threading.Thread(target=_alert_loop, name="downloader", daemon=True)
        _alert_thread.start()
        logger.info(f"[downloader] 内置下载器已启动，端口 {_session.listen_port()}，"
                    f"恢复 {len(_handles)} 个任务")
        return _session


def _restore_params(infohash, meta):
    if lt is None:
        return None
    resume_file = _resume_path(infohash)
    if os.path.exists(resume_file):
        with open(resume_file, "rb") as f:
            return lt.read_resume_data(f.read())
    torrent_file = meta.get("torrent_file") or ""
    if torrent_file and os.path.exists(torrent_file):
        params = lt.add_torrent_params()
        params.ti = lt.torrent_info(torrent_file)
        return params
    if meta.get("magnet"):
        return lt.parse_magnet_uri(meta["magnet"])
    return None


def start_background():
    """应用启动时调用：提前拉起会话并恢复任务"""
    if lt is None:
        logger.warning("[downloader] 未安装 libtorrent，内置下载器不可用")
        return
    try:
        _ensure_session()
    except Exception as e:
        logger.error(f"[downloader] 启动内置下载器失败: {e}", exc_info=True)


def apply_config():
    """配置变更后热更新会话参数（端口、限速等），会话未启动时由 start_background 负责"""
    with _lock:
        if _session is None:
            return
        try:
            _session.apply_settings(_session_settings(get_downloader_config()))
            logger.info("[downloader] 下载器配置已应用到当前会话")
        except Exception as e:
            logger.warning(f"[downloader] 应用下载器配置失败: {e}")


def shutdown():
    """退出前保存续传数据，避免重启后整库重新校验"""
    global _session
    with _lock:
        if _session is None:
            return
        for handle in list(_handles.values()):
            try:
                handle.save_resume_data()
            except Exception:
                pass
        deadline = time.time() + 3
        while time.time() < deadline:
            try:
                alerts = _session.pop_alerts()
            except Exception:
                break
            if not alerts:
                time.sleep(0.05)
                continue
            _handle_alerts(alerts)
        _stop.set()
        try:
            _session.pause()
        except Exception:
            pass
        _session = None
        _handles.clear()
    logger.info("[downloader] 内置下载器已安全退出")


# ---------- 状态与列表 ----------

def _status_state(status, meta, infohash):
    if status.errc.value() != 0 or meta.get("error"):
        return "error"
    if meta.get("paused") or status.paused:
        return "paused"
    if infohash in _moving:
        return "moving"
    mapping = {
        "checking_files": "checking",
        "checking_resume_data": "checking",
        "queued_for_checking": "queued",
        "downloading_metadata": "metadata",
        "downloading": "downloading",
        "allocating": "allocating",
        "finished": "seeding",
        "seeding": "seeding",
        "unknown": "unknown",
    }
    return mapping.get(str(status.state), "unknown")


def _to_dto(infohash, handle, meta):
    status = handle.status()
    state = _status_state(status, meta, infohash)
    size = int(getattr(status, "total_wanted", 0) or 0)
    downloaded = int(getattr(status, "total_wanted_done", 0) or 0)
    progress = round(max(0.0, min(1.0, float(status.progress))) * 100, 2)
    down_rate = int(status.download_rate or 0)
    eta = -1
    if state in ("downloading", "metadata") and down_rate > 0 and size > downloaded:
        eta = int((size - downloaded) / down_rate)

    error = meta.get("error") or ""
    if not error and status.errc.value() != 0:
        error = status.errc.message()

    return {
        "hash": infohash,
        "name": meta.get("name") or status.name or infohash,
        "state": state,
        "progress": progress,
        "size": size,
        "downloaded": downloaded,
        "uploaded": int(status.total_upload or 0),
        "downloadSpeed": down_rate,
        "uploadSpeed": int(status.upload_rate or 0),
        "eta": eta,
        "seeds": int(status.num_seeds or 0),
        "peers": int(status.num_peers or 0),
        "seedsTotal": max(0, int(status.num_complete or 0)),
        "savePath": meta.get("save_path") or "",
        "addedAt": int(meta.get("added_at") or 0),
        "completedAt": int(meta.get("completed_at") or 0),
        "paused": bool(meta.get("paused")),
        "forced": bool(meta.get("forced")),
        "error": error,
    }


def list_torrents():
    _ensure_session()
    result = []
    with _lock:
        for infohash, handle in list(_handles.items()):
            meta = _store["torrents"].get(infohash) or {}
            try:
                result.append(_to_dto(infohash, handle, meta))
            except Exception as e:
                logger.warning(f"[downloader] 读取种子状态失败 {infohash}: {e}")
    result.sort(key=lambda item: item["addedAt"], reverse=True)
    return result


def status():
    session = _ensure_session()
    config = get_downloader_config()
    return {
        "provider": "builtin",
        "name": "内置下载器",
        "version": f"libtorrent {getattr(lt, '__version__', '')}",
        "webApiVersion": "",
        "savePath": config["save_path"],
        "listenPort": session.listen_port(),
        "downloadLimit": config["download_limit"],
        "uploadLimit": config["upload_limit"],
        "seedEnabled": config["seed_enabled"],
        "torrentCount": len(_handles),
    }


# ---------- 种子操作 ----------

def _fetch_torrent_blob(url):
    """下载 .torrent 文件（复用搜索配置的 UA；HTTP 抓取使用全局代理设置）"""
    from utils.fun_request import get_request_config

    config = get_request_config(use_proxy=False)
    proxies = proxy_helper.request_proxies()
    verify = not (proxies.get("https") and url.startswith("https://"))
    response = proxy_helper.new_session().get(
        url,
        headers=config.get("headers"),
        proxies=proxies,
        timeout=30,
        verify=verify,
    )
    response.raise_for_status()
    return response.content


def _torrent_info(blob):
    try:
        return lt.torrent_info(lt.bdecode(blob))
    except Exception:
        _ensure_dirs()
        tmp_path = os.path.join(_torrent_dir(), f"tmp-{int(time.time() * 1000)}.torrent")
        with open(tmp_path, "wb") as f:
            f.write(blob)
        try:
            return lt.torrent_info(tmp_path)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def add_torrents(urls, save_path="", paused=False):
    """按链接批量添加：支持磁力链接与 http(s) 的 .torrent 地址"""
    session = _ensure_session()
    config = get_downloader_config()
    target = str(save_path or "").strip() or config["save_path"]
    os.makedirs(target, exist_ok=True)

    added, skipped, errors = 0, 0, []
    for raw in urls or []:
        url = str(raw or "").strip()
        if not url:
            continue
        try:
            if url.lower().startswith("magnet:"):
                params = lt.parse_magnet_uri(url)
                magnet = url
                torrent_info = None
            else:
                blob = _fetch_torrent_blob(url)
                torrent_info = _torrent_info(blob)
                params = lt.add_torrent_params()
                params.ti = torrent_info
                magnet = ""

            params.save_path = target
            if paused:
                params.flags |= lt.torrent_flags.paused
            else:
                params.flags &= ~lt.torrent_flags.paused

            handle = session.add_torrent(params)
            infohash = str(handle.info_hash())
            with _lock:
                if infohash in _store["torrents"]:
                    skipped += 1
                    continue
                torrent_file = ""
                if torrent_info is not None:
                    torrent_file = _torrent_path(infohash)
                    with open(torrent_file, "wb") as f:
                        f.write(blob)
                    _store["torrents"][infohash] = {
                        "name": torrent_info.name(),
                        "save_path": target,
                        "added_at": int(time.time()),
                        "completed_at": 0,
                        "paused": bool(paused),
                        "forced": False,
                        "error": "",
                        "magnet": "",
                        "torrent_file": torrent_file,
                    }
                else:
                    _store["torrents"][infohash] = {
                        "name": "",
                        "save_path": target,
                        "added_at": int(time.time()),
                        "completed_at": 0,
                        "paused": bool(paused),
                        "forced": False,
                        "error": "",
                        "magnet": magnet,
                        "torrent_file": "",
                    }
                _save_store()
                _handles[infohash] = handle
            added += 1
        except Exception as e:
            logger.warning(f"[downloader] 添加任务失败 {url}: {e}")
            errors.append(f"{url}: {e}")

    logger.info(f"[downloader] 添加任务完成：成功 {added}，重复 {skipped}，失败 {len(errors)}")
    return {"added": added, "skipped": skipped, "errors": errors}


def torrent_action(hashes, action, enabled=None):
    """种子动作：pause / resume / forceStart / recheck / reannounce"""
    _ensure_session()
    affected = 0
    with _lock:
        for infohash in hashes or []:
            handle = _handles.get(infohash)
            if handle is None:
                continue
            meta = _store["torrents"].setdefault(infohash, {})
            try:
                if action == "pause":
                    handle.pause()
                    meta["paused"] = True
                    handle.save_resume_data()
                elif action == "resume":
                    handle.resume()
                    meta["paused"] = False
                elif action == "forceStart":
                    on = True if enabled is None else bool(enabled)
                    meta["forced"] = on
                    if on:
                        handle.unset_flags(lt.torrent_flags.auto_managed)
                        handle.resume()
                        meta["paused"] = False
                    else:
                        handle.set_flags(lt.torrent_flags.auto_managed)
                elif action == "recheck":
                    handle.force_recheck()
                elif action == "reannounce":
                    handle.force_reannounce()
                else:
                    continue
                affected += 1
            except Exception as e:
                logger.warning(f"[downloader] 操作种子失败 {infohash} {action}: {e}")
        _save_store()
    return affected


def remove_torrents(hashes, delete_files=False):
    session = _ensure_session()
    affected = 0
    with _lock:
        for infohash in hashes or []:
            handle = _handles.get(infohash)
            if handle is None:
                continue
            try:
                # remove_torrent 的第二个参数是整型标志位，delete_files 即 int(1)
                flags = lt.options_t.delete_files if delete_files else 0
                session.remove_torrent(handle, flags)
            except Exception as e:
                logger.warning(f"[downloader] 删除种子失败 {infohash}: {e}")
                continue
            _handles.pop(infohash, None)
            _store["torrents"].pop(infohash, None)
            _moving.discard(infohash)
            for path in (_resume_path(infohash), _torrent_path(infohash)):
                try:
                    os.remove(path)
                except OSError:
                    pass
            affected += 1
        _save_store()
    return affected


def set_location(hashes, location):
    _ensure_session()
    location = str(location or "").strip()
    if not location:
        return 0
    os.makedirs(location, exist_ok=True)
    affected = 0
    with _lock:
        for infohash in hashes or []:
            handle = _handles.get(infohash)
            if handle is None:
                continue
            try:
                if handle.move_storage(location):
                    _moving.add(infohash)
                    meta = _store["torrents"].setdefault(infohash, {})
                    meta["save_path"] = location
                    affected += 1
            except Exception as e:
                logger.warning(f"[downloader] 移动存储失败 {infohash}: {e}")
        _save_store()
    return affected


# ---------- 未完成文件（供媒体库扫描跳过） ----------

def incomplete_paths():
    """返回未完成任务当前写入的文件绝对路径集合；会话未启动时返回空集合"""
    if _session is None:
        return set()
    result = set()
    with _lock:
        for infohash, handle in list(_handles.items()):
            try:
                state = handle.status()
                if state.progress >= 1:
                    continue
                torrent_info = handle.torrent_file()
                if torrent_info is None:
                    continue
                meta = _store["torrents"].get(infohash) or {}
                save_path = meta.get("save_path") or ""
                files = torrent_info.files()
                for index in range(files.num_files()):
                    full_path = os.path.join(save_path, files.file_path(index))
                    result.add(os.path.normcase(os.path.abspath(full_path)))
            except Exception as e:
                logger.debug(f"[downloader] 读取未完成文件失败 {infohash}: {e}")
    return result
