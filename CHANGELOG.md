# Changelog

## [1.3.2] - 2026-11-29

### 修复
- **归档钩子从未触发**（根因）：`archive_before_compact` 原先定义在 `hook.py` 的
  `ArchiveHookMixin` 里。AstrBot 用
  `handler.handler_module_path == 插件模块路径`（**精确相等**）来把装饰器注册的
  钩子绑定到插件实例，而子模块里的函数 `__module__` 是 `xxx.hook`，
  永远匹配不上 `xxx`，钩子因此从未执行 —— 归档目录始终为空，
  思考内容自然也无从体现。
  - 钩子、`_archive_store`、`_resolve_umo` / `_resolve_cid` 全部移入 `main.py`
  - 删除 `hook.py`
  - 新增回归测试：断言钩子定义在插件主模块

- **POST body 读不到**：`_call_view(view_func, path_params)` 只传 URL 占位符，
  请求体不进 `kwargs`，导致 `format` / `file` / `include_thinking` / `mode`
  全部失效，只能吃配置默认值（`include_thinking` 默认 false）。
  - 新增 `_read_body()`，优先从 quart 兼容上下文取 JSON，兜底 starlette
  - `generate` / `archive/export` / `archive/delete` 三个 POST 接口统一补齐

### 测试
- 导出 68 → 71 项，新增钩子位置回归用例。


## [1.3.1] - 2026-11-29

### 修复
- **归档未保存思考内容**：`archive.py` 原先只提取正文，思考在快照阶段就丢了，
  之后无论怎么勾「包含思考过程」都拿不回来。
  - 新增 `extract_parts()`，归档时同时保存 `content` 与 `thinking`
  - 兼容 `thinking` / `reasoning_content` / `reasoning` / `thought`
    字段及 `thinking` / `reasoning` 类型段，含消息层级存放
  - `merge_history()` 支持后补：后续批次补上思考时合并进已有条目
- 快照去重逻辑修正：内容指纹相同但思考是后补的，仍会落盘。

### 改进
- 归档列表显示「含思考 N 条」。

### 测试
- 归档 25 → 31 项，新增思考归档、后补补齐用例。


## [1.3.0] - 2026-11-29

### 新增：压缩前自动归档
- **背景**：AstrBot 的 `ContextManager.process()` 在上下文超限时截断会话历史，
  结果直接写回 `run_context.messages`，数据库里的旧消息随之永久消失
  （`max_context_length` 默认 50 轮，`dequeue_context_length` 默认 10 轮）。
- 新增 `archive.py` + `hook.py`：在 `on_llm_request` 钩子里、压缩**之前**
  把 `req.contexts` 完整快照写入 `data/plugin_data/astrbot_chat_export/archive/`。
- 按 `(umo, cid)` 聚合，每会话一个 JSONL，内容指纹去重，不重复写相同历史。
- `merge_history()` 跨批次合并去重，能还原压缩前的完整对话。
- WebUI 新增「4. 压缩前归档」面板：刷新列表、选中、合并导出。
- 新接口：`GET /archives`、`POST /archive/export`、`POST /archive/delete`。
- 钩子内所有异常静默吞掉，归档失败绝不影响聊天。

### 新增：思考过程可选导出
- `_extract_parts()` 拆分正文与思考，兼容 `thinking` / `reasoning_content`
  / `reasoning` / `thought` 字段及 `thinking` / `reasoning` 类型段。
- 页面新增「包含思考过程」勾选框；配置项 `include_thinking`（默认 false）。
- txt 用 `| ` 缩进标注，md 用 `<details>` 折叠块，json 输出 `thinking` 字段。

### 配置
- 新增 `include_thinking`（false）、`archive_enabled`（true）、`archive_max_batches`（200）。

### 测试
- 68 项（导出）+ 25 项（归档）= 93 项。


## [1.2.2] - 2026-11-29

### 新增
- 诊断新增历史完整性探查：末条消息、疑似摘要消息（摘要/summary/已压缩等关键字）、
  history 前 8 个 role、history 原始总条数。用于判断「早期消息丢失」
  是 AstrBot 截断（max_context_length / dequeue_context_length）还是压缩成摘要。


## [1.2.1] - 2026-11-29

### 修复
- **导出文件中文乱码**：下载时给 txt/md 内容加 UTF-8 BOM（`\uFEFF`）。
  Windows 记事本和部分 iOS/安卓查看器不读 `Content-Type`，无 BOM 会按
  GBK/Latin-1 解码。json 不加 BOM（会破坏 JSON 解析）。
- **正文混入系统提示**：新增 `_clean_text()`，过滤 `<system_reminder>` 标签、
  AstrBot 注入的 `[发送者：ID ...]` 行，并压掉多余空行。

### 测试
- 55 → 59 项，新增文本清洗用例。


## [1.2.0] - 2026-11-29

