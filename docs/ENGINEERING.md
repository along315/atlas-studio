# 内容创作工作室后端工程说明

> 文中测试数量是各模块开发时的阶段记录。整仓构建、浏览器场景和补充专项测试见[版本验收记录](VERIFICATION.md)。

这套独立复现把运营简报变成有版本的图文。写作完成后可回退改稿，失败后只补未完成的图，运营明确选用才送素材库待审。P07-01 至 P07-05 和第 7 页的对应关系来自验收清单。并发上限、租约长度、价格状态和插画风格均为复现设计。

## 启动与最短复现

使用 Python 3.12。先按仓库部署文档准备独立数据库和账号。下列命令适用于空白的本地隔离目录。预先设置仅用于本次合成演示的 `ATLAS_SEED_PASSWORD`，长度至少 12 位。禁止在已有正式账号库上加载样本。生产使用 HTTPS 和安全 Cookie。

```bash
python -m pip install -r requirements-dev.txt
export STUDIO_MODEL_MODE=offline STUDIO_IMAGE_MODE=offline
export ATLAS_SECURE_COOKIE=0
python -m app.bootstrap --seed
python -m uvicorn app.main:app --host 127.0.0.1 --port 8617
```

登录 `operator-a`，从创作台提交三图简报并打开离线失败演练。完成前两张、最后一张失败后重启当前应用。再次登录，恢复同一篇稿件。选题和写作各保留一次，图一和图二的 ID 不变，图三多一条成功请求。要求“按准备、查找、核对三个动作重写”，检查旧稿仍在，第二版仅新增一次写作和三次配图。选择第二版其中一张，确认送审。未配置 P08 时应提示服务不可用，正文和图片仍保留。

也可在已登录的同源会话中按下表复现。接口以 `/api` 开头。请求不接受店号、身份、凭据或回调地址，读权限为本店 admin、operator、reviewer，写权限为 admin、operator。核账仅限 admin。

| 方法与路径 | 输入及响应 |
| --- | --- |
| POST /articles | 例 `{"brief":"第一次出行如何整理行李","request_id":"travel-001","product_id":"TRAVEL-01","tone":"实用","complexity":"auto","image_count":3,"simulate_failure":true}`。异步返回已排队文章，加 `?wait=true` 复用同一结果，最长等待 240 秒，超时后任务继续 |
| GET /articles 与 /articles/{id} | 列表支持 limit 1–100 与 offset。快照含当前图文、版本、状态、逐次指标与累计金额 |
| GET /articles/{id}/events | 标准 SSE，默认消息。以 `Last-Event-ID` 和 `after` 较大者为排他游标，只追赶当前执行轮次。结束事件附当前文章。历史轮次从 history 查看 |
| GET /articles/{id}/history | 返回所有已落库事件和完成写作的各版正文、标题、改写要求 |
| GET /articles/{id}/images/{image_id} | 本店 PNG 预览，禁止缓存，无外链或公共对象地址 |
| POST /articles/{id}/resume | `{"version":1}`。仅失败态，复用当前版本。支持 wait |
| POST /articles/{id}/rewrite | `{"version":1,"instruction":"简短些，改成清单"}`。要求已存在正文，沿用选题，新版本重走写作和配图。支持 wait |
| POST /articles/{id}/adopt | `{"version":2,"image_ids":["实际选中的图片编号"]}`。仅完成态，版本冲突 409，P08 不可用 503 |
| POST /articles/{id}/calls/{request_id}/settle | `{"version":1,"cost_cents":4,"reference":"synthetic-receipt-01"}`。只能核账非运行中的待核对或预估项目，金额单位为美元分。核实上游未交付可用结果后再人工恢复 |
| GET /studio/health | 返回 ready、实际文字和图片配置、检查点类型、每进程图片并行上限与熔断状态。探测业务表、检查点读及消费者。就绪探针不购买模型调用，不能证明供应商当前可用 |

## 调用路径与存储

