# 数据契约（当前实现）

以 `models.py`、`config.py`、`storage.py`、`desktop_service.py` 和 `desktop/src/api.ts` 为准。改变字段、含义或兼容性时同步修改本文件和相应测试。

## 文章与状态

`NewsItem`：`id`、`title`、`summary`、`source`、`url` 为非空字符串；`url` 必须是无空白及凭据的 HTTP(S) URL；`published_at` 必须带时区；`organization` 可空，展示时回退到 `source`；`category` 为下列五种之一。入库后 URL 字段名为 `canonical_url`，时间写为 UTC ISO 8601；另存 `first_seen_at`、`status`、`notified_at`。已读时间 `read_at` 来自独立的 `article_read` 表，不改变通知状态。桌面查询可附加缓存的 `chinese_summary`、`importance_score`。

类别：`research`、`model_release`、`api_update`、`product_update`、`company_news`。来源类别是默认值，`priorities.classify()` 可按标题规则改写。旧 arXiv 文章在桌面查询时显示为 `research`。

文章状态：`baseline`（该来源首次成功抓取时入库，不通知）、`pending`（后续新文章）、`notified`（通知接口提交成功）。失败发送保持 `pending`。`canonical_url` 唯一；另以机构、规范化标题、UTC 发布日的散列去重。首次抓取标记按来源 URL 保存在 `initialized_feeds`。

## 来源与设置

TOML 的 `[[sources]]` 必填 `name`、`organization`、`type`、`url`、`enabled`、`category`；`type` 为 `rss`、`atom`、`webpage`。网页来源还需 `card_tag`、`card_attribute` 或 `card_classes`，以及 `link_prefix`。来源 URL 必须唯一。旧 JSON 的 `feeds` 仍可由 `load_config()` 读取。

`[settings]`：`refresh_minutes`（默认 60）、`max_notifications_per_cycle`（3）、`max_article_age_hours`（48）、`notifications_enabled`（true）。`[notifications]`：`categories`、`exclude_keywords`。`[llm]` 使用 `LLMConfig` 的模式、服务商、模型、密钥引用、请求限制、估算价格与缓存设置；`[news_filter]` 使用相关性/重要性阈值、语言与标题翻译设置。完整字段和校验范围见 `config.py`。桌面设置保存在用户数据目录的 `desktop.json`，窗口与安静时段偏好保存在 `preferences.json`；API 只返回 `has_api_key`，不返回密钥引用。

## 桌面 IPC 与通知

Phase 5 扩展：文章新增可空 `updated_at`（来源修订时间）和 `fetched_at`（本地首次抓取时间）。旧行的 `fetched_at` 从 `first_seen_at` 补齐，旧库升级前生成一次 `.pre-phase5.bak` 备份。缺少来源日期的条目会记录解析警告并跳过，不会把抓取时间伪装成发布日期。只提供更新时间的非 arXiv Atom/RSS 条目使用该来源时间作排序日期，并同时保留 `updated_at`；arXiv 要求初次发布日期，修订只更新 `updated_at`。来源可配置 `official_authors`；Hugging Face 默认只接受 `huggingface` 署名或组织博客路径。

`source_status` 表以来源 URL 为键保存 `last_attempt`、`last_success`、`state`、`last_error`、`articles_added`。`get_news` 增加 `view`（`official`、`research`、`history`）和 `recommended` 排序。官方视图仅返回当前启用的非 arXiv 来源，论文视图返回 arXiv，历史视图不受停用影响。首页按 `home_source_quota` 轮流展示来源；完整查询无配额。推荐分数为类别权重（模型发布 4、API 更新 3、研究 2、产品更新 1、其他 0）乘 7，再加至多 30 天的新近分；同分按发布时间和 ID 倒序。`newest` 按发布时间倒序，缺失时回退到 `fetched_at`。

配置新增 `home_source_quota`、`default_view`、`default_sort`；通知设置新增 `sources`（空数组表示所有启用来源，`["__none__"]` 表示都不提醒）和 `research`。偏好 `start_at_login` 由 Tauri 同步到当前用户的 Windows Run 项。旧设置和文章保留。

每条请求：`{"id": number, "method": string, "params": object}`；响应：`{"id": number, "result": value}` 或 `{"id": number, "error": string}`。方法为 `get_state`、`get_news`、`refresh`、`set_monitoring`、`set_read`、`save_config`、`save_preferences`、`test_connection`。具体请求/响应由 `desktop_service.py` 定义，前端类型在 `desktop/src/api.ts`；新增字段须两端同步。`refresh` 返回状态，状态中的 `last_result` 包含 `feeds_ok`、`feeds_failed`、`articles_added`、`notified`。`source_status` 从 SQLite 读取并跨进程重启保留。

启动流程仍使用相同的 JSON 行协议。Tauri 不在 setup 中等待 `get_state`；前端首次异步请求期间显示加载状态，连接失败时展示错误并可重试。窗口初始可见性和关闭到托盘偏好由 Tauri 直接读取同一份 `preferences.json`，字段名与 Python 服务保持一致；`--minimized` 启动参数也会隐藏主窗口。

内部通知边界以 `NotificationService.send(NewsItem) -> None` 为基础；Windows 实现还支持多篇新闻分组发送。单条 toast 使用标题、摘要前 180 字和原始 URL 作为点击链接；分组 toast 点击第一篇的原文。当前没有持久化的通用“通知事件”总线或事件表。

