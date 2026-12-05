# AI 相关路由（对话、配置）
import logging

from flask import Blueprint, request

from utils import fun_aiJobs, fun_aiProviders
from utils.fun_config import get_ai_chat_config, save_ai_chat_config
from utils.fun_conversation import (
    list_conversations, get_conversation, create_conversation,
    delete_conversation, rename_conversation
)
from utils.fun_response import success, error

logger = logging.getLogger(__name__)
ai_bp = Blueprint('ai', __name__)


@ai_bp.route("/aiChatConfig", methods=["GET"])
def get_ai_chat_configuration():
    try:
        config = get_ai_chat_config()
        return success(config)
    except Exception as e:
        logger.error(f"[aiChatConfig] 获取配置失败: {str(e)}", exc_info=True)
        return error("获取AI对话配置失败", 500, msg=str(e))


@ai_bp.route("/saveAiChatConfig", methods=["POST"])
def submit_saveaichatconfig():
    if request.method == "POST":
        data = request.json
        if not data:
            return error("请求体为空", 400)
        try:
            save_ai_chat_config(data)
            return success()
        except Exception as e:
            logger.error(f"[saveAiChatConfig] 保存配置失败: {str(e)}", exc_info=True)
            return error("保存AI对话配置失败", 500, msg=str(e))
    else:
        return error("请求方法不被允许", 405)


@ai_bp.route("/aiChat", methods=["POST"])
def submit_aiChat():
    """启动一轮 AI 生成：后端后台执行，前端通过事件接口获取输出"""
    if request.method != "POST":
        return error("请求方法不被允许", 405)
    data = request.json
    if not data:
        return error("请求体为空", 400)
    username = str(data.get("username") or "").strip()
    if not username:
        return error("缺少username参数", 400)
    message = str(data.get("message") or "").strip()
    if not message:
        return error("请输入消息内容", 400)

    try:
        job = fun_aiJobs.start_job(
            username,
            message,
            data.get("conversation_id") or None,
            provider=data.get("provider") or None,
            model=data.get("model") or None,
        )
        return success({
            "conversation_id": job["conversation_id"],
            "status": job["status"],
        })
    except Exception as e:
        logger.error(f"[aiChat] 启动失败: {str(e)}", exc_info=True)
        return error("启动AI对话失败", 500, msg=str(e))


@ai_bp.route("/aiChatEvents", methods=["GET"])
def submit_aiChatEvents():
    """读取指定对话当前任务的输出事件（支持从 offset 续传）"""
    username = request.args.get("username", "").strip()
    conversation_id = request.args.get("conversation_id", "").strip()
    if not username:
        return error("缺少username参数", 400)
    if not conversation_id:
        return error("缺少对话ID", 400)
    try:
        return success(fun_aiJobs.snapshot(username, conversation_id, request.args.get("offset", 0)))
    except Exception as e:
        logger.error(f"[aiChatEvents] 获取失败: {str(e)}", exc_info=True)
        return error("获取AI对话输出失败", 500, msg=str(e))


@ai_bp.route("/aiChatStop", methods=["POST"])
def submit_aiChatStop():
    """停止指定对话正在进行的生成"""
    data = request.json or {}
    username = str(data.get("username") or "").strip()
    conversation_id = str(data.get("conversation_id") or "").strip()
    if not username:
        return error("缺少username参数", 400)
    if not conversation_id:
        return error("缺少对话ID", 400)
    try:
        return success({"stopped": fun_aiJobs.stop_job(username, conversation_id)})
    except Exception as e:
        logger.error(f"[aiChatStop] 停止失败: {str(e)}", exc_info=True)
        return error("停止AI对话失败", 500, msg=str(e))


@ai_bp.route("/aiProviders", methods=["GET"])
def submit_aiProviders():
    """预设的 AI 服务商列表（名称、OpenAI 兼容地址、获取密钥入口）"""
    try:
        return success({"presets": fun_aiProviders.get_presets()})
    except Exception as e:
        logger.error(f"[aiProviders] 获取服务商列表失败: {str(e)}", exc_info=True)
        return error("获取AI服务商列表失败", 500, msg=str(e))


