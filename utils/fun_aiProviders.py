# AI 服务商预设与模型目录获取
# 预设平台统一走 OpenAI 兼容接口；Gemini 的模型列表使用官方原生接口获取
import logging
import re
from urllib.parse import urlparse

import requests

from utils import fun_proxy

logger = logging.getLogger(__name__)


class ProviderError(Exception):
    """服务商配置或请求异常，message 可直接展示给用户"""


# base_url 为 OpenAI SDK 风格的根地址（已包含版本路径），
# 对话地址统一为 {base_url}/chat/completions，模型地址为 {base_url}/models
PROVIDER_PRESETS = [
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "api_mode": "openai",
        "key_url": "https://platform.deepseek.com/api_keys",
    },
    {
        "id": "siliconflow",
        "name": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "api_mode": "openai",
        "key_url": "https://cloud.siliconflow.cn/account/ak",
    },
    {
        "id": "gemini",
        "name": "Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "api_mode": "gemini",
        "key_url": "https://aistudio.google.com/app/apikey",
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "api_mode": "openai",
        "key_url": "https://platform.openai.com/api-keys",
    },
    {
        "id": "kimi",
        "name": "Kimi (Moonshot)",
        "base_url": "https://api.moonshot.cn/v1",
        "api_mode": "openai",
        "key_url": "https://platform.moonshot.cn/console/api-keys",
    },
    {
        "id": "minimax",
        "name": "MiniMax",
        "base_url": "https://api.minimax.chat/v1",
        "api_mode": "openai",
        "key_url": "https://platform.minimaxi.com/user-center/basic-information/interface-key",
    },
    {
        "id": "glm",
        "name": "GLM (智谱AI)",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_mode": "openai",
        "key_url": "https://open.bigmodel.cn/usercenter/apikeys",
    },
]

_PRESET_MAP = {item["id"]: item for item in PROVIDER_PRESETS}

# 默认服务商
DEFAULT_PROVIDER_ID = PROVIDER_PRESETS[0]["id"]

# 版本路径判断：旧配置的 base_url 不含版本段（旧版代码固定拼 /v1）
_VERSION_PATH_RE = re.compile(r"/v\d+(?:beta)?(?:/|$)")


def get_presets():
    """返回预设服务商列表（不含任何密钥）"""
    return [dict(item) for item in PROVIDER_PRESETS]


def get_preset(provider_id):
    preset = _PRESET_MAP.get(provider_id)
    return dict(preset) if preset else None


def _legacy_base_url(base_url):
    """旧版配置的 base_url 不含版本路径，迁移时补上 /v1"""
    url = str(base_url or "").strip().rstrip("/")
    if not url:
        return ""
    if _VERSION_PATH_RE.search(url) or url.endswith("/openai") or "/paas/v4" in url:
        return url
    return f"{url}/v1"


def _match_preset(base_url):
    """按域名匹配预设服务商"""
    host = urlparse(str(base_url or "")).hostname
    if not host:
        return None
    for preset in PROVIDER_PRESETS:
        if urlparse(preset["base_url"]).hostname == host:
            return preset
    return None


def resolve_provider(providers, provider_id):
    """把服务商 ID 解析成实际使用的连接信息"""
    entry = (providers or {}).get(provider_id) or {}
    preset = _PRESET_MAP.get(provider_id) or {}
    return {
        "id": provider_id,
        "name": entry.get("name") or preset.get("name") or provider_id,
        "base_url": str(entry.get("base_url") or preset.get("base_url") or "").rstrip("/"),
        "api_mode": preset.get("api_mode", "openai"),
        "api_key": str(entry.get("api_key") or ""),
        "models": list(entry.get("models") or []),
        "enabled": bool(entry.get("enabled", False)),
        "preset": bool(preset),
    }


