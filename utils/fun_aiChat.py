import json
import logging
import time

import requests

from utils import fun_aiProviders, fun_proxy
from utils.fun_config import get_ai_chat_config

logger = logging.getLogger(__name__)

# AI 请求失败重试：最多尝试 5 次（含首次），可重试错误按指数退避
AI_MAX_ATTEMPTS = 5
AI_RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class AIRequestError(Exception):
    """AI 请求重试后仍失败，异常信息可直接展示给用户"""


def _extract_error_detail(resp):
    """从服务商错误响应中提取可读信息，兼容 OpenAI 与 Gemini 的返回结构"""
    payload = None
    try:
        payload = resp.json()
    except Exception:
        payload = None

    text = ""
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("status") or "")
        elif isinstance(err, str):
            text = err
        elif payload.get("message"):
            text = str(payload.get("message"))
    elif isinstance(payload, list) and payload and isinstance(payload[0], dict):
        err = payload[0].get("error")
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("status") or "")
        elif isinstance(err, str):
            text = err

    if not text:
        try:
            text = (resp.text or "").strip()
        except Exception:
            text = ""
    # 压缩空白并截断，避免把整段 HTML/JSON 塞进界面
    text = " ".join(text.split())
    return text[:400] or "无详细错误信息"


def _retry_delay(resp, attempt):
    """优先使用服务端 Retry-After，否则指数退避，最长 10 秒"""
    if resp is not None:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return max(1, min(int(float(retry_after)), 10))
            except (TypeError, ValueError):
                pass
    return min(2 ** (attempt - 1), 8)


def _sleep_with_cancel(delay, cancel_event):
    """带取消检查的等待：用户点停止后能立刻退出，而不是卡在退避里"""
    end = time.time() + delay
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return False
        remaining = end - time.time()
        if remaining <= 0:
            return True
        time.sleep(min(0.2, remaining))


def _post_chat_stream(chat_url, headers, payload, cancel_event=None):
    """发起流式对话请求；限流、服务端异常、网络异常自动重试。

    生成器产出:
        {"type": "retry", "content": str} 重试提示（调用方可直接转发给前端）
        {"type": "_response", "response": resp} 请求成功的响应
    用户取消时直接结束；重试用尽则抛出 AIRequestError。
    """
    last_error = ""
    attempts = 0
    for attempt in range(1, AI_MAX_ATTEMPTS + 1):
        if cancel_event is not None and cancel_event.is_set():
            return
        attempts = attempt
        try:
            # 连接超时 10s，读取超时 60s：代理或服务端无响应时不会长时间卡住
            resp = requests.post(
                chat_url,
                headers=headers,
                json=payload,
                stream=True,
                timeout=(10, 60),
                proxies=fun_proxy.request_proxies("ai"),
            )
            # 未声明 charset 的响应统一按 UTF-8 读取，避免错误日志与正文乱码
            resp.encoding = "utf-8"
        except requests.exceptions.RequestException as e:
            last_error = f"网络请求异常：{type(e).__name__}: {e}"
            if attempt >= AI_MAX_ATTEMPTS:
                break
            delay = _retry_delay(None, attempt)
            logger.warning(
                f"[aiChat] {last_error}（第 {attempt}/{AI_MAX_ATTEMPTS} 次），{delay}s 后重试"
            )
            yield {
                "type": "retry",
                "content": f"AI 请求失败（{type(e).__name__}），{delay} 秒后重试（{attempt}/{AI_MAX_ATTEMPTS}）",
            }
            if not _sleep_with_cancel(delay, cancel_event):
                return
            continue

        if resp.status_code == 200:
            yield {"type": "_response", "response": resp}
            return

        detail = _extract_error_detail(resp)
        last_error = f"HTTP {resp.status_code} - {detail}"
        retryable = resp.status_code in AI_RETRY_STATUS
        delay = _retry_delay(resp, attempt)
        try:
            resp.close()
        except Exception:
            pass

        if not retryable or attempt >= AI_MAX_ATTEMPTS:
            break
        logger.warning(
            f"[aiChat] {last_error}（第 {attempt}/{AI_MAX_ATTEMPTS} 次），{delay}s 后重试"
        )
        yield {
            "type": "retry",
            "content": f"AI 请求失败（HTTP {resp.status_code}），{delay} 秒后重试（{attempt}/{AI_MAX_ATTEMPTS}）",
        }
        if not _sleep_with_cancel(delay, cancel_event):
            return

    raise AIRequestError(f"{last_error}（已尝试 {attempts} 次）")

# 单个工具返回给 AI 的 RSS 条目标题上限，避免多轮搜索把上下文撑爆
MAX_RSS_TITLES = 60
# 单个搜索工具返回给 AI 的条目上限
MAX_SEARCH_ITEMS = 20

# ---------- API 配置（从 ai_chat_config.json 读取） ----------
def _get_chat_config():
    return get_ai_chat_config()


