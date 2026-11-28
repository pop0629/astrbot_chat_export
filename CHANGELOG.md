# Changelog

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
