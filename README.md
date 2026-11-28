# astrbot_chat_export

在 AstrBot WebUI 里按时间段导出聊天记录，支持 TXT / Markdown / JSON。

## 安装

```bash
cd ~/AstrBot/data/plugins/
git clone https://github.com/pop0629/astrbot_chat_export.git
```

重启 AstrBot，插件列表里会出现「聊天记录导出」。

## 用法

插件页 → 聊天记录导出：

1. 选时间段（今天 / 昨天 / 本周 / 本月 / 全部 / 自定义）
2. 选格式（TXT / Markdown / JSON）
3. 勾选会话（默认全选）
4. 点「生成并下载」

命令快速预览：`/export [today|yesterday|week|month|all] [txt|md|json]`

## 关于时间精度

AstrBot 的会话记录不保存单条消息的时间戳，所以：

- 时间段筛选按**会话的最后活动时间**判断
- 导出的文件头会写明这一点
- 会话内部消息保持原始顺序

## 格式示例

**TXT** — 人眼阅读，手机直接打开
**Markdown** — 带标题层级，适合归档
**JSON** — 结构化，便于二次处理

## 配置

| 项 | 默认 | 说明 |
|---|---|---|
| `page_size` | 200 | 会话列表最多显示条数 |
| `include_system` | false | 是否导出 system 消息 |