# ---------- 工具定义 ----------
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_rss_bangumi",
            "description": (
                "【RSS 资源搜索】在网页「设置」中当前启用的 RSS 站点（蜜柑计划/MioBT/ACG.RIP/萌番组，可用 match_download_rule 切换）"
                "搜索可下载的番剧与剧集资源，返回番剧匹配项、RSS 搜索链接以及 RSS 条目标题。"
                "这是唯一能查到可下载/可订阅资源（单集、合集、字幕组）的搜索工具。"
                "keyword 支持用空格拼接多个筛选关键词，站点会按空格拆词同时匹配，"
                "例如「葬送的芙莉莲 樱都字幕组 1080p 简日」，用于把结果限定到指定字幕组/分辨率/语言，避免同一集出现多个重复版本。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "搜索关键词，可用空格拼接多个筛选词，例如「葬送的芙莉莲 樱都字幕组 1080p」"
                    }
                },
                "required": ["keyword"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_bangumi_api",
            "description": (
                "【Bangumi 条目搜索】调用 Bangumi(bgm.tv) 公共接口搜索番剧条目元数据，"
                "返回条目ID、原名、中文名、放送日期、平台、集数、评分、简介。"
                "用于查询番剧的官方资料（原名、共几集、哪年放送、评分多少），不返回任何下载资源；"
                "返回的 id 是 bgm.tv 条目ID，不能用于订阅或字幕组查询。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "番剧名称关键词，建议用原名或中文名"
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回多少条，默认 10"
                    }
                },
                "required": ["keyword"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_subgroup_info",
            "description": "获取指定番剧在 RSS 站点上的所有字幕组信息，bangumi_id 需取自 search_rss_bangumi 的返回结果",
            "parameters": {
                "type": "object",
                "properties": {
                    "bangumi_id": {
                        "type": "string",
                        "description": "番剧ID，从 search_rss_bangumi 结果中获取"
                    }
                },
                "required": ["bangumi_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "add_rss_subscription",
            "description": "添加RSS订阅源到下载器，输入RSS链接和保存路径",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "RSS订阅链接"
                    },
                    "path": {
                        "type": "string",
                        "description": "保存目录路径，默认为空字符串表示默认路径"
                    }
                },
                "required": ["url"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "subscribe_rss_search",
            "description": (
                "【通过 RSS 搜索链接订阅】把空格拼接的关键词拼成当前 RSS 站点的搜索链接，作为订阅源加入下载器。"
                "关键词必须先用 search_rss_bangumi 验证过，确认结果中每一集都唯一且符合要求（指定字幕组/分辨率/语言）后再调用；"
                "只写番剧名会导致同时订阅到多个字幕组，同一集出现重复版本，"
                "应写成「番剧名 字幕组 分辨率 语言」这样的组合。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "空格拼接的筛选关键词，例如「葬送的芙莉莲 樱都字幕组 1080p 简日」"
                    },
                    "path": {
                        "type": "string",
                        "description": "保存目录路径，留空使用默认路径"
                    }
                },
                "required": ["keyword"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_rss_feeds",
            "description": "获取下载器中当前的RSS订阅源列表和RSS条目",
            "parameters": {
                "type": "object",
                "properties": {
                    "withData": {
                        "type": "boolean",
                        "description": "是否附带条目的详细数据，默认为false"
                    }
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_rss_subscription",
            "description": (
                "删除下载器中已订阅的RSS订阅源。feed_path 需与 get_rss_feeds 返回的订阅源名称完全一致，"
                "删除前应先调用 get_rss_feeds 确认名称，且必须经用户确认后再执行"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "feed_path": {
                        "type": "string",
                        "description": "要删除的订阅源名称（即 get_rss_feeds 返回的 feeds 列表中的名称）"
                    }
                },
                "required": ["feed_path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_rss_download_rule",
            "description": "为下载器的RSS订阅设置自动下载规则。需要规则名称和规则定义(JSON格式)",
            "parameters": {
                "type": "object",
                "properties": {
                    "rule_name": {
                        "type": "string",
                        "description": "规则名称"
                    },
                    "rule_def": {
                        "type": "object",
                        "description": "规则定义，包含enabled(true/false)、mustContain(必须包含的文本)、mustNotContain(不得包含的文本)、useRegex(true/false)、episodes(剧集过滤，如1-12,13)、feedIds(生效的订阅源ID列表，空表示全部)、savePath(保存目录，留空使用默认)、addPaused(是否暂停添加)等字段"
                    }
                },
                "required": ["rule_name", "rule_def"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_rss_rules",
            "description": "获取下载器中已有的RSS下载规则列表",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_rss_download_rule",
            "description": (
                "删除下载器中已存在的RSS下载规则。rule_name 需与 get_rss_rules 返回的规则名称完全一致，"
                "删除前应先调用 get_rss_rules 确认名称，且必须经用户确认后再执行"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "rule_name": {
                        "type": "string",
                        "description": "要删除的规则名称（即 get_rss_rules 返回的规则名）"
                    }
                },
                "required": ["rule_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "add_download_task",
            "description": "添加下载任务到下载器，可以传入磁力链接、种子URL或直接下载链接",
            "parameters": {
                "type": "object",
                "properties": {
                    "urls": {
                        "type": "string",
                        "description": "下载链接，支持磁力链接或HTTP下载链接，多个链接用换行分隔"
                    },
                    "savepath": {
                        "type": "string",
                        "description": "保存目录路径，留空则使用默认路径"
                    }
                },
                "required": ["urls"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_download_status",
            "description": "获取下载器当前下载任务列表和状态",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "match_download_rule",
            "description": "切换使用现有的搜索规则（如mikan_project、acg_rip等），切换后搜索番剧时将使用该规则",
            "parameters": {
                "type": "object",
                "properties": {
                    "rule_name": {
                        "type": "string",
                        "description": "规则名称，如：mikan_project、acg_rip、bangumi_moe、mio_bt"
                    }
                },
                "required": ["rule_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_disk_roots",
            "description": (
                "【磁盘容量】列出运行本软件的机器上所有磁盘/挂载点及其容量"
                "（总容量、已用、可用、使用率）。要决定下载保存到哪个盘时先调用本工具，"
                "优先选择剩余空间充足的磁盘。"
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_local_directory",
            "description": (
                "【浏览本地目录】列出指定目录下的子文件夹与所在磁盘容量，路径需为部署机上的真实路径。"
                "includeFiles 为 true 时同时列出文件（含大小），可用于确认目录是否已存在、"
                "或检查是否已经下载过同名内容。只输入盘符（如 D:）也可正常读取该盘根目录。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "要查看的目录路径，例如 D:\\ 或 D:\\Downloads\\番剧"
                    },
                    "includeFiles": {
                        "type": "boolean",
                        "description": "是否同时列出文件，默认 false"
                    }
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_local_directory",
            "description": (
                "【新建目录】在指定父目录下新建文件夹，用于下载前准备好保存目录。"
                "父目录必须已存在；文件夹已存在时会提示。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "parent": {
                        "type": "string",
                        "description": "父目录路径，必须已存在，例如 D:\\Downloads\\番剧"
                    },
                    "name": {
                        "type": "string",
                        "description": "要新建的文件夹名称"
                    }
                },
                "required": ["parent", "name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_downloader_config",
            "description": (
                "【下载器设置】查看当前下载器配置：下载器类型、默认保存路径、下载/上传限速、"
                "是否做种、RSS 刷新间隔。用于了解默认下载位置与限速情况。"
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    }
]


# ---------- 工具 → 前端组件映射 ----------
# 每种工具返回：(ai_text, component, data)
#   ai_text   — 发给 AI 的文字描述（裁剪后）
#   component — 前端要渲染的组件名
#   data      — 前端组件的 props 数据

# ---------- RSS / 下载状态辅助函数 ----------
def _extract_rss_titles(rss_json):
    """从 RSS 搜索结果里取出条目标题列表"""
    try:
        data = json.loads(rss_json) if isinstance(rss_json, str) else rss_json
        items = data["rss"]["channel"].get("item") or []
        if isinstance(items, dict):
            items = [items]
        return [str(item.get("title", "")) for item in items if isinstance(item, dict)]
    except Exception:
        return []


def _summarize_rss_search(raw):
    """把 RSS 搜索结果整理成便于 AI 判断的文本（番剧匹配项 + 条目标题）"""
    bangumi_items = raw.get("bangumiItem") or []
    lines = [f"番剧匹配数: {len(bangumi_items)}"]
    for item in bangumi_items[:MAX_SEARCH_ITEMS]:
        lines.append(
            f"- {item.get('title', '')} | bangumiId: {item.get('bangumiId', '')} | 订阅源: {item.get('rss_url', '')}"
        )

    titles = _extract_rss_titles(raw.get("rss"))
    lines.append(f"RSS 条目数: {len(titles)}")
    for title in titles[:MAX_RSS_TITLES]:
        lines.append(f"- {title}")
    if len(titles) > MAX_RSS_TITLES:
        lines.append(f"...（其余 {len(titles) - MAX_RSS_TITLES} 条已省略）")
    return "\n".join(lines)


def _search_bangumi_api(keyword, limit=10):
    """调用 Bangumi 公共接口搜索番剧条目，复用 routes/bangumi.py 的请求实现

    返回整理后的条目列表；请求失败返回 None。
    """
    from routes.bangumi import request_bangumi_api, BangumiApiError

    try:
        payload = request_bangumi_api(
            "v0/search/subjects",
            method="POST",
            data=json.dumps({"keyword": keyword, "filter": {"type": [2]}}, ensure_ascii=False),
            headers={"Content-Type": "application/json"},
        )
    except BangumiApiError as e:
        logger.error(f"[aiChat] Bangumi 搜索失败: {str(e)}")
        return None

    subjects = (payload or {}).get("data") or []
    return [
        {
            "bgmId": s.get("id"),
            "name": s.get("name", ""),
            "name_cn": s.get("name_cn", ""),
            "放送日期": s.get("date", ""),
            "平台": s.get("platform", ""),
            "集数": s.get("eps"),
            "评分": (s.get("rating") or {}).get("score"),
            "简介": (s.get("summary") or "")[:80],
        }
        for s in subjects[:limit]
    ]


def _count_rss_items(feeds_data):
    """统计 RSS 条目总数（新接口返回订阅数组）"""
    if not isinstance(feeds_data, list):
        return 0
    return sum(len(feed.get("articles") or []) for feed in feeds_data)


def _summarize_torrents(torrents):
    """汇总种子下载状态"""
    if not isinstance(torrents, list):
        return json.dumps(torrents, ensure_ascii=False)
    summaries = []
    for t in torrents:
        name = t.get("name", "未知")
        progress = float(t.get("progress") or 0)
        state = t.get("state", "unknown")
        size = t.get("size", 0)
        summaries.append(f"{name} | 进度: {progress:.1f}% | 状态: {state} | 大小: {size/(1024**3):.2f}GB")
    return "\n".join(summaries[:20])  # 最多返回20条


def _summarize_rss_rules(rules):
    """汇总 RSS 下载规则"""
    if not isinstance(rules, list):
        return json.dumps(rules, ensure_ascii=False)
    summaries = []
    for rule in rules:
        name = rule.get("name", "")
        enabled = rule.get("enabled", False)
        must_contain = rule.get("mustContain", "")
        must_not = rule.get("mustNotContain", "")
        status = "启用" if enabled else "禁用"
        line = f"[{status}] {name} | 必须包含: {must_contain or '无'} | 排除: {must_not or '无'}"
        summaries.append(line)
    return "\n".join(summaries) if summaries else "暂无RSS下载规则"


# ---------- 本地文件 / 磁盘辅助函数 ----------
# 单个目录返回给 AI 的子文件夹 / 文件数量上限
MAX_DIR_ITEMS = 60
MAX_DIR_FILES = 80


def _format_bytes(value):
    """把字节数格式化为便于阅读的容量文本"""
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "未知"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    index = 0
    while size >= 1024 and index < len(units) - 1:
        size /= 1024
        index += 1
    if index == 0:
        return f"{int(size)}B"
    return f"{size:.1f}{units[index]}"


def _summarize_roots(roots):
    """汇总各磁盘/挂载点的容量"""
    if not roots:
        return "未检测到可用的磁盘或挂载点"
    lines = [f"磁盘数量: {len(roots)}"]
    for root in roots:
        disk = root.get("disk") or {}
        lines.append(
            f"- {root.get('name', '')} | 路径: {root.get('path', '')}"
            f" | 总容量: {_format_bytes(disk.get('total'))}"
            f" | 已用: {_format_bytes(disk.get('used'))}"
            f" | 可用: {_format_bytes(disk.get('free'))}"
            f" | 使用率: {disk.get('percent', 0)}%"
        )
    return "\n".join(lines)


def _summarize_dir(result):
    """汇总目录结构（子文件夹、可选文件、所在磁盘容量）"""
    disk = result.get("disk") or {}
    lines = [
        f"目录: {result.get('path', '')}",
        f"所在磁盘: 总容量 {_format_bytes(disk.get('total'))}"
        f" | 可用 {_format_bytes(disk.get('free'))}"
        f" | 使用率 {disk.get('percent', 0)}%",
    ]

    dirs = result.get("dirs") or []
    lines.append(f"子文件夹数: {len(dirs)}")
    for item in dirs[:MAX_DIR_ITEMS]:
        lines.append(f"- {item.get('name', '')}")
    if len(dirs) > MAX_DIR_ITEMS:
        lines.append(f"...（其余 {len(dirs) - MAX_DIR_ITEMS} 个子文件夹已省略）")

    files = result.get("files")
    if files is not None:
        lines.append(f"文件数: {len(files)}")
        for item in files[:MAX_DIR_FILES]:
            lines.append(f"- {item.get('name', '')} | {_format_bytes(item.get('size'))}")
        if len(files) > MAX_DIR_FILES:
            lines.append(f"...（其余 {len(files) - MAX_DIR_FILES} 个文件已省略）")
    return "\n".join(lines)


def _execute_tool(name, arguments):
    """执行工具，返回 (ai_text, component, data) 三元组。"""
    try:
        if name == "search_rss_bangumi":
            from crawler.get_info import get_info_list
            keyword = arguments.get("keyword", "")
            raw = get_info_list(banguminame=keyword)
            if not raw:
                return "RSS 搜索失败或未找到相关资源，请检查网络与代理设置", None, {"message": "RSS 搜索失败或未找到相关资源"}
            ai_text = _summarize_rss_search(raw)
            # 前端用完整数据渲染搜索结果卡片，AI 只看整理后的文本
            return ai_text, "SearchResult", raw

        elif name == "search_bangumi_api":
            keyword = arguments.get("keyword", "")
            try:
                limit = int(arguments.get("limit") or 10)
            except (TypeError, ValueError):
                limit = 10
            if not keyword:
                return "请提供番剧名称关键词", None, {"message": "请提供番剧名称关键词"}
            subjects = _search_bangumi_api(keyword, limit=limit)
            if subjects is None:
                return "Bangumi 接口请求失败，请检查网络或代理设置", None, {"message": "Bangumi 接口请求失败"}
            if not subjects:
                return f"Bangumi 上没有找到与「{keyword}」相关的番剧条目", None, {"message": "未找到相关番剧条目"}
            ai_text = json.dumps(subjects, ensure_ascii=False)
            return ai_text, None, {"message": ai_text}

        elif name == "get_subgroup_info":
            from crawler.get_subgroupinfo import get_subgroup_info
            raw = get_subgroup_info(bangumiId=arguments.get("bangumi_id", ""))
            if not raw:
                return "未找到字幕组信息", "SubgroupList", []
            ai_text = json.dumps(raw, ensure_ascii=False)
            return ai_text, "SubgroupList", raw

        # ---------- 下载器 / RSS 工具 ----------
        elif name == "subscribe_rss_search":
            from crawler.get_info import build_rss_search_url
            from utils import downloader
            keyword = (arguments.get("keyword") or "").strip()
            if not keyword:
                return "订阅关键词不能为空", None, {"message": "订阅关键词不能为空"}
            url = build_rss_search_url(keyword, url_encode=True)
            try:
                downloader.add_feed(url, name=arguments.get("path", ""))
                return f"已通过 RSS 搜索链接订阅: {url}", None, {"message": f"已订阅: {url}"}
            except Exception as e:
                return f"订阅失败: {e}", None, {"message": f"订阅失败: {e}"}

        elif name == "add_rss_subscription":
            from utils import downloader
            url = arguments.get("url", "")
            try:
                downloader.add_feed(url, name=arguments.get("path", ""))
                return f"已成功添加RSS订阅: {url}", None, {"message": f"已添加RSS订阅: {url}"}
            except Exception as e:
                return f"添加RSS订阅失败: {e}", None, {"message": f"添加失败: {e}"}

        elif name == "get_rss_feeds":
            from utils import downloader
            with_data = bool(arguments.get("withData", False))
            try:
                feeds = downloader.list_feeds(with_data=with_data)
            except Exception as e:
                return f"获取RSS订阅失败: {e}", None, {"message": f"获取RSS订阅失败: {e}"}
            if not feeds:
                return "当前没有RSS订阅源", None, {"message": "当前没有RSS订阅源"}
            ai_text = json.dumps({
                "feeds": [feed.get("name") for feed in feeds],
                "total_items": _count_rss_items(feeds),
            }, ensure_ascii=False)
            return ai_text, "SubscribeTable", feeds

        elif name == "delete_rss_subscription":
            from utils import downloader
            feed_path = arguments.get("feed_path", "")
            if not feed_path:
                return "请提供要删除的订阅源名称", None, {"message": "请提供要删除的订阅源名称"}
            feeds = downloader.list_feeds(with_data=False)
            target = next((feed for feed in feeds if feed.get("name") == feed_path), None)
            if target is None:
                tip = f"订阅源 '{feed_path}' 不存在，当前订阅源: {', '.join(f.get('name', '') for f in feeds)}"
                return tip, None, {"message": tip}
            try:
                downloader.remove_feeds([target["id"]])
                return f"已成功删除RSS订阅源: {feed_path}", None, {"message": f"已删除订阅源: {feed_path}"}
            except Exception as e:
                return f"删除订阅源失败: {e}", None, {"message": f"删除失败: {e}"}

        elif name == "set_rss_download_rule":
            from utils import downloader
            rule_name = arguments.get("rule_name", "")
            rule_def = arguments.get("rule_def", {})
            if not rule_name or not rule_def:
                return "规则名称和规则定义不能为空", None, {"message": "规则名称和规则定义不能为空"}
            try:
                downloader.save_rule(rule_name, rule_def)
                return f"已成功设置RSS下载规则: {rule_name}", None, {"message": f"已设置RSS下载规则: {rule_name}"}
            except Exception as e:
                return f"设置RSS规则失败: {e}", None, {"message": f"设置失败: {e}"}

        elif name == "get_rss_rules":
            from utils import downloader
            try:
                rules = downloader.list_rules()
            except Exception as e:
                return f"获取RSS规则失败: {e}", None, {"message": f"获取失败: {e}"}
            return json.dumps(rules, ensure_ascii=False), None, {"message": _summarize_rss_rules(rules)}

        elif name == "delete_rss_download_rule":
            from utils import downloader
            rule_name = arguments.get("rule_name", "")
            if not rule_name:
                return "请提供要删除的规则名称", None, {"message": "请提供要删除的规则名称"}
            rule_names = [rule.get("name") for rule in downloader.list_rules()]
            if rule_name not in rule_names:
                tip = f"规则 '{rule_name}' 不存在，当前规则: {', '.join(rule_names)}"
                return tip, None, {"message": tip}
            try:
                downloader.remove_rule(rule_name)
                return f"已成功删除RSS下载规则: {rule_name}", None, {"message": f"已删除规则: {rule_name}"}
            except Exception as e:
                return f"删除RSS下载规则失败: {e}", None, {"message": f"删除失败: {e}"}

        elif name == "add_download_task":
            from utils import downloader
            urls = arguments.get("urls", "")
            if isinstance(urls, str):
                urls = [line.strip() for line in urls.splitlines() if line.strip()]
            if not urls:
                return "下载链接不能为空", None, {"message": "下载链接不能为空"}
            try:
                result = downloader.add_torrents(
                    urls, save_path=arguments.get("savepath", ""), paused=False)
                return f"已添加下载任务 {result['added']} 个", None, {"message": "下载任务已添加"}
            except Exception as e:
                return f"添加下载任务失败: {e}", None, {"message": f"添加失败: {e}"}

        elif name == "get_download_status":
            from utils import downloader
            try:
                torrents = downloader.list_torrents()
            except Exception as e:
                return f"获取下载状态失败: {e}", None, {"message": f"获取失败: {e}"}
            summary = _summarize_torrents(torrents)
            return summary, None, {"message": summary}

        elif name == "match_download_rule":
            from utils.fun_config import update_used_rule, get_rule_config
            rule_name = arguments.get("rule_name", "")
            if not rule_name:
                return "请提供规则名称", None, {"message": "请提供规则名称"}
            available_rules = [r["name"] for r in get_rule_config().get("rule_list", [])]
            if rule_name not in available_rules:
                return f"规则 '{rule_name}' 不存在，可用规则: {', '.join(available_rules)}", None, {"message": f"规则不存在，可用: {', '.join(available_rules)}"}
            if update_used_rule(rule_name):
                return f"已切换到搜索规则: {rule_name}", None, {"message": f"已切换到搜索规则: {rule_name}"}
            return f"切换规则失败", None, {"message": "切换规则失败"}

        # ---------- 本地文件 / 磁盘工具 ----------
        elif name == "list_disk_roots":
            from utils import fun_fs
            try:
                roots = fun_fs.list_roots()
            except Exception as e:
                return f"读取磁盘列表失败: {e}", None, {"message": f"读取磁盘列表失败: {e}"}
            ai_text = _summarize_roots(roots)
            return ai_text, None, {"message": ai_text}

        elif name == "list_local_directory":
            from utils import fun_fs
            path = str(arguments.get("path") or "").strip()
            if not path:
                return ("请提供要查看的目录路径，可先用 list_disk_roots 获取各盘符根路径",
                        None, {"message": "请提供要查看的目录路径"})
            try:
                result = fun_fs.list_dir(
                    path, include_files=bool(arguments.get("includeFiles", False)))
            except FileNotFoundError:
                return f"目录不存在: {path}", None, {"message": f"目录不存在: {path}"}
            except PermissionError:
                return f"没有访问权限: {path}", None, {"message": f"没有访问权限: {path}"}
            except OSError as e:
                return f"读取目录失败: {e}", None, {"message": f"读取目录失败: {e}"}
            ai_text = _summarize_dir(result)
            return ai_text, None, {"message": ai_text}

        elif name == "create_local_directory":
            from utils import fun_fs
            parent = str(arguments.get("parent") or "").strip()
            folder = str(arguments.get("name") or "").strip()
            if not parent or not folder:
                return "请提供父目录路径与文件夹名称", None, {"message": "请提供父目录路径与文件夹名称"}
            try:
                created = fun_fs.create_dir(parent, folder)
            except FileExistsError:
                return (f"文件夹已存在: {parent} 下的 {folder}",
                        None, {"message": f"文件夹已存在: {folder}"})
            except ValueError as e:
                return f"新建文件夹失败: {e}", None, {"message": f"新建文件夹失败: {e}"}
            except FileNotFoundError:
                return f"父目录不存在: {parent}", None, {"message": f"父目录不存在: {parent}"}
            except PermissionError:
                return f"没有访问权限: {parent}", None, {"message": f"没有访问权限: {parent}"}
            except OSError as e:
                return f"新建文件夹失败: {e}", None, {"message": f"新建文件夹失败: {e}"}
            created_path = created.get("path", "")
            return f"已创建文件夹: {created_path}", None, {"message": f"已创建文件夹: {created_path}"}

        elif name == "get_downloader_config":
            from utils.downloader.config import get_downloader_config
            try:
                config = get_downloader_config()
            except Exception as e:
                return f"获取下载器配置失败: {e}", None, {"message": f"获取下载器配置失败: {e}"}
            ai_text = (
                f"下载器类型: {config.get('provider', '')}\n"
                f"默认保存路径: {config.get('save_path', '')}\n"
                f"下载限速: {config.get('download_limit', 0)} KB/s（0 表示不限速）\n"
                f"上传限速: {config.get('upload_limit', 0)} KB/s（0 表示不限速）\n"
                f"做种: {'开启' if config.get('seed_enabled') else '关闭'}\n"
                f"RSS 刷新间隔: {config.get('rss_refresh_minutes', 0)} 分钟"
            )
            return ai_text, None, {"message": ai_text}

        else:
            return f"未知工具: {name}", "ErrorCard", {"message": f"未知工具: {name}"}

    except Exception as e:
        logger.error(f"[aiChat] 工具执行失败: {name}({arguments}) - {str(e)}", exc_info=True)
        return f"工具执行出错: {str(e)}", "ErrorCard", {"message": str(e)}


# ---------- SSE 流解析 ----------
def _parse_sse_stream(response):
    """逐行解析 SSE 流，产出 dict 事件。

    统一按 UTF-8 解码：部分服务商（如硅基流动）的流式响应未声明 charset，
    requests 会退回 ISO-8859-1，导致中文变成乱码。
    """
    for raw_line in response.iter_lines(decode_unicode=False):
        if not raw_line:
            continue
        try:
            line = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            line = raw_line.decode("utf-8", "replace")
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            return
        if not data_str:
            continue
        try:
            yield json.loads(data_str)
        except json.JSONDecodeError:
            logger.debug(f"[aiChat] 忽略无法解析的 SSE 行: {data_str[:200]}")
            continue


def _aggregate_stream_events(response):
    """聚合流式事件。

    产出:
        {"type": "reply_chunk", "content": str}
        {"type": "_tool_calls_aggregated", "tool_calls": [...]}
    """
    tool_calls_accum = {}

    for event in _parse_sse_stream(response):
        choices = event.get("choices") or []
        if not choices:
            continue

        choice = choices[0]
        delta = choice.get("delta") or choice.get("message") or {}
        finish_reason = choice.get("finish_reason") or ""

        content = delta.get("content") or ""
        if content:
            yield {"type": "reply_chunk", "content": content}

        for tc in delta.get("tool_calls") or []:
            idx = tc.get("index")
            tc_id = tc.get("id")
            # 部分服务商（如 Gemini）不返回 index：优先按 id 归并，其次续用最后一个调用
            if idx is None:
                if tc_id:
                    idx = next(
                        (k for k, v in tool_calls_accum.items() if v.get("id") == tc_id),
                        None,
                    )
                    if idx is None:
                        idx = max(tool_calls_accum) + 1 if tool_calls_accum else 0
                else:
                    idx = max(tool_calls_accum) if tool_calls_accum else 0

            if idx not in tool_calls_accum:
                tool_calls_accum[idx] = {
                    "id": tc_id or "",
                    "function": {"name": "", "arguments": ""}
                }
            acc = tool_calls_accum[idx]
            if tc_id:
                acc["id"] = tc_id
            func = tc.get("function") or {}
            if func.get("name"):
                acc["function"]["name"] = func["name"]
            args = func.get("arguments")
            # 少数服务商直接给对象而不是 JSON 字符串
            if isinstance(args, dict):
                args = json.dumps(args, ensure_ascii=False)
            if args:
                acc["function"]["arguments"] += args

        if finish_reason:
            if finish_reason not in ("stop", "length", "content_filter", "tool_calls"):
                logger.debug(f"[aiChat] 未识别的 finish_reason: {finish_reason}")
            break

    # Gemini 等部分服务商在工具调用时返回 stop 或直接 [DONE]，
    # 不能依赖 finish_reason 判断，只要聚合到工具调用就产出，避免调用被丢弃
    if tool_calls_accum:
        yield {"type": "_tool_calls_aggregated", "tool_calls": list(tool_calls_accum.values())}


# ---------- AI 系统描述 ----------
SYSTEM_PROMPT = (
    "你是一个番剧搜索、订阅与下载管理助手，通过调用工具完成任务。\n"
    "\n"
    "【两个搜索工具的区别，务必按需选择】\n"
    "1. search_rss_bangumi —— RSS 资源搜索：查的是网页「设置」里当前启用的 RSS 站点"
    "（蜜柑计划/MioBT/ACG.RIP/萌番组等，可用 match_download_rule 切换）上的可下载资源，"
    "能看到番剧匹配项、字幕组、以及每条 RSS 的剧集标题（单集/合集/分辨率/语言）。"
    "这是唯一能查到可下载、可订阅资源的搜索工具。\n"
    "2. search_bangumi_api —— Bangumi 条目搜索：查的是 Bangumi(bgm.tv) 的番剧资料，"
    "包括原名、中文名、放送日期、平台、总集数、评分、简介，属于元数据，不含任何下载资源。\n"
    "注意：两者返回的 ID 互不相同（RSS 站点番剧ID / bgm.tv 条目ID），"
    "只有 RSS 站点番剧ID 能用于 get_subgroup_info，禁止混用。\n"
    "\n"
    "【搜索订阅流程，必须按此执行】\n"
    "1. 用户要订阅番剧时，先用 search_rss_bangumi 搜索，keyword 用空格拼接多个筛选关键词，"
    "站点会按空格拆词同时匹配，例如「葬送的芙莉莲 樱都字幕组 1080p 简日」。\n"
    "2. 检查返回的 RSS 条目：若同一集出现多个版本（不同字幕组/不同分辨率/不同语言）、"
    "或缺少目标集数，就调整筛选词重新搜索，直到每一集都唯一且符合要求。\n"
    "3. 确认无误后，再用 subscribe_rss_search 传入同一组关键词完成订阅。\n"
    "4. 订阅后可用 get_rss_rules 查看规则，用 set_rss_download_rule 配置 mustContain / mustNotContain，"
    "并开启 smartFilter 与 previouslyMatchedEpisodes，避免同一集重复下载。\n"
    "只写番剧名作为关键词会同时订阅到多个字幕组、同一集重复下载，因此订阅关键词必须带上"
    "字幕组、分辨率、语言等限定词；如果用户没有指定，先询问用户或根据搜索结果显示的常见版本给出建议。\n"
    "\n"
    "【下载保存位置，必须用工具判断】\n"
    "需要决定下载/订阅保存到哪个目录时，按以下顺序操作，禁止凭空编造路径：\n"
    "1. 先调用 list_disk_roots 查看各盘符的剩余空间，优先选择可用空间充足的磁盘；\n"
    "2. 再用 list_local_directory 浏览候选目录结构，需要确认是否已下载过同名内容时把 includeFiles 设为 true；\n"
    "3. 目标文件夹不存在时用 create_local_directory 创建（父目录必须已存在）；\n"
    "4. 最终把确认后的路径用于 add_download_task 的 savepath，或 set_rss_download_rule 的 savePath。\n"
    "get_downloader_config 可查看当前默认保存路径与限速，用户未指定位置时以其默认保存路径为基准。\n"
    "\n"
    "【其他工具】\n"
    "- get_subgroup_info：查看某番剧在某 RSS 站点上的字幕组（bangumi_id 取自 search_rss_bangumi）\n"
    "- add_rss_subscription：添加一个已知的 RSS 链接\n"
    "- get_rss_feeds：查看已订阅的 RSS 源与条目\n"
    "- delete_rss_subscription：删除某个已订阅的 RSS 源（先用 get_rss_feeds 确认名称，再经用户确认后执行）\n"
    "- get_rss_rules：查看已有的 RSS 下载规则\n"
    "- set_rss_download_rule：新增或修改 RSS 下载规则\n"
    "- delete_rss_download_rule：删除某条 RSS 下载规则（先用 get_rss_rules 确认名称，再经用户确认后执行）\n"
    "- add_download_task：添加磁力/种子下载任务\n"
    "- get_download_status：查看下载进度\n"
    "- match_download_rule：切换使用的 RSS 站点\n"
    "- list_disk_roots：查看各盘符容量与可用空间\n"
    "- list_local_directory：浏览本地目录结构（可选含文件），并显示所在磁盘容量\n"
    "- create_local_directory：在已存在的父目录下新建文件夹\n"
    "- get_downloader_config：查看下载器类型、默认保存路径与限速设置\n"
    "删除类工具属于不可逆操作：必须先查询并确认要删除的对象名称，向用户说明后获得确认才能调用。\n"
    "\n"
    "涉及番剧、订阅、下载的问题必须先用工具查询，不要凭记忆编造结果；"
    "每次调用工具前用一句话说明你的判断依据；回答使用与用户相同的语言。"
)


def _sanitize_context(messages):
    """裁掉末尾未配齐 tool 结果的 assistant 工具调用消息。

    网络中断或用户中途停止时，上下文可能停在「已发起工具调用但结果没全部写入」
    的状态，这种半截消息会让下一次请求被 API 拒绝，因此落盘前统一裁掉。
    """
    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            expected = {tc.get("id") for tc in msg["tool_calls"]}
            actual = {m.get("tool_call_id") for m in messages[i + 1:] if m.get("role") == "tool"}
            if not expected.issubset(actual):
                del messages[i:]
            return messages
    return messages


# ---------- 核心对话逻辑 ----------
def chat(message, conversation_id=None, username="", provider=None, model=None, cancel_event=None):
    """返回生成器，逐个产出事件。
    conversation_id: 对话 ID，传 None 表示新对话（后端自动创建）。
    username: 账号名，对话内容按账号分开存储。
    provider/model: 指定本轮使用的服务商与模型，未指定时使用当前配置。
    cancel_event: 后端任务停止事件，重试等待期间可被中断。
    每个轮次结束（正常完成、工具轮次超限、请求出错、用户中断）都会保存已产生的上下文
    （含 tool_calls / tool 结果），下次继续对话时 AI 无需重复调用工具。
    """
    from utils.fun_conversation import (
        get_context_messages, create_conversation, save_conversation_turn
    )

    if not message:
        yield {"type": "error", "content": "请输入消息内容"}
        yield {"type": "done"}
        return

    config = _get_chat_config()
    provider_id = str(provider or config.get("provider") or "").strip()
    active = fun_aiProviders.resolve_provider(config.get("providers") or {}, provider_id)
    api_key = active["api_key"]
    model = str(model or config.get("model") or "").strip()
    chat_url = fun_aiProviders.chat_completions_url(active["base_url"])
    max_tool_rounds = int(config.get("max_tool_rounds") or 50)
    logger.debug(f"[aiChat] 使用服务商: {active['name']}({provider_id}) | 模型: {model}")

    if not api_key:
        yield {"type": "error", "content": "AI 服务未配置，请在对话页打开「AI 服务商」填写对应服务商的 API Key 并启用"}
        yield {"type": "done"}
        return

    if not active.get("enabled"):
        yield {"type": "error", "content": f"服务商「{active['name']}」未启用，请在对话页打开「AI 服务商」开启后重试"}
        yield {"type": "done"}
        return

    if not model:
        yield {"type": "error", "content": "尚未选择对话模型，请在对话页的模型选择器中切换，或打开「AI 服务商」获取模型"}
        yield {"type": "done"}
        return

    if not chat_url:
        yield {"type": "error", "content": "AI 服务地址无效，请在对话页打开「AI 服务商」检查配置"}
        yield {"type": "done"}
        return

    # 确保有对话 ID
    is_new_conv = not conversation_id
    if is_new_conv:
        conversation_id = create_conversation(username)
    yield {"type": "conversation_id", "content": conversation_id}

    # 加载历史上下文（含 tool_calls / tool 结果，AI 无需重复调用工具）
    context_messages = get_context_messages(username, conversation_id) if not is_new_conv else []
    logger.debug(
        f"[aiChat] 对话 {conversation_id} | 新建: {is_new_conv} | 上下文消息数: {len(context_messages)}"
    )

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(context_messages)
    messages.append({"role": "user", "content": message})

    # 本轮新增的展示项（用于前端渲染 & 持久化）
    display_items = []
    # 本轮新增的上下文消息（用户消息 + AI 回复 + 工具调用/结果）
    new_context = [{"role": "user", "content": message}]
    # 本轮已流式产出的文本
    full_reply_parts = []
    # 展示项中是否已写入文本，避免出错落盘时重复追加
    text_item_saved = False

    def persist_turn():
        """把本轮已产生的上下文与展示项落盘。

        正常结束、工具轮次超限、网络/接口出错、用户中断都会走到这里，
        避免一次失败就把整轮上下文丢掉，下次继续对话时 AI 仍能看到
        之前的消息与工具调用结果。
        """
        nonlocal text_item_saved
        all_context = _sanitize_context(context_messages + new_context)
        if not text_item_saved and full_reply_parts:
            # 中途出错/中断时已流式输出的文本，同样补进展示项与上下文，保持前后端一致
            partial_text = "".join(full_reply_parts)
            display_items.append({"type": "text", "content": partial_text})
            all_context.append({"role": "assistant", "content": partial_text})
            text_item_saved = True
        title = message[:30] if is_new_conv else None
        save_conversation_turn(username, conversation_id, message, all_context, display_items, title=title)
        logger.debug(
            f"[aiChat] 落盘对话 {conversation_id} | 上下文消息数: {len(all_context)}"
            f" | 展示项: {len(display_items)}"
        )

    yield {"type": "thinking", "content": "正在分析你的需求..."}

    try:
        for round_num in range(max_tool_rounds):
            resp = None
            try:
                for notice in _post_chat_stream(
                    chat_url,
                    {
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json"
                    },
                    {
                        "model": model,
                        "messages": messages,
                        "tools": TOOLS,
                        "stream": True
                    },
                    cancel_event=cancel_event,
                ):
                    if notice["type"] == "_response":
                        resp = notice["response"]
                    else:
                        # 重试提示实时给到界面，避免看起来像卡死
                        yield notice
            except AIRequestError as e:
                error_text = f"AI 请求失败：{e}"
                logger.error(f"[aiChat] {error_text}")
                # 落盘到展示项，避免前端刷新/续接时错误信息被吞掉
                display_items.append({"type": "text", "content": error_text})
                yield {"type": "error", "content": error_text}
                yield {"type": "done"}
                return

            if resp is None:
                # 用户在重试等待期间点了停止，直接收尾落盘
                return

            aggregated_tool_calls = None
            round_text_parts = []

            try:
                for event in _aggregate_stream_events(resp):
                    if event["type"] == "reply_chunk":
                        full_reply_parts.append(event["content"])
                        round_text_parts.append(event["content"])
                        yield event
                    elif event["type"] == "_tool_calls_aggregated":
                        aggregated_tool_calls = event["tool_calls"]
            except requests.exceptions.RequestException as e:
                error_text = f"AI 响应中断：{type(e).__name__}: {e}"
                logger.error(f"[aiChat] {error_text}")
                display_items.append({"type": "text", "content": error_text})
                yield {"type": "error", "content": error_text}
                yield {"type": "done"}
                return

            # ---- 工具调用 ----
            if aggregated_tool_calls:
                normalized = []
                for tc in aggregated_tool_calls:
                    normalized.append({
                        "id": tc.get("id", ""),
                        "type": "function",
                        "function": tc["function"]
                    })

                # assistant 消息：保留工具调用前的文本内容
                round_text = "".join(round_text_parts)
                # content 统一用字符串而非 None，兼容 Gemini 等对 null 较严格的服务商
                assistant_msg = {"role": "assistant", "content": round_text, "tool_calls": normalized}
                messages.append(assistant_msg)
                new_context.append(assistant_msg)

                for tc in aggregated_tool_calls:
                    func_name = tc["function"]["name"]
                    try:
                        func_args = json.loads(tc["function"]["arguments"])
                    except json.JSONDecodeError:
                        func_args = {}

                    yield {"type": "thinking", "content": f"调用工具: {func_name}"}
                    yield {"type": "tool_call", "name": func_name, "arguments": func_args}

                    # 记录展示项
                    display_items.append({
                        "type": "tool_call",
                        "name": func_name,
                        "args": json.dumps(func_args, ensure_ascii=False, indent=2)
                    })

                    ai_text, component, data = _execute_tool(func_name, func_args)
                    yield {
                        "type": "tool_result",
                        "name": func_name,
                        "result": ai_text,
                        "component": component,
                        "data": data
                    }

                    # 记录展示项
                    display_items.append({
                        "type": "tool_result",
                        "result": ai_text,
                        "component": component,
                        "data": data
                    })

                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tc.get("id", ""),
                        "content": ai_text
                    }
                    messages.append(tool_msg)
                    new_context.append(tool_msg)

                logger.debug(f"[aiChat] 第 {round_num + 1} 轮工具调用完成，继续对话...")
                continue

            # ---- 正常结束 ----
            full_reply = "".join(full_reply_parts)
            if not full_reply:
                full_reply = "抱歉，我没有获取到有效的回复。"

            # 保存最终 AI 回复到上下文
            final_msg = {"role": "assistant", "content": full_reply}
            messages.append(final_msg)
            new_context.append(final_msg)

            # 记录展示项
            display_items.append({"type": "text", "content": full_reply})
            text_item_saved = True

            yield {"type": "reply_complete", "content": full_reply}

            logger.info(f"[aiChat] 完成 {conversation_id} | {active['name']} / {model} | 回复 {len(full_reply)} 字")
            yield {"type": "done"}
            return

        yield {"type": "error", "content": f"工具调用轮次已达上限（{max_tool_rounds} 轮），请简化问题后重试"}
        yield {"type": "done"}

    except requests.exceptions.Timeout:
        logger.error("[aiChat] API 请求超时")
        yield {"type": "error", "content": "AI 服务响应超时，请稍后重试"}
        yield {"type": "done"}
    except requests.exceptions.ConnectionError:
        logger.error("[aiChat] API 连接失败")
        yield {"type": "error", "content": "无法连接 AI 服务，请检查网络"}
        yield {"type": "done"}
    except requests.exceptions.RequestException as e:
        # 流式传输中途断开（ChunkedEncodingError 等）也归到这里
        logger.error(f"[aiChat] API 请求异常: {type(e).__name__} - {str(e)}")
        error_text = f"AI 服务连接中断：{type(e).__name__}: {e}"
        display_items.append({"type": "text", "content": error_text})
        yield {"type": "error", "content": error_text}
        yield {"type": "done"}
    except Exception as e:
        logger.error(f"[aiChat] 对话处理失败: {str(e)}", exc_info=True)
        error_text = f"AI 对话处理出错：{str(e)}"
        display_items.append({"type": "text", "content": error_text})
        yield {"type": "error", "content": error_text}
        yield {"type": "done"}
    finally:
        # 正常结束、报错、被中断都统一在此落盘，保证上下文不因一次失败而丢失
        persist_turn()
