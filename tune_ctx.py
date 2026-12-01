#!/usr/bin/env python3
"""AstrBot 上下文压缩配置优化工具。

用法：
    python3 tune_ctx.py            # 预览将要做的修改（不写入）
    python3 tune_ctx.py --apply    # 实际写入（自动备份）
    python3 tune_ctx.py --show     # 只看当前配置
"""

import glob
import json
import os
import shutil
import sys
import time

# 目标配置
TARGET = {
    "max_turns": 60,
    "trim_turns": 10,
    "overflow_strategy": "truncate_by_turns",
    "fallback_max_tokens": 64000,
}

BASE_CANDIDATES = [
    "data/config",
    "/AstrBot/data/config",
    os.path.expanduser("~/AstrBot/data/config"),
    os.path.expanduser("~/astrbot/data/config"),
]


def find_configs():
    """定位所有可能含 compression 段的配置文件。"""
    for base in BASE_CANDIDATES:
        if not os.path.isdir(base):
            continue
        files = []
        for pat in ("*.json",):
            files.extend(glob.glob(os.path.join(base, pat)))
        files = [f for f in files if os.path.isfile(f)]
        if not files:
            continue
        hits = []
        for f in files:
            try:
                with open(f, encoding="utf-8") as fh:
                    raw = fh.read()
                data = json.loads(raw)
            except Exception:
                continue
            if _has_compression(data):
                hits.append((f, data, raw))
        if hits:
            return hits
    return []


def _has_compression(node, depth=0):
    """递归找压缩段（配置可能是嵌套 provider/agent 结构）。"""
    if depth > 6:
        return False
    if isinstance(node, dict):
        if "compression" in node and isinstance(node["compression"], dict):
            return True
        if "overflow_strategy" in node or "max_turns" in node:
            return True
        for v in node.values():
            if _has_compression(v, depth + 1):
                return True
    elif isinstance(node, list):
        for v in node:
            if _has_compression(v, depth + 1):
                return True
    return False


def walk(node, path=""):
    """遍历所有 compression 段，产出 (路径, 字典引用)。"""
    if isinstance(node, dict):
        if "compression" in node and isinstance(node["compression"], dict):
            yield f"{path}.compression".lstrip("."), node["compression"]
        for k, v in node.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, f"{path}[{i}]")


def show(hits):
    for f, data, _ in hits:
        print(f"\n=== {f} ===")
        found = False
        for p, seg in walk(data):
            found = True
            print(f"\n[{p}]")
            for k in ("max_turns", "trim_turns", "overflow_strategy",
                      "fallback_max_tokens", "keep_recent_ratio",
                      "provider_id", "instruction"):
                if k in seg:
                    print(f"  {k} = {seg[k]!r}")
        if not found:
            print("  未找到 compression 段")


def apply(hits, write=False):
    if not hits:
        print("未找到任何含 compression 的配置文件。")
        return False

    changed_any = False
    for f, data, raw in hits:
        changed = False
        for p, seg in walk(data):
            for k, v in TARGET.items():
                old = seg.get(k)
                if old != v:
                    print(f"[{os.path.basename(f)}] {p}.{k}: {old!r} -> {v!r}")
                    seg[k] = v
                    changed = True
        if not changed:
            print(f"[{os.path.basename(f)}] 已是最优，无需修改")
            continue

        changed_any = True
        if not write:
            print("  （预览模式，未写入）")
            continue

        bak = f + f".bak.{time.strftime('%Y%m%d_%H%M%S')}"
        shutil.copy2(f, bak)
        tmp = f + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, f)
        print(f"  已写入，备份：{os.path.basename(bak)}")

    return changed_any


def main():
    args = sys.argv[1:]
    write = "--apply" in args

    print("AstrBot 上下文配置优化")
    print("=" * 50)

    hits = find_configs()
    if not hits:
        print("\n未找到配置文件。")
        print("请在 AstrBot 根目录下运行本脚本，或用 --dir 指定。")
        print("已尝试：")
        for b in BASE_CANDIDATES:
            print(f"  {b}{'  (存在)' if os.path.isdir(b) else ''}")
        return 1

    if "--show" in args:
        show(hits)
        return 0

    print(f"\n找到 {len(hits)} 个配置文件：")
    for f, _, _ in hits:
        print(f"  {f}")

    print("\n将应用的修改：")
    changed = apply(hits, write=write)

    if not changed:
        print("\n当前配置已符合优化建议，无需改动。")
        return 0

    if write:
        print("\n完成。请重启 AstrBot 使配置生效。")
    else:
        print("\n以上为预览。确认无误后加 --apply 执行：")
        print("  python3 tune_ctx.py --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
