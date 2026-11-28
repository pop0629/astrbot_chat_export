"""聊天记录导出插件测试。

覆盖：
  1. 核心渲染（txt/md/json）
  2. 会话解析（含多模态）
  3. 时间筛选（预设 + 自定义）
  4. 插件 API（模拟 conversation_manager）
"""
import json

import asyncio
import os
import sys
import types
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, PKG)
sys.path.insert(0, os.path.dirname(PKG))

# ---------------- 纯逻辑 ----------------
from exporter import (  # noqa: E402
    pick_history, try_json_list,
    parse_conversation, render, summarize, parse_date, preset_range, in_range,
)

ok = total = 0
def check(n, c, e=""):
    global ok, total
    total += 1
    ok += bool(c)
    print(f"{'PASS' if c else 'FAIL'}  {n} {e}")

now = time.time()

# 1) 解析
raw = [
    {"role": "user", "content": "你好"},
    {"role": "assistant", "content": "在呢"},
    {"role": "system", "content": "忽略我"},
    {"role": "user", "content": [{"type": "text", "text": "看图"},
                                 {"type": "image_url", "image_url": {"url": "x"}}]},
]
c = parse_conversation("c1", raw, now - 3600, now, "default:FriendMessage:1")
check("解析出 4 条消息", len(c.messages) == 4, len(c.messages))
check("角色顺序正确", [m.role for m in c.messages] == ["user", "assistant", "system", "user"])
check("多模态压成文本", c.messages[3].content == "看图\n[图片]", repr(c.messages[3].content))
check("标题取首条用户消息", c.title == "你好", c.title)

# 空内容
c = parse_conversation("c2", [], now, now)
check("空会话无消息", len(c.messages) == 0)
check("空会话有兜底标题", "会话" in c.title)

# 2) 三种格式
meta = {"exported_at": now, "range_text": "测试区间"}
for fmt in ("txt", "md", "json"):
    out = render(fmt, [c], meta)
    check(f"{fmt} 渲染非空", len(out) > 30, len(out))
    check(f"{fmt} 含时间范围说明", "测试区间" in out)

import json as _json
j = _json.loads(render("json", [c], meta))
check("json 结构合法", "conversations" in j)
check("json 含说明字段", "note" in j)

# 3) 时间
for name in ("today", "yesterday", "week", "month", "all"):
    r = preset_range(name)
    check(f"预设 {name}", r is not None and r[0] <= r[1])

check("解析日期", parse_date("2026-11-01") is not None)
check("解析日期时间", parse_date("2026-11-01 12:30") is not None)
check("解析非法返回 None", parse_date("xxx") is None)
check("空字符串返回 None", parse_date("") is None)

old = parse_conversation("old", raw, now - 86400 * 100, now - 86400 * 100)
check("100 天前不在今天区间", not in_range(old, *preset_range("today")))
check("100 天前在 all 区间", in_range(old, *preset_range("all")))
recent = parse_conversation("new", raw, now - 60, now - 60)
_today = preset_range("today")
check("1 分钟前落在今天或昨天区间",
      in_range(recent, *_today) or in_range(recent, *preset_range("yesterday")),
      f"now_hour={time.localtime(now).tm_hour}")

# 4) 字段兼容
class _O: pass
o = _O(); o.history = [{"role": "user", "content": "a"}]; o.content = ""
check("pick_history list", len(pick_history(o)) == 1)

o = _O()
o.history = json.dumps([{"role": "user", "content": "a"},
                        {"role": "assistant", "content": "b"}])
o.content = "conversation"
check("pick_history JSON 字符串", len(pick_history(o)) == 2)

o = _O(); o.history = "conversation"; o.content = "conversation"
o.messages = [{"role": "user", "content": "c"}]
check("pick_history 回退 messages", len(pick_history(o)) == 1)

o = _O(); o.history = json.dumps({"messages": [{"role": "user", "content": "x"}]})
o.content = ""
check("pick_history 嵌套结构", len(pick_history(o)) == 1)

o = _O(); o.history = "conversation"; o.content = "conversation"
check("pick_history 全部无效", pick_history(o) is None)

check("try_json_list 非 JSON 返回 None", try_json_list("hello") is None)
check("try_json_list 空串返回 None", try_json_list("") is None)

_big = json.dumps([{"role": "user", "content": "x" * 50} for _ in range(500)])
check("try_json_list 大字符串", len(try_json_list(_big)) == 500)

