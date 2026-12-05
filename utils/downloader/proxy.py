# 下载器代理辅助：BT 上传/下载开关由全局代理设置控制，HTTP 抓取使用同一代理
# 注意：requests 默认会读取系统环境变量代理，下载相关请求必须显式关闭
from urllib.parse import unquote, urlparse

import requests

from utils import fun_proxy


def new_session():
    """下载相关请求使用的会话：不读取系统代理环境变量，代理由全局代理设置显式决定"""
    session = requests.Session()
    session.trust_env = False
    return session


def request_proxies():
    """RSS / 种子文件等 HTTP 抓取使用的 proxies，受全局代理开关控制"""
    return fun_proxy.request_proxies()


def libtorrent_settings():
    """libtorrent 会话的代理设置；未开启 BT 代理时显式关闭所有代理连接"""
    settings = {
        "proxy_type": 0,
        "proxy_peer_connections": False,
        "proxy_tracker_connections": False,
        "proxy_hostnames": False,
    }

    url = fun_proxy.torrent_proxy_url()
    if not url:
        return settings

    parsed = urlparse(url if "://" in url else "http://" + url)
    scheme = (parsed.scheme or "http").lower()
    host = parsed.hostname or ""
    if not host:
        return settings

    if scheme.startswith("socks5"):
        # libtorrent: 2=socks5，3=socks5_pw
        proxy_type = 2
        hostnames = scheme == "socks5h"  # 远程 DNS，避免本机解析失败
        default_port = 1080
    elif scheme.startswith("socks4"):
        proxy_type = 1
        hostnames = False
        default_port = 1080
    else:
        # http / https 代理统一按 http 代理处理：4=http，5=http_pw
        proxy_type = 4
        hostnames = False
        default_port = 8080

    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    if username and proxy_type in (2, 4):
        proxy_type += 1
        settings["proxy_username"] = username
        settings["proxy_password"] = password

    settings.update({
        "proxy_type": proxy_type,
        "proxy_hostname": host,
        "proxy_port": int(parsed.port or default_port),
        "proxy_peer_connections": True,
        "proxy_tracker_connections": True,
        "proxy_hostnames": hostnames,
    })
    return settings
