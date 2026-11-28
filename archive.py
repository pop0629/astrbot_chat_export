"""上下文压缩前自动归档。

AstrBot 的 ContextManager.process() 会按 max_context_length / max_context_tokens
截断或压缩会话历史，结果直接写回 run_context.messages，数据库里的旧消息随之消失。

本模块在 on_llm_request 钩子里、压缩发生之前，把 req.contexts（完整历史）
快照落盘到插件数据目录，供 WebUI 检索与下载。

设计要点：
- 只读快照，不干预请求流程，任何异常都吞掉（绝不因为归档失败影响聊天）。
- 按 (umo, cid) 聚合，每轮追加，自动去重，避免同一段历史反复写。
- 单个会话一个 JSONL 文件，行数即批次，便于按时间检索。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Any


def text_of(raw: Any) -> str:
    """把 AstrBot 的 content 形态压成纯文本。"""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts = []
        for item in raw:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for k in ("content", "text", "message"):
                    v = item.get(k)
                    if isinstance(v, str) and v:
                        parts.append(v)
                        break
                else:
                    t = item.get("type")
                    if t in ("image_url", "image"):
                        parts.append("[图片]")
                    elif t in ("audio", "input_audio"):
                        parts.append("[语音]")
            elif isinstance(item, (int, float)):
                parts.append(str(item))
        return "\n".join(p for p in parts if p)
    if isinstance(raw, dict):
        for k in ("content", "text", "message"):
            v = raw.get(k)
            if isinstance(v, str):
                return v
        msgs = raw.get("messages")
        if isinstance(msgs, list):
            return "\n".join(text_of(m) for m in msgs)
        return ""
    return str(raw)


def msg_sig(role: str, content: str) -> str:
    """消息指纹，用于去重。"""
    h = hashlib.sha1()
    h.update((role or "").encode("utf-8", "replace"))
    h.update(b"\x00")
    h.update((content or "").encode("utf-8", "replace"))
    return h.hexdigest()[:16]


@dataclass
class ArchiveStore:
    """按会话存放历史快照。"""

    root: str
    max_batches: int = 200
    max_chars_per_batch: int = 400_000

    def _dir(self) -> str:
        d = os.path.join(self.root, "archive")
        os.makedirs(d, exist_ok=True)
        return d

    def _path(self, umo: str, cid: str) -> str:
        key = hashlib.sha1(f"{umo}|{cid}".encode("utf-8", "replace")).hexdigest()[:16]
        return os.path.join(self._dir(), f"{key}.jsonl")

    def snapshot(
        self,
        umo: str,
        cid: str,
        contexts: list,
        *,
        reason: str = "pre_compact",
    ) -> dict | None:
        """把当前完整历史存一份。返回写入摘要，失败返回 None。"""
        if not contexts:
            return None

        msgs = []
        total = 0
        for item in contexts:
            if isinstance(item, dict):
                role = str(item.get("role") or "unknown").strip().lower()
                content = text_of(item.get("content"))
            else:
                role = str(getattr(item, "role", "unknown") or "unknown").lower()
                content = text_of(getattr(item, "content", item))
            if not (content or "").strip():
                continue
            msgs.append({"role": role, "content": content, "sig": msg_sig(role, content)})
            total += len(content)
            if total > self.max_chars_per_batch:
                break

        if not msgs:
            return None

        path = self._path(umo, cid)

        seen_last_sigs: set[str] = set()
        batches = 0
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        batches += 1
                        seen_last_sigs = set(rec.get("sigs") or [])
        except Exception:
            pass

        cur_sigs = [m["sig"] for m in msgs]

        if batches and set(cur_sigs) == seen_last_sigs:
            return None

        new_count = len(set(cur_sigs) - seen_last_sigs) if batches else len(cur_sigs)

        rec = {
            "ts": time.time(),
            "umo": umo,
            "cid": cid,
            "reason": reason,
            "count": len(msgs),
            "new": new_count,
            "sigs": cur_sigs,
            "messages": msgs,
        }
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self._trim(path)
        except Exception:
            return None

        return {
            "path": path,
            "count": len(msgs),
            "new": new_count,
            "batch": batches + 1,
        }

    def _trim(self, path: str) -> None:
        """保留最近 max_batches 批。"""
        if self.max_batches <= 0:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) <= self.max_batches:
                return
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(lines[-self.max_batches:])
        except Exception:
            pass

    # ---------------- 读取侧 ----------------

    def list_archives(self) -> list[dict]:
        """列出所有归档会话的概要。"""
        d = self._dir()
        out = []
        try:
            names = [n for n in os.listdir(d) if n.endswith(".jsonl")]
        except Exception:
            return out

        for name in names:
            path = os.path.join(d, name)
            try:
                size = os.path.getsize(path)
                batches = 0
                last_ts = 0.0
                max_count = 0
                umo = ""
                cid = ""
                total_new = 0
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        batches += 1
                        last_ts = max(last_ts, rec.get("ts") or 0)
                        max_count = max(max_count, rec.get("count") or 0)
                        total_new += rec.get("new") or 0
                        umo = rec.get("umo") or umo
                        cid = rec.get("cid") or cid
                if not batches:
                    continue
                out.append({
                    "file": name,
                    "umo": umo,
                    "cid": cid,
                    "batches": batches,
                    "peak_messages": max_count,
                    "total_new": total_new,
                    "size": size,
                    "last_ts": last_ts,
                })
            except Exception:
                continue

        out.sort(key=lambda x: x["last_ts"], reverse=True)
        return out

    def read_latest(self, file: str) -> dict | None:
        """取某个归档文件的最新一批（完整历史）。"""
        path = os.path.join(self._dir(), os.path.basename(file))
        if not os.path.exists(path):
            return None
        last = None
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        last = json.loads(line)
                    except Exception:
                        continue
        except Exception:
            return None
        return last

    def read_all_batches(self, file: str) -> list[dict]:
        """取所有批次（用于跨压缩合并导出）。"""
        path = os.path.join(self._dir(), os.path.basename(file))
        if not os.path.exists(path):
            return []
        out = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        continue
        except Exception:
            return []
        return out

    def merge_history(self, file: str) -> list[dict]:
        """把多个批次按出现顺序合并去重，得到跨压缩的完整消息序列。"""
        batches = self.read_all_batches(file)
        if not batches:
            return []
        seen: set[str] = set()
        merged: list[dict] = []
        for rec in batches:
            for m in rec.get("messages") or []:
                sig = m.get("sig") or msg_sig(m.get("role", ""), m.get("content", ""))
                if sig in seen:
                    continue
                seen.add(sig)
                merged.append({"role": m.get("role", "unknown"),
                               "content": m.get("content", "")})
        return merged

    def delete(self, file: str) -> bool:
        path = os.path.join(self._dir(), os.path.basename(file))
        try:
            os.remove(path)
            return True
        except Exception:
            return False