### 修复（**「导出失败：生成失败」的真正根因**）
- AstrBot 宿主 `PluginViewPage.vue:389` 把桥接响应处理成：
  `sendBridgeResponse(requestId, true, response.data?.data ?? response.data)`
  ——**只把返回体里的 `data` 字段传给前端**，`status` 被吃掉。
  前端拿到的是 `{filename, content, summary}`，`j.status` 恒为 `undefined`，
  于是 `j.status !== "ok"` 恒真，永远抛「生成失败」。
- 前端改为直接判断 `j.content && j.filename`，不再检查 `status`。
- 列表接口同理：原读 `j.data.items`（`j.data` 恒 undefined）导致**列表一直为空**，
  改为 `j.items`。诊断接口的 `j.data.steps` / `j.data.preview` 一并修正。

### 说明
- 此前多轮排查（history JSON 解析、render/summarize 异常捕获、selftest 接口）
  修的都是真问题但不是这个；端到端自检全绿正好反证了渲染链路无碍。


## [1.1.5] - 2026-11-29

### 改进
- 自检逻辑并入「诊断」接口（`/debug`）。独立 `/selftest` 路由在部分环境下
  经 bridge 返回空，诊断接口是已验证可用的 GET 通道，更可靠。
  现在点「诊断」会在原有字段检查之后，追加完整链路结果：
  `_collect` → `render txt/md/json` → `summarize`，失败带堆栈和内容预览。


## [1.1.4] - 2026-11-29

### 新增
- **端到端自检接口** `/{plugin}/selftest` + 页面「自检」按钮。
  按 generate 的真实路径依次跑 `_collect` → `render` → `summarize` → JSON 序列化，
  每步返回成败、耗时结果、失败堆栈和内容预览，一眼看出崩在哪一环。

### 说明
- 读 AstrBot v4.29.4 源码确认：`_call_view(view_func, path_params)` 只传 URL
  占位符，**不传 query 和 POST body**。路由没有 `{xxx}` 占位符时 handler 收到空 kwargs。


## [1.1.3] - 2026-11-29

### 修复
- **「导出失败：生成失败」的真正根因**：`render()` / `summarize()` 在
  try 块之外，抛异常时接口 500、响应体为空，前端拿到 null 后只能显示兜底文案。
  现在渲染失败会返回 `message` + `traceback`。
- 前端在 `j` 为 null 时明确提示「后端无响应」，并展示后端 traceback。


## [1.1.2] - 2026-11-29

### 改进
- 诊断接口新增解析结果：直接显示 pick_history / parse_conversation
  解析出多少条消息、首条消息内容，以及解析失败时的堆栈
- 采集失败时返回完整 traceback，前端可见


## [1.1.1] - 2026-11-29

### 修复
- **history 是 JSON 字符串而非列表**

  诊断显示 `history → type=str len=196962`。4.29.x 把历史序列化成
  JSON 字符串存放，不是已解析的 list。上一版只接受 list，仍然读不到。

  修复：`pick_history()` 遇到字符串时尝试 JSON 解析，支持三种形态：
  - 直接是 list
  - JSON 字符串形式的 list
  - JSON 字符串里的 `{messages: [...]}` / `{history: [...]}` 等嵌套结构

  1MB 字符串解析实测 17ms，性能无压力。


## [1.1.0] - 2026-11-29

### 修复
- **消息读不到（返回 0 个会话/0 条消息）**

  诊断确认：AstrBot 4.29.x 的 Conversation 把消息放在 `history` 字段，
  而 `content` 只是一个 9 字符的占位字符串（非列表）。

  原实现只读 `content`，且因类型不是 list 直接跳过，导致所有会话被判定为空。

  修复：新增 `_pick_history()`，依次尝试 `history` / `content` / `messages`，
  只接受 list 类型。取完整会话时同样适用。

### 测试
- 新增 4 项 history 形态用例（列表、消息数、导出、内容包含）


## [1.0.5] - 2026-11-29

### 新增
- 诊断接口 `/debug` 与页面「诊断」按钮
  可直接查看 conversation_manager 的原始返回结构、属性名、异常堆栈


## [1.0.4] - 2026-11-29

### 改进
- 接口异常不再静默：返回具体错误类型与信息，便于定位
- get_conversations 兼容多种调用形式，适配不同 AstrBot 版本
- api_generate 补上异常捕获


## [1.0.3] - 2026-11-28

### 修复
- JS 注释中出现 `</body>` 字样导致 HTML 解析器提前闭合 body，
  后面的脚本被当成正文渲染，功能全部失效

## [1.0.2] - 2026-11-28

### 修复
- bridge 脚本异步加载，改为轮询等待就绪（最多 8 秒）

## [1.0.1] - 2026-11-28

### 修复
- views 目录结构修正为 `views/<name>/index.html`
- metadata 移除 ViewSpec 不支持的 file/icon 字段
- API 调用改用 bridge SDK，路由带插件名前缀

## [1.0.0] - 2026-11-28

### 新增
- 首个版本：WebUI 按时间段导出聊天记录
- 支持 TXT / Markdown / JSON
- 时间预设：今天/昨天/本周/本月/全部/自定义
- 会话列表可勾选
- 命令预览 `/export`
