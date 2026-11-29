# 第三方依赖与许可（当前实际使用）

以下是运行所用的主要依赖。准确版本见 [Python 依赖锁](../backend/requirements.lock.txt) 和 [前端依赖锁](../frontend/pnpm-lock.yaml)。许可条款以各发行包随附的原文为准。

## 1. 运行时依赖（Python）

| 组件 | 版本 | 许可 | 用途 |
|---|---|---|---|
| FastAPI / Starlette / Uvicorn | 0.156.4 / 1.8.0 / 0.54.0 | MIT / BSD-3-Clause / BSD-3-Clause | HTTP API |
| Pydantic / pydantic-settings | 2.14.1 / 2.16.0 | MIT | 契约与配置 |
| SQLAlchemy / Alembic | 2.1.5 / 1.20.0 | MIT | 持久化与迁移 |
| LangGraph / langgraph-checkpoint-sqlite | 1.2.16 / 3.1.2 | MIT | 编排与 checkpoint |
| LangChain Core / langchain-deepseek | 1.6.12 / 1.1.1 | MIT | 消息与适配 |
| faiss-cpu | 1.15.1 | MIT（Facebook FAISS） | 向量检索 |
| pdfplumber / pdfminer.six | 0.11.10 / 20260107 | MIT | 文本与坐标提取 |
| pypdfium2 | 5.14.0 | Apache-2.0（绑定）/ BSD-3（PDFium） | 页面渲染备用 |
| pypdf | 6.20.1 | BSD-3-Clause | 加密/页数校验、PDF 读取 |
| Jinja2 | 3.1.6 | BSD-3-Clause | 报告模板 |
| matplotlib | 3.11.2 | PSF-based（matplotlib license） | 图表渲染 |
| numpy / pandas | 1.26.4 / 3.0.6 | BSD-3-Clause | 数值与数据 |
| httpx | 0.28.1 | BSD-3-Clause | Provider HTTP |
| sse-starlette | 3.5.0 | BSD-3-Clause | SSE |
| sentence-transformers | 4.1.0 | Apache-2.0 | 本地 embedding |

## 2. 模型

| 模型 | 来源 | 许可 | 备注 |
|---|---|---|---|
| `intfloat/multilingual-e5-small` | HuggingFace | MIT | 锁定 revision `614241f622f53c4eeff9890bdc4f31cfecc418b3`，384 维，约 470 MB |
| DeepSeek Chat API | DeepSeek 官方 API | 受服务条款约束 | 仅在服务端调用，key 不入库；调用受费用与配额约束 |

## 3. 前端

| 组件 | 许可 | 用途 |
|---|---|---|
| React / React DOM 19 | MIT | UI |
| react-router-dom 7 | MIT | 路由 |
| pdfjs-dist 6 | Apache-2.0 | PDF 渲染与坐标高亮 |
| Vite 7 / TypeScript 5.9 | MIT / Apache-2.0 | 构建 |
| Vitest 4 / Testing Library | MIT | 单元与组件测试 |


## 4. 随仓库分发的字体

中文 PDF 导出使用文泉驿正黑。随附文件包含[字体来源、作者与再分发许可](../backend/src/paper_assistant/exports/data/WQY-ZenHei-COPYRIGHT)和 [GPL-2 正文](../backend/src/paper_assistant/exports/data/GPL-2.txt)。

## 5. 随包分发的英文词表

文本提取使用 Carnegie Mellon University 的 CMU Pronouncing Dictionary 派生词表。源代码和二进制再分发须保留[上游版权声明、条件和免责声明](../backend/src/paper_assistant/documents/data/CMUDICT-LICENSE.txt)。

## 6. 外部组件与参考工作流

Docker worker 构建时安装指定版本的 [Agent-Reach](https://github.com/Panniantong/Agent-Reach/tree/8d9ecc1f5521fe7d223cde782aaa4005695e2671)，该项目的代码适用上游许可。

下列项目提供了工作流参考。本项目的技能清单和提示词为独立编写。

- [zsyggg/paper-craft-skills](https://github.com/zsyggg/paper-craft-skills)
- [Norman-bury/research-writing-skill](https://github.com/Norman-bury/research-writing-skill)
- [Nxzzz93/Paper-to-HTML](https://github.com/Nxzzz93/Paper-to-HTML)
