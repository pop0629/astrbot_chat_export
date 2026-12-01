#!/usr/bin/env python3
"""AstrBot 上下文压缩配置优化工具（免 cd 版）。

用法：
    curl -sL <url> -o /tmp/t.py
    python3 /tmp/t.py            # 自动找配置并预览
    python3 /tmp/t.py --apply    # 实际写入（自动备份）
    python3 /tmp/t.py --show     # 只看当前配置
    python3 /tmp/t.py --dir /路径 # 手动指定 AstrBot 根目录
"""

import glob
import json
import os
import shutil
import subprocess
import sys
import time

TARGET = {
    "max_turns": 60,
    "trim_turns": 10,
    "overflow_strategy": "truncate_by_turns",
    "fallback_max_tokens": 64000,
}


def guess_roots():
    """尽可能找到 AstrBot 根目录。"""
    roots = []

    # 1) 常见位置
    for p in (
        "/AstrBot", "/root/AstrBot", "/opt/AstrBot", "/app",
        "/root/astrbot", "/opt/astrbot", "/home/astrbot",
        os.path.expanduser("~/AstrBot"),
        os.path.expanduser("~/astrbot"),
    ):
        if os.path.isdir(p):
            roots.append(p)

    # 2) 全局搜 data/config 目录
    try:
        out = subprocess.run(
            ["find", "/", "-maxdepth", "6", "-type", "d",
             "-name", "config", "-path", "*/data/config"],
            capture_output=True, text=True, timeout=60,
        ).stdout
        for line in out.splitlines():
            root = line.strip()
            if root.endswith("/data/config") and "/proc/" not in root:
                roots.append(root[:-len("/data/config")])
    except Exception:
        pass

    # 3) Docker 容器
    try:
        out = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=10,
        ).stdout
        for name in out.split():
            if "astrbot" in name.lower():
                print(f"检测到 Docker 容器: {name}")
                print(f"  容器内路径通常是 /AstrBot/data/config")
                print(f"  本机映射可用: docker inspect {name} | grep -A3 Mounts")
    except Exception:
        pass

    # 去重保序
    seen, out_roots = set(), []
    for r in roots:
        r = os.path.abspath(r)
        if r not in seen and os.path.isdir(os.path.join(r, "data", "config")):
            seen.add(r)
            out_roots.append(r)
    return out_roots


def find_configs(roots):
    hits = []
    for root in roots:
        cfg_dir = os.path.join(root, "data", "config")
        for f in glob.glob(os.path.join(cfg_dir, "*.json")):
            try:
                with open(f, encoding="utf-8-sig") as fh:
                    data = json.load(fh)
            except Exception as e:
                if "--debug" in sys.argv:
                    print(f"  [跳过] {f}: {type(e).__name__}: {e}")
                continue
            if _has_compression(data):
                hits.append((f, data))
    return hits


def _has_compression(node, depth=0):
    if depth > 8:
        return False
    if isinstance(node, dict):
        if isinstance(node.get("compression"), dict):
            return True
        if "overflow_strategy" in node:
            return True
        return any(_has_compression(v, depth + 1) for v in node.values())
    if isinstance(node, list):
        return any(_has_compression(v, depth + 1) for v in node)
    return False


def walk(node, path=""):
    if isinstance(node, dict):
        if isinstance(node.get("compression"), dict):
            yield f"{path}.compression".lstrip("."), node["compression"]
        for k, v in node.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, f"{path}[{i}]")


def show(hits):
    for f, data in hits:
        print(f"\n=== {f} ===")
        found = False
        for p, seg in walk(data):
            found = True
            print(f"\n[{p}]")
            for k in ("max_turns", "trim_turns", "overflow_strategy",
                      "fallback_max_tokens", "keep_recent_ratio"):
                if k in seg:
                    print(f"  {k} = {seg[k]!r}")
        if not found:
            print("  (未找到 compression 段)")


def apply(hits, write=False):
    changed_any = False
    for f, data in hits:
        changed = False
        for p, seg in walk(data):
            for k, v in TARGET.items():
                if seg.get(k) != v:
                    print(f"[{os.path.basename(f)}] {p}.{k}: {seg.get(k)!r} -> {v!r}")
                    seg[k] = v
                    changed = True
        if not changed:
            print(f"[{os.path.basename(f)}] 已符合建议，无需修改")
            continue
        changed_any = True
        if not write:
            print("  (预览，未写入)")
            continue
        bak = f + f".bak.{time.strftime('%Y%m%d_%H%M%S')}"
        shutil.copy2(f, bak)
        # 保持原文件的 BOM 状态，避免 AstrBot 读取行为变化
        has_bom = False
        try:
            with open(f, "rb") as fh:
                has_bom = fh.read(3) == b"\xef\xbb\xbf"
        except Exception:
            pass
        enc = "utf-8-sig" if has_bom else "utf-8"
        tmp = f + ".tmp"
        with open(tmp, "w", encoding=enc) as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, f)
        if has_bom:
            print("  (保留了原文件的 BOM)")
        print(f"  已写入，备份 {os.path.basename(bak)}")
    return changed_any


def main():
    args = sys.argv[1:]
    write = "--apply" in args

    print("AstrBot 上下文配置优化")
    print("=" * 50)

    roots = []
    if "--dir" in args:
        i = args.index("--dir")
        if i + 1 < len(args):
            roots = [args[i + 1]]
    if not roots:
        roots = guess_roots()

    if not roots:
        print("\n没找到 AstrBot 目录。")
        print("请用 --dir 指定，例如：")
        print("  python3 /tmp/t.py --dir /你的/AstrBot 路径")
        return 1

    print(f"\n发现 {len(roots)} 个候选根目录：")
    for r in roots:
        print(f"  {r}")

    hits = find_configs(roots)
    if not hits:
        print("\n候选目录里没有含 compression 的配置文件。")
        print("列一下配置文件看看：")
        for r in roots:
            d = os.path.join(r, "data", "config")
            if os.path.isdir(d):
                for f in sorted(glob.glob(os.path.join(d, "*"))):
                    print(f"  {f}")
        return 1

    if "--show" in args:
        show(hits)
        return 0

    print(f"\n找到 {len(hits)} 个配置：")
    for f, _ in hits:
        print(f"  {f}")

    print("\n将应用的修改：")
    changed = apply(hits, write=write)

    if not changed:
        print("\n无需改动。")
        return 0

    if write:
        print("\n完成，请重启 AstrBot。")
    else:
        print("\n预览结束。确认后加 --apply 写入：")
        print("  python3 /tmp/t.py --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
