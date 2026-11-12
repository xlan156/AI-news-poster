# Phase 7 — BYOK Provider & Model Management

## 目标

优化 AI-news-poster 现有的 BYOK（Bring Your Own Key）模式，使普通用户只需要选择 API 服务商、选择模型、输入 API Key，即可使用 LLM 功能。应用自动处理 API 地址、请求协议、模型适配、地域以及连接验证。

本阶段是对现有 BYOK 模块的重构和扩展，不允许重复实现已有 LLM 调用逻辑，也不要影响现有的 Free API / Disabled 模式及新闻摘要功能。

## 1. Provider 管理

内置以下主流服务商：

- OpenAI
- Anthropic
- DeepSeek
- Qwen（阿里云百炼）
- Google Gemini
- OpenRouter
- Custom OpenAI-Compatible

在 Python 后端建立统一的 Provider Registry，管理各服务商的：

- Provider ID、显示名称
- 官方 API Endpoint
- 默认推荐模型
- 可用 API 模型列表及其官方来源
- 请求协议或 Adapter 类型
- 地域配置（适用于 Qwen 等）
- 模型能力信息（如支持文本、推理、结构化输出等）

React 前端只负责读取后端返回的 Provider 和 Model 数据，不得重复硬编码服务商地址和模型 ID。

尽可能复用现有的 OpenAI-Compatible Adapter；对于 Anthropic、Gemini 等使用不同协议的服务商，复用现有适配器或增加最小必要实现，避免重复开发 HTTP 请求逻辑。

## 2. 官方模型列表与同步

用户选择 Provider 后，应用应展示该服务商常见、当前可通过 API 使用的模型，而不是让用户手动输入 Model ID。

采用两级模型发现机制：

**第一层：官方动态模型查询**

对于提供模型列表 API 的服务商，在用户配置有效 Key 后，使用官方接口获取可用模型及其 Model ID。

- 遵循各 Provider 的官方 API 文档。
- 只展示符合当前应用文本生成需求的模型，或清晰标注其他用途。
- 处理分页、鉴权、网络错误和限流。
- 不得假设所有 Provider 的模型查询接口格式一致。

**第二层：官方模型预设与缓存**

对于不支持模型查询，或接口无法完整反映可用聊天模型的 Provider，在后端维护经过官方文档确认的推荐模型目录。

- 每个 Provider 展示约 3–6 个常用模型，优先包括快速/低成本、均衡、高能力三个档位。
- 显示模型名称、Model ID、简短特点和推荐用途。
- 保留官方文档链接和最后核验时间。
- 模型列表优先从官方来源更新，不使用未经核实的第三方模型 ID。
- 支持手动刷新模型列表、缓存及失败回退。
- 不要把模型目录的实时更新与应用启动强耦合，避免拖慢 UI。

注意：模型列表接口返回某个 ID，并不代表该模型一定有当前 Key 的调用权限。最终可用性以实际调用验证为准。

## 3. 简化 BYOK 界面

在现有 Settings / LLM 页面改为以下流程：

1. **选择 Provider**：下拉选择 OpenAI、Anthropic、DeepSeek、Qwen 等。
2. **选择 Model**：显示该 Provider 的常用 API 模型，默认选择推荐模型。允许切换快速、均衡、高能力模型。
3. **输入 API Key**：提供密码输入框，并支持已保存 Key 的隐藏展示。
4. **验证并启用**：调用选中模型进行一次最小化文本生成请求，验证成功后保存并启用。

连接已保存时，提供「启用」「更换模型」「更新 Key」「删除连接」。

高级设置默认折叠，包含 Base URL、地域、超时、模型 ID 手动覆盖等。普通用户不需要接触这些参数。

界面应清楚显示模型来源、上次同步时间及当前连接状态。模型同步失败时允许使用缓存，不应导致整个设置页面不可用。

## 4. 多 Provider 连接与安全

每个 Provider 可独立保存一个连接，包括选择的模型、非敏感配置及凭据引用。

- API Key 安全存储在 Windows Credential Manager，不得明文存储于 JSON 或日志。
- 设置文件只存储当前启用的连接 ID 和非敏感参数。
- 切换已保存的 Provider 无需重新输入 Key。
- 修改 Key 或模型时，先验证新配置，成功后再替换当前生效配置。
- 验证失败时保留原来的可用连接，不能让新闻摘要功能失效。
- 兼容并迁移旧版 BYOK 配置，不应无故丢失已有 Key。
- 不得在 UI、错误信息、日志或调试输出中泄露 API Key。

对于 Qwen 等有地域区分的服务商，预设官方 Endpoint 并允许用户选择地域。禁止自动将同一 Key 逐一发送至多个地域 Endpoint。

## 5. LLM 调用层统一化

重构后的所有 LLM 功能应通过现有统一调用入口使用当前激活的连接，避免每个新闻功能分别实现 Provider 选择。

要求：

- Provider Registry 负责服务商配置。
- Model Catalog 负责模型列表、官方来源、缓存及同步。
- Credential Store 负责 Key 读取、保存与删除。
- Connection Manager 负责配置验证、激活、切换和迁移。
- LLM Adapter 负责实际 API 请求。

明确模块职责，优先扩展已有代码，不要平行增加第二套 Provider 配置系统。

新闻摘要和后续新增 LLM 功能统一通过当前激活的连接调用模型。

## 6. 开发与验收

先阅读当前项目结构，定位现有 BYOK、Settings、Python Service、IPC、LLM Adapter 和配置存储实现，再进行增量修改。

完成以下验收：

1. 选择 DeepSeek，自动展示其常见 API 模型；输入 Key，验证并启用。
2. 选择 Qwen，自动提供常用模型和地域预设；验证并启用。
3. 切回 DeepSeek，不需要重新输入 Key。
4. 将 Qwen Key 修改为错误值并验证，确保原来已激活的连接仍然可用。
5. 切换同一 Provider 下不同模型，确保模型 ID 正确传入请求。
6. 模拟模型目录获取失败，确保可以显示本地缓存并正常使用。
7. 验证 API Key 不会出现在配置文件或日志中。
8. 升级旧版配置，确认原来的 BYOK 设置可以正常迁移。
9. 验证新闻摘要仍通过统一 LLM 调用入口工作。
10. 验证 Windows 开发模式下 UI 可以热更新，无需每次修改 React 界面都重新编译 Rust。

增加必要的单元测试和集成测试，并提供人工验收步骤。

**完成标准：** 普通用户无需理解 API 协议、Base URL 或模型 ID，只需准备对应服务商的 API Key，选择 Provider 和 Model，即可启用 AI 新闻分析功能。

不要为了本阶段重构与 BYOK 无关的新闻抓取、Benchmark、通知或 UI 模块。