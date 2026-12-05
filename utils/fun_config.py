import copy
import hashlib
import json
import os
from utils import fun_aiProviders
from utils._version import VERSION
from utils.config_manager import get_config_path, load_json_safe, save_json_safe

rule_config_path = get_config_path('rule_config.json')
rule_info_path = get_config_path('rule_info.json')
url_config_path = get_config_path('url_config.json')
ai_chat_config_path = get_config_path('ai_chat_config.json')
search_config_path = get_config_path('search_config.json')
scan_config_path = get_config_path('scan_config.json')
auth_config_path = get_config_path('auth_config.json')

DEFAULT_URL_CONFIG = {
    "qBittorrent_host": "127.0.0.1",
    "qBittorrent_port": 8080,
    "qBittorrent_username": "",
    "qBittorrent_password": "",
    # 是否绑定 qBittorrent：未绑定时前端不展示订阅/下载相关功能，后端也可正常运行
    "qBittorrent_enabled": False,
    # 弹弹play 开放 API 凭证（签名模式）：用于文件识别与番剧信息
    "dandanPlay_app_id": "",
    "dandanPlay_app_secret": ""
}

# 媒体库扫描配置：扫描目录列表 + 黑名单（路径或文件名的正则，命中即跳过）
DEFAULT_SCAN_CONFIG = {
    "scan_paths": [],
    "scan_blacklist": [],
    # 周期自动扫描：默认开启，每 30 分钟触发一次快速扫描（只处理从未扫描过的新文件）
    "auto_scan_enabled": True,
    "auto_scan_interval": 30
}

DEFAULT_SEARCH_CONFIG = {
    "search_header": "",
    "proxy_enabled": False,
    "proxy_protocol": "http",
    "proxy_host": "",
    "proxy_port": ""
}

DEFAULT_RULE_CONFIG = {
    "used_rule": {
        "name": "",
        "title": ""
    },
    "rule_list": []
}

# AI 对话配置：按服务商保存密钥与模型目录，provider 为当前使用的服务商 ID
DEFAULT_AI_CHAT_CONFIG = {
    "provider": "deepseek",
    "model": "",
    "max_tool_rounds": 50,
    "providers": {}
}

DEFAULT_AUTH_CONFIG = {
    "auth_enabled": False,
    "auth_password": "admin123"
}

# 生成访问令牌用的固定盐值，修改密码后旧令牌自动失效
_AUTH_TOKEN_SALT = "tsuiban_driver_auth"

# 应用信息内置在代码中，不再落地为外部配置文件，由 /allVersion 接口直接返回
APP_INFO = [
    { "name": "后端版本", "value": VERSION },
    { "name": "作者", "value": "@DoubleEnd", "href": "https://github.com/DoubleEnd"},
    { "name": "邮箱", "value": "doubleend@qq.com" },
    { "name": "项目地址", "value": "server_for_TsuiBanDriver", "href": "https://github.com/DoubleEnd/server_for_TsuiBanDriver" },
    { "name": "开源协议", "value": "CC BY-NC 4.0", "href": "https://creativecommons.org/licenses/by-nc/4.0/deed.zh-hans" },
    { "name": "下载器版本", "value": "" },
    { "name": "下载器接口版本", "value": "" }
]

def ensure_config_file(file_path, default_config):
    if not os.path.exists(file_path):
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(default_config, f, ensure_ascii=False, indent=2)

ensure_config_file(url_config_path, DEFAULT_URL_CONFIG)
ensure_config_file(search_config_path, DEFAULT_SEARCH_CONFIG)
ensure_config_file(scan_config_path, DEFAULT_SCAN_CONFIG)
ensure_config_file(rule_config_path, DEFAULT_RULE_CONFIG)
ensure_config_file(rule_info_path, {})
ensure_config_file(ai_chat_config_path, DEFAULT_AI_CHAT_CONFIG)
ensure_config_file(auth_config_path, DEFAULT_AUTH_CONFIG)

def load_json(file_path):
    data = load_json_safe(file_path)
    if data is None:
        return {}
    return data

def get_url_config():
    """凭证配置：qBittorrent 已迁到 downloader_config.json，这里只保留弹弹play"""
    url_config = load_json(url_config_path) or DEFAULT_URL_CONFIG
    return {
        'dandanPlay_app_id': url_config.get('dandanPlay_app_id', ''),
        'dandanPlay_app_secret': url_config.get('dandanPlay_app_secret', '')
    }

