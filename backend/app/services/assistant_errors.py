"""Safe diagnostics for the assistant's model boundary; never expose credentials."""
import logging
import re
import traceback
from uuid import uuid4


logger = logging.getLogger(__name__)


class AssistantModelError(RuntimeError):
    def __init__(self, code, message, retryable=False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def model_error(exc):
    # HelloAgents wraps SDK exceptions, so inspect the chain first and only use
    # its known status-code format as a fallback. Do not return upstream text.
    chain, seen = [], set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    status = next((getattr(e, "status_code", None) for e in chain
                   if isinstance(getattr(e, "status_code", None), int)), None)
    if status is None:
        match = re.search(r"Error code:\s*(\d{3})\b", str(exc))
        status = int(match[1]) if match else None
    if status in (401, 403):
        return AssistantModelError("MODEL_AUTH_FAILED",
            "模型服务鉴权失败，请管理员检查模型密钥和访问权限并重启后端。需求草稿和已有方案已保留；反复重试无法修复鉴权问题。")
    if status == 429:
        return AssistantModelError("MODEL_RATE_LIMITED",
            "模型服务额度不足或请求过于频繁，请检查额度或稍后重试。需求草稿和已有方案已保留。", True)
    if any(isinstance(e, TimeoutError) or "timeout" in type(e).__name__.lower() for e in chain):
        return AssistantModelError("MODEL_TIMEOUT",
            "模型响应超时，本次协商未完成。需求草稿和已有方案已保留，可以重试。", True)
    return AssistantModelError("MODEL_UNAVAILABLE",
        "暂时无法连接模型服务，本次协商未完成。需求草稿和已有方案已保留，请稍后重试。", True)


def log_failure(exc, code):
    error_id = uuid4().hex[:12]
    frames = []
    current, seen = exc, set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames.extend(f"{f.filename}:{f.lineno}:{f.name}"
                      for f in traceback.extract_tb(current.__traceback__))
        current = current.__cause__ or current.__context__
    # No exception messages, source lines, locals, prompts, response bodies or
    # URLs: upstream errors can contain bearer tokens and private request data.
    logger.error("assistant_failure error_id=%s code=%s exception_type=%s frames=%s",
                 error_id, code, type(exc).__name__, " -> ".join(frames))
    return error_id