## Phase 6 增量

- `refresh` 立即返回状态并异步执行。若已有刷新任务，返回该任务状态。`get_status` 只读取状态，新增 `refresh_state`（`idle`、`running`、`complete`、`failed`）、`initial_fetch` 和 `refresh_error`。服务启动时按数据库总篇数判断是否首次抓取。空库入库的文章强制标记为 `baseline`，即使某个来源曾初始化过。
- `get_article_analysis({id})` 查询缓存或任务状态，`analyze_article({id})` 显式发起任务。两者返回 `idle`、`running`、`complete`、`unavailable` 或 `failed`。running 附 `stage`（`fetching`、`analyzing`）及分析阶段的 `content_origin`。成功含 `summary` 和 `coverage`（`full` 表示送入全部已提取且明确归属原文的段落，`partial` 表示截断或正文边界不确定，`excerpt` 明确表示只使用来源摘录）。另附 `language`、`provider`、`model`、`content_origin`、`body_version` 和 `completed_at`。失败可附 `reason`；正文获取问题另用 `content_reason` 表示 `timeout`、`http`、`robots`、`restricted`、`extraction` 或 `network`，不会冒充 API 失败。
- `llm_cache` 沿用原表。原文索引依据文章 ID、规范 URL、标题、摘录、来源修订时间、服务商、模型、上下文限制、解读语言和提示词版本定位摘要。数据键另含段落、边界可信度及来源类型的内容指纹；已缓存正文改变时，旧摘要失效。通知摘要仍使用原有缓存键。`body:v2:` 正文键依据文章元数据及提取器版本，值为 `paragraphs`、`scoped`、`origin`（`feed` / `web`）；失败值为 `failed_at`、`reason`，5 分钟后可显式重试。摘录摘要同样 5 分钟到期，以便后续恢复全文。正文独立于模型和摘要 cache_enabled 设置，API 重试和 Provider 切换可复用。发布方未在 feed 中更新修订元数据时，有效网页正文不会主动重抓；feed 重新提供正文时会更新内容指纹。旧缓存保留但不再命中新版提示词。
- `NewsItem.article_body` 是新增的可选段落 tuple，默认空，不影响旧构造调用和数据库结构；只接受明确 content 字段经过正文校验的文本，description/abstract 仍是摘录。新闻详情解读语言由 `news_filter.language` 控制（`zh-CN` 或 `en`），与缓存关联；通知摘要沿用原有中文规则。
- `get_benchmarks({refresh_id?})` 返回来源目录、可空 `snapshot` 和 `loading`、`stale`、`failed` 标志。首次进入时自动刷新过期来源，`refresh_id` 可重抓指定来源。设置 `benchmark_refresh_hours` 默认为 24，可从桌面设置或配置文件修改。
- `benchmark_snapshots` 按评测 ID 保存最后成功的 JSON 快照。快照保存来源组织、URL、抓取时间、数据集、指标、单位、排序方向与分组。记录保存来源发布的模型标签、可空模型版本、分数、评测日期、评测配置和核验类型。未披露的日期或版本保留为 `null`。一份快照的原子替换不会修改文章或通知表。

## Phase 7 增量

- 桌面设置 `desktop.json` 新增 `byok.active`（服务商 ID 或 `null`）及 `byok.connections`（按服务商 ID 保存 `model`、`region`、`base_url` 覆盖值、`request_timeout`、`verified_at` 和 `api_key_ref`）。`llm` 保存 Free / Disabled 设置及分析限额。读取配置时将活动连接覆盖到有效的 `Config.llm` 上。旧版 BYOK 使用原来的系统凭据或环境变量引用迁移。已知百炼地址上的旧兼容连接映射到对应的 Qwen 地域。TOML 的单连接配置仍可用于 CLI。
- `get_byok` 返回服务商目录、已保存连接、活动 ID、可空凭据提示以及最近验证状态。公共返回值省略 `api_key_ref`。`configure_byok({provider, model?, region?, base_url?, request_timeout?, api_key?})` 返回状态为 `running` 的验证任务，最终结果由 `get_byok` 读取。Key 留空时沿用该连接的旧 Key。更换地址或地域时要求重新填写 Key。`activate_byok({provider})` 使用已保存配置。`delete_byok({provider})` 删除该连接并清理应用管理的凭据。删除活动连接后分析模式变为 Disabled。Free / Disabled 通过 `save_config` 切换。
- `get_byok_catalog({provider, refresh?})` 返回 `models`、`source`（`preset`、`official`、`cache`）、`synced_at`、`verified_at`、`can_refresh`、`loading` 和 `error`。模型记录含 ID、名称、档位、用途及能力。快照保存在 `byok-models.json`，按服务商、地址和凭据引用匹配，保存最后一次完整同步成功的模型列表。官方列表仍需实际生成验证权限。Qwen 使用地区预设及官方文档模型，Custom 使用手动配置。
- 单独切换到 Free API 时优先恢复可用的 Free 配置。若原服务商或 OpenRouter 模型与 Free 模式不兼容，则改用 OpenRouter 的 `openrouter/free`，使用对应的 Free 凭据引用。