def get_rule_config():
    return load_json(rule_config_path)

def get_rule_info():
    return load_json(rule_info_path)

def update_used_rule(rule_name):
    rule_config = load_json(rule_config_path)
    is_have = False
    for rule in rule_config['rule_list']:
        if rule['name'] == rule_name:
            rule_config['used_rule'] = rule
            save_json_safe(rule_config_path, rule_config)
            is_have = True
            break
    return is_have

def request_rule_msg(rule_name):
    rule_info_data = load_json(rule_info_path)
    rule_info = rule_info_data.get(rule_name)
    if rule_info:
        return f"使用规则：{rule_name}\n{rule_info}"
    else:
        return f"未配置规则：{rule_name}"

def match_rule():
    rule_config = load_json(rule_config_path)
    used_rule_name = rule_config["used_rule"]["name"]
    rule_info = load_json(rule_info_path)
    return rule_info.get(used_rule_name)

def add_edit_rule(data):
    rule_config = load_json(rule_config_path)
    rule_info = load_json(rule_info_path)
    is_exist = False
    for rule in rule_config['rule_list']:
        if rule['name'] == data["name"]:
            rule['title'] = data["title"]
            rule_info[data["name"]] = data["info"]
            is_exist = True
            break
    if not is_exist:
        new_rule = {
            'name': data["name"],
            'title': data["title"],
        }
        rule_config['rule_list'].append(new_rule)
        rule_info[data["name"]] = data["info"]
    save_json_safe(rule_config_path, rule_config)
    save_json_safe(rule_info_path, rule_info)
    return is_exist

def delete_rule(rule_name):
    rule_config = load_json(rule_config_path)
    rule_info = load_json(rule_info_path)
    is_exist = False
    for rule in rule_config['rule_list']:
        if rule['name'] == rule_name:
            rule_config['rule_list'].remove(rule)
            is_exist = True
            break
    if is_exist:
        rule_info.pop(rule_name, None)
    save_json_safe(rule_config_path, rule_config)
    save_json_safe(rule_info_path, rule_info)
    return is_exist

def get_ai_chat_config():
    """获取 AI 对话配置：归一化为多服务商结构，并自动迁移旧版扁平配置"""
    raw = load_json(ai_chat_config_path) or {}
    config = fun_aiProviders.normalize_config(raw)
    if config != raw:
        save_json_safe(ai_chat_config_path, config)
    return config

def save_ai_chat_config(data):
    """保存 AI 对话配置，未提供的字段保持原值"""
    config = get_ai_chat_config()
    providers = {
        pid: dict(entry) for pid, entry in (config.get("providers") or {}).items()
    }

    inbound = data.get("providers")
    if isinstance(inbound, dict):
        for pid, entry in inbound.items():
            pid = str(pid or "").strip()
            if not pid:
                continue
            if entry is None:
                # 值为 null 表示删除该服务商
                providers.pop(pid, None)
            elif isinstance(entry, dict):
                merged = dict(providers.get(pid) or {})
                merged.update(entry)
                providers[pid] = merged

    # 兼容旧版前端只提交 api_key / base_url 的写法
    if not isinstance(inbound, dict) and ("api_key" in data or "base_url" in data):
        provider_id = str(data.get("provider") or config.get("provider") or "").strip()
        entry = dict(providers.get(provider_id) or {})
        if "api_key" in data:
            entry["api_key"] = data["api_key"]
        if "base_url" in data:
            entry["base_url"] = str(data["base_url"] or "").strip().rstrip("/")
        providers[provider_id] = entry

    merged = dict(config)
    if "provider" in data:
        merged["provider"] = data["provider"]
    if "model" in data:
        merged["model"] = data["model"]
    if data.get("max_tool_rounds") is not None:
        merged["max_tool_rounds"] = data["max_tool_rounds"]
    merged["providers"] = providers

    merged = fun_aiProviders.normalize_config(merged)
    save_json_safe(ai_chat_config_path, merged)
    return True

def get_search_config():
    return load_json(search_config_path) or DEFAULT_SEARCH_CONFIG