def normalize_config(raw):
    """把配置归一化为多服务商结构，并迁移旧版扁平字段"""
    config = dict(raw or {})

    providers = {}
    for pid, entry in (config.get("providers") or {}).items():
        pid = str(pid or "").strip()
        if not pid or not isinstance(entry, dict):
            continue
        api_key = str(entry.get("api_key") or "").strip()
        models = [str(m).strip() for m in (entry.get("models") or []) if str(m).strip()]
        enabled = entry.get("enabled")
        if enabled is None:
            # 旧数据没有开关：填写了密钥与模型即视为启用
            enabled = bool(api_key and models)
        item = {
            "api_key": api_key,
            "models": models,
            "enabled": bool(enabled),
        }
        # 已添加模型的能力信息（用于设置页列表展示）
        model_meta = {}
        raw_meta = entry.get("model_meta")
        if isinstance(raw_meta, dict):
            for model_name, meta in raw_meta.items():
                model_name = str(model_name or "").strip()
                if not model_name or model_name not in models or not isinstance(meta, dict):
                    continue
                info = {
                    "vision": bool(meta.get("vision")),
                    "reasoning": bool(meta.get("reasoning")),
                    "tools": bool(meta.get("tools")),
                }
                context = _as_int(meta.get("context"))
                if context:
                    info["context"] = context
                model_meta[model_name] = info
        if model_meta:
            item["model_meta"] = model_meta
        name = str(entry.get("name") or "").strip()
        if name:
            item["name"] = name
        base_url = str(entry.get("base_url") or "").strip().rstrip("/")
        if base_url:
            item["base_url"] = base_url
        providers[pid] = item

    # 没有任何服务商配置时，尝试迁移旧版 api_key / base_url / model
    if not providers:
        legacy_base = str(config.get("base_url") or "").strip()
        legacy_key = str(config.get("api_key") or "").strip()
        legacy_model = str(config.get("model") or "").strip()
        if legacy_base or legacy_key:
            base_url = _legacy_base_url(legacy_base)
            preset = _match_preset(base_url)
            if preset:
                pid = preset["id"]
                providers[pid] = {
                    "api_key": legacy_key,
                    "models": [legacy_model] if legacy_model else [],
                    "enabled": bool(legacy_key),
                }
            else:
                pid = "custom_default"
                providers[pid] = {
                    "name": "自定义",
                    "base_url": base_url,
                    "api_key": legacy_key,
                    "models": [legacy_model] if legacy_model else [],
                    "enabled": bool(legacy_key),
                }
            config["provider"] = pid
            if legacy_model:
                config["model"] = legacy_model

    provider_id = str(config.get("provider") or "").strip()
    if provider_id not in providers:
        provider_id = next(iter(providers), "")
    if not provider_id:
        provider_id = DEFAULT_PROVIDER_ID
        providers[provider_id] = {"api_key": "", "models": [], "enabled": False}
    config["provider"] = provider_id

    active = resolve_provider(providers, provider_id)
    config["providers"] = providers
    # 顶层字段保留给旧调用方，统一以当前服务商解析结果为准
    config["api_key"] = active["api_key"]
    config["base_url"] = active["base_url"]
    config["model"] = str(config.get("model") or "").strip()
    try:
        config["max_tool_rounds"] = int(config.get("max_tool_rounds") or 50)
    except (TypeError, ValueError):
        config["max_tool_rounds"] = 50
    return config


def chat_completions_url(base_url):
    """OpenAI 兼容的对话接口地址"""
    url = str(base_url or "").strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def _raise_for_status(resp):
    if resp.status_code == 200:
        return
    detail = ""
    try:
        payload = resp.json()
        err = payload.get("error")
        if isinstance(err, dict):
            detail = str(err.get("message") or "")
        elif isinstance(err, str):
            detail = err
        elif isinstance(payload.get("message"), str):
            detail = payload["message"]
    except Exception:
        pass
    if not detail:
        detail = (resp.text or "").strip()[:200]
    detail = detail or "无返回内容"

    if resp.status_code in (401, 403):
        raise ProviderError(f"API Key 无效或无权限（HTTP {resp.status_code}）：{detail}")
    if resp.status_code == 404:
        raise ProviderError("该服务商未提供模型列表接口（HTTP 404），请手动输入模型名称")
    raise ProviderError(f"获取模型列表失败（HTTP {resp.status_code}）：{detail}")


