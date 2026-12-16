# 本地配置与测试

- 新增 API Key、Secret、Token 或邮箱授权码时，将实际值以明文写入项目根目录的 `.env`，每行一项。通过 `binance-gateway/dashboard_config.py` 读取，并同步更新 `.env.example` 的空值字段和相关使用说明。
- 网关测试放在 `tmp/gateway/`，看板测试放在 `tmp/web/`。临时验证文件也放在根目录 `tmp/` 下。
- 保持 `.env` 和 `/tmp/` 的 Git 忽略规则。提交前检查暂存内容，确保真实凭据、测试脚本和本机运行数据留在本地。