# 5) 统计
# 用两条明确的会话来验证统计（注意 c 前面已被空会话覆盖）
full = parse_conversation("full", raw, now - 3600, now)
empty = parse_conversation("empty", [], now, now)
s = summarize([full, empty])
check("统计会话数", s["conversations"] == 2)
check("统计消息数(空会话计 0)", s["messages"] == len(raw), f"got={s['messages']}")
check("统计按角色分组", s["by_role"]["user"] == 2 and s["by_role"]["assistant"] == 1,
      s["by_role"])

# ---------------- 插件集成 ----------------
api = types.ModuleType("astrbot.api")
api.logger = types.SimpleNamespace(info=lambda *a, **k: None,
                                   warning=lambda *a, **k: None,
                                   error=lambda *a, **k: None)
api.AstrBotConfig = dict
ev = types.ModuleType("astrbot.api.event")
class _F:
    def command(self, *a, **k): return lambda fn, *x, **y: fn
    def on_llm_request(self, *a, **k): return lambda fn, *x, **y: fn
    def on_llm_response(self, *a, **k): return lambda fn, *x, **y: fn
ev.filter = _F()
ev.AstrMessageEvent = object
st = types.ModuleType("astrbot.api.star")
class Star:
    def __init__(self, context, config=None):
        self.context = context
        self.cfg = config or {}
    async def get_kv_data(self, k, d=None): return d
    async def put_kv_data(self, k, v): return True
st.Star = Star
st.Context = object
core = types.ModuleType("astrbot.core"); core.__path__ = []
prov = types.ModuleType("astrbot.core.provider"); prov.__path__ = []
for n, m in [("astrbot", types.ModuleType("astrbot")), ("astrbot.api", api),
             ("astrbot.api.event", ev), ("astrbot.api.star", st),
             ("astrbot.core", core), ("astrbot.core.provider", prov)]:
    m.__dict__.setdefault("__path__", [])
    sys.modules[n] = m

import importlib
ChatExportPlugin = importlib.import_module(
    "astrbot_chat_export.main").ChatExportPlugin

class FakeConv:
    def __init__(self, cid, content, created, updated, umo):
        self.cid = cid
        self.content = content
        self.created_at = created
        self.updated_at = updated
        self.user_id = umo

class FakeCM:
    def __init__(self, convs): self.convs = convs
    async def get_conversations(self, umo=None, platform=None): return self.convs
    async def get_conversation(self, umo, cid):
        for c in self.convs:
            if c.cid == cid: return c
        return None

class FakeCtx:
    def __init__(self, cm):
        self.conversation_manager = cm
        self.registered = []
    def register_web_api(self, route, handler, methods, desc):
        self.registered.append(route)

class HistoryConv:
    """4.29.x 形态：history 是 JSON 字符串，content 是占位字符串。"""
    def __init__(self, cid, hist, created, updated, umo):
        self.cid = cid
        self.history = json.dumps(hist) if isinstance(hist, list) else hist
        self.content = "conversation"   # 占位，非列表
        self.created_at = created
        self.updated_at = updated
        self.user_id = umo

history_conv = HistoryConv(
    "h1",
    [{"role": "user", "content": "history 里的消息"},
     {"role": "assistant", "content": "收到"}],
    now - 120, now - 60, "default:FriendMessage:9",
)

convs = [
    FakeConv("c1", [{"role": "user", "content": "今天的对话"},
                    {"role": "assistant", "content": "在"}],
             now - 600, now - 300, "default:FriendMessage:1"),
    FakeConv("c2", [{"role": "user", "content": "很久以前"}],
             now - 86400 * 50, now - 86400 * 50, "default:FriendMessage:2"),
]

