# 书签管理器（第二规格，验收 v2）

## 目标

单用户 Web 书签管理。每条书签包含稳定 `id`、`title`、`url`，服务端将书签保存到本机数据目录；浏览器刷新、页面重新打开或服务停止后使用同一数据目录重启，书签仍然存在。

## 本机运行与页面契约（必须满足）

- 技术栈：Node.js 标准库单进程 HTTP 服务，不引入第三方 npm 依赖或外部服务。
- 项目根目录必须包含 `package.json` 与 `server.js`；`package.json` 的 `scripts.start` 和 `scripts.dev` 均为 `node server.js`。
- 服务监听 `process.env.HOST || "127.0.0.1"` 和 `process.env.PORT || 3000`，提供 `GET /health` 返回 HTTP 200，提供 `GET /` 返回完整 HTML 页面，并由同一进程提供书签数据 API。
- 数据必须保存到本机文件（例如项目目录下的 `data/bookmarks.json`），不得只保存在浏览器内存或 `localStorage`；页面加载和操作后通过服务端读取真实持久化结果。
- 页面加载时默认显示全部书签；标题和 URL 必填；空白标题或非 http/https URL 拒绝保存且列表不变。
- 稳定 DOM 选择器契约：标题输入框 `#title`，URL 输入框 `#url`，添加按钮 `#add`，搜索输入框 `#search`；每条记录 `.bookmark`（内含 `.title` 标题文本、`.delete` 删除按钮）；按标题搜索时命中记录显示、不相关记录隐藏，清空搜索恢复全部记录。

## 功能
- F1 添加书签：标题和 URL 必填，空白标题与非法 URL（非 http/https）拒绝保存且列表不变。
- F2 按标题搜索：输入关键词立即过滤；命中记录显示，不相关记录隐藏；清空搜索恢复全部记录。
- F3 删除书签：删除后该记录从列表与持久化存储消失。
- F4 重启持久化：停止服务后使用同一数据目录重启，新的浏览器上下文仍可读取剩余书签。

## 验收脚本
1. 输入空标题或 `javascript:alert(1)` 点击添加：记录数为 0。
2. 添加 `MDN` / `https://developer.mozilla.org` 与 `Example` / `https://example.com`：记录数 2。
3. 搜索 `MDN`：仅 MDN 可见，Example 隐藏；清空搜索恢复 2 条。
4. 删除 MDN 并刷新：仅剩 Example。
5. 停止并重启同一隔离数据目录，在新浏览器上下文打开：Example 仍在，MDN 不存在。