```mermaid
sequenceDiagram
    participant O as 运营
    participant A as 文章接口
    participant D as 业务库
    participant G as LangGraph 消费者
    participant C as 检查点库
    participant M as 文字或图片适配器
    participant P as P08
    O->>A: 创建并指定请求编号
    A->>D: 限流、幂等检查、入队、审计
    A-->>O: 文章编号
    G->>D: 条件领取、续租
    G->>C: 读取本店本版本线程
    loop 选题、写作、缺失图位
        G->>D: 复核租约并登记请求
        G->>M: 在线程中同步调用
        M-->>G: 产物及回执或受控失败
        G->>D: 同事务保存回执与产物
        G->>C: 同步持久化子图状态
    end
    O->>A: 按游标订阅
    A->>D: 读取已提交事件和终态
    A-->>O: 正文分片及结果
    O->>A: 明确确认所选图位
    A->>P: 按稳定来源逐张导入
    P-->>A: 待审素材编号
    A->>D: 逐张保存回执和审计
```

| 数据表或结构 | 不变量 |
| --- | --- |
| studio_articles | 店铺与请求号唯一。同号异参或换人重放冲突。版本用于改写，cycle 用于同版恢复，随机租约防止旧处理者回写 |
| studio_drafts | 店铺、文章、版本联合主键。写作结果和正文版本在同一事务落库 |
| studio_illustrations | 店铺、文章、版本、图序唯一。PNG 二进制按需读取，不随列表拉取。保存首次确认的维护人、送审租约和素材编号 |
| studio_calls | 一次请求一行。节点、版本、图序、模型、单独请求号、尝试序号、用量、耗时、计价口径、费用和错误可回查 |
| studio_events | 自增序号用于续传。每篇文章内的写入先取得文章行的执行权，避免并发图位乱序提交导致遗漏 |
| studio_budget | 每店一行固定分钟窗口，在入队事务内原子扣减。并发重放不会额外消耗额度 |
| LangGraph 检查点 | 顶层线程名由店、文章 UUID 和版本组成，子图有各自命名空间。检查点只存可序列化进度、标题、正文和图序，不放图像二进制和密钥 |

`studio_flow.Pipeline.run` 将三个已编译的子图挂在父图，使用 `astream_events(version="v2", durability="sync")` 读取写作完成事件。先验证完整结构和敏感字段，再以 48 字符为一片投影至 SSE，避免展示半截敏感文本。这里衡量的是首个可展示的正文片段，不代表模型逐 Token 传输。事件与客户端连接解耦，浏览器断线不会取消任务。检查点和业务库不能共同提交，恢复时额外检查正文、图位与未决调用。检查点缺失时可按业务快照重建执行起点。两者均丢失时无法保证历史恢复，需从一致性备份恢复。

`studio_flow.claim` 对待处理或到期的任务做条件更新，领取后重新核对账号启用状态及角色。每次副作用均按店、文章、版本、状态、租约和有效期校验。租期 90 秒，长调用每 30 秒续租。关停先停接单并等待至多 10 秒，剩余任务取消后重新排队。系统崩溃只允许回收过期租约。若外部调用已发起但响应未持久化，先保留未决请求，禁止自动再次购买。

`studio_flow.MetricsContext` 为每次尝试先写请求记录，再用 `asyncio.to_thread` 运行同步接口。图位在进程内共享信号量，使用 gather 等待所有图位收敛。明确的限流、连接未建立、连接池超时最多按 1、2、4 秒重试。读取超时、不确定的服务器错误、非法结构或不可恢复参数错误均无自动重试。按店和供应通道连续四次失败后熔断 30 秒，半开只放行一次探测。熔断状态和并发槽为进程内资源，多副本的总上限需结合副本数配置。

`domain.reserve_selection` 先核验整个选图集合，再预占 120 秒。网络阶段释放数据库连接，P08 的 `source=P07`，`external_id={文章编号}:v{版本}:p{图序}`，同步传递商品、作者、确认人、标题、正文、检索文本与 PNG。若第一张已送达、第二张回执丢失，第一张编号保留，重放第二张沿用同一来源。送审过程中拒绝并发改写。后台不调用 P08 批准接口，批准前 P06 不可见的验证需要运行跨仓场景。

## 配置与账务

