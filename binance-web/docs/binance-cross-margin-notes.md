# 币安全仓保证金怎么算

核查日期为 2026-12-07（北京时间）。本文列出不同账户模式的公式作参考。当前看板和价格试算只接受启用联合保证金模式、非零持仓均为全仓的 U 本位账户。

| 交易页显示 | 系统比较什么 | 强平边界 |
|---|---|---|
| U 本位合约 · 单资产全仓 | 同一保证金币种的全仓维持保证金 ÷ 全仓保证金余额 | 比率升至 100% [合约强平规则][protocol] |
| U 本位合约 · 联合保证金（Multi-Assets Mode） | 各全仓仓位维持保证金的美元折合值 ÷ 全仓账户权益的美元折合值 | 比率升至 100% [联合保证金规则][multi] |
| 现货杠杆 · 全仓经典模式 | 按强平抵押率计入的资产价值 ÷ 借款本息 | 3 倍和 5 倍均为风险率降至 1.10 [现货杠杆规则][spot] |
| 统一账户（Portfolio Margin） | 统一账户调整后权益 ÷ 统一维持保证金，币安称为 `uniMMR` | 官方风险表列 `uniMMR ≤ 1.05` [统一账户规则][pm] |

## U 本位合约如何算一笔仓位

以 USDT 结算的线性合约、单资产全仓、单向持仓为例。设 `q` 为带符号的标的数量，多仓为正、空仓为负。`P` 为标记价格，`E` 为开仓均价，`W` 为 USDT 全仓钱包余额 `crossWalletBalance`。每笔仓位先算三项，再做账户汇总。[盈亏计算][pnl] · [强平公式][fliq]

| 项目 | 算式 |
|---|---|
| 仓位名义价值 | `N = abs(q) × P` |
| 未实现盈亏 | `U = q × (P − E)` |
| 维持保证金 | `M = N × r − c`，`r` 是该标的当前名义价值档位的维持保证金率，`c` 是同一档位的速算数 `cum` |
| 全仓保证金余额 | `B = W + ΣU`，加总同一 USDT 全仓下的所有未实现盈亏 |
| 账户保证金比率 | `ΣM ÷ B`，`B` 降至 `ΣM` 时触及强平边界 |

开仓时，按成交价估算的初始保证金为 `abs(q) × E ÷ 设定杠杆倍数`。例如开仓名义价值 20,000 USDT，选 10 倍约需 2,000 USDT，选 20 倍约需 1,000 USDT。如果实际持仓数量、钱包余额、风险档位及其他仓位都相同，两种设置算出的维持保证金和参考强平价相同。手续费、已结算的资金费和划转通过钱包余额影响后续计算。[合约计算器][calc] · [杠杆与保证金][lev] · [合约费用][fees]

**风险档位决定大仓位的计算结果。** 2026-12-07 查到的 BTCUSDT 永续公开首档上限为 300,000 USDT，`r = 0.40%`、`c = 0`。第二档上限为 800,000 USDT，`r = 0.50%`、`c = 300 USDT`。例如名义价值 350,000 USDT 时，维持保证金为 `350,000 × 0.50% − 300 = 1,450 USDT`。公开档位会调整，账户专属档位可由签名接口读取。[BTCUSDT 公开档位][btcbr] · [个人风险档位 API][brapi]

### 一笔仓位的参考强平价

固定其他标的的标记价格，令 `Q = abs(q)`，并令 `A = W + 其他全仓仓位未实现盈亏 − 其他全仓仓位维持保证金`。单独改变目标合约价格，解 `保证金余额 = 总维持保证金`，可得以下结果。[币安完整公式][fliq]

| 目标仓位 | 参考强平标记价 |
|---|---|
| 多仓 | `P = (Q × E − A − c) ÷ [Q × (1 − r)]` |
| 空仓 | `P = (Q × E + A + c) ÷ [Q × (1 + r)]` |

