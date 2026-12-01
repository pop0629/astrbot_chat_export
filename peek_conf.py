#!/usr/bin/env python3
"""AstrBot 配置结构查看器（只读，不修改任何文件）。

用法：
    python3 peek_conf.py                  # 自动找
    python3 peek_conf.py --dir /AstrBot   # 指定目录
"""

import glob
import json
import os
import sys


def tree(node, prefix="", depth=0, max_depth=3):
    """打印字典键树。"""
    if depth > max_depth:
        return
    if isinstance(node, dict):
        for k in sorted(node.keys()):
            v = node[k]
            if isinstance(v, dict):
                print(f"{prefix}{k}/")
                tree(v, prefix + "  ", depth + 1, max_depth)
            elif isinstance(v, list):
                n = len(v)
                sample = ""
                if n and isinstance(v[0], dict):
                    sample = " 键:" + ",".join(list(v[0].keys())[:6])
                elif n:
                    sample = f" 首项={v[0]!r}"
                print(f"{prefix}{k} [list x{n}]{sample}")
            else:
                s = repr(v)
                if len(s) > 60:
                    s = s[:57] + "..."
                print(f"{prefix}{k} = {s}")


def main():
    args = sys.argv[1:]
    root = "/AstrBot"
    if "--dir" in args:
        i = args.index("--dir")
        if i + 1 < len(args):
            root = args[i + 1]

    cfg_dir = os.path.join(root, "data", "config")
    if not os.path.isdir(cfg_dir):
        print(f"目录不存在: {cfg_dir}")
        return 1

    files = sorted(glob.glob(os.path.join(cfg_dir, "*.json")))
    main_files = [f for f in files if os.path.basename(f).startswith("abconf_")]
    others = [f for f in files if f not in main_files]

    print(f"配置目录: {cfg_dir}")
    print(f"文件数: {len(files)}（主配置 {len(main_files)} 个）")
    print("=" * 60)

    for f in main_files + others:
        print(f"\n### {os.path.basename(f)}")
        try:
            with open(f, encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except Exception as e:
            print(f"  读取失败: {type(e).__name__}: {e}")
            continue
        if not isinstance(data, dict):
            print(f"  顶层类型: {type(data).__name__}")
            continue
        print(f"  顶层键: {', '.join(sorted(data.keys()))}")
        tree(data, "  ", 0, 2)

        # 针对性搜索压缩相关关键词
        print("\n  --- 压缩相关关键词 ---")
        hits = search_keys(data, ("context", "compress", "turn", "token",
                                  "history", "truncat", "dequeue", "max_"))
        if hits:
            for path, val in hits[:40]:
                print(f"  {path} = {val!r}")
        else:
            print("  （无匹配）")

    return 0


def search_keys(node, words, path="", out=None, depth=0):
    """递归搜索键名含关键词的项。"""
    if out is None:
        out = []
    if depth > 8:
        return out
    if isinstance(node, dict):
        for k, v in node.items():
            p = f"{path}.{k}".lstrip(".")
            kl = str(k).lower()
            if any(w in kl for w in words):
                if not isinstance(v, (dict, list)):
                    out.append((p, v))
                elif isinstance(v, list):
                    out.append((p, f"[list x{len(v)}]"))
                else:
                    out.append((p, f"{{dict x{len(v)}}}"))
            search_keys(v, words, p, out, depth + 1)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            search_keys(v, words, f"{path}[{i}]", out, depth + 1)
    return out


if __name__ == "__main__":
    sys.exit(main())
