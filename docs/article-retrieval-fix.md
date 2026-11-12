# 新闻原文与 LLM 解读修复记录

日期：2026-11-12。基线提交：`c701e9c`。开始时已有 Phase 7 等未提交修改，本次在其上增量修复，保留已有变更；没有提交、打标签或发布安装包。

## 定位结果

代码审计与可复现的离线样本确认了以下问题：

1. `parse_feed()` 只读取 summary/description，截取 500 字；RSS content:encoded 和 Atom content 没有传到 NewsItem 或数据库。即使发布方提供了全文，分析也依赖再次抓网页。
2. 原始文章 URL 已按 `canonical_url` 保存，且点击分析时确实发送网页请求。不是只读 RSS，也没有发现 IPC 丢失已提取正文。网页提取器要求单个候选至少 200 字，且只收集特定段落标签，短公告和正文直接位于 div 的页面会失败。
3. `article_analysis()` 将抓取异常统一转换为 `reason=content`，然后直接返回，没有调用 LLM；原提示由这个分支触发，无法区分 403、超时、访问规则与 HTML 提取失败。
4. 只缓存成功摘要，没有独立缓存正文。API 故障、模型切换、请求重试都会重新下载文章。
5. 原文解读提示词及输出校验固定中文。既有语言字段只允许 zh-CN。

这些是确认存在的数据链路缺陷。由于下面的网络环境限制，**尚未确认用户具体某篇新闻触发提示的站点级原因**，不能把本环境 DNS 故障推断为用户应用中的同一故障。

## 实现与兼容性

- `models.py` / `ingestion.py`：保留明确 feed content，description/abstract 继续作为摘录；改进已有 HTMLParser，支持正文语义容器与常见正文 class、div 文本、短中英文公告，排除导航/广告/侧栏及链接密集候选。边界不确定的旧式页面标记 partial。没有新增抓取器或 Provider。
- HTTP 仍使用原有逐跳 robots、公网地址固定、Host/SNI、HTTPS 和限制大小的请求链路。页面请求共用 18 秒截止时间，最多 5 次文章跳转，每次 robots 最多 3 次跳转；不自动循环重试下载。保留登录/付费/反爬及发布方限制，不运行 JS，不解决 CAPTCHA。支持响应头 charset、HTML meta charset 和 UTF-8 BOM。
- `storage.py`：沿用 llm_cache，新增 body:v2 命名空间保存有效正文或短暂失败记录，不改变数据库 schema。更新 feed 修订时同步标题/摘录；旧记录、已读、通知状态保留。缓存正文按文章元数据版本定位，不受模型切换影响；feed 内容变化会使摘要指纹失效。
- `desktop_service.py`：沿用后台 worker 和 SQLite 所在线程，获取正文与 API 分阶段报告。相同分析合并；不同 Provider 的任务串行复用正文。正文故障 5 分钟冷却；有足够可信摘录时可调用原统一 Analyzer，明确返回 coverage=excerpt。没有可信摘录时不调用 API。
- `analysis.py` / `config.py`：复用当前有效 Provider、Model、限额、重试和用量计费入口。保持原有保守 UTF-8 字节预算及截断逻辑；截断标记 partial。缓存关联文章、Provider、Model、端点、语言、输入/输出限制、提示词和正文内容版本。摘录摘要 5 分钟到期，之后显式分析可恢复全文。
- `ArticleAnalysis.tsx` / `api.ts` / `App.tsx`：区分获取正文、分析正文、全文/部分/摘录完成和 API/来源失败；沿用 CSS 与原控件样式。AI 设置的原文解读语言支持中文/English，切换后详情组件重新查询对应缓存。通知摘要仍遵循原有中文规则。详情仍需显式点击分析，打开页面不会自动付费。

没有新增依赖、数据库迁移或安装包；增量 IPC 字段保持原 status 枚举。旧版 full-v1 摘要不会命中新版提示词，首次分析可能产生一次新请求。有效网页正文会持续复用，发布方不更新 feed 修订元数据时不会主动检测静默网页改动。

