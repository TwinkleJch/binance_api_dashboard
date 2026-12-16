# 币安持仓查询

在 `binance-web/` 目录运行 `python .\binance_positions.py` 即可查看当前持仓。默认查询 U 本位合约、币本位合约、现货和现货全仓杠杆。合约表列出每笔非零仓位的方向、数量、杠杆、标记价、未实现盈亏和参考强平价。工具直接调用 Binance.com 的只读 REST 接口。

## 常用命令

| 用途 | 命令 |
|---|---|
| 查看默认四类账户 | `python .\binance_positions.py` |
| 只看 U 本位合约 | `python .\binance_um_positions.py`（等同于 `python .\binance_positions.py --account um`） |
| 获取 U 本位合约的 JSON | `python .\binance_um_positions.py --json` |
| 获取 U 本位和币本位合约的 JSON | `python .\binance_positions.py --account um cm --json` |
| 查现货资产和全仓杠杆借款 | `python .\binance_positions.py --account spot margin` |
| 查统一账户的 `uniMMR` 与合约持仓 | `python .\binance_positions.py --account portfolio` |

U 本位联合保证金模式下，账户比率为 `totalMaintMargin ÷ totalMarginBalance × 100%`，两项金额均按美元折算。表中的单笔盈亏保留各自的保证金币种。币本位仓位数量以合约张数表示。币安返回强平价 `0` 时，表格显示 `—`，JSON 保留原值。双向持仓会分别列出多、空两行。[币安账户接口](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/account#account-information-v3) · [保证金算法笔记](./binance-cross-margin-notes.md)

## 在 Python 中调用

```python
from binance_positions import get_holdings

snapshot = get_holdings('um')
positions = snapshot['accounts']['um']['positions']
if positions is not None:
    for p in positions:
        print(p['symbol'], p['positionAmt'], p['unRealizedProfit'])
if snapshot['errors']:
    print(snapshot['errors'])
```

`asOf` 是查询结束时的北京时间。各接口依次取数，行情可能在两次响应之间变化。`accounts` 按账户返回数据，`errors` 按具体查询项返回错误码。成功查询到空仓时 `positions` 为 `[]`，持仓接口查询失败时为 `null`。命令退出码 `0` 表示所选查询全部成功，`1` 表示至少一项读取失败，`2` 表示参数或凭据配置有误。`--json` 向标准输出写入 UTF-8 JSON，凭据配置错误写入标准错误。

## 密钥配置

工具依次读取进程环境变量、项目根目录的 `.env` 和 Windows 凭据管理器。可将 [配置模板](../../.env.example) 复制到项目根目录并命名为 `.env`，以 UTF-8 明文填写 `BINANCE_API_KEY` 和 `BINANCE_API_SECRET`。两项必须来自同一来源。

使用 Windows 凭据管理器时，凭据名称为 `BinanceHoldings/ReadOnly`。用 `python .\binance_positions.py --configure` 在终端依次输入 HMAC API Key 和 API Secret。Windows 凭据功能使用 `pywin32`，新环境可运行 `python -m pip install pywin32`。

也可以在启动进程时同时提供 `BINANCE_API_KEY` 和 `BINANCE_API_SECRET`。环境变量优先于本地凭据，适用于 Windows、Linux 和 macOS。使用环境变量时，查询功能仅依赖 Python 标准库。

## 可参考的 GitHub 项目

| 项目 | 与持仓分析相关的用途 |
|---|---|
| 币安官方 Python SDK | U 本位、币本位、现货杠杆与统一账户有各自的模块。官方示例直接演示读取 U 本位持仓和账户总额。[项目](https://github.com/binance/binance-connector-python) · [持仓示例](https://github.com/binance/binance-connector-python/blob/master/clients/derivatives_trading_usds_futures/examples/rest_api/Trade/position_information_v3.py) · [账户示例](https://github.com/binance/binance-connector-python/blob/master/clients/derivatives_trading_usds_futures/examples/rest_api/Account/account_information_v3.py) |
| python-binance | 社区 Python 客户端，提供 `futures_position_information()`、`futures_coin_position_information()` 和 `get_account()`。[项目](https://github.com/sammchardy/python-binance) |
| CCXT | 多交易所接口。用 `fetch_positions()` 和 `fetch_balance()` 可以给币安与其他交易所复用查询逻辑。[项目](https://github.com/ccxt/ccxt) |
| Binance Public Data | 币安官方历史行情，现货及合约的 K 线和成交记录按日、月归档，适合回测持仓在历史行情下的表现。[项目](https://github.com/binance/binance-public-data) |

币安旧版 Python 合约连接器的 README 已标注弃用并指向模块化 SDK。[旧仓库迁移说明](https://github.com/binance/binance-futures-connector-python)
