# f-261228-atlas-studio · 内容创作工作室

把简报送入选题、写作和配图流程。页面能看到每个节点、正文版本、失败原因和成本状态。配图中断后可从保存的进度继续。

## 首次部署

使用 [Compose 脚本](../../docs/QUICKSTART.md) 时空库可自动建表。需要分离建表权限的正式环境可先由数据库管理员准备独立 PostgreSQL 17、vector 扩展和应用角色。再由目标表所有者在空库执行下列 SQL 文件。命令通过本机 libpq 的 PGHOST、PGDATABASE、PGUSER 和受限凭据文件选择目标。

```bash
psql -X -v ON_ERROR_STOP=1 -f versions/f-261228-atlas-studio/ddl.sql
python -m app.schema_check
```

运行检查前将 `DATABASE_URL` 设置为同一数据库的 SQLAlchemy 连接地址。核对成功后设置 `ATLAS_BOOTSTRAP_SCHEMA=0`。SQL 文件与自动建表二选一。脚本以事务执行，遇到已存在的表会停止，不能用于覆盖旧库。应用首次启动时第三方组件可另行维护自身的检查点结构。

## 业务初始化与升级

正式新稿显式登记商品。正文生成可记录首个有效输出，支持纯文字、真实图片提供方和按节点回退。配图失败与费用未确认分开处理。离线样例含演练插图。正式图像生成、计费核账和外部检查点存储需要单独配置并验证。

从 `2cee2a62d1` 更新时，先在隔离副本执行 `./scripts/verify-release.sh upgrade`。具体见[数据迁移与回退](../../docs/UPGRADE.md)。更新后需重新登录。首次运行自己的商品请按 [README](../../README.md) 操作，合成样本只允许独立演练空库。

[接口结构](../../docs/API.md) · [业务复核](../../docs/BUSINESS_REVIEW.md) · [页面复核](../../docs/FRONTEND_REVIEW.md) · [实测与限制](../../docs/VERIFICATION.md)
