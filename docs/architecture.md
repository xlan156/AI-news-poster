# 项目架构（当前实现）

本文件描述当前代码，不把下一阶段的需求当成已实现功能。修改组件职责、跨进程接口或数据流时同步更新。

## 组件与职责

| 组件 | 代码位置 | 职责与边界 |
| --- | --- | --- |
| 来源与抓取 | `src/ai_news_desktop/config.py`、`ingestion.py`、`priorities.py` | RSS、Atom、网页适配器与可选原文提取。原文请求逐跳检查 robots、解析并固定公网地址，保留原站 TLS 校验，限制时间和响应体大小。 |
| 持久化 | `src/ai_news_desktop/storage.py` | 文章、来源基线、通知、已读、LLM 缓存与用量，以及独立评测快照。SQLite 保持既有去重和增量迁移。 |
| 刷新与调度 | `src/ai_news_desktop/pipeline.py`、`desktop_service.py`、`__main__.py` | CLI 和桌面共用 `refresh()`。桌面首次空库、手动和定时触发共用一个刷新任务。后台工作线程串行执行新闻刷新和原文分析，并向服务线程提交存储操作。 |
| 分析 | `src/ai_news_desktop/analysis.py`、`llm.py` | 通知摘要和按需原文解读使用同一服务商、配额和用量记录，各有独立提示词与缓存命名空间。 |
| BYOK 连接 | `providers.py`、`model_catalog.py`、`credentials.py`、`byok.py`、`desktop/src/ByokSettings.tsx` | Python 提供官方地址、地域和模型目录，连接管理器复用 `llm.py` 验证候选连接。Windows 凭据管理器保存密钥。React 通过 IPC 展示目录及连接状态。 |
| 基准评测 | `src/ai_news_desktop/benchmarks.py`、`desktop/src/BenchmarkDashboard.tsx` | 维护方适配器从公开评测资产提取可比较结果。每个来源可独立更新，成功快照经桌面服务线程入库。 |
| 通知 | `src/ai_news_desktop/notifications.py` | `NotificationService.send(NewsItem)` 边界及 Windows toast 实现；只由 Python 刷新链路调用。提交成功后写入 `notified`，不代表用户实际看见或点击。 |
| 桌面界面 | `desktop/src/App.tsx`、`api.ts`、`desktop/src-tauri/src/main.rs` | React 展示和操作；Tauri 管理窗口、托盘、单实例和 Python 子进程。前端经 Tauri 命令发送请求，不直接访问 SQLite、抓取来源或发送新闻通知。 |

## 数据流与进程边界

```text
React 页面 → Tauri backend_command → 单个 Python desktop_service → refresh()
                                                     ↓
来源配置 → 抓取/解析 → NewsItem → SQLite 去重/状态 → 规则及可选 LLM → Windows toast
                                                     ↓
React 页面 ← Tauri ← 按 id 对应的 JSON 响应 ← 查询/状态/设置
```

Tauri 通过子进程 stdin/stdout 传输 UTF-8 JSON 行，日志走 stderr。抓取、原文分析和评测更新用短 IPC 返回状态，前端轮询进度，耗时请求由后台线程执行。服务线程独占 SQLite，并在处理用户命令的同一队列执行后台提交的存储操作与完成回调。刷新和原文分析顺序执行，使桌面通知摘要与原文解读共享限额；评测不使用 LLM，可以独立抓取。CLI 是另一种运行入口，与桌面程序之间没有跨进程调度锁。新闻视图查询本地库，首页配额只影响返回的列表。Windows 开机启动、托盘和单实例由 Tauri 管理。

Windows release 启动 Python 子进程时使用 `CREATE_NO_WINDOW`，保留 stdin/stdout 管道。Tauri setup 只创建子进程、读取本地窗口偏好并设置托盘；首个 `get_state` 由 React 在窗口显示后异步请求。子进程启动失败时保留空状态，前端显示错误并允许重试；进程退出后下一次命令可重新启动单个服务。当前 NSIS 用户级安装目录也在 `%LOCALAPPDATA%\AI News Desktop`；卸载器删除程序文件并保留 SQLite 与偏好文件。

BYOK 验证与官方模型同步在独立线程发请求，由服务线程提交结果。验证成功后先写入独立凭据条目，再原子替换配置并启用新连接。旧凭据等已开始的新闻任务用完后移除。分析模块继续通过 `Config.llm` 和 `make_provider()` 获取当前设置。首次进入已保存服务商的目录时可触发同步，启动流程只加载本地配置和模型缓存。

原文修复：`parse_feed()` 保留明确的 RSS content / Atom content，校验后以 `NewsItem.article_body` 传到 `Store.save_feed()`。完整正文缓存与摘要缓存分离，使用既有 `llm_cache` 的 `body:v2:` 命名空间，不新增表或依赖。按需分析先读取有效正文，再使用既有安全 HTTP 提取器访问原始 URL；失败缓存 5 分钟。`article_jobs` 继续合并同一分析任务，串行 worker 让不同模型复用正文下载结果。正文/API 故障分开返回；仅有可信摘录时通过同一 Analyzer 生成标注为 excerpt 的摘要。详情不自动支付 API 请求。

## 演进原则

先审计并扩展现有 `FeedFetcher`、`Store`、`refresh()`、`DesktopService` 与 `NotificationService`。只有职责或现有接口确实无法覆盖需求时才增加服务、抽象或依赖。新增依赖、数据库结构变更、公共接口变更和较大重构，应在实施计划中逐项写明理由、兼容性与回退风险。Windows 打包与既有验证记录见 [phase4-desktop.md](phase4-desktop.md)。