| 配置 | 约定 |
| --- | --- |
| DATABASE_URL | 业务库使用共享 SQLAlchemy 配置。生产配置必须显式使用 PostgreSQL，SQLite 仅用于隔离开发和测试 |
| STUDIO_CHECKPOINT_URL | 独立检查点连接，可省略。默认 PostgreSQL 复用同库，SQLite 使用业务文件旁的 `.studio-checkpoints` 文件。拒绝内存检查点。启动调用 saver.setup，PostgreSQL 以建议锁串行化迁移。备份和还原要同时涵盖两种存储 |
| STUDIO_WORKERS、STUDIO_PARALLELISM、STUDIO_RPM | 进程消费者默认 2 个，允许 1–8。全进程图片并行默认 3，允许 1–6。每店每分钟默认 30 次入队 |
| STUDIO_MODEL_MODE | 支持 offline、gateway、openai、cli、appkey。未指定时继承 ATLAS_LLM_MODE，两者都未指定时使用 cli。已入队文章冻结模式，不因故障自动降级。详见[文字与配图来源](TEXT_MODEL.md) |
| STUDIO_LITE_MODEL、STUDIO_PRO_MODEL | 选题默认轻量，复杂写作用高档。auto 在简报和编辑意见合计超过 80 字或简报含对比、多语言、深度、长文时选高档。gateway 通过本店 atlas-gateway 调用，默认 atlas-lite 与 atlas-pro |
| ATLAS_LLM_MODE、ATLAS_LLM_MODEL | cli 或 appkey 使用共享 app.llm.complete，校验实际来源和模型。共用单模型时记录实际模型，不能视作两档模型都已加载。未安装共用模块报告未就绪。STUDIO_TEXT_TIMEOUT_SECONDS 可设 1–300 秒，默认 CLI 120 秒、AppKey 60 秒，包含并发队列等待 |
| OPENAI_BASE_URL、OPENAI_API_KEY、OPENAI_MODEL | openai 文字直连，地址含版本前缀。两档未单独配置时使用 OPENAI_MODEL。只能使用 HTTPS 或明确的 HTTP 回环地址 |
| STUDIO_IMAGE_MODE | 默认 offline，按正文、简报和图序生成确定性旅行插画。openai 使用 STUDIO_IMAGE_BASE_URL、STUDIO_IMAGE_API_KEY、STUDIO_IMAGE_MODEL，必须返回 b64_json。拒绝任意远程图片 URL，限制响应字节和像素，剥离元数据并重新编码 |
| ATLAS_PEERS_JSON | P05 与 P08 凭据按目标和店铺绑定。未配 P08 时不能送审。仅允许平台注入凭据，禁止写入文档或日志 |
| STUDIO_PRICING_VERSION | 直连供应商的报价口径标识，未设置时为 provider-receipt。明确回传的定价版本优先。没有凭证时禁止据模型名猜测费用 |

`cost_cents` 是各版本已记录金额之和，币种 USD。其中分列 confirmed 已核实、estimated 网关合成计价、free 明确未计费、offline 本地演练。pending 不计入金额，单列 `pending_costs`。存在未决或预估金额时，合计不能当作云端账单。缺少用量回执时 `usage_known=false`，数值字段的 0 仅为兼容旧界面的缺失标记。P05 明示离线且响应符合其沟通提纲格式时，工作室按本地规则扩写，计为 offline。其余格式错误直接失败。普通日志只包含请求号、调用号、版本、节点、图序、耗时、状态和错误类型。排错先定位 article.request_id，再用 metrics[].request_id 和 provider_id 核账。

## 参考实现与取舍

