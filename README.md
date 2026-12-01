# Paper Assistant · 论文阅读助手

在浏览器里读论文、查看中英文对照，并向 Agent 追问具体的表格或公式。回答附有可点击的原文证据；点开就能回到相应论文版本和页码。研究过程面板展示实际执行的查阅、补查和证据记录。

![阅读器底部的论文问答和可定位的原式](docs/images/reader-equation.png)

## v0.2.0 · 中文查表、公式取证与历史对话

- **用中文查英文论文。** “表三”“表 3”“Table III”指向同一编号。问“表三中哪种方法的碰撞率更低？”时，可以点开回答中的证据，在原表分别核对两种方法的行、指标列和数值。问“解释公式（一）”时，阅读器优先展示整式及附近的符号说明。
- **重开旧对话。** 在阅读器底部点 **＋ → 历史对话**，按首问和最近提问找到当时的话题。有分支时可以选择从哪一轮继续。切换浏览器后，同一服务仍能读回已保存的对话；打开历史无需调用模型。
- **追问较早的内容。** 提问时带入当前分支最近三轮，并按表号、公式号或方法名找回最多两条相关旧轮次。历史用来理解问题，回答的依据仍来自当前论文版本的原文。

## 用 Docker 在本机启动

需要 Git 和支持 Linux 容器的 Docker Desktop，或 Linux 上的 Docker Engine 与 Compose v2。默认部署面向 x86-64 CPU。初次构建需要联网获取基础镜像和依赖，首次建索引还需要下载本地检索模型。

**首版部署验证进度**：Compose 配置检查已通过，本机安装发布包后已验证数据库迁移、上传和解析 PDF。全新克隆的 Docker 首次构建在下载依赖时遇到网络中断，完整冷启动仍待验证。

**1. 克隆项目，创建本机配置。**

```powershell
git clone https://github.com/clouds443/Paper-Assistant.git
cd Paper-Assistant
Copy-Item deploy/compose.env.example .env.compose.local
```

macOS 或 Linux 终端把最后一行换成 `cp deploy/compose.env.example .env.compose.local`。下面的 Docker 命令在各平台相同。

