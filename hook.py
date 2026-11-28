"""在上下文压缩前自动归档完整历史。

AstrBot 的截断/压缩发生在 ToolLoopAgentRunner 的 process() 里，
结果直接写回 run_context.messages，数据库旧消息随之消失。
on_llm_request 钩子在此之前触发，req.contexts 仍是完整历史。
"""

from __future__ import annotations

import time

from astrbot.api import logger
from astrbot.api.event import filter

from .archive import ArchiveStore

PLUGIN_NAME = "astrbot_chat_export"

_LAST_SNAP: dict[str, float] = {}
_MIN_INTERVAL = 0.0  # 每轮都存，靠内容去重避免重复写


def _resolve_umo(req, event) -> str:
    """尽力取出会话标识。"""
    for getter in (
        lambda: getattr(event, "unified_msg_origin", None),
        lambda: getattr(req, "session_id", None),
    ):
        try:
            v = getter()
            if v:
                return str(v)
        except Exception:
            continue
    conv = getattr(req, "conversation", None)
    if conv is not None:
        try:
            v = getattr(conv, "user_id", None) or getattr(conv, "unified_msg_origin", None)
            if v:
                return str(v)
        except Exception:
            pass
    return "unknown"


def _resolve_cid(req, event, umo: str) -> str:
    conv = getattr(req, "conversation", None)
    if conv is not None:
        try:
            v = getattr(conv, "cid", None) or getattr(conv, "conversation_id", None)
            if v:
                return str(v)
        except Exception:
            pass
    try:
        cm = getattr(event, "context", None)
    except Exception:
        cm = None
    return f"session:{umo.split(':')[-1] if umo else 'unknown'}"


class ArchiveHookMixin:
    """混入 ChatExportPlugin，提供归档钩子。"""

    def _archive_store(self) -> ArchiveStore:
        root = getattr(self, "_archive_root", None)
        if not root:
            try:
                from astrbot.core.star.star_tools import StarTools
                root = str(StarTools.get_data_dir(PLUGIN_NAME))
            except Exception:
                try:
                    from astrbot.core.utils.astrbot_path import get_astrbot_data_path
                    root = f"{get_astrbot_data_path()}/plugin_data/{PLUGIN_NAME}"
                except Exception:
                    root = "/tmp/astrbot_chat_export"
            self._archive_root = root
        return ArchiveStore(
            root=root,
            max_batches=int((getattr(self, "cfg", {}) or {}).get("archive_max_batches", 200)),
        )

    @filter.on_llm_request()
    async def archive_before_compact(self, event, req):
        """每次请求前把完整历史快照存盘。压缩后就再也看不到了。"""
        cfg = getattr(self, "cfg", {}) or {}
        if not cfg.get("archive_enabled", True):
            return

        try:
            contexts = getattr(req, "contexts", None)
            if not contexts:
                return

            umo = _resolve_umo(req, event)
            cid = _resolve_cid(req, event, umo)
            key = f"{umo}|{cid}"

            now = time.time()
            last = _LAST_SNAP.get(key, 0.0)
            if _MIN_INTERVAL and now - last < _MIN_INTERVAL:
                return

            # 快照前先数一下，判断这一轮是否触发了压缩
            store = self._archive_store()
            before = len(contexts)

            res = store.snapshot(umo, cid, contexts, reason="pre_compact")
            _LAST_SNAP[key] = now

            if res is None:
                return

            # 连续两批条数变少 = 上一轮之后发生了截断/压缩
            prev = getattr(self, "_last_count", {})
            prev_n = prev.get(key)
            if prev_n and before < prev_n:
                logger.info(
                    f"[{PLUGIN_NAME}] 检测到上下文收缩 {prev_n} -> {before} 条，"
                    f"已归档 {res['count']} 条到 {res['path']}"
                )
            prev[key] = before
            self._last_count = prev
        except Exception as e:
            # 归档失败绝不影响聊天
            try:
                logger.debug(f"[{PLUGIN_NAME}] archive hook skipped: {e}")
            except Exception:
                pass
