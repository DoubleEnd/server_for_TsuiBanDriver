import atexit
import logging
import sys

from flask import Flask
from flask_cors import CORS

from routes import register_blueprints
from utils import downloader as fun_downloader
from utils import fun_instance
from utils import fun_scan
from utils.fun_logger import archive_log, log_startup_info, setup_logging

logger = logging.getLogger(__name__)

app = Flask(__name__)
CORS(app)

# 注册所有路由 Blueprint
register_blueprints(app)

if __name__ == "__main__":
    # 日志：实时写 logs/backend.log，退出时归档到 logs/archive/
    setup_logging()
    atexit.register(archive_log)

    # 单实例保护：避免重复启动多个后端（端口冲突、重复下载器/RSS 调度）
    if not fun_instance.acquire():
        fun_instance.notify_already_running()
        sys.exit(0)

    logger.info("[启动] 启动应用服务器...")
    log_startup_info()

    # 内置下载器：恢复未完成任务，并启动 RSS 订阅刷新调度
    fun_downloader.start_background()
    atexit.register(fun_downloader.shutdown)

    # 周期自动扫描：后台线程按配置间隔触发快速扫描（只处理新文件）
    fun_scan.start_auto_scan()

    # 关闭重载器：Windows 下重载器会强杀子进程，导致退出时的日志归档无法执行
    app.run(host="0.0.0.0", debug=True, use_reloader=False)