async def run():
    ctx = FakeCtx(FakeCM(convs))
    p = ChatExportPlugin(ctx, {})
    await p.initialize()
    check("注册了 7 个 API 路由", len(ctx.registered) == 7, ctx.registered)
    check("路由带插件名前缀",
          all(r.startswith("/astrbot_chat_export/") for r in ctx.registered),
          ctx.registered)

    # list
    r = await p.api_list()
    check("list 返回 ok", r["status"] == "ok")
    check("list 含 2 个会话", len(r["data"]["items"]) == 2, len(r["data"]["items"]))
    check("list 统计正确", r["data"]["summary"]["messages"] == 3)

    # generate - 全部
    r = await p.api_generate(format="txt", preset="all")
    check("generate all 成功", r["status"] == "ok", r.get("message"))
    check("文件名带扩展名", r["data"]["filename"].endswith(".txt"), r["data"]["filename"])
    check("内容含两个会话", r["data"]["summary"]["conversations"] == 2)

    # generate - md 格式（用 all 避免跨天边界影响）
    r = await p.api_generate(format="md", preset="all")
    check("md 格式成功", r["status"] == "ok", r.get("message"))
    check("md 含两个会话", r["data"]["summary"]["conversations"] == 2,
          r["data"]["summary"])
    check("md 格式正确", r["data"]["filename"].endswith(".md"))

    # generate - 指定 ids
    r = await p.api_generate(format="json", preset="all", ids='["c2"]')
    check("按 ids 筛选", r["data"]["summary"]["conversations"] == 1,
          r["data"]["summary"]["conversations"])

    # 不支持格式
    r = await p.api_generate(format="pdf")
    check("拒绝不支持的格式", r["status"] == "error", r.get("message"))

    # history 字段形态（4.29.x）
    ctx3 = FakeCtx(FakeCM([history_conv]))
    p3 = ChatExportPlugin(ctx3, {})
    await p3.initialize()
    r = await p3.api_list()
    check("history 形态能解析出会话", len(r["data"]["items"]) == 1,
          r["data"]["items"])
    check("history 形态消息数正确",
          r["data"]["items"][0]["messages"] == 2,
          r["data"]["items"][0]["messages"] if r["data"]["items"] else None)
    r = await p3.api_generate(format="txt", preset="all")
    check("history 形态能导出", r["status"] == "ok", r.get("message"))
    check("导出内容含 history 消息",
          "history 里的消息" in r["data"]["content"],
          r["data"]["content"][:80] if r["status"] == "ok" else None)

    # 空结果
    ctx2 = FakeCtx(FakeCM([]))
    p2 = ChatExportPlugin(ctx2, {})
    await p2.initialize()
    r = await p2.api_generate(format="txt", preset="all")
    check("无数据时给出提示", r["status"] == "error", r.get("message"))

    # 文本清洗
    from exporter import _clean_text
    t = ("[发送者：ID ABC]\n正文第一句\n"
         "<system_reminder>Current datetime: 2026-11-28 (CST)</system_reminder>")
    out = _clean_text(t)
    check("清洗 system_reminder", "<system_reminder>" not in out, out)
    check("清洗发送者标记", "发送者" not in out, out)
    check("保留正文", "正文第一句" in out, out)
    check("空串安全", _clean_text("") == "")

    # 思考内容
    from exporter import parse_conversation as _pc, render as _rd
    hist = [
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "先想想怎么回答"},
            {"type": "text", "text": "答案是 42"}]},
        {"role": "assistant", "content": "普通回复",
         "reasoning_content": "消息层级的思考"},
    ]
    _c = _pc("t1", hist, 1.0, 2.0, "u")
    check("拆出思考", _c.messages[0].thinking == "先想想怎么回答", _c.messages[0].thinking)
    check("正文不含思考", "先想想" not in _c.messages[0].content, _c.messages[0].content)
    check("消息层级思考", _c.messages[1].thinking == "消息层级的思考", _c.messages[1].thinking)

    plain = _rd("txt", [_c], {"include_thinking": False})
    witht = _rd("txt", [_c], {"include_thinking": True})
    check("默认不含思考", "先想想" not in plain, plain[:120])
    check("可选包含思考", "先想想" in witht, witht[:200])
    check("txt 思考标记", "（思考）" in witht)
    md_t = _rd("md", [_c], {"include_thinking": True})
    check("md 用折叠块", "<details>" in md_t)
    js_t = _rd("json", [_c], {"include_thinking": True})
    check("json 含 thinking 字段", '"thinking"' in js_t)
    js_p = _rd("json", [_c], {"include_thinking": False})
    check("json 默认无 thinking", '"thinking"' not in js_p)

    # 钩子必须定义在 main.py（插件模块）里
    # AstrBot 用 handler_module_path == 插件模块路径 精确匹配绑定实例，
    # 放在子模块/Mixin 里的钩子永远不会触发。
    import inspect as _ins
    cls = type(p)
    check("主类有归档钩子",
          hasattr(cls, "archive_before_compact"),
          [n for n in dir(cls) if "archive" in n])
    fn = getattr(cls, "archive_before_compact", None)
    mod = getattr(_ins.unwrap(fn), "__module__", "") if fn else ""
    check("钩子定义在 main 模块", mod.endswith("main") or mod.endswith("__init__"), mod)
    check("主类有 _archive_store", hasattr(cls, "_archive_store"))

    print(f"\n--- 聊天导出: {ok}/{total} ---")
    return ok == total

sys.exit(0 if asyncio.run(run()) else 1)
