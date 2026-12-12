# 行情来源与时间口径

行情模块通过 HTTPS 只读访问公开接口，无需交易账户。价格可能有延迟，接口也可能限流或临时不可用。每次请求的网络超时为 6 秒，异常时尝试同一来源的备用域名。两次均失败会抛出 `MarketError`，不会拼接其他交易所报价或生成模拟价格。网络设置沿用 Python 标准库 `urllib`，可使用 `HTTPS_PROXY`。

| 模拟器代码 | 来源及计价 | 日线完成时间 |
| --- | --- | --- |
| GOLD | [COMEX 黄金期货 GC=F](https://finance.yahoo.com/quote/GC%3DF/history/)，美元 / 金衡盎司 | 纽约 17:00 |
| BTC、PEPE | Binance 现货 [BTCUSDT](https://www.binance.com/en/trade/BTC_USDT)、[PEPEUSDT](https://www.binance.com/en/trade/PEPE_USDT)，USDT | 次日 UTC 00:00 |
| 3690.HK、0100.HK | [美团](https://finance.yahoo.com/quote/3690.HK/history/)、[MiniMax](https://finance.yahoo.com/quote/0100.HK/history/)，港元 / 股 | 香港 16:10，含收市竞价 |
| MU、QQQ、AAPL、KO | Yahoo Finance 美股及 ETF，美元 / 股 | 纽约 16:00 |
| SOXX | [iShares 半导体 ETF](https://finance.yahoo.com/quote/SOXX/history/)，板块参考，美元 / 股 | 纽约 16:00 |

黄金使用连续报价。合约换月可能引起跳价，回测未单独重建每份合约的展期。股票和 ETF 使用 Yahoo Finance 同一组按拆股调整的开、高、低、收和成交量，未混入计入分红的 `adjclose`。成交量单位为股、合约或交易对中的基础币。跨资产比较成交量时需先统一单位。

## 使用方式

在项目目录运行 Python 3.10 或更新版本。Windows 缺少系统时区库时可安装 `tzdata`。

```python
from leek import market

latest = market.quote("0100.HK")
print(latest["date"], latest["close"], latest["complete"], latest["source"])
bars = market.fetch_history("BTC", "2026-08-01", "2026-08-31")
closed = [b for b in bars if b["complete"]]
```

- `fetch(symbol)` 返回最近两年的日线，加密资产返回最近 1000 天。标的上市时间较短时只取已有记录。
- `fetch_history(symbol, start, end)` 按交易日取两端都包含的日期范围，日期格式为 `YYYY-MM-DD`。若区间完全处于上市前或休市期，则返回空列表。加密资产按每页至多 1000 条自动翻页。
- `quote(symbol)` 返回最近一根日线快照。休市时通常是上一交易日收盘，盘中 `close` 随最近报价更新。此接口按需轮询，无法保证逐笔实时。

每条记录包含 `date`、`ts`、`complete`、`open`、`high`、`low`、`close`、`volume`、`source`。列表按日期升序，不补休市日或缺失值。日期采用交易所当地时间，加密资产采用 UTC。时间戳 `ts` 为 Unix 秒。已收盘的记录使用表中的常规收盘时刻，按历史夏令时换算。提前收市日也按常规时间释放，避免过早使用收盘数据。未收盘记录使用报价时间或响应时间。若 Yahoo 的最后成交时间早于常规收盘，收盘后再留 30 分钟等待延迟数据。

回测须按 `complete` 和 `ts <= 决策时刻` 同时过滤。不同市场的同名日期无法直接代表同一时刻。即使满足该条件，公开历史数据也可能被供应商修订，无法还原当时网络延迟及每次订正。

## 验证

在项目目录运行 `python -m unittest tests.test_market -v` 可离线检查时区、跨日、分页、异常值和备用域名。设置环境变量 `LEEK_LIVE_MARKET=1` 后同一条命令会额外访问全部十个标的的历史和最新报价。

2026 年 12 月 12 日用真实接口核对了 2022 年 1 月 1 日起至核对当天的历史区间。十个标的与短窗口查询重叠的已收盘记录逐项一致。MiniMax 首日为 2026 年 1 月 9 日，PEPEUSDT 首日为 2023 年 5 月 5 日。SOXX 于 2026 年 11 月 5 日发生 1 股拆为 3 股，拆股前后的序列已按供应商口径统一。历史查询使用固定起止日期，不依赖滚动窗口。

[Binance 日线接口说明](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints#klinecandlestick-data) · [Yahoo Finance 历史行情示例](https://finance.yahoo.com/quote/MU/history/)