代回 `Q × P` 检查候选价格落在哪一档。若和假定档位不同，换用对应的 `r`、`c` 重算。双向持仓模式下，同一合约的多腿和空腿各自贡献盈亏与维持保证金，需用官方双向公式。标记价格触线会启动强平流程，实际成交价取决于当时市场。[强平价格计算][fliq] · [强平流程][protocol]

### BTC 仓位相同，为什么强平价会动

假设全仓钱包有 2,000 USDT，以 100,000 USDT 做多 0.2 BTC。比较时 BTC 标记价格均为 100,000。第二、三行另持有 1 ETH 多仓，开仓价为 2,500 USDT。两份合约在这些价格下均落入公开首档，`r = 0.40%`、`c = 0`。假设期间没有手续费、资金费结算或划转。[BTCUSDT 档位][btcbr] · [ETHUSDT 档位][ethbr]

| 同账户的 ETH 仓位 | 其他仓位浮盈亏 | 其他仓位维持保证金 | 当前账户保证金比率 | BTC 参考强平价 |
|---|---:|---:|---:|---:|
| 只有 BTC 仓位 | 0 | 0 | 4.00% | 90,361.45 USDT |
| ETH 标记价 2,500 | 0 | 10.00 USDT | 4.50% | 90,411.65 USDT |
| ETH 标记价 2,100 | −400 USDT | 8.40 USDT | 5.53% | 92,411.65 USDT |

第三行的 `A = 2,000 − 400 − 8.40 = 1,591.60 USDT`。因此，BTC 的参考强平价为 `(20,000 − 1,591.60) ÷ (0.2 × 0.996) = 92,411.65 USDT`。ETH 下跌减少了能支撑 BTC 仓位的账户权益。两者同时波动时，应同时更新两笔仓位的盈亏与维持保证金。[币安多仓位示例][fliq]

## 持有 USDT 和 USDC 合约时

先读 `multiAssetsMargin` 判断是否启用联合保证金。在联合保证金模式下，账户以美元统一估值。币安按资产兑换报价折算各币种权益与维持保证金，稳定币折算价也会变化。官方示例对每种资产按 `min(该币权益 × bidRate, 该币权益 × askRate)` 计入权益，按 `askRate` 折算该币维持保证金。用 BTC、ETH 等作抵押时还要计入适用的估值折扣。[联合保证金计算示例][multi] · [可用抵押资产][collateral] · [账户模式 API][modeapi]

对现有账户，最直接的交叉验证是取同一份 `/fapi/v3/account` 响应，用 `totalMaintMargin ÷ totalMarginBalance × 100%` 算合约账户保证金比率。`totalMarginBalance` 已包含未实现盈亏。`availableBalance` 是可用余额，回答的是还能动用多少保证金。各标的的 `liquidationPrice` 是当前持仓接口给出的参考值，其他仓位盈亏、已结算费用或折算价变化都可能推动它变化。[账户信息 API][acctapi] · [持仓风险 API][posapi] · [联合保证金规则][multi]

**联合保证金下还可以用账户快照反推空仓的强平价。** 以单向持有的 USDT 线性空仓为例，设 `P₀` 为当前标记价，`Q` 为空仓数量绝对值，`B₀`、`M₀` 分别为当前账户美元保证金余额与美元维持保证金。固定其他仓位价格和折算率，并假设直到触线，USDT 分项权益始终为正、目标仓位始终在同一档。标记价每上涨 1 USDT，美元权益减少 `Q × bidRate`，美元维持保证金增加 `Q × r × askRate`。据此可由两者的差额解出 `参考强平价 = P₀ + (B₀ − M₀) ÷ [Q × (bidRate + r × askRate)]`。若 USDT 权益中途变号或仓位跨档，应按新的折算率或风险档位分段求解。[联合保证金折算示例][multi] · [维持保证金与分档][fliq]

币本位反向合约另按保证金币种结算。若 `D` 是带方向的美元面值（合约张数乘每张面值，多正空负），则 `未实现盈亏 = D × (1/E − 1/P)`，所得单位为保证金币种。币安另列了币本位全仓的维持保证金分档与强平公式。[币本位强平公式][coin] · [合约盈亏公式][pnl]