**2. 配置自己的 DeepSeek API 密钥。** 在本机用文本编辑器打开 `.env.compose.local`。找到下面几行，将自己的 API 密钥填到 `DEEPSEEK_API_KEY=` 等号右边，保存文件。需要密钥时，可从 [DeepSeek 官方 API 文档](https://api-docs.deepseek.com/) 进入申请页面。

```dotenv
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash
```

`DEEPSEEK_MODEL` 是可配置的模型名。模板使用 `deepseek-flash`。也可改为 `deepseek-v4-pro`，模型可用性和价格以 [DeepSeek 官方模型表](https://api-docs.deepseek.com/quick_start/pricing) 为准。密钥由服务端读取，请保存在本机配置文件中。论文问答、精读和翻译会将任务所需的论文片段发送给 DeepSeek，消耗该账号的额度。想先体验界面，可以留空密钥，创建项目、上传 PDF、阅读原文和查看已建好的引用索引。

**3. 启动服务。**

```sh
docker compose --env-file .env.compose.local config --quiet
docker compose --env-file .env.compose.local up -d --build
docker compose --env-file .env.compose.local ps -a
```

打开 [论文助手](http://127.0.0.1:18080)，创建项目并上传一份有文字层的 PDF。解析就绪后即可打开原文；在阅读器底部提问，或在「中英对照」中生成中文 PDF。项目开启本地检索时，首次加载 `intfloat/multilingual-e5-small` 可能需要等待，后续使用模型缓存卷。

| 服务 | 正常状态与用途 |
|---|---|
| Web | 在 `http://127.0.0.1:18080` 提供阅读界面 |
| API | 在 `http://127.0.0.1:18000` 提供接口。用[存活检查](http://127.0.0.1:18000/api/v1/health/live)检查连接，用[就绪检查](http://127.0.0.1:18000/api/v1/health/ready)查看数据库、worker 和模型配置状态 |
| worker | 后台执行研究、翻译和索引任务；任务提交后可以关闭浏览器 |
| migrate | 为本次部署升级数据库结构，成功后显示 `Exited (0)` |

模板将端口绑定到本机回环地址，适合个人电脑使用。若端口被占用，在 `.env.compose.local` 中修改 `WEB_PORT` 和 `API_PORT`，按所填端口访问。就绪检查中 `llm.text` 表示服务已读取模型配置，实际连通性和额度可用一次简短问答验证。

### 从已有 Docker 安装升级

在现有项目目录中执行以下命令。先等正在进行的任务结束，沿用原来的 `.env.compose.local` 和 Compose 项目名。如果原先使用了 `-p` 指定项目名，下面的 Compose 命令也要带同一个 `-p` 参数，这样升级后仍能打开原论文库。

```sh
git pull --ff-only origin main
docker compose --env-file .env.compose.local config --quiet
docker compose --env-file .env.compose.local up -d --build
docker compose --env-file .env.compose.local ps -a
```

本版默认沿用向量与关键词混合检索。选用实验性的 CPU 重排时，可在 `.env.compose.local` 设置 `RETRIEVAL_CPU_RERANK=true`，并先在 `model-cache` 卷中准备 `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` 的固定版本 `1427fd652930e4ba29e8149678df786c240d8825`。查询时只读取本地缓存；模型缺失、内存不足或推理失败时自动回到混合检索排序。在本次 42 题评测中，启用后前八名命中从 38 题降到 36 题。同机热查询 P95 从 93 毫秒增至 3.24 秒，日常使用建议保留默认值 `false`。

## 可以用它做什么

截图均取自实际运行的前端。公式问答、中英文对照、精读和引用网络采用专门编写的演示论文 *Learning from Residuals*、示例引用关系和演示任务记录；资料卡使用 TFS-Diff 公开原文中的仓库声明。首图展示**公式问答**：展开研究过程，或点原式回到英文 PDF 核对符号和上下文。

### 中英文对照

左侧阅读英文原文，右侧查看独立生成的中文 PDF。点击一段译文，可定位到对应的原文段落。

![英文原文与中文译本的对应段落](docs/images/bilingual.png)

### 全文精读

从精读结果查看核心结论及其证据，并区分作者自述的局限和本次分析的限制。

![精读结果中的结论、原文依据和局限](docs/images/deep-read.png)

### 引用网络

以当前论文为中心查看它引用的文献。点击节点或关系可查看书目和引用位置，已导入的论文可继续作为新起点。

![以当前论文为中心的引用网络](docs/images/citation-network.png)

### 代码与复现资料

点击「查找代码与复现资料」，查看作者在原文中给出的项目链接、仓库归属依据，以及代码、权重和数据各自的核实状态。主动发起查找时才使用外部资料渠道。

![资料卡中的仓库归属和原文出处](docs/images/official-code.png)

## 停止、恢复和更换密钥

论文、项目数据库、任务和产物保存在 Compose 的 `app-data` 命名卷，检索模型保存在 `model-cache`。保持 `COMPOSE_PROJECT_NAME` 一致即可继续使用同一组卷。

```sh
# 停止服务并保留数据
docker compose --env-file .env.compose.local stop

# 再次使用
docker compose --env-file .env.compose.local up -d

# 修改密钥或模型名后，重新加载后端配置
docker compose --env-file .env.compose.local up -d --no-deps --force-recreate api worker
```

启动有问题时，可运行 `docker compose --env-file .env.compose.local logs --tail=80 migrate api worker` 在本机查看原因。分享诊断信息之前请移除论文内容和身份凭据。`down -v` 会删除项目命名卷。

## 技术与第三方组件

前端使用 React、TypeScript 和 PDF.js。后端使用 FastAPI、LangGraph 和 SQLite；API 接收请求，worker 执行有检查点的任务，原文证据保留论文版本与页内定位。公开资料查找使用固定版本的 Agent-Reach。第三方组件的许可说明见[依赖与许可](docs/licenses.md)。
