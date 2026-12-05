import base64
import hashlib
import time

import requests
import urllib3

from utils import fun_proxy
from utils.fun_config import get_url_config, get_search_config

# 禁用 SSL 证书验证警告
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# 弹弹play 开放 API 地址（签名模式）
DANDANPLAY_API_BASE = "https://api.dandanplay.net"


def get_request_config(use_proxy=True):
    """获取搜索配置中的请求头，以及全局代理设置

    Args:
        use_proxy: 是否按「搜索 / 番剧信息」路由使用代理
    """
    search_config = get_search_config()
    config = {}

    # 设置请求头
    if search_config.get('search_header'):
        config['headers'] = {'User-Agent': search_config['search_header']}
    else:
        config['headers'] = {'User-Agent': "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"}

    # 代理统一由全局代理设置管理；显式空值可屏蔽系统环境代理
    config['proxies'] = (
        fun_proxy.request_proxies("search")
        if use_proxy
        else {"http": None, "https": None}
    )

    return config


def is_dandanplay_configured():
    """是否已配置弹弹play 开放 API 凭证（签名模式）"""
    config = get_url_config() or {}
    app_id = str(config.get("dandanPlay_app_id") or "").strip()
    app_secret = str(config.get("dandanPlay_app_secret") or "").strip()
    return bool(app_id and app_secret)


def dandanplay_signature_headers(path):
    """生成签名模式请求头：X-AppId + X-Timestamp + X-Signature

    算法：base64(sha256(AppId + Timestamp + Path + AppSecret))，
    Path 为接口路径且不含查询参数。未配置凭证时返回空字典。
    """
    config = get_url_config() or {}
    app_id = str(config.get("dandanPlay_app_id") or "").strip()
    app_secret = str(config.get("dandanPlay_app_secret") or "").strip()
    if not app_id or not app_secret:
        return {}
    timestamp = str(int(time.time()))
    raw = f"{app_id}{timestamp}{path}{app_secret}"
    signature = base64.b64encode(hashlib.sha256(raw.encode("utf-8")).digest()).decode()
    return {"X-AppId": app_id, "X-Timestamp": timestamp, "X-Signature": signature}


def api_dandanPlay_request(config):
    """弹弹play 开放 API 请求（签名模式，直连）"""
    path = config.get('url', '')
    headers = dict(config.get('headers') or {})
    headers.update(dandanplay_signature_headers(path))
    config['headers'] = headers
    return request(config, DANDANPLAY_API_BASE + path, use_proxy=False)


def post_or_put(sender, url, params, json_body, data, cookie, headers, proxies, timeout, verify_ssl):
    """POST/PUT 请求：有 json 体时以 JSON 发送，否则按表单发送"""
    common = dict(params=params, cookies=cookie, headers=headers,
                  proxies=proxies, timeout=timeout, verify=verify_ssl)
    if json_body is not None:
        return sender(url, json=json_body, **common)
    return sender(url, data=data, **common)


def request(config, url, use_proxy=True):
    """通用请求函数
    
    Args:
        config: 请求配置字典
        url: 完整的 URL
        use_proxy: 是否使用代理
    """
    method = config.get('method', 'GET').upper()
    params = config.get('params', {})
    headers = config.get('headers', {})
    data = config.get('data', {})
    # json 存在时以 JSON 方式发送请求体（如弹弹play 的 match 接口）
    json_body = config.get('json')
    cookie = config.get('cookie', '')
    timeout = config.get('timeout', 15)
    
    # 获取搜索配置中的请求设置
    search_request_config = get_request_config(use_proxy=use_proxy)
    
    # 合并请求头：优先使用传入的headers，否则使用配置中的
    if not headers:
        headers = search_request_config.get('headers', {})
    else:
        # 合并headers，传入的优先级更高
        default_headers = search_request_config.get('headers', {})
        headers = {**default_headers, **headers}
    
    # 获取代理设置
    proxies = search_request_config.get('proxies')

    # 判断是否需要禁用 SSL 证书验证
    # 当使用代理访问 HTTPS 时，需要禁用 SSL 证书验证以避免握手失败
    verify_ssl = True
    proxy_in_use = bool((proxies or {}).get('https'))
    if use_proxy and proxy_in_use and url.startswith('https://'):
        verify_ssl = False

    try:
        if method == 'GET':
            response = requests.get(url, params=params, cookies=cookie, headers=headers, proxies=proxies, timeout=timeout, verify=verify_ssl)
        elif method == 'POST':
            response = post_or_put(requests.post, url, params, json_body, data, cookie, headers, proxies, timeout, verify_ssl)
        elif method == 'PUT':
            response = post_or_put(requests.put, url, params, json_body, data, cookie, headers, proxies, timeout, verify_ssl)
        elif method == 'DELETE':
            response = requests.delete(url, params=params, cookies=cookie, headers=headers, proxies=proxies, timeout=timeout, verify=verify_ssl)
        elif method == 'HEAD':
            response = requests.head(url, params=params, cookies=cookie, headers=headers, proxies=proxies, timeout=timeout, verify=verify_ssl)
        else:
            raise ValueError(f"该请求方式: {method} 不被支持")

        if response.status_code == 401:
            # 处理登录状态过期的情况
            pass
        return response
    except requests.RequestException as e:
        raise e