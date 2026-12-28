# HTTP 接口索引

以下列表从应用路由生成。参数、请求结构和响应类型请导入 [OpenAPI 文档](openapi.json)。接口按会话授权，未登录返回 401，无操作权限时返回 403。浏览器修改请求须来自允许的来源，凭据不要放入 URL。

| 方法 | 路径 | 处理说明 |
|---|---|---|
| GET | `/health` | 无参数，检查数据库连通性后返回状态字典，数据库异常使探针失败 |
| POST | `/api/auth/login` | 校验 Login、Request 来源和 Session，给 Response 设置 Cookie，返回身份字典，失败抛 401 或 429 |
| POST | `/api/auth/logout` | 从 Request 读取令牌，在 Session 和 Response 同时撤销，返回状态字典，数据库异常回滚 |
| GET | `/api/auth/me` | 返回 Actor 身份字典，身份缺失由依赖抛 401 |
| GET | `/api/audit` | 按 Actor 店铺从 Session 分页读取审计，整数 limit 和 offset 限制范围，可选追踪串筛选；返回字典，越权或参数无效抛 HTTPException |
| GET | `/ready` | 接收 Request，仅返回包含 ready 布尔值的 JSONResponse，未就绪为 503，无预期异常 |
| GET | `/api/admin/readiness` | 按 Request 与已认证管理员 me（Actor）实时核验本店，返回字典，未登录或越权由依赖抛 HTTPException |
| GET | `/api/studio/health` | 检查业务库、检查点、消费者和配置；request 为 Request，me 为 Actor，返回状态 dict，探测失败报告未就绪 |
| POST | `/api/articles` | 提交创作；request 为 Request，body 为 Brief，wait 为同步等待 bool，me 为 Actor，返回文章 dict，重复冲突、超额或超时抛 HTTPException |
| GET | `/api/articles` | 分页查看本店稿件；limit、offset 为页长和偏移 int，me 为 Actor，session 为 Session，返回 dict，数据库异常向上传递 |
| GET | `/api/articles/{key}` | 查看创作结果；key 为文章 str，me 为 Actor，返回 dict，不存在或跨店抛 404 |
| POST | `/api/articles/{key}/resume` | 恢复失败任务；key 为文章 str，body 为 Recovery，wait 为等待 bool，me 为 Actor，返回 dict，无权、冲突或超时抛 HTTPException |
| POST | `/api/articles/{key}/rewrite` | 要求改写；key 为文章 str，body 为 Rewrite，wait 为等待 bool，me 为 Actor，返回 dict，无权、冲突或超时抛 HTTPException |
| POST | `/api/articles/{key}/rollback` | 回滚到指定版本节点 |
| GET | `/api/articles/{key}/images/{image_id}` | 预览本店配图；key、image_id 为文章和图 str，me 为 Actor，session 为 Session，返回 PNG Response，越权抛 404 |
| GET | `/api/articles/{key}/history` | 回看事件和版本；key 为文章 str，me 为 Actor，session 为 Session，返回 dict，越权抛 404 |
| GET | `/api/articles/{key}/metrics` | 按版本和节点统计真实调用 |
| GET | `/api/articles/{key}/events` | 按游标续读；request 为 Request，key 为文章 str，after、last_event_id 为序号 int，me 为 Actor，返回 StreamingResponse，无权抛 404 |
| POST | `/api/articles/{key}/adopt` | 确认选图；key 为文章 str，body 为 Selection，me 为 Actor，返回最新快照 dict，越权、冲突或上游失败抛 HTTPException |
| POST | `/api/articles/{key}/calls/{call_id}/settle` | 管理员按凭证核账；key、call_id 为文章及调用 str，body 为 Settlement，me 为 Actor，返回快照 dict，无权或重复确认抛 HTTPException |