def get_app_info():
    # 返回副本，避免调用方（如 /allVersion 回填下载器版本）污染内置数据
    return copy.deepcopy(APP_INFO)

def save_search_config(data):
    # 代理已迁移到独立的代理设置；这里保留旧字段，仅更新搜索头
    search_config = dict(get_search_config())
    if "search_header" in data:
        search_config["search_header"] = data.get("search_header")
    for key, default in DEFAULT_SEARCH_CONFIG.items():
        search_config.setdefault(key, default)
    save_json_safe(search_config_path, search_config)
    return True

def get_url_config_all():
    """凭证配置（不含密钥）：qBittorrent 已迁移到下载器配置"""
    url_config = load_json(url_config_path) or DEFAULT_URL_CONFIG
    return {
        "dandanPlay_app_id": url_config.get("dandanPlay_app_id", ""),
        # 密钥不下发给前端，只告知是否已配置
        "dandanPlay_has_secret": bool(url_config.get("dandanPlay_app_secret", ""))
    }

def save_url_config(data):
    """保存凭证配置：未传入的字段保留原值，旧的 qBittorrent 字段原样保留以便迁移"""
    existing = load_json(url_config_path) or {}

    url_config = dict(existing)
    if "dandanPlay_app_id" in data:
        url_config["dandanPlay_app_id"] = str(data.get("dandanPlay_app_id") or "")
    if "dandanPlay_app_secret" in data:
        url_config["dandanPlay_app_secret"] = str(data.get("dandanPlay_app_secret") or "")
    for key, default in DEFAULT_URL_CONFIG.items():
        url_config.setdefault(key, default)
    save_json_safe(url_config_path, url_config)
    return True

def get_scan_config():
    """获取扫描配置，缺失字段自动用默认值补全"""
    config = load_json(scan_config_path)
    if not config:
        config = {}
    changed = False
    for key, default_value in DEFAULT_SCAN_CONFIG.items():
        if key not in config:
            config[key] = default_value
            changed = True
    if changed:
        save_json_safe(scan_config_path, config)
    return config

def save_scan_config(data):
    """保存扫描配置：扫描目录、黑名单与周期自动扫描设置

    扫描目录/黑名单做去空去重；未提交的字段沿用已保存的值
    （前端各入口只提交自己负责的字段）。
    """
    def _clean(values):
        result = []
        for item in values or []:
            text = str(item).strip()
            if text and text not in result:
                result.append(text)
        return result

    current = get_scan_config()

    enabled = data.get("auto_scan_enabled", current.get("auto_scan_enabled"))
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() in ("1", "true", "yes", "on")

    try:
        interval = max(1, int(data.get("auto_scan_interval", current.get("auto_scan_interval"))))
    except (TypeError, ValueError):
        interval = DEFAULT_SCAN_CONFIG["auto_scan_interval"]

    config = {
        "scan_paths": _clean(data.get("scan_paths", current.get("scan_paths"))),
        "scan_blacklist": _clean(data.get("scan_blacklist", current.get("scan_blacklist"))),
        "auto_scan_enabled": bool(enabled),
        "auto_scan_interval": interval
    }
    save_json_safe(scan_config_path, config)
    return True

def get_auth_config():
    """获取密码保护配置，缺失字段自动用默认值补全"""
    config = load_json(auth_config_path)
    if not config:
        config = {}
    changed = False
    for key, default_value in DEFAULT_AUTH_CONFIG.items():
        if key not in config:
            config[key] = default_value
            changed = True
    if changed:
        save_json_safe(auth_config_path, config)
    return config

def save_auth_config(data):
    """保存密码保护配置，密码留空表示不修改"""
    config = get_auth_config()
    if "auth_enabled" in data:
        config["auth_enabled"] = bool(data["auth_enabled"])
    if data.get("auth_password"):
        config["auth_password"] = str(data["auth_password"])
    save_json_safe(auth_config_path, config)
    return True

def get_auth_token():
    """由当前密码推导访问令牌"""
    password = get_auth_config()["auth_password"]
    return hashlib.sha256(f"{password}{_AUTH_TOKEN_SALT}".encode('utf-8')).hexdigest()

def check_auth_token(token):
    """校验访问令牌，未开启密码保护时直接放行"""
    if not get_auth_config()["auth_enabled"]:
        return True
    if not token:
        return False
    return token == get_auth_token()