@ai_bp.route("/fetchAiModels", methods=["POST"])
def submit_fetchAiModels():
    """按服务商接口拉取模型目录，供设置页直接选择添加"""
    data = request.json or {}
    provider_id = str(data.get("provider") or "").strip()
    if not provider_id:
        return error("缺少服务商参数", 400)

    preset = fun_aiProviders.get_preset(provider_id) or {}
    saved = (get_ai_chat_config().get("providers") or {}).get(provider_id) or {}
    api_mode = preset.get("api_mode", "openai")
    base_url = str(data.get("base_url") or saved.get("base_url") or preset.get("base_url") or "").strip()
    api_key = str(data.get("api_key") or saved.get("api_key") or "").strip()

    try:
        models = fun_aiProviders.fetch_models(api_mode, base_url, api_key)
        return success({"models": models})
    except fun_aiProviders.ProviderError as e:
        return error(str(e), 400)
    except Exception as e:
        logger.error(f"[fetchAiModels] 获取模型列表失败: {str(e)}", exc_info=True)
        return error("获取模型列表失败", 500, msg=str(e))


@ai_bp.route("/aiConversations", methods=["GET"])
def submit_aiConversations():
    """该账号的对话列表"""
    username = request.args.get("username", "").strip()
    if not username:
        return error("缺少username参数", 400)
    try:
        return success(list_conversations(username))
    except Exception as e:
        logger.error(f"[aiConversations] 获取对话列表失败: {str(e)}", exc_info=True)
        return error("获取对话列表失败", 500, msg=str(e))


@ai_bp.route("/aiConversation", methods=["GET"])
def submit_aiConversation():
    """该账号下某个对话的完整内容"""
    conv_id = request.args.get("id", "")
    username = request.args.get("username", "").strip()
    if not conv_id:
        return error("缺少对话ID", 400)
    if not username:
        return error("缺少username参数", 400)
    try:
        conv = get_conversation(username, conv_id)
        if conv is None:
            return error("对话不存在", 404)
        return success(conv)
    except Exception as e:
        logger.error(f"[aiConversation] 获取对话失败: {str(e)}", exc_info=True)
        return error("获取对话失败", 500, msg=str(e))


@ai_bp.route("/newAiConversation", methods=["POST"])
def submit_newAiConversation():
    data = request.json or {}
    username = str(data.get("username") or "").strip()
    if not username:
        return error("缺少username参数", 400)
    try:
        conv_id = create_conversation(username)
        return success({"id": conv_id})
    except Exception as e:
        logger.error(f"[newAiConversation] 创建对话失败: {str(e)}", exc_info=True)
        return error("创建对话失败", 500, msg=str(e))


@ai_bp.route("/deleteAiConversation", methods=["POST"])
def submit_deleteAiConversation():
    data = request.json
    if not data or not data.get("id"):
        return error("缺少对话ID", 400)
    username = str(data.get("username") or "").strip()
    if not username:
        return error("缺少username参数", 400)
    try:
        if delete_conversation(username, data["id"]):
            return success()
        return error("对话不存在", 404)
    except Exception as e:
        logger.error(f"[deleteAiConversation] 删除对话失败: {str(e)}", exc_info=True)
        return error("删除对话失败", 500, msg=str(e))


@ai_bp.route("/renameAiConversation", methods=["POST"])
def submit_renameAiConversation():
    data = request.json
    if not data or not data.get("id") or not data.get("title"):
        return error("缺少对话ID或标题", 400)
    username = str(data.get("username") or "").strip()
    if not username:
        return error("缺少username参数", 400)
    try:
        if rename_conversation(username, data["id"], data["title"]):
            return success()
        return error("对话不存在", 404)
    except Exception as e:
        logger.error(f"[renameAiConversation] 重命名对话失败: {str(e)}", exc_info=True)
        return error("重命名对话失败", 500, msg=str(e))
