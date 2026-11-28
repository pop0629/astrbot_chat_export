"""AstrBot 聊天记录导出插件。

在 AstrBot WebUI 的插件页面里选择时间段和格式，直接在浏览器下载。

数据来源是 conversation_manager。注意：AstrBot 的会话记录不保存单条消息
的时间戳，因此时间段筛选作用于「会话」，导出的文件里会写明这一点。
"""

from __future__ import annotations

import io
import json
import time
from datetime import datetime

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .exporter import (
    pick_history as _pick_history,
    parse_conversation,
    in_range,
    parse_date,
    preset_range,
    render,
    summarize,
)

PLUGIN_NAME = "astrbot_chat_export"


async def _read_body(kwargs: dict) -> dict:
    """读取 POST body。

    AstrBot 的 `_call_view(view_func, path_params)` 只把 URL 占位符作为 kwargs
    传入，请求体不会自动进入参数。这里从请求上下文补齐。
    """
    merged = dict(kwargs or {})
    if merged:
        return merged

    # 1) quart 兼容上下文（asgi_runtime 会构造 quart test request）
    try:
        from quart import request as qreq
        try:
            data = await qreq.get_json(silent=True)
        except Exception:
            data = None
        if isinstance(data, dict):
            return data
    except Exception:
        pass

    # 2) 兜底：starlette 请求对象
    try:
        from astrbot.dashboard.asgi_runtime import _request_var
        req = _request_var.get()
        if req is not None:
            data = await req.json()
            if isinstance(data, dict):
                return data
    except Exception:
        pass

    return {}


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


class ChatExportPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context, config or {})
        self.cfg = config or {}
        self._archive_root = None
        self._last_count = {}

    # ---------------- 压缩前归档钩子 ----------------
    # 注意：钩子必须定义在插件主类所在模块（main.py），
    # AstrBot 用 handler_module_path == 插件模块路径 精确匹配来绑定实例，
    # 放在 hook.py 里的 Mixin 方法不会被绑定，钩子永不触发。

    def _archive_store(self):
        """归档存储实例（惰性初始化）。"""
        from .archive import ArchiveStore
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
            max_batches=int((getattr(self, "cfg", {}) or {}).get(
                "archive_max_batches", 200)),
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

    async def initialize(self):
        # Web API 通过 context.register_web_api 注册
        try:
            self.context.register_web_api(
                f"/{PLUGIN_NAME}/list",
                self.api_list,
                ["GET"],
                "列出可导出的会话",
            )
            self.context.register_web_api(
                f"/{PLUGIN_NAME}/generate",
                self.api_generate,
                ["POST"],
                "生成导出文件",
            )
            self.context.register_web_api(
                f"/{PLUGIN_NAME}/archives",
                self.api_archives,
                ["GET"],
                "列出压缩前归档",
            )
            self.context.register_web_api(
                f"/{PLUGIN_NAME}/archive/export",
                self.api_archive_export,
                ["POST"],
                "导出归档会话",
            )
            self.context.register_web_api(
                f"/{PLUGIN_NAME}/archive/delete",
                self.api_archive_delete,
                ["POST"],
                "删除归档",
            )
            self.context.register_web_api(
                f"/{PLUGIN_NAME}/selftest",
                self.api_selftest,
                ["GET"],
                "端到端自检",
            )
            self.context.register_web_api(
                f"/{PLUGIN_NAME}/debug",
                self.api_debug,
                ["GET"],
                "诊断会话数据结构",
            )
            logger.info(f"[{PLUGIN_NAME}] web api registered")
        except Exception as e:
            logger.warning(f"[{PLUGIN_NAME}] 注册 web api 失败: {e}")
        logger.info(f"[{PLUGIN_NAME}] loaded")

    # ---------------- 数据采集 ----------------

    async def _collect(self, start: float | None, end: float | None) -> list:
        """从 AstrBot 拉取会话并转成内部结构。"""
        try:
            cm = self.context.conversation_manager
        except Exception as e:
            logger.warning(f"[{PLUGIN_NAME}] 无法获取 conversation_manager: {e}")
            return []

        convs = []
        raw_list = None
        # 依次尝试几种已知调用形式，兼容不同版本
        for call in (
            lambda: cm.get_conversations(None, None),
            lambda: cm.get_conversations(),
            lambda: cm.get_conversations(unified_msg_origin=None, platform_id=None),
        ):
            try:
                raw_list = await call()
                if raw_list is not None:
                    break
            except TypeError:
                continue
        if raw_list is None:
            logger.warning(f"[{PLUGIN_NAME}] 所有 get_conversations 调用形式都失败")
            return []

        for item in raw_list or []:
            try:
                cid = getattr(item, "cid", None) or getattr(item, "conversation_id", "")
                # 不同版本字段不同：history（4.29.x）优先，回退 content
                content = _pick_history(item)
                created = _as_ts(getattr(item, "created_at", 0))
                updated = _as_ts(getattr(item, "updated_at", 0))
                umo = getattr(item, "user_id", "") or getattr(item, "unified_msg_origin", "")

                # 列表里的 history 可能是空的，需要单独取一次完整会话
                if not content and cid and umo:
                    try:
                        full = await cm.get_conversation(umo, cid)
                        if full is not None:
                            content = _pick_history(full)
                            created = _as_ts(getattr(full, "created_at", created)) or created
                            updated = _as_ts(getattr(full, "updated_at", updated)) or updated
                    except Exception as e:
                        logger.debug(f"[{PLUGIN_NAME}] 取完整会话失败 {cid}: {e}")

                conv = parse_conversation(str(cid), content, created, updated, str(umo))
                if not conv.messages:
                    continue
                if in_range(conv, start, end):
                    convs.append(conv)
            except Exception as e:
                logger.debug(f"[{PLUGIN_NAME}] 解析会话失败: {e}")
                continue

        convs.sort(key=lambda c: (c.created_at or 0), reverse=True)
        return convs

    # ---------------- Web API ----------------

    async def api_list(self):
        """返回可选会话列表与统计。"""
        try:
            convs = await self._collect(None, None)
        except Exception as e:
            import traceback
            logger.error(f"[{PLUGIN_NAME}] list 采集失败: {e}\n{traceback.format_exc()}")
            return {"status": "error",
                    "message": f"采集失败: {type(e).__name__}: {e}",
                    "traceback": traceback.format_exc()[-1200:]}
        items = [
            {
                "id": c.cid,
                "title": c.title,
                "umo": c.umo,
                "created_at": c.created_at,
                "updated_at": c.updated_at,
                "created_text": _fmt(c.created_at),
                "updated_text": _fmt(c.updated_at),
                "messages": len(c.messages),
            }
            for c in convs
        ]
        return {"status": "ok", "data": {"items": items, "summary": summarize(convs)}}

    async def api_generate(self, **kwargs):
        """生成导出文件内容，前端拿到后自己触发下载。"""
        kwargs = await _read_body(kwargs)
        cfg = getattr(self, "cfg", {}) or {}
        fmt = str(kwargs.get("format") or "txt").lower()
        if fmt not in ("txt", "md", "json"):
            return {"status": "error", "message": "不支持的格式"}

        start = _to_ts(kwargs.get("start"))
        end = _to_ts(kwargs.get("end"), end_of_day=True)

        preset = str(kwargs.get("preset") or "").strip()
        if preset and preset != "custom":
            rng = preset_range(preset)
            if rng:
                start, end = rng

        only_ids = kwargs.get("ids")
        if isinstance(only_ids, str):
            try:
                only_ids = json.loads(only_ids)
            except Exception:
                only_ids = None

        try:
            convs = await self._collect(start, end)
        except Exception as e:
            import traceback
            logger.error(f"[{PLUGIN_NAME}] generate 采集失败: {e}\n{traceback.format_exc()}")
            return {"status": "error",
                    "message": f"采集失败: {type(e).__name__}: {e}",
                    "traceback": traceback.format_exc()[-1200:]}
        if isinstance(only_ids, list) and only_ids:
            wanted = {str(x) for x in only_ids}
            convs = [c for c in convs if c.cid in wanted]

        if not convs:
            return {"status": "error", "message": "所选范围内没有可导出的聊天记录"}

        incl = kwargs.get("include_thinking", cfg.get("include_thinking", False))
        if isinstance(incl, str):
            incl = incl.lower() in ("1", "true", "yes", "on")
        meta = {
            "exported_at": time.time(),
            "start": start or 0,
            "end": end or 0,
            "range_text": _range_text(start, end),
            "include_thinking": bool(incl),
        }
        try:
            content = render(fmt, convs, meta)
            summary = summarize(convs)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            logger.error(f"[{PLUGIN_NAME}] generate 渲染失败: {e}\n{tb}")
            return {"status": "error",
                    "message": f"渲染失败: {type(e).__name__}: {e}",
                    "traceback": tb[-1200:]}
        filename = f"chat_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{fmt}"
        return {
            "status": "ok",
            "data": {
                "filename": filename,
                "content": content,
                "format": fmt,
                "summary": summary,
            },
        }

    async def api_selftest(self):
        """端到端自检：按 generate 的真实路径跑一遍，逐步返回结果。"""
        import traceback
        steps = []
        def step(name, ok, detail=""):
            steps.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})

        out = {"status": "ok", "data": {"steps": steps}}
        fmt = "txt"
        try:
            convs = await self._collect(None, None)
            step("_collect", True, f"{len(convs)} 个会话, "
                 f"{sum(len(c.messages) for c in convs)} 条消息")
        except Exception as e:
            step("_collect", False, f"{type(e).__name__}: {e}")
            out["traceback"] = traceback.format_exc()[-1500:]
            return out

        if not convs:
            step("会话为空", False, "没有可导出的会话")
            return out

        meta = {"exported_at": time.time(), "start": 0, "end": 0, "range_text": "全部"}
        try:
            content = render(fmt, convs, meta)
            step("render", True, f"len={len(content)}")
            out["data"]["preview"] = content[:300]
        except Exception as e:
            step("render", False, f"{type(e).__name__}: {e}")
            out["traceback"] = traceback.format_exc()[-1500:]
            return out

        try:
            summary = summarize(convs)
            step("summarize", True, json.dumps(summary, ensure_ascii=False)[:200])
        except Exception as e:
            step("summarize", False, f"{type(e).__name__}: {e}")
            out["traceback"] = traceback.format_exc()[-1500:]
            return out

        try:
            import json as _j
            _j.dumps({"content": content, "summary": summary}, ensure_ascii=False)
            step("JSON 序列化", True, "ok")
        except Exception as e:
            step("JSON 序列化", False, f"{type(e).__name__}: {e}")
            out["traceback"] = traceback.format_exc()[-1500:]
            return out

        step("端到端", True, "全部通过，generate 应该能成功")
        return out

    async def api_archives(self):
        """列出压缩前归档的会话快照。"""
        try:
            store = self._archive_store()
            items = store.list_archives()
            return {"status": "ok", "data": {"items": items,
                                             "root": str(store._dir())}}
        except Exception as e:
            import traceback
            return {"status": "error", "message": f"读取归档失败: {e}",
                    "traceback": traceback.format_exc()[-800:]}

    async def api_archive_export(self, **kwargs):
        """导出某个归档会话。默认合并全部批次，还原跨压缩的完整历史。"""
        from .exporter import Conversation, Message as _Msg
        import traceback
        kwargs = await _read_body(kwargs)
        cfg = getattr(self, "cfg", {}) or {}
        file = str(kwargs.get("file") or "").strip()
        fmt = str(kwargs.get("format") or "txt").lower()
        if fmt not in ("txt", "md", "json"):
            return {"status": "error", "message": "不支持的格式"}
        if not file:
            return {"status": "error", "message": "缺少 file 参数"}

        mode = str(kwargs.get("mode") or "merge")
        try:
            store = self._archive_store()
            batches = store.read_all_batches(file)
            if not batches:
                return {"status": "error", "message": "归档不存在或为空"}

            if mode == "latest":
                rows = (batches[-1].get("messages") or [])
                umo = batches[-1].get("umo", "")
                cid = batches[-1].get("cid", "")
            else:
                rows = store.merge_history(file)
                umo = batches[-1].get("umo", "")
                cid = batches[-1].get("cid", "")

            conv = Conversation(cid=cid, umo=umo,
                                created_at=batches[-1].get("ts") or 0,
                                updated_at=batches[-1].get("ts") or 0)
            for i, r in enumerate(rows, 1):
                conv.messages.append(_Msg(role=r.get("role", "unknown"),
                                          content=r.get("content", ""),
                                          index=i,
                                          thinking=r.get("thinking", "") or ""))

            incl = kwargs.get("include_thinking", cfg.get("include_thinking", False))
            if isinstance(incl, str):
                incl = incl.lower() in ("1", "true", "yes", "on")

            content = render(fmt, [conv], {
                "exported_at": time.time(),
                "start": 0, "end": 0,
                "range_text": f"归档还原（{len(batches)} 批）",
                "include_thinking": bool(incl),
            })
            return {"status": "ok", "data": {
                "filename": f"archive_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{fmt}",
                "content": content,
                "format": fmt,
                "messages": len(rows),
                "batches": len(batches),
            }}
        except Exception as e:
            return {"status": "error", "message": f"归档导出失败: {e}",
                    "traceback": traceback.format_exc()[-1000:]}

    async def api_archive_delete(self, **kwargs):
        kwargs = await _read_body(kwargs)
        file = str(kwargs.get("file") or "").strip()
        if not file:
            return {"status": "error", "message": "缺少 file 参数"}
        ok = self._archive_store().delete(file)
        return {"status": "ok", "data": {"deleted": ok}}

    async def api_debug(self):
        """诊断：把会话管理器的原始返回打出来。"""
        info = {"steps": []}
        def step(name, ok, detail=""):
            info["steps"].append({"name": name, "ok": ok, "detail": str(detail)[:300]})

        cm = getattr(self.context, "conversation_manager", None)
        step("context.conversation_manager", cm is not None, type(cm).__name__ if cm else "None")
        if cm is None:
            return {"status": "ok", "data": info}

        fn = getattr(cm, "get_conversations", None)
        step("has get_conversations", fn is not None)
        if fn is None:
            return {"status": "ok", "data": info}

        try:
            raw = await fn(None, None)
            step("call(None,None)", True, f"type={type(raw).__name__} len={len(raw) if hasattr(raw,'__len__') else '?'}")
            if raw:
                first = raw[0]
                step("first item type", True, type(first).__name__)
                attrs = [a for a in dir(first) if not a.startswith("_")]
                step("first item attrs", True, ", ".join(attrs[:25]))
                for k in ("history", "content", "cid", "created_at", "updated_at", "user_id"):
                    v = getattr(first, k, "<missing>")
                    if k in ("content", "history"):
                        ln = len(v) if hasattr(v, "__len__") else "?"
                        extra = ""
                        if isinstance(v, list) and v:
                            first = v[0]
                            extra = f" first={type(first).__name__}"
                            if isinstance(first, dict):
                                extra += f" keys={list(first.keys())[:6]}"
                        step(f"  {k}", True, f"type={type(v).__name__} len={ln}{extra}")
                    else:
                        step(f"  {k}", True, repr(v)[:100])
            info["count"] = len(raw) if hasattr(raw, "__len__") else -1

            # 用实际解析逻辑跑一遍，看能解析出多少消息
            if raw:
                try:
                    first = raw[0]
                    msgs = _pick_history(first)
                    step("pick_history 结果", msgs is not None,
                         f"{len(msgs) if msgs else 0} 条" + (f" first={msgs[0]}" if msgs else " (None)"))
                    conv = parse_conversation(
                        getattr(first, "cid", "?"), msgs,
                        _as_ts(getattr(first, "created_at", 0)),
                        _as_ts(getattr(first, "updated_at", 0)),
                        getattr(first, "user_id", ""))
                    step("parse_conversation 结果", True,
                         f"{len(conv.messages)} 条, 标题={conv.title!r}")
                    if conv.messages:
                        m = conv.messages[0]
                        step("首条消息", True, f"role={m.role} content={m.content[:50]!r}")
                        step("末条消息", True,
                             f"role={conv.messages[-1].role} "
                             f"content={conv.messages[-1].content[:50]!r}")
                        # 找压缩/摘要痕迹
                        hits = []
                        for k, mm in enumerate(conv.messages):
                            c = (mm.content or "")[:200]
                            if ("摘要" in c or "summary" in c.lower()
                                    or "已压缩" in c or "以下是之前" in c
                                    or "compressed" in c.lower()):
                                hits.append(f"#{mm.index}:{c[:40]}")
                        step("疑似摘要消息", True,
                             f"{len(hits)} 条" + (" | " + "; ".join(hits[:3]) if hits else ""))
                        # 原始 history 里的 role 序列（前 8 个）
                        roles = []
                        for it in (msgs or [])[:8]:
                            if isinstance(it, dict):
                                roles.append(it.get("role", "?"))
                        step("history 前 8 个 role", True, ",".join(roles))
                        step("history 总条数", True, str(len(msgs or [])))
                    else:
                        step("首条消息", False, "消息为空")
                except Exception as e:
                    import traceback
                    step("解析失败", False, f"{type(e).__name__}: {e}")
                    info["parse_traceback"] = traceback.format_exc()[-600:]
        except Exception as e:
            import traceback
            step("call(None,None) FAILED", False, f"{type(e).__name__}: {e}")
            info["traceback"] = traceback.format_exc()[-800:]

        # ---- 完整链路自检：等价于 generate 的执行路径 ----
        import traceback as _tb
        try:
            convs = await self._collect(None, None)
            step("[自检] _collect", True,
                 f"{len(convs)} 会话 / {sum(len(c.messages) for c in convs)} 消息")
        except Exception as e:
            step("[自检] _collect", False, f"{type(e).__name__}: {e}")
            info["selftest_traceback"] = _tb.format_exc()[-1500:]
            return {"status": "ok", "data": info}

        if not convs:
            step("[自检] 会话为空", False, "没有可导出的会话")
            return {"status": "ok", "data": info}

        try:
            txt = render("txt", convs, {"exported_at": time.time(),
                                        "start": 0, "end": 0, "range_text": "全部"})
            step("[自检] render txt", True, f"len={len(txt)}")
            info["preview"] = txt[:300]
        except Exception as e:
            step("[自检] render txt", False, f"{type(e).__name__}: {e}")
            info["selftest_traceback"] = _tb.format_exc()[-1500:]
            return {"status": "ok", "data": info}

        try:
            summ = summarize(convs)
            step("[自检] summarize", True, json.dumps(summ, ensure_ascii=False)[:180])
        except Exception as e:
            step("[自检] summarize", False, f"{type(e).__name__}: {e}")
            info["selftest_traceback"] = _tb.format_exc()[-1500:]
            return {"status": "ok", "data": info}

        for f in ("md", "json"):
            try:
                out = render(f, convs, {"exported_at": time.time(), "start": 0,
                                        "end": 0, "range_text": "全部"})
                step(f"[自检] render {f}", True, f"len={len(out)}")
            except Exception as e:
                step(f"[自检] render {f}", False, f"{type(e).__name__}: {e}")
                info["selftest_traceback"] = _tb.format_exc()[-1500:]

        step("[自检] 结论", True, "链路全通，generate 应能成功")
        return {"status": "ok", "data": info}

    # ---------------- 命令 ----------------

    @filter.command("export")
    async def cmd_export(self, event: AstrMessageEvent):
        """快速导出：/export [today|yesterday|week|month|all] [txt|md|json]"""
        raw = (getattr(event, "message_str", "") or "").strip()
        parts = raw.split()[1:] if len(raw.split()) > 1 else []
        preset = "all"
        fmt = "txt"
        for p in parts:
            low = p.lower()
            if low in ("today", "yesterday", "week", "month", "all"):
                preset = low
            elif low in ("txt", "md", "json"):
                fmt = low

        rng = preset_range(preset)
        start, end = rng if rng else (None, None)
        convs = await self._collect(start, end)
        if not convs:
            yield event.plain_result("所选范围内没有可导出的聊天记录。")
            return

        meta = {"exported_at": time.time(), "start": start or 0, "end": end or 0,
                "range_text": _range_text(start, end)}
        content = render(fmt, convs, meta)
        s = summarize(convs)
        tip = (
            f"已生成 {len(convs)} 个会话、{s['messages']} 条消息。\n"
            f"完整导出（含文件下载）请在 WebUI 插件页面操作。\n"
            f"以下为预览（前 1500 字）：\n\n{content[:1500]}"
        )
        yield event.plain_result(tip)

    async def terminate(self):
        pass


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------

def _as_ts(v) -> float:
    """把 datetime / int / float 统一成秒级时间戳。"""
    if not v:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, datetime):
        return v.timestamp()
    return 0.0


def _to_ts(v, end_of_day: bool = False) -> float | None:
    if v in (None, "", 0):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if s.isdigit():
        return float(s)
    return parse_date(s, end_of_day=end_of_day)


def _fmt(ts: float) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def _range_text(start, end) -> str:
    if not start and not end:
        return "全部时间"
    a = _fmt(start) if start else "最早"
    b = _fmt(end) if end else "现在"
    return f"{a} ~ {b}"
