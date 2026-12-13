# 币安广场公开讨论

在「市场情绪」选择 BTC 或 PEPE，按来源筛选 Binance Square。点击「查看原帖」核对正文，点击「原帖评论区」查看相关讨论。**标注「首次采集」的回复，实际发表时间可能更早。**

## 采集范围

| 标的 | 中文标签页 | 英文标签页 |
|---|---|---|
| BTC | [#btc](https://www.binance.com/zh-CN/square/hashtag/btc) | [#btc](https://www.binance.com/en/square/hashtag/btc) |
| PEPE | [#pepe](https://www.binance.com/zh-CN/square/hashtag/pepe) | [#pepe](https://www.binance.com/en/square/hashtag/pepe) |

每次只读取两个公开页面首屏数据中的目标标签列表。略过侧栏推荐、标签置顶帖、单独展示的回复卡片和不可识别的卡片。短帖取原文，长文取页面提供的标题和正文预览。保留原语言，忽略机器翻译和 AI 摘要。跨语言重复出现的同一帖按平台编号合并，统一链接到中文界面的原帖。

只收录原帖卡片中 `hotComment` 和 `hotComments` 有文字的公开回复，按原帖和评论编号去重。平台显示的回复总数仅作原帖元数据。例如原帖显示 100 条回复而预览提供 2 条文字，则最多收录 2 条回复。楼中楼也归入对应原帖的讨论，不能据此推断是直接回复作者。回复可能谈论同帖中其他代币。

## 时间与核验

- 原帖按 `date` 的 UTC 秒记录发布时间。跳过未来发布或未来编辑的版本。带有明确 `date` 的回复须落在原帖发布与当前采集之间。
- 当前公开热门回复预览没有发布时间。采集器标记 `timeBasis=observed`，本地日志按首次采集时刻保留，重复看到同一条不会向后刷新时间。此类回复不能回填历史行情或用来推算当时的发言量。
- 热门回复预览提供评论编号，没有独立的网页直链。记录里的 `#square-comment-编号` 是本地去重标记。核验时使用 `parentUrl` 打开原帖，再查看评论区。平台排序、删除、登录限制等可能使某条回复无法再次找到。
- 作者优先按公开账号标识在本地散列。回复通常只给昵称，同名或改名会影响去重，原帖和回复的身份也可能无法相互匹配。排除平台标记 `isCreatedByAI`、`isAIReply` 的内容，以及部分明确标为 AI 助手或声明由 AI 生成的发言。未标注的自动化账号、广告或机器生成内容仍可能混入。

标签页和热评受推荐排序、缓存和语言影响。这里只能观察公开样本，无法从条数推断全站活跃度，也无法核实作者是否持仓。采集到零条不代表无人关注。

## 连接与排查

程序只发送公开 HTTPS GET 请求，无需账号、Cookie 或 API 密钥。每个进程串行访问这四个页面，请求开始时间至少相隔 1 秒，网络超时为 8 秒，单页压缩前后均限制在 4 MiB 内。遇到重定向、验证页、访问受限、超时或标签列表结构无法识别时，本轮对该标的报错。不会重试绕过限制或把故障登记为零讨论。

在项目根目录可单独联网检查 BTC 的原帖和回复条数。此命令不写入日志，也不调用模型。

```bash
python3 -c 'import time; from collections import Counter; from leek.square import fetch; print(Counter(row["kind"] for row in fetch("BTC", int(time.time()))))'
```

离线测试使用合成数据，运行 `python3 -m unittest tests.test_square`。
