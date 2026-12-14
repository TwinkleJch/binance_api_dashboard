# Binance Web

币安 U 本位全仓联合保证金实时看板和价格试算页面，配套本地 Python 服务运行。看板要求账户启用联合保证金模式，所有非零持仓均为全仓。逐仓和单资产全仓模式不在当前试算范围内。

## 启动

在 Windows 上双击 start_dashboard.bat。服务启动后，在浏览器打开 http://127.0.0.1:8765/live。关闭服务时在控制台按 Ctrl+C。

也可以在此目录打开终端并运行 python binance_um_live.py。

同时运行本机网关时，实时看板、价格试算、委托、成交明细和成交复盘都使用 `127.0.0.1:8766` 的数据。实时页跟随持仓标记价，委托与成交随用户事件更新。成交明细分页查询。成交复盘按合约查看每个订单的成交均价、数量和末笔成交时刻，并以逐笔成交回推净持仓。标记重叠时会错开显示。图上可点击标记，也可用「查看成交」逐笔定位。悬浮净持仓副图可查看对应的北京时间和净持仓。详见 [网关接口说明](../binance-gateway/README.md)、[Agent 调用手册](../binance-gateway/AGENT_API.md) 和 [本机连接与维护](docs/binance-local-connectivity.md)。

## 风险设置与试算

连接本机网关时，右上角「风险设置」中的起始缓冲和入金线写入 `binance-gateway/data/risk-settings.json`，以两位小数显示，由实时看板、试算和 Agent 共用。网关首次保存时可迁移原浏览器里已有的设置。直接打开离线快照时，设置保存在当前浏览器。留空可关闭对应进度或提示。试算页会显示折算价和风险档位的有效状态。选择已有持仓，先输入加仓成交价，再输入数量，页面会沿该仓位方向保存一笔模拟成交，重算综合成本、盈亏、维持保证金和剩余缓冲。提交时，试算标记价设为这笔加仓成交价，之后可继续用滑块调价。支持连续加仓和多个合约同时试算，每笔记录都可以单独编辑或删除，手续费和资金费按 0 计。提交后焦点回到加仓成交价输入框，便于连续输入。NVDA 和 BTC 价格最多显示两位小数。点击「清除全部模拟加仓」可撤销全部模拟仓位，载入新快照后会开始新的试算。网页滑块使用载入的基准即时计算，Agent 通过网关试算接口采用该次调用的基准。可以在浏览器直接打开 `binance-um-scenario.html`，用「载入快照」导入 [模拟快照](examples/scenario-demo.json) 离线体验。

## API 凭据

服务从 Windows 凭据管理器读取 Binance API 凭据。可运行 python binance_positions.py --configure 保存凭据，这一步需要安装 pywin32。

也可以在启动服务前设置环境变量 BINANCE_API_KEY 和 BINANCE_API_SECRET。服务只监听本机地址 127.0.0.1，默认端口为 8765。

## 目录内容

- binance-um-scenario.html 是看板和试算页面。
- `risk-format.js` 供实时看板和试算页共用。比率四舍五入到 100.00% 时，按剩余缓冲区分未触线、刚好触线和已越线。离线使用时，请将这个脚本与 HTML 文件放在同一目录。
- binance_um_live.py 是本地 Web 服务。
- binance_positions.py、binance_um_snapshot.py 和 binance_um_positions.py 是账户数据与快照模块及命令入口。
- binance-um-icon.png 是页面图标。
- docs/ 保存项目说明和市场资料。
- data/ 保存市场数据文件。

页面和服务依赖 Python 标准库。Windows 凭据管理器存取功能额外依赖 pywin32。