## 现货杠杆全仓经典模式如何算

2026-06-15 起，强平用的风险率纳入抵押品折扣。按各币种的指数价格把资产、借款和未还利息折为同一单位，币安规则以 BTC 汇总。每个币种中，已有资产覆盖同币借款本息的那部分按 100% 计入，超出同币债务的净正资产按该币适用的**强平抵押率**折算。[风险率及风险控制][spot] · [抵押品估值折扣][hair]

设某币资产数量为 `a`，同币借款加未还利息数量为 `d`，指数价格为 `p`。如果净正部分处于单一抵押率 `h`，该币计入的抵押品价值为 `p × [min(a, d) + h × max(a − d, 0)]`。汇总后，`风险率 = 总抵押品价值 ÷ Σ(p × d)`。有分档时按币安公布的适用参数折算净正部分，借款风险率和转出风险率分别采用各自的抵押率及估值规则。[风险率详解][spot] · [币安杠杆数据][mdata]

| 全仓经典模式 | 官方表列追加保证金通知区间 | 强平边界 |
|---|---|---|
| 3 倍 | `1.10 < 风险率 ≤ 1.30` | `风险率 ≤ 1.10` |
| 5 倍 | `1.10 < 风险率 ≤ 1.16` | `风险率 ≤ 1.10` |

例如，持有 100 单位某资产，假设强平抵押率固定为 95%，仅欠 7,600 USDT（已含利息），账户里没有剩余 USDT。统一换算为 USDT 等值后，单价 100 时风险率为 `100 × 100 × 95% ÷ 7,600 = 1.25`。若债务、抵押率均不变，单价跌到 88 时风险率恰为 `1.10`。此例中的 95% 是演算假设。币安帮助中心记载，现货全仓杠杆专业模式（Cross Margin Pro）已于 2026-02-05 终止。[强平阈值][strig] · [专业模式终止说明][hair]

[protocol]: https://www.binance.info/zh-CN/support/faq/detail/360033525271
[multi]: https://www.binance.info/zh-CN/support/faq/detail/c983a9268cfa4e70a4916c276bb3b7bc
[collateral]: https://www.binance.info/en/support/faq/detail/29b45c485d664028b9ca1cdf90b24f6f
[spot]: https://www.binance.info/zh-CN/support/faq/detail/360030493931
[pm]: https://www.binance.info/zh-CN/support/faq/detail/4868b2f1aa6c4d08af973328462bb0bd
[pnl]: https://www.binance.info/en/support/faq/detail/3a55a23768cb416fb404f06ffedde4b2
[fliq]: https://www.binance.info/zh-CN/support/faq/detail/b3c689c1f50a44cabb3a84e663b81d93
[calc]: https://www.binance.info/zh-CN/support/faq/detail/360036498511
[lev]: https://www.binance.info/zh-CN/support/faq/detail/360033162192
[fees]: https://www.binance.info/en/support/faq/detail/98488a516eb84e3eb34605683dffd554
[btcbr]: https://www.binance.com/bapi/futures/v1/friendly/future/common/brackets?symbol=BTCUSDT
[ethbr]: https://www.binance.com/bapi/futures/v1/friendly/future/common/brackets?symbol=ETHUSDT
[brapi]: https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/account#notional-and-leverage-brackets
[modeapi]: https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/account#get-current-multi-assets-mode
[acctapi]: https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/account#account-information-v3
[posapi]: https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/trade#position-information-v3
[coin]: https://www.binance.info/zh-CN/support/faq/detail/ceccfcfb4e3a45e3b48b0b1bb1a8ae46
[hair]: https://www.binance.info/zh-CN/support/faq/detail/4bec9126c021472285b20874f9380dfb
[mdata]: https://www.binance.info/en/margin-fee#collateralratio
[strig]: https://www.binance.info/zh-CN/support/faq/detail/c08f0ef718214f40b651a2018ce1f71b
