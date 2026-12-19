# Vibe-Trading 集成说明

本项目已将 [HKUDS/Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) 的全部前后端功能集成到 TradingAgents-CN 中，统一挂载在 `/vibe/` 路径下，与原有 Vue 3 前端和 FastAPI 后端共享同一进程与端口。

## 架构

| 路径 | 内容 |
|------|------|
| `/vibe/` | Vibe-Trading React SPA（Vite 构建，`vibe/frontend/dist`） |
| `/vibe/api/...`、`/vibe/sessions/...`、`/vibe/settings/...` 等 | Vibe-Trading REST API / SSE 流 |
| `/web` 等原有路径 | TradingAgents-CN 原有 Vue 3 前端与 `/api` 后端，行为不变 |

- `vibe/agent/`：Vibe-Trading Python/FastAPI 后端源码（保留原始 MIT `LICENSE` / `NOTICE`，同时位于 `vibe/` 根目录）。其中包含 `evals/harness/`（确定性离线评测器及 21 个内置评测用例），`Research Lab` 的 `/api/research-lab/catalog` 与回放功能依赖该包；缺失时该接口会返回 500。
- `vibe/frontend/`：Vibe-Trading React 源码，构建配置 `base` 为 `/vibe/`。
- `app/vibe_integration.py`：负责环境变量、`sys.path`、子应用挂载、SPA 静态托管及子应用生命周期管理。
- `app/main.py`：在主应用启动时进入 Vibe 子应用 lifespan，关闭时退出；Vibe 启动失败只记录日志，不阻断主应用启动。

## 本地开发

### 1. 安装依赖

```bash
pip install -e .          # pyproject.toml 已合并 Vibe-Trading 后端依赖
```

如只需补装 Vibe 依赖，可使用 `vibe/agent/requirements.txt` 中列出的包。

### 2. 构建 Vibe 前端

```bash
cd vibe/frontend
npm ci
npm run build             # 输出到 vibe/frontend/dist
```

> Node.js 需 >= 22.22（Vite 8 要求）。

### 3. 启动后端

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

启动后访问：

- Vibe-Trading：<http://localhost:8000/vibe/>
- TradingAgents-CN 原有前端：<http://localhost:3000>（Vite dev）或生产静态站点

Vue 前端侧边栏新增了「Vibe-Trading」子菜单（位于靠前位置），展开后列出 Vibe 的 11 个功能页（智能体、分析报告、研究项目、模拟交易、投资组合、Alpha Zoo、研究实验室、期权实验室、相关性分析、定时任务、运行状态）。**点击在当前页内嵌打开，不新开窗口**：

> **设置已合并**：Vibe 的「设置」页（`/vibe/settings`，含模型与密钥、数据源令牌、渠道通知、界面显示、软件更新、历史存储等）已合并到宿主「配置管理」(`/settings/config`) 新增的「Vibe-Trading 设置」标签中（`frontend/src/views/Settings/ConfigManagement.vue` 内嵌 `VibeEmbedFrame`）。Vibe 子菜单不再显示「设置」，旧地址 `/vibe-app/settings` 会重定向到 `/settings/config?tab=vibe-settings`。

- 菜单项路由到宿主的 `/vibe-app/<页面>`（`frontend/src/views/VibeWorkspace/index.vue`），由 iframe 加载 `/vibe/<页面>?embed=1`。
- Vibe 布局（Layout.tsx）在 `?embed=1` 时隐藏自身侧边栏，宿主侧边栏成为唯一导航菜单；页签栏仍可同时打开多个 Vibe 功能页。
- **风格一致**：嵌入模式下 Vibe（`index.css` 的 `:root.vibe-embedded`）将设计令牌对齐宿主的 Element Plus 主题——中性灰背景、Element Plus 蓝主色 `#409EFF`、4px 圆角、相同字体栈；深浅色由宿主通过 `?theme=` 传入，并在切换时用 `postMessage` 实时同步，避免 iframe 重载。iframe 容器无边框，与宿主内容区自然融合。
- 宿主侧边栏按 Vibe 功能去重：移除了与 Vibe 重复的「模拟交易」「分析报告」「定时任务」「设置」入口；宿主独有的系统管理页（数据库/缓存/日志等）改归「系统管理 → 系统配置 / 运维管理」，路由与页面代码均未删除。
- 侧边栏折叠时该子菜单仍可通过图标展开，弹层中的菜单项同样有效。

Vue 开发服务器（`frontend/vite.config.ts`）已将 `/vibe`、`/vibe/...` 正则代理到 `http://localhost:8000`（精确匹配，避免误伤宿主的 `/vibe-app/<页面>` 路由）。生产环境的 `docker/nginx.conf` 与 `nginx/nginx.conf` 使用 `^~ /vibe/` 前缀，与 `/vibe-app` 无冲突。

### 菜单精简（已移除）

宿主已删除「策略引擎」（`/strategies`）与「量化回测」（`/backtest`）的菜单入口、前端页面/路由/API，以及对应的后端路由（`/api/strategies`、`/api/backtest`）与 `app/services/strategy_engine`、`app/services/backtest` 服务代码。`monitoring_service` 仅依赖的绩效指标纯函数已抽离至 `app/services/performance_metrics.py`。

### 配置深度整合

Vibe-Trading 的配置与宿主原有配置（MongoDB `system_configs` / `llm_providers`）已做前后台整合：

