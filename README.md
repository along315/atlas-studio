# 内容创作工作室

把简报送入选题、写作和配图流程。页面能看到每个节点、正文版本、失败原因和成本状态。配图中断后可从保存的进度继续。

[查看实机操作视频 · 26.8 秒](docs/media/walkthrough.mp4)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![内容创作工作室的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。使用能读取此私有仓库的 GitHub 账号。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-studio.git
cd atlas-studio
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8617/health
```

打开 [本机工作台](http://127.0.0.1:8617/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

在工作室提交业务简报与配图数。在运行明细检查节点耗时、调用回执和待核对项。只有明确选中的素材才交给 P08，发布前仍需审核。

[业务模型配置](docs/TEXT_MODEL.md)

## 复现视频中的案例

在另一份全新克隆的仓库目录里运行下面的命令。若本机已运行当前项目，先停止前一实例或在首次启动时加上 `--port 新端口`。样本只写入全新的本机验收库，不能导入已经创建管理员的实例。

```bash
./scripts/atlas.sh up --offline
./scripts/atlas.sh seed --prompt
./scripts/atlas.sh status
```

用 `admin-a` 和刚设置的样本口令登录。B 店账号为 `admin-b`，两店数据彼此隔离。录制使用合成数据和显式离线的模型配置。

1. 在离线模式下新建稿件，输入「为第一次出行的客户写一篇远行服务包使用指南」，选择温暖语气和 2 张配图。
2. 展开「生成选项」，勾选「模拟配图失败」并开始创作。观察已保存的文稿和失败节点。
3. 点击「恢复创作」，核对版本和正文保持不变，确认生成两张配图。打开「运行明细」查看节点记录，再回到预览放大首图。

演示使用内置离线引擎和故障演练功能。每次录制只新增本次稿件，不送审、不调用付费服务。

[打开或下载 MP4](docs/media/walkthrough.mp4) · [重跑浏览器场景](e2e/README.md)

![内容创作工作室的案例结果](docs/media/result.png)

## 技术栈与调用链

| 层次 | 实现 |
|---|---|
| 浏览器 | React 19、TypeScript、Vite、Node.js 22 构建，依赖见 [package-lock.json](web/package-lock.json) |
| 应用 | Python 3.12、FastAPI、SQLAlchemy、psycopg、httpx、Argon2，会话与页面同源 |
| 数据 | PostgreSQL 17、pgvector，独立数据库与文件卷。SQLite 用于隔离回归 |
| 专项依赖 | LangGraph、PostgreSQL Checkpointer、SSE、Pillow、中文字体 |
| 模型 | Ollama CLI 默认使用 `qwen2.5:3b`，也支持兼容 Chat Completions 的 AppKey |
| 发布 | Docker 多阶段构建、非 root 运行、Compose 健康检查、GitHub Actions |

```mermaid
flowchart LR
    A["选题与文章版本"] --> B["配图并发、检查点与恢复"] --> C["预览、节点用量和素材送审"]
    B --> D["本店业务记录与审计"]
```

文字默认跟随部署的 CLI，也可接 AppKey 或模型网关。图片默认使用本地排版绘图。远程图片生成必须另行配置 STUDIO_IMAGE_MODE 和图片服务凭据。

模型参数存放在本机 `runtime.env`。使用 AppKey 时，先执行 `./scripts/atlas.sh init --mode appkey --model 模型名`，通过安全编辑器设置 `ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`，再执行 `./scripts/atlas.sh up`。已有实例直接编辑原配置。禁止提交密钥。详见[模型接入和失败语义](docs/MODELS.md)。

## 执行脚本

| 命令 | 作用 |
|---|---|
| `./scripts/atlas.sh config` | 校验配置，不输出完整密钥 |
| `./scripts/atlas.sh test` | 构建页面并在隔离容器中运行后端测试 |
| `./scripts/atlas.sh logs app` | 查看近期应用日志 |
| `./scripts/atlas.sh backup` | 短暂停止业务，备份数据库和文件卷 |
| `./scripts/atlas.sh restore 备份目录 restore-check` | 在新项目和空卷里恢复，不覆盖原实例 |
| `./scripts/atlas.sh down` | 停止本仓容器，保留数据卷 |

直接开发可先安装[系统依赖](docs/OPERATIONS.md)，再运行以下命令。前端构建结果由 FastAPI 托管。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
(cd web && npm ci && npm run build)
```

## 交付范围

模型超时后已有请求可能仍在远端执行，应核对回执后再恢复。外置检查点需要与业务数据库一起备份。录制未向外部图片服务发起付费调用。

- [产品目标与权限](docs/PRODUCT.md) · [分项验收设计](docs/DELIVERY.md) · [前端版本说明](web/docs/features/README.md)
- [后端版本与建库](versions/f-261228-atlas-studio/update.md) · [OpenAPI 文件](docs/openapi.json) · [运维手册](docs/OPERATIONS.md)
- 可选关联仓库　[模型治理网关](https://github.com/along315/atlas-gateway) · [多模态素材库](https://github.com/along315/atlas-assets)
- 实现参考　[langgraph](https://github.com/langchain-ai/langgraph)。具体采用范围和取舍见[工程说明](docs/ENGINEERING.md)。
