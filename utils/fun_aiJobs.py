# AI 对话任务：生成在后台线程持续执行，与前端连接完全解耦
# 前端通过轮询事件接口展示输出，离开页面或刷新浏览器都不会中断生成
import logging
import threading
import time
import uuid

from utils.fun_conversation import create_conversation

logger = logging.getLogger(__name__)

# 已结束任务的事件保留时长，便于前端最后一次拉取到收尾状态
_JOB_RETENTION = 5 * 60

_lock = threading.RLock()
# key: (username, conversation_id) -> job dict
_jobs = {}


def _new_job(username, conversation_id, message, provider=None, model=None):
    now = time.time()
    return {
        "id": uuid.uuid4().hex[:12],
        "username": username,
        "conversation_id": conversation_id,
        "message": message,
        "provider": provider or "",
        "model": model or "",
        "events": [],
        "status": "running",  # running / done / stopped / error
        "error": "",
        "created_at": now,
        "updated_at": now,
        "stop_event": threading.Event(),
    }


def _append(job, event):
    with _lock:
        job["events"].append(event)
        job["updated_at"] = time.time()


def _set_status(job, status, error=""):
    with _lock:
        if job["status"] == "running":
            job["status"] = status
            if error:
                job["error"] = error
        job["updated_at"] = time.time()


def _cleanup_stale():
    now = time.time()
    with _lock:
        stale = [
            key for key, job in _jobs.items()
            if job["status"] != "running" and now - job["updated_at"] > _JOB_RETENTION
        ]
        for key in stale:
            _jobs.pop(key, None)


def start_job(username, message, conversation_id=None, provider=None, model=None):
    """启动一轮 AI 生成，立即返回任务信息；同一对话运行中的任务会被复用"""
    _cleanup_stale()

    if not conversation_id:
        conversation_id = create_conversation(username)
    if not conversation_id:
        raise ValueError("创建对话失败")

    key = (username, conversation_id)
    with _lock:
        existing = _jobs.get(key)
        if existing and existing["status"] == "running":
            return existing
        job = _new_job(username, conversation_id, message, provider=provider, model=model)
        _jobs[key] = job

    thread = threading.Thread(target=_run_job, args=(job,), name=f"ai-job-{job['id']}", daemon=True)
    thread.start()
    logger.debug(f"[aiJobs] 启动任务 {job['id']} | {username} / {conversation_id}")
    return job


def _run_job(job):
    from utils.fun_aiChat import chat

    generator = chat(
        job["message"],
        conversation_id=job["conversation_id"],
        username=job["username"],
        provider=job.get("provider") or None,
        model=job.get("model") or None,
        cancel_event=job["stop_event"],
    )
    try:
        for event in generator:
            _append(job, event)
            if job["stop_event"].is_set():
                break
    except Exception as e:
        logger.error(f"[aiJobs] 任务 {job['id']} 异常: {e}", exc_info=True)
        _set_status(job, "error", str(e))
        _append(job, {"type": "error", "content": f"AI 对话处理出错: {e}"})
        _append(job, {"type": "done"})
    finally:
        # 关闭生成器会触发 fun_aiChat 的 finally，把本轮已产生的上下文落盘
        try:
            generator.close()
        except Exception:
            pass
        with _lock:
            stopped = job["stop_event"].is_set()
        _set_status(job, "stopped" if stopped else "done")
        logger.debug(f"[aiJobs] 任务 {job['id']} 结束: {job['status']}")


def snapshot(username, conversation_id, offset=0):
    """返回任务状态与从 offset 开始的新事件"""
    _cleanup_stale()
    with _lock:
        job = _jobs.get((username, conversation_id))
        if not job:
            return {
                "conversationId": conversation_id,
                "status": "none",
                "message": "",
                "events": [],
                "next": 0,
                "error": "",
            }
        events = job["events"]
        try:
            start = max(0, min(int(offset or 0), len(events)))
        except (TypeError, ValueError):
            start = 0
        return {
            "conversationId": conversation_id,
            "status": job["status"],
            "message": job["message"],
            "provider": job.get("provider") or "",
            "model": job.get("model") or "",
            "events": events[start:],
            "next": len(events),
            "error": job["error"],
        }


def stop_job(username, conversation_id):
    """请求停止生成；后台线程在下一个事件到达时收尾并落盘"""
    with _lock:
        job = _jobs.get((username, conversation_id))
        if not job or job["status"] != "running":
            return False
        job["stop_event"].set()
        job["updated_at"] = time.time()
    logger.debug(f"[aiJobs] 请求停止任务 {job['id']}")
    return True