def _as_int(value):
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# 模型能力推断：优先读取服务商返回的元数据，缺失时按模型名做保守推断
_CONTEXT_KEYS = (
    "context_length", "context_window", "max_context_length", "max_input_tokens",
    "max_model_len", "context_size", "inputTokenLimit", "max_tokens",
)
_CONTEXT_FAMILIES = (
    ("gemini", 1000000),
    ("gpt-5", 400000),
    ("claude", 200000),
    ("minimax", 200000),
    ("gpt-4o", 128000),
    ("gpt-4.1", 128000),
    ("qwen", 128000),
    ("glm", 128000),
    ("deepseek", 128000),
    ("kimi", 128000),
    ("moonshot", 128000),
    ("mimo", 128000),
)
_VISION_NAME_HINTS = (
    "vision", "gpt-4o", "gpt-4.1", "gpt-5", "gemini", "claude-3", "claude-4",
    "claude-sonnet", "claude-opus", "pixtral", "llava", "glm-4v", "glm-4.1v",
    "glm-4.5v", "minimax-vl", "mimo-vl",
)
_REASONING_NAME_HINTS = (
    "reasoner", "reasoning", "thinking", "deepseek-r1", "qwq", "qvq",
    "glm-z1", "gpt-5", "gemini-2.5", "minimax-m1", "minimax-m2",
)
# 非对话类模型不默认标记为支持工具调用
_TOOL_EXCLUDE_HINTS = (
    "embed", "rerank", "tts", "whisper", "moderation", "dall-e",
    "stable-diffusion", "flux", "sd-", "audio", "image-generation",
)


def _context_of(item, model_id):
    for key in _CONTEXT_KEYS:
        value = _as_int(item.get(key))
        if value and value > 0:
            return value
    lowered = model_id.lower()
    # 模型名自带上下文，如 moonshot-v1-128k
    match = re.search(r"(?<![a-z0-9])(\d{1,3})k(?![a-z0-9])", lowered)
    if match:
        return int(match.group(1)) * 1024
    for family, size in _CONTEXT_FAMILIES:
        if family in lowered:
            return size
    return None


def _has_vision(item):
    for key in ("vision", "supports_vision", "is_vision"):
        if item.get(key) is True:
            return True
    caps = item.get("capabilities")
    if isinstance(caps, dict) and caps.get("vision") is True:
        return True
    arch = item.get("architecture")
    if isinstance(arch, dict):
        inputs = arch.get("input_modalities") or []
        if isinstance(inputs, list) and any(str(x).lower() == "image" for x in inputs):
            return True
        if "image" in str(arch.get("modality") or "").lower():
            return True
    for key in ("modalities", "input_modalities"):
        values = item.get(key)
        if isinstance(values, list) and any(str(x).lower() == "image" for x in values):
            return True
    return False


def _has_reasoning(item):
    for key in ("reasoning", "supports_reasoning"):
        if item.get(key) is True:
            return True
    caps = item.get("capabilities")
    if isinstance(caps, dict) and caps.get("reasoning") is True:
        return True
    params = item.get("supported_parameters")
    if isinstance(params, list):
        lowered = {str(p).lower() for p in params}
        if lowered & {"reasoning", "reasoning_effort", "include_reasoning"}:
            return True
    return False