## 自动验证

基线：74 tests、15 subtests 通过。修复后：93 tests、15 subtests 通过；feedparser 原有弃用警告 30 条。TypeScript 和 Vite 生产构建通过，git diff --check 通过。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
node desktop/node_modules/typescript/bin/tsc -b desktop
node desktop/node_modules/vite/bin/vite.js build desktop
git diff --check
```

新增 `tests/test_article_retrieval.py` 覆盖：

| 验收内容 | 结果与证据范围 |
| --- | --- |
| RSS 完整正文 → 入库 → Summary | 模拟 feed 通过，断言不发网页请求 |
| RSS 只有 description → 网页抓取 | 解析边界及 description→真实提取器/MockTransport→Summary→重启缓存集成验证通过；真实来源未验证 |
| 导航、广告、侧栏及链接噪声 | HTML 样本通过，断言正文不含噪声 |
| 短英文/中文、div 正文、旧式页面 | 通过，语义不明确时 partial |
| 403、超时、跳转、header/meta 编码 | MockTransport 通过，日志检查阶段/域名/HTTP 状态/异常类型 |
| 正文成功、API 失败 | 通过，失败 reason=response；重试沿用缓存正文 |
| Full Summary 成功及再次打开 | Phase 6 重启缓存回归与新增测试通过，Provider 不重复调用 |
| DeepSeek / Qwen 切换 | 模拟 Provider 通过，同一正文只下载一次；真实账号调用未验证 |
| 来源失败后的摘录、冷却与恢复 | 通过，摘要标记 excerpt；到期后恢复 full，无有效摘录不请求 API |
| 正文变动与语言切换 | 通过，旧摘要失效，中英文分别缓存 |
| Windows 边距、对齐、布局 | 尚未验证；复用原样式不等于视觉验收通过 |

所有付费 API 和自动测试网络均为模拟，没有使用用户 Key 或发生真实 LLM 请求。

## 真实来源与环境限制

使用 `.venv` 的现有 FeedFetcher，逐个尝试配置中的以下来源，每个来源计划获取第一篇新闻并调用 fetch_article_body：

| 来源 | 本次结果 | 可据此得出的结论 |
| --- | --- | --- |
| OpenAI News | feed 请求 ConnectError / Errno 11001 getaddrinfo failed | 尚未得到文章，不能确认全文能力 |
| Anthropic Newsroom | 同上 | 尚未得到文章，不能确认 HTML 适配或站点限制 |
| DeepSeek Research & News | 同上 | 同上 |
| Google DeepMind Blog | 同上 | 尚未得到文章，不能确认 feed 是否提供全文 |
| Google Research Blog | 同上 | 同上 |
| Hugging Face Official Blog | 同上 | 同上 |

**本次没有任何真实来源完成应用端全文获取验收。** 网络工具的远程访问不能替代应用的真实 HTTP 路径，因此不据此宣称来源已修复。403、robots、动态渲染或付费墙等站点限制在本次也无法逐站确认；相关降级机制仅由模拟请求验证。

Windows 开发检查：`tools/dev-desktop.ps1 -UiOnly` 的 Vite 成功就绪于 127.0.0.1:1420，但内置浏览器返回“Tab 1 is not part of browser session”；完整 `tools/dev-desktop.ps1` 持续等待同一 Vite URL，未进入桌面窗口。已停止本次启动的会话。未进行真实窗口视觉验收，也未重建 sidecar、release EXE 或 NSIS。

## 仍需完成的验收

在具备正常 DNS/本机端口访问的普通 Windows PowerShell 中启动开发版，对多个真实来源检查全文及摘要；检查真实 BYOK 调用、来源限制、详情页全部状态与语言选择的视觉一致性。只有这些检查通过，才可宣称满足本次全部完成标准。后续制作 release 时需重新构建 Python sidecar。