- **前端去重**：`Vibe-Trading 设置` 标签内嵌 Vibe 设置页时（`?embed=1`），隐藏与宿主重叠的「设置引导、大模型配置、自定义厂家、数据源令牌、来源优先级」区块，仅保留 Vibe 专属设置（API 访问密钥、通知渠道、时间显示、软件更新、历史存储）；页面顶部提示并可在 `配置管理` 内一键跳转到「大模型配置 / 厂家管理 / 数据源配置」或触发「重载配置」。
- **宿主 → Vibe 同步**：`app/vibe_config_sync.py` 的 `sync_host_config_to_vibe()` 挂接在 `app/core/config_bridge.py: bridge_config_to_env()` 末尾（启动、`/api/config/reload`、配置验证时触发）。它读取宿主当前默认 LLM（provider/model/base_url/API Key/温度/超时/重试）与数据源令牌（Tushare 等），写入 Vibe 设置文件（`$VIBE_TRADING_HOME/.env`）并同步到进程环境变量（`LANGCHAIN_PROVIDER`、`LANGCHAIN_MODEL_NAME`、`<PROVIDER>_BASE_URL`、`<PROVIDER>_API_KEY`、`LANGCHAIN_TEMPERATURE`、`TIMEOUT_SECONDS`、`MAX_RETRIES`、`TUSHARE_TOKEN` 等）。
  - 安全保护：仅当宿主能解析到**有效** API Key（非 `your-*` 占位符）或该提供商无需 Key 时才覆盖 Vibe LLM 配置，避免宿主未配置的默认值覆盖 Vibe 已有可用配置。
- **Vibe → 宿主回写**：Vibe 设置 API（`vibe/agent/src/api/settings_routes.py`）在保存 LLM / 数据源设置后，通过可选钩子调用宿主的 `apply_vibe_llm_settings_to_host()` / `apply_vibe_data_source_settings_to_host()`，把变更回写到宿主 MongoDB（更新 `llm_providers.api_key`、`llm_configs` 参数/默认模型、`system_settings.default_provider`、`data_source_configs` 中 Tushare 令牌等）。Vibe 独立运行时宿主模块不可导入，钩子自动跳过。
- **测试**：`tests/services/test_vibe_config_sync.py` 覆盖占位符过滤、提供商映射、默认模型选择、配置翻译与保守覆盖策略。

Vibe 前端自身也可单独开发：

```bash
cd vibe/frontend
VITE_API_URL=http://localhost:8000 npm run dev   # http://localhost:5899/vibe/
```

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `VIBE_TRADING_HOME` | `<项目根>/data/vibe-trading`（Docker：`/app/data/vibe-trading`） | Vibe 运行时数据根目录（会话、运行记录、上传文件、`.env` 设置等） |
| `VIBE_TRADING_TRUST_PROXY` | 关闭 | 设为 `1` 时，允许可信反向代理通过 `X-Forwarded-For` 传递真实客户端 IP；当转发来源为回环地址（或启用下方 Docker 网关信任且来源为 Docker 默认网关）时保留本地开发信任并跳过回环 Host 校验。仅应在自有 Nginx/反向代理后开启 |
| `VIBE_TRADING_TRUST_DOCKER_LOOPBACK` | 关闭 | 设为 `1` 且所在容器默认网关 IP 出现在 `X-Forwarded-For`（或直连网关）时，将其视作本机回环访问，使宿主机浏览器经 Nginx 访问 Docker 部署的后端时无需配置 API Key。仅应在可信 Docker 网络/本机部署开启 |
| `API_AUTH_KEY`（或别名 `VIBE_TRADING_API_KEY`） | 空 | Vibe API 访问密钥。未配置时仅信任本机回环客户端；生产/Docker 环境请务必配置，并在 Vibe 设置界面填入同一密钥 |
| `VIBE_TRADING_EXTRA_CORS_ORIGINS` | 空 | 追加允许的 CORS Origin（逗号分隔，禁止 `*`） |

Docker 部署（`docker-compose.yml`、`docker-compose.hub.nginx.yml`、`docker-compose.hub.nginx.arm.yml`）已设置：

- 后端镜像 `Dockerfile.backend` 使用 Python 3.11，并在构建阶段用 Node 22 编译 `vibe/frontend`，拷贝构建产物到 `/app/vibe/frontend/dist`；同时安装 WeasyPrint 所需系统库与中文字体。
- `VIBE_TRADING_HOME=/app/data/vibe-trading`（数据已通过 `./data:/app/data` 持久化）。
- `VIBE_TRADING_TRUST_PROXY=1`、`VIBE_TRADING_TRUST_DOCKER_LOOPBACK=1`：允许经 Nginx 转发的宿主机浏览器保持本地访问能力。
- 前端 Nginx（`docker/nginx.conf`）与根 Nginx（`nginx/nginx.conf`）均增加 `/vibe/` 反向代理，关闭响应缓冲并支持 SSE 长连接。

> 安全提示：Docker/局域网/公网访问时，Vibe 后端不信任非本机来源。请配置 `API_AUTH_KEY` 并在 Vibe 页面中保存该密钥；如无需免密本地访问，请移除 `VIBE_TRADING_TRUST_DOCKER_LOOPBACK`，且不要将 `VIBE_TRADING_TRUST_PROXY` 暴露在不可信网络环境。

## 安全与路径适配

- Vibe 安全中间件路径判断已适配 ASGI `root_path`（`/vibe` 前缀），包括 CSP / 安全响应头、SPA 深链回退和校验异常处理。
- CSP 的 `frame-ancestors` 为 `'self'`，`X-Frame-Options` 为 `SAMEORIGIN`，禁止跨站嵌入。
- Vibe 前端所有 API、EventSource（SSE ticket）、路由 basename、硬编码链接和静态资源路径均带 `/vibe` 前缀。
- 反向代理会以 `$remote_addr` 覆盖 `X-Forwarded-For`，避免客户端伪造来源 IP。

## 许可证

Vibe-Trading 采用 MIT License，原始 `LICENSE`、`NOTICE` 及文档已保留在 `vibe/` 目录下。
