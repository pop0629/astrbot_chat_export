"""ArchiveStore 测试：快照、去重、合并、裁剪。"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from archive import ArchiveStore, msg_sig, text_of  # noqa: E402

ok = 0
total = 0


def check(name, cond, detail=None):
    global ok, total
    total += 1
    if cond:
        ok += 1
        print(f"PASS  {name}")
    else:
        print(f"FAIL  {name}  {detail!r}")


def msgs(*pairs):
    return [{"role": r, "content": c} for r, c in pairs]


def main():
    tmp = tempfile.mkdtemp()
    try:
        store = ArchiveStore(root=tmp, max_batches=3)

        # 1. 首次快照
        a = msgs(("user", "你好"), ("assistant", "你好呀"))
        r1 = store.snapshot("umo1", "cid1", a)
        check("首次写入成功", r1 is not None, r1)
        check("首次条数", r1["count"] == 2, r1)
        check("首次 new=2", r1["new"] == 2, r1)

        # 2. 完全相同 -> 不写
        r2 = store.snapshot("umo1", "cid1", a)
        check("重复快照不写", r2 is None, r2)

        # 3. 追加一轮
        b = a + msgs(("user", "再问"), ("assistant", "再答"))
        r3 = store.snapshot("umo1", "cid1", b)
        check("追加成功", r3 is not None, r3)
        check("追加 new=2", r3["new"] == 2, r3)
        check("追加 batch=2", r3["batch"] == 2, r3)

        # 4. 压缩后只剩后两条
        c = msgs(("user", "再问"), ("assistant", "再答"))
        r4 = store.snapshot("umo1", "cid1", c)
        check("压缩后落盘", r4 is not None, r4)
        check("压缩后条数变少", r4["count"] == 2, r4)

        # 5. 合并还原
        merged = store.merge_history(
            os.path.basename(store._path("umo1", "cid1")))
        check("合并还原 4 条", len(merged) == 4, merged)
        check("合并保序", merged[0]["content"] == "你好", merged)
        check("合并含压缩前消息", any(m["content"] == "你好呀" for m in merged), merged)
        check("合并无重复", len({m["content"] for m in merged}) == len(merged), merged)

        # 6. 列表
        items = store.list_archives()
        check("列表 1 项", len(items) == 1, items)
        check("列表批次 3", items[0]["batches"] == 3, items[0])
        check("列表 umo", items[0]["umo"] == "umo1", items[0])

        # 7. 裁���（max_batches=3）
        for i in range(5):
            store.snapshot("umo1", "cid1", msgs(("user", f"追加{i}"),
                                                ("assistant", f"回{i}")))
        items = store.list_archives()
        check("裁剪到 3 批", items[0]["batches"] == 3, items[0])

        # 8. 删除
        check("删除成功", store.delete(os.path.basename(
            store._path("umo1", "cid1"))))
        check("删除后列表空", len(store.list_archives()) == 0)

        # 9. 工具函数
        check("msg_sig 稳定", msg_sig("user", "x") == msg_sig("user", "x"))
        check("msg_sig 区分角色", msg_sig("user", "x") != msg_sig("assistant", "x"))
        check("text_of 列表", text_of([{"type": "text", "text": "a"}]) == "a")
        check("text_of 图片", text_of([{"type": "image_url"}]) == "[图片]")

        # 9b. 思考内容归档
        think_ctx = [
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "内部推理过程"},
                {"type": "text", "text": "对外回答"}]},
            {"role": "assistant", "content": "第二条",
             "reasoning_content": "消息层思考"},
        ]
        store.snapshot("umo2", "cid2", think_ctx)
        f2 = os.path.basename(store._path("umo2", "cid2"))
        merged2 = store.merge_history(f2)
        check("归档保留思考", len(merged2) == 2, merged2)
        check("content 段思考", merged2[0]["thinking"] == "内部推理过程", merged2[0])
        check("正文不受影响", merged2[0]["content"] == "对外回答", merged2[0])
        check("消息层思考", merged2[1]["thinking"] == "消息层思考", merged2[1])
        items2 = store.list_archives()
        hit = [x for x in items2 if x["umo"] == "umo2"]
        check("列表统计思考条数", hit and hit[0]["thinking_messages"] == 2, hit)

        # 9c. 后续批次补思考
        store.snapshot("umo3", "cid3", msgs(("assistant", "答")))
        store.snapshot("umo3", "cid3", [
            {"role": "assistant", "content": "答", "reasoning_content": "补上的思考"}])
        merged3 = store.merge_history(os.path.basename(store._path("umo3", "cid3")))
        check("后批补齐思考", merged3[0].get("thinking") == "补上的思考", merged3)

        # 10. 空输入
        check("空上下文返回 None", store.snapshot("u", "c", []) is None)
        check("全空消息返回 None",
              store.snapshot("u", "c", msgs(("user", ""))) is None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n--- 归档: {ok}/{total} ---")
    return ok == total


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