def _tool_flag(item):
    """返回服务商元数据中的工具调用能力，未知时返回 None"""
    for key in ("tools", "supports_tools", "tool_calling", "supports_tool_calling"):
        value = item.get(key)
        if isinstance(value, bool):
            return value
    caps = item.get("capabilities")
    if isinstance(caps, dict):
        for key in ("tools", "tool_calling"):
            value = caps.get(key)
            if isinstance(value, bool):
                return value
    params = item.get("supported_parameters")
    if isinstance(params, list):
        lowered = {str(p).lower() for p in params}
        if lowered & {"tools", "tool_choice"}:
            return True
    return None


def _build_model_entry(item, name):
    meta = item if isinstance(item, dict) else {}
    lowered = name.lower()
    vision = _has_vision(meta) or any(h in lowered for h in _VISION_NAME_HINTS)
    if not vision:
        vision = re.search(r"(?:^|[-_/])vl(?:[-_/]|$)", lowered) is not None
    reasoning = _has_reasoning(meta) or any(h in lowered for h in _REASONING_NAME_HINTS)
    if not reasoning:
        reasoning = re.search(r"(?:^|[-_/])o[134](?:[-_/]|$)", lowered) is not None
    tools = _tool_flag(meta)
    if tools is None:
        tools = not any(h in lowered for h in _TOOL_EXCLUDE_HINTS)
    entry = {
        "id": name,
        "vision": bool(vision),
        "reasoning": bool(reasoning),
        "tools": bool(tools),
    }
    context = _context_of(meta, name)
    if context:
        entry["context"] = context
    return entry


def _extract_models(payload):
    """兼容不同服务商的模型列表返回格式，并附带能力信息"""
    items = None
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for key in ("data", "models", "result", "items"):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
    if not items:
        return []

    models = {}
    for item in items:
        if isinstance(item, str):
            name = item
        elif isinstance(item, dict):
            name = item.get("id") or item.get("name") or item.get("model")
        else:
            name = ""
        name = str(name or "").strip()
        if name.startswith("models/"):
            name = name[len("models/"):]
        if name and name not in models:
            models[name] = _build_model_entry(item, name)
    return [models[name] for name in sorted(models)]


def _fetch_openai_models(base_url, api_key, timeout, proxies):
    url = f"{str(base_url).rstrip('/')}/models"
    resp = requests.get(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        timeout=timeout,
        proxies=proxies,
    )
    _raise_for_status(resp)
    return _extract_models(resp.json())


def _fetch_gemini_models(api_key, timeout, proxies):
    """Gemini 模型目录走官方原生接口，只保留支持 generateContent 的模型"""
    resp = requests.get(
        "https://generativelanguage.googleapis.com/v1beta/models",
        params={"key": api_key},
        timeout=timeout,
        proxies=proxies,
    )
    _raise_for_status(resp)
    payload = resp.json()
    models = {}
    for item in payload.get("models") or []:
        methods = item.get("supportedGenerationMethods") or []
        if methods and "generateContent" not in methods:
            continue
        name = str(item.get("name") or "").strip()
        if name.startswith("models/"):
            name = name[len("models/"):]
        if name and name not in models:
            models[name] = _build_model_entry(item, name)
    return [models[name] for name in sorted(models)]


def fetch_models(api_mode, base_url, api_key, timeout=20):
    """通过服务商接口获取模型目录，返回模型名称列表"""
    api_key = str(api_key or "").strip()
    base_url = str(base_url or "").strip()
    if not api_key:
        raise ProviderError("请先填写 API Key")
    if api_mode != "gemini" and not base_url:
        raise ProviderError("请先填写 API 地址")

    proxies = fun_proxy.request_proxies("ai")
    try:
        if api_mode == "gemini":
            return _fetch_gemini_models(api_key, timeout, proxies)
        return _fetch_openai_models(base_url, api_key, timeout, proxies)
    except ProviderError:
        raise
    except requests.exceptions.Timeout:
        raise ProviderError("请求服务商超时，请检查网络或代理设置")
    except requests.exceptions.RequestException as e:
        raise ProviderError(f"请求服务商失败：{str(e)}")