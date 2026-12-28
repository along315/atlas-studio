# 文字与配图来源

新建稿件默认通过 Ollama CLI 调用 `qwen2.5:3b` 生成选题、标题和正文。配图默认由本地绘图程序 `atlas-landscape-v1` 根据简报、正文和图序绘制旅行插画。它不读取原始照片，也不调用图像生成服务。只选择 AppKey 文字模式不会向图片供应商发送数据。

![本地 CLI 生成的行李整理短稿及本地插画](media/local-cli.png)

[查看移动端创作设置](media/local-cli-mobile.png)

## 独立启动

首次部署按[单仓运行说明](QUICKSTART.md)选择一种方式。已有部署可在权限为 600 的 `runtime.env` 中更新参数，执行 `./scripts/atlas.sh config` 和 `./scripts/atlas.sh up` 重新加载。模型和密钥仅由服务端读取。

| 需求 | 配置 | 实际调用 |
| --- | --- | --- |
| 默认文字推理和本地配图 | 不设置 `STUDIO_MODEL_MODE`、`STUDIO_IMAGE_MODE`。默认 `ATLAS_LLM_MODE=cli`，`ATLAS_LLM_MODEL=qwen2.5:3b` | 选题和写作各发起一次 CLI 请求，图片由本地程序绘制。若自行指定 `OLLAMA_HOST`，请先确认该服务可接收简报数据 |
| 使用兼容的文字接口 | 保持 `STUDIO_MODEL_MODE` 未设置。指定 `ATLAS_LLM_MODE=appkey`、`ATLAS_LLM_BASE_URL`（获准的 HTTPS 路径，含 `/v1`）、`ATLAS_LLM_MODEL`，并从密钥管理工具注入 `ATLAS_LLM_APPKEY` | 发送创作所需的简报、商品编码、语气、选题、改写意见与上一稿等文字。返回来源和实际模型标识须符合部署配置。可能产生费用 |
| 离线模板和本地配图 | 指定 `ATLAS_LLM_MODE=offline`、`STUDIO_IMAGE_MODE=offline`，不覆盖文字模式 | 模板选题、规则写作和本地插画。只有此组合支持「模拟配图失败」 |
| 单独启用图像供应商 | 指定 `STUDIO_IMAGE_MODE=openai`，独立配置 `STUDIO_IMAGE_BASE_URL`、`STUDIO_IMAGE_MODEL` 和 `STUDIO_IMAGE_API_KEY` | 每个图位单独请求兼容的图像接口，接收并校验 Base64 图像。文字模式仍由文字配置控制 |

`STUDIO_MODEL_MODE` 优先于共享文字配置。显式选择 `cli` 或 `appkey` 时，须保持与 `ATLAS_LLM_MODE` 一致。共享模式对选题和写作使用同一部署模型，页面显示「按部署模型」。独立的 `gateway` 与 `openai` 适配器可配置不同模型档位，详见[工程说明](ENGINEERING.md#配置与账务)。

## 核对一次真实生成

1. 「服务状态」可查看当前文字和图片来源、任务消费者和检查点。探针不生成稿件。合成种子固定采用离线模板与本地插画，已有稿件继续使用入队时的模式。
2. 点击「新建稿件」，填写合成简报“为第一次出行的旅客写两段中文行李整理建议，分别说明如何收纳证件和衣物。”选择两张配图并提交。等待选题、写作、配图依次完成。
3. 打开「简报与选题」核对该稿件自身的文字与配图来源。「运行明细」应分别列出两个文字节点及两个配图图位，可核对模型、调用状态、耗时和用量。缺失的 Token 数据显示为未报告。待核账金额不能当作零费用。
4. 共享文字单次调用预算为 CLI 120 秒、AppKey 60 秒，可通过 `STUDIO_TEXT_TIMEOUT_SECONDS` 设置 1 至 300 秒。超时或结构错误将保留已完成阶段，不会用模板补造成功结果。失败调用费用未知时，先核实供应商账单，再由管理员登记凭证并恢复。

## 实际样稿与恢复记录

独立验证使用新建 SQLite 业务库和文件检查点，完成合成初始化、管理员登录、异步提交、同请求编号重放和进程重启后的浏览器读取。未设置文字或图片模式时，选题和写作实际调用本机 `qwen2.5:3b`，耗时分别为 14.485 秒和 26.058 秒。两次输入与输出分别为 195 / 20 和 240 / 71 Token。上方截图展示首次生成的 79 字符正文和其中一张本地插画。该稿只有一段，未完全满足简报的分段要求。

针对这个问题，CLI 写作现在对“写两段”“改为 3 个段落”等明确的 1 至 9 段要求分别生成字段，校验段数、空段和敏感内容，再按顺序拼接。不明确的自然语言仍交给模型处理。系统不会通过截断句子或补写缺失段落来通过校验。

第二份同简报稿件的首次写作因结构不符失败。在新进程恢复后，选题只调用过一次，稿件保持 V1，写作耗时 22.293 秒，输入 273、输出 94 Token，得到两个独立段落，共 105 个字符。两张 1080 × 720 PNG 均通过解码，历史保留 17 条事件及失败尝试。模型给出的证件与现金存放建议仍需编辑复核，样稿未送审。本次没有调用云端模型，观测耗时不能外推至其他部署。

![同一版本中的失败写作、恢复及两张本地配图调用明细](media/local-cli-recovery.png)

自动回归使用 `python -m pytest -q tests/test_domain_adapters.py tests/test_acceptance.py`。在已有模型的隔离环境，可将 `P07_TEST_LOCAL_CLI=1` 和 `P07_TEST_OLLAMA_HOST` 设置为已确认的 HTTP 回环服务后，运行 `python -m pytest -q -s tests/test_domain_adapters.py::test_local_cli_when_enabled` 复核单图任务。