查阅了 LangChain 官方 [LangGraph 异步 PostgreSQL 保存器源码](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/aio.py) 和 [MIT 许可](https://github.com/langchain-ai/langgraph/blob/main/LICENSE)。实现中 `from_conn_string` 管理自动提交连接和生命周期，`setup` 按迁移记录创建或升级结构，`aget_tuple` 按线程读取快照。项目直接使用其公开 API，未复制上游实现。结合[子图说明](https://docs.langchain.com/oss/python/langgraph/use-subgraphs)、[持久化说明](https://docs.langchain.com/oss/python/langgraph/persistence)及[流事件说明](https://docs.langchain.com/oss/python/langgraph/streaming)，采用共享状态和版本独立线程。代价是检查点与业务表都要持久化，收益是可以逐图核账、重放和授权，不依赖模型重复生成相同内容。

直连适配器依据官方 [Chat Completions](https://developers.openai.com/api/reference/resources/chat) 和 [Images](https://developers.openai.com/api/reference/resources/images) 请求与响应约定，测试通过 HTTPX MockTransport 截取实际序列化请求。没有购买或调用云端服务。

## 验收证据与边界

| 编号 | 关键入口与用例 | 本地证据及缺口 |
| --- | --- | --- |
| P07-01 | Pipeline.run、claim、test_process_restart_and_checkpoint_history、test_postgres_checkpoint_reopens | 两个独立 Python 进程通过 SQLite 文件检查点完成失败、重启、恢复。核对了子图命名空间和新增请求数。专用 PostgreSQL 库未配置，复连用例跳过 |
| P07-02 | stream、page、Job.text_events、test_stream_matches_sync_and_cursor | 同一输入对照正文、版本、图序、PNG 字节和 SSE 游标，终态与详情一致。服务端验证未代替浏览器断网实测 |
| P07-03 | MetricsContext.execute、parse_copy、decode_png | 测得图像线程重叠，真实等待 1、2、4 秒，覆盖 429、畸形结构、超时、无效图像、部分成功与费用不明 |
| P07-04 | route、receipt_for、settle、test_openai_wire_contract_and_png | 合成 HTTP 回执核对请求映射、用量和费用重算。本地 Qwen CLI 实跑既有成功也有超时，见下文。云端模型、真实价格和账单待验 |
| P07-05 | health、lifespan、reserve_selection、send_image | 已模拟关停、抢占、熔断、两店隔离、重复送审和接收后丢回执。独立验收另已验证 P08 待审、批准检索及 P02 回流待审。P06 对本次选图的召回和撤回待联测 |

独立测试工程师提供的跨进程验收中，`test_selected_image_requires_two_reviews` 和 `test_studio_checkpoint_survives_process_replacement` 均通过。前者对 P07、P08、P02 分别使用独立进程和真实 HTTP，核实选图重放只发一次、审核前查不到、批准后可以检索、回流后仍需知识审核。后者在失败态替换工作室进程，重用 SQLite 数据和检查点。跨仓工具及日志由联合验收环境维护，未包含在本独立仓的测试套件中。

执行测试前使用隔离环境，清除外部模型配置、独立检查点连接及真实服务凭据。默认测试数据库由公共夹具创建并清空，严禁把正式库用于测试。仅在已授权的独立 PostgreSQL 空库显式指定 `P07_TEST_CHECKPOINT_POSTGRES_URL` 才运行保存器复连测试，该项会创建检查点结构。

```bash
pytest -q tests/test_domain*.py
pytest -q tests/test_acceptance.py
pytest -q -s tests/test_domain_experiment.py
```

本次开发工作区执行 `pytest -q --tb=short` 得到 81 条通过、5 条跳过，耗时 75.30 秒。跳过项为专用 PostgreSQL 检查点复连和显式启用的本地 CLI 场景。随后以故意无效的检查点、模型与图片环境配置运行两条独立验收和回执中断核账用例，3 条均通过，确认公共测试夹具在应用启动前隔离配置。pytest-asyncio 报告尚未设置默认异步夹具事件循环作用域的弃用提示。

### 本地真实文本模型

已在隔离 CPU 服务上使用本地 qwen2.5:3b，经共享 app.llm.complete 和 Ollama CLI 完成一篇合成简报，图像通道明确为 offline。首次实跑选题输入 196、输出 8 Token，用时 15412 毫秒。写作输入 203、输出 115 Token，用时 59158 毫秒。保存 171 字正文和一张 PNG，插画用时 146 毫秒。上述 Token 来自 CLI 原生计数。观察到写作接近共享接口默认 60 秒，因此将工作室 CLI 默认单次预算调整为 120 秒。该次没有使用云端模型、付费服务或真实账号。

第二次以相同简报运行，选题 18666 毫秒，输入 196、输出 10 Token。写作在 120014 毫秒触发超时，未交付正文和图片，已保存选题。为避免本地模型在没有明确篇幅的普通简报上持续输出，现对 CLI 普通短稿提示 80–120 字并设置 384 Token 验收预算。明确长文、深度、多语言或指定字数的请求仍保留长稿预算。CLI 无原生硬截断，超额响应会被拒绝，不能保证消除超时。

第三次复测在选题阶段 120042 毫秒超时，未进入写作。单独读取本地模型元数据可用，无法据此确认生成服务的等待时间和吞吐。超时后不静默改用规则文案。

共享适配器更新后第四次复测通过，选题 21995 毫秒，输入 196、输出 12 Token，写作 16021 毫秒，输入 233、输出 43 Token，生成正文 42 字和一张离线图。42 字符合业务结构的 10–6000 字硬限制，未达到短稿提示的 80–120 字建议范围。共四次两次完成、两次超时，期间有预算和提示调整，不能据此估计生产成功率或断定超时已经消除。

本地复跑只允许预先部署的回环服务，须显式指定 P07_TEST_OLLAMA_HOST 和 P07_TEST_LOCAL_CLI。模型未预装时不要将失败解读为离线能力通过。下列端口仅为本次隔离实验示例。

```bash
P07_TEST_LOCAL_CLI=1 P07_TEST_OLLAMA_HOST=http://127.0.0.1:11544 pytest -q -s tests/test_domain_adapters.py::test_local_cli_when_enabled
```

### 离线实验记录

Linux x86_64 共享开发机，Python 3.12.16、LangGraph 1.3.6、SQLite 文件库、Pillow 13.0.0。相同“为首次出行者整理深度行李攻略”输入，四张 1080×720 图，两个消费者，每组预热一次后采三次。首段从提交开始到 ASGI 发出第一段已校验正文，非流式计至完整响应。配图计配图开始至最后一张保存。总时长计至客户端收到终态。测试核对四组标题、正文及所有 PNG 的组合摘要相同，12 个正式样本均完成。

| 输出与模型 | 首段原始样本 ms | 配图原始样本 ms | 终态原始样本 ms | 首段 / 配图 / 终态中位数 ms | 每篇高档文字调用 |
| --- | --- | --- | --- | --- | --- |
| SSE，三并发，路由 | 363.9、435.1、461.8 | 408.2、263.8、341.0 | 903.9、761.1、807.3 | 435.1 / 341.0 / 807.3 | 1 |
| 同步，三并发，路由 | 729.0、722.9、701.3 | 255.6、210.1、264.6 | 731.0、725.1、704.4 | 722.9 / 255.6 / 725.1 | 1 |
| SSE，串行，路由 | 371.2、647.8、401.9 | 505.4、427.8、585.4 | 1035.5、1105.6、1172.4 | 401.9 / 505.4 / 1105.6 | 1 |
| SSE，三并发，固定高档 | 544.6、428.9、400.8 | 330.2、482.5、347.4 | 904.5、964.8、855.6 | 428.9 / 347.4 / 904.5 | 2 |

复跑时 SSE、同步首段中位数分别为 499.4、900.0 毫秒，三并发和串行的图阶段中位数分别为 475.0、423.4 毫秒，第二轮并发耗时更长。两轮数字受磁盘、并发负载及轮询周期影响，样本不足以证明稳定改善。离线四组均无外部计费，高档调用次数变化不能推出节约金额。未验证历史首字、配图或成本降幅。若需线上对照，保持相同任务和质量约束，另记浏览器首次可见正文、供应商已核账费用、错误率及不同网络条件。

## 运维注意事项

- 初始业务表由共享 Base 注册，检查点表由保存器迁移。已存在不同结构的库需要单独设计增量迁移并验证回滚。生产请对检查点表设置最小权限，并在启动迁移前备份。
- 代理应关闭 SSE 缓冲并允许长连接。断线时按游标续读，先查看当前版本与轮次，禁止重建任务来补读事件。
- 本地算法仅生成通用旅行建议和合成插画，不提供商品权益、报价与医疗建议。与外部模型联用仍需人工核查事实、图片内容和可用授权。
- 检查点、历史稿、未采用图片和事件未设置自动删除策略。投产前应确定保留期限并演练一致性备份，不能清除仍需核账、复核或已产生素材引用的记录。
