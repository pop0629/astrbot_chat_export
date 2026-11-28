"""聊天记录导出的核心逻辑（不依赖 AstrBot，可独立测试）。

设计说明
--------
AstrBot 的会话存在 ConversationV2.content 里，是一个纯 JSON 列表：

    [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}]

单条消息**没有独立时间戳**（新表 conversation_events 有，但没有公开读取接口）。
所以这里的策略是：

  - 会话有 created_at / updated_at（秒级）
  - 消息按顺序排列，导出时用序号 + 会话时间范围标注
  - 时间段筛选作用于「会话」，不是「单条消息」

这个限制会在导出的文件头里写明，避免使用者误解。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Message:
    role: str          # user / assistant / system
    content: str
    index: int = 0
    thinking: str = ""  # 模型的思考过程，导出时可选


@dataclass
class Conversation:
    cid: str
    umo: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    messages: list[Message] = field(default_factory=list)

    @property
    def title(self) -> str:
        """用第一条用户消息做标题。"""
        for m in self.messages:
            if m.role == "user" and m.content.strip():
                t = m.content.strip().replace("\n", " ")
                return t[:40] + ("…" if len(t) > 40 else "")
        return f"会话 {self.cid[:8]}"


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------

_CONTENT_KEYS = ("content", "text", "message")

# 思考/推理内容的字段名（不同 provider 不一致，全部兼容）
_THINK_KEYS = ("thinking", "reasoning_content", "reasoning", "thought")
_THINK_TYPES = ("thinking", "reasoning", "thought")


_NOISE_PATTERNS = [
    re.compile(r"<system_reminder>.*?</system_reminder>\s*", re.S | re.I),
    re.compile(r"<system_reminder>[^<]*$", re.S | re.I),
    re.compile(r"<[a-z_]*reminder[^>]*>.*?</[a-z_]*reminder>\s*", re.S | re.I),
    re.compile(r"^\s*\[发送者：ID [^\]]*\]\s*$", re.M),
]


def _clean_text(text: str) -> str:
    """去掉系统注入的噪声（system_reminder、发送者标记行等）。"""
    if not text:
        return ""
    for pat in _NOISE_PATTERNS:
        text = pat.sub("", text)
    # 压掉多余空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _is_think_part(item: dict) -> bool:
    """判断这一段是不是思考内容。"""
    if item.get("type") in _THINK_TYPES:
        return True
    for k in _THINK_KEYS:
        v = item.get(k)
        if isinstance(v, str) and v.strip():
            return True
    return False


def _extract_parts(raw) -> tuple[str, str]:
    """拆出 (正文, 思考)。未开启思考导出时调用方只用正文。"""
    if raw is None:
        return "", ""
    if isinstance(raw, str):
        return _clean_text(raw), ""
    if isinstance(raw, dict):
        msgs = raw.get("messages")
        if isinstance(msgs, list):
            body, think = _extract_parts(msgs)
            return body, think
        if _is_think_part(raw):
            for k in _THINK_KEYS + _CONTENT_KEYS:
                v = raw.get(k)
                if isinstance(v, str) and v.strip():
                    return "", _clean_text(v)
            return "", ""
        for k in _CONTENT_KEYS:
            v = raw.get(k)
            if isinstance(v, str):
                return _clean_text(v), ""
        return "", ""
    if isinstance(raw, list):
        body_parts, think_parts = [], []
        for item in raw:
            if isinstance(item, str):
                body_parts.append(item)
                continue
            if isinstance(item, dict):
                if _is_think_part(item):
                    for k in _THINK_KEYS + _CONTENT_KEYS:
                        v = item.get(k)
                        if isinstance(v, str) and v.strip():
                            think_parts.append(v)
                            break
                    continue
                for k in _CONTENT_KEYS:
                    v = item.get(k)
                    if isinstance(v, str) and v:
                        body_parts.append(v)
                        break
                else:
                    t = item.get("type")
                    if t in ("image_url", "image"):
                        body_parts.append("[图片]")
                    elif t in ("audio", "input_audio"):
                        body_parts.append("[语音]")
                continue
            if isinstance(item, (int, float)):
                body_parts.append(str(item))
        return (_clean_text("\n".join(p for p in body_parts if p)),
                _clean_text("\n".join(p for p in think_parts if p)))
    return _clean_text(str(raw)), ""


def _extract_text(raw) -> str:
    """把各种 content 形态压成纯文本（只取正文）。"""
    body, _ = _extract_parts(raw)
    return body


def parse_conversation(cid: str, content, created_at: float = 0.0,
                       updated_at: float = 0.0, umo: str = "") -> Conversation:
    """把 AstrBot 的会话对象转成 Conversation。"""
    conv = Conversation(cid=str(cid), umo=umo,
                        created_at=float(created_at or 0.0),
                        updated_at=float(updated_at or 0.0))
    if not content:
        return conv

    if isinstance(content, dict):
        content = content.get("messages") or content.get("content") or []

    n = 0
    for item in content:
        if not isinstance(item, dict):
            text, think = _extract_parts(item)
            if text or think:
                n += 1
                conv.messages.append(
                    Message(role="unknown", content=text, index=n, thinking=think))
            continue
        role = str(item.get("role") or "").strip().lower() or "unknown"
        text, think = _extract_parts(item.get("content"))
        # assistant 消息可能把思考放在消息层级而非 content 里
        if not think:
            for k in _THINK_KEYS:
                v = item.get(k)
                if isinstance(v, str) and v.strip():
                    think = _clean_text(v)
                    break
        if not text.strip() and not think.strip():
            continue
        n += 1
        conv.messages.append(
            Message(role=role, content=text, index=n, thinking=think))
    return conv


# --------------------------------------------------------------------------
# 时间筛选
# --------------------------------------------------------------------------

def parse_date(s: str, end_of_day: bool = False) -> float | None:
    """解析 YYYY-MM-DD 或 YYYY-MM-DD HH:MM。失败返回 None。"""
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%m-%d", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        if fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m-%d"):
            if dt.year == 1900:
                dt = dt.replace(year=datetime.now().year)
            if end_of_day:
                dt = dt.replace(hour=23, minute=59, second=59)
        return dt.timestamp()
    return None


def preset_range(name: str, now: float | None = None) -> tuple[float, float] | None:
    """预设时间段。返回 (start, end) 秒时间戳。"""
    now = time.time() if now is None else now
    d = datetime.fromtimestamp(now)
    midnight = d.replace(hour=0, minute=0, second=0, microsecond=0)

    if name == "today":
        return midnight.timestamp(), now
    if name == "yesterday":
        y = midnight.timestamp() - 86400
        return y, y + 86400
    if name == "week":
        start = midnight.timestamp() - d.weekday() * 86400
        return start, now
    if name == "month":
        start = midnight.replace(day=1).timestamp()
        return start, now
    if name == "all":
        return 0.0, now
    return None


def in_range(conv: Conversation, start: float | None, end: float | None) -> bool:
    """会话是否落在区间内（按 updated_at 判断）。"""
    if start is None and end is None:
        return True
    ref = conv.updated_at or conv.created_at
    if ref <= 0:
        return True  # 无时间信息时不筛掉
    if start is not None and ref < start:
        return False
    if end is not None and ref > end:
        return False
    return True


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------

ROLE_LABEL = {
    "user": "用户",
    "assistant": "助手",
    "system": "系统",
    "tool": "工具",
    "unknown": "未知",
}


def _fmt_time(ts: float) -> str:
    if not ts:
        return "未知"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def render_txt(convs: list[Conversation], meta: dict | None = None) -> str:
    meta = meta or {}
    lines = []
    lines.append("=" * 60)
    lines.append("聊天记录导出")
    lines.append("=" * 60)
    lines.append(f"导出时间: {_fmt_time(meta.get('exported_at') or time.time())}")
    if meta.get("range_text"):
        lines.append(f"时间范围: {meta['range_text']}")
    lines.append(f"会话数量: {len(convs)}")
    lines.append(f"消息总数: {sum(len(c.messages) for c in convs)}")
    lines.append("")
    lines.append("注意: AstrBot 的会话记录不保存单条消息的时间戳，")
    lines.append("      因此这里按会话时间范围标注，消息保持原始顺序。")
    lines.append("")

    for i, c in enumerate(convs, 1):
        lines.append("=" * 60)
        lines.append(f"[会话 {i}] {c.title}")
        lines.append(f"  ID: {c.cid}")
        if c.umo:
            lines.append(f"  来源: {c.umo}")
        lines.append(f"  开始: {_fmt_time(c.created_at)}")
        lines.append(f"  最后: {_fmt_time(c.updated_at)}")
        lines.append(f"  消息: {len(c.messages)} 条")
        lines.append("-" * 60)
        show_think = bool(meta.get("include_thinking"))
        for m in c.messages:
            label = ROLE_LABEL.get(m.role, m.role)
            if show_think and m.thinking:
                lines.append(f"[{m.index:>4}] {label}（思考）:")
                for tl in m.thinking.splitlines() or [""]:
                    lines.append(f"       | {tl}")
            lines.append(f"[{m.index:>4}] {label}: {m.content}")
        lines.append("")
    return "\n".join(lines)


def render_md(convs: list[Conversation], meta: dict | None = None) -> str:
    meta = meta or {}
    out = []
    out.append("# 聊天记录导出\n")
    out.append(f"- 导出时间：{_fmt_time(meta.get('exported_at') or time.time())}")
    if meta.get("range_text"):
        out.append(f"- 时间范围：{meta['range_text']}")
    out.append(f"- 会话数量：{len(convs)}")
    out.append(f"- 消息总数：{sum(len(c.messages) for c in convs)}")
    out.append("")
    out.append("> 注意：会话记录不含单条消息时间戳，此处按会话标注时间范围。")
    out.append("")

    for i, c in enumerate(convs, 1):
        out.append(f"## {i}. {c.title}\n")
        out.append(f"- ID：`{c.cid}`")
        if c.umo:
            out.append(f"- 来源：`{c.umo}`")
        out.append(f"- 开始：{_fmt_time(c.created_at)}")
        out.append(f"- 最后：{_fmt_time(c.updated_at)}")
        out.append(f"- 消息数：{len(c.messages)}")
        out.append("")
        show_think = bool(meta.get("include_thinking"))
        for m in c.messages:
            label = ROLE_LABEL.get(m.role, m.role)
            if show_think and m.thinking:
                tbody = m.thinking.replace("\n", "\n  ")
                out.append(f"<details><summary>💭 {label} 的思考（#{m.index}）</summary>\n\n"
                           f"{tbody}\n\n</details>\n")
            body = m.content.replace("\n", "\n  ")
            out.append(f"**{label}**（#{m.index}）：\n\n  {body}\n")
        out.append("---\n")
    return "\n".join(out)


def render_json(convs: list[Conversation], meta: dict | None = None) -> str:
    meta = meta or {}
    payload = {
        "exported_at": meta.get("exported_at") or time.time(),
        "exported_at_text": _fmt_time(meta.get("exported_at") or time.time()),
        "range": {
            "start": meta.get("start") or 0,
            "end": meta.get("end") or 0,
            "text": meta.get("range_text") or "",
        },
        "note": "AstrBot 会话记录不含单条消息时间戳，消息按原始顺序导出。",
        "conversations": [
            {
                "id": c.cid,
                "umo": c.umo,
                "created_at": c.created_at,
                "updated_at": c.updated_at,
                "title": c.title,
                "messages": [
                    _msg_obj(m, bool(meta.get("include_thinking")))
                    for m in c.messages
                ],
            }
            for c in convs
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _msg_obj(m: Message, include_thinking: bool) -> dict:
    obj = {"index": m.index, "role": m.role, "content": m.content}
    if include_thinking and m.thinking:
        obj["thinking"] = m.thinking
    return obj


RENDERERS = {"txt": render_txt, "md": render_md, "json": render_json}


def render(fmt: str, convs: list[Conversation], meta: dict | None = None) -> str:
    fn = RENDERERS.get(fmt)
    if not fn:
        raise ValueError(f"不支持的格式: {fmt}")
    return fn(convs, meta)


def summarize(convs: list[Conversation]) -> dict:
    return {
        "conversations": len(convs),
        "messages": sum(len(c.messages) for c in convs),
        "by_role": {
            r: sum(1 for c in convs for m in c.messages if m.role == r)
            for r in ("user", "assistant")
        },
    }


# ----------------------------------------------------------------
# 会话消息字段兼容
# ----------------------------------------------------------------


def pick_history(obj) -> list | None:
    """从会话对象里取出消息列表。

    不同 AstrBot 版本 / 存储形态字段不同：
      - history：可能是 list[dict]，也可能是 JSON 字符串（约 200KB）
      - content：可能是 list[dict]，也可能是 9 字符的占位字符串
      - messages：兜底
    只返回真正的消息列表；占位字符串解析失败时视为无效。
    """
    for name in ("history", "content", "messages"):
        v = getattr(obj, name, None)
        if isinstance(v, list):
            return v
        if isinstance(v, str) and len(v) > 2:
            parsed = try_json_list(v)
            if parsed is not None:
                return parsed
    return None


def try_json_list(raw: str) -> list | None:
    """把 JSON 字符串解析成消息列表；失败返回 None。"""
    t = raw.strip()
    if not t or t[0] not in "[{":
        return None
    try:
        data = json.loads(t)
    except Exception:
        return None
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ("messages", "history", "content", "data"):
            inner = data.get(k)
            if isinstance(inner, list):
                return inner
            if isinstance(inner, str):
                got = try_json_list(inner)
                if got is not None:
                    return got
    return None


