# X 公开讨论

默认关闭 X 联网搜索。可以只导入自己有权使用的 X API v2 公开搜索响应，离线读取文件不需要 X 凭据。两种方式都不读取账号私信、登录 Cookie 或个人数据归档。

## 本地导入

将一个标的的公开搜索响应保存为 UTF-8 JSON，例如 `data/private-x/BTC.json`、`data/private-x/0100.HK.json`。指定了 `--data` 时，使用对应目录下的 `private-x`。每个文件上限 16 MiB。请勿保存请求头或凭据。发布或分享数据前需确认适用的 X 开发者条款和内容权限。

文件顶层为单个对象，`data` 是公开帖子数组。可把多次公开搜索的 `data` 数组合并，并相应合并 `includes.tweets` 和 `includes.users`。保留原始的帖子编号和时间。导入按 UTC 截止秒过滤最近 24 天，可用于本地基线。一次近期搜索最多覆盖 7 天，较早的基线需要已留存的合法样本。

| API 字段 | 用途 |
|---|---|
| `id`、`author_id` | 保留 X 返回的数字字符串。由帖子编号生成永久链接，按作者编号的稳定散列识别同一账号 |
| `created_at` | 带时区的发布时间，精确到秒或更细。先核对时间，再向上取整到 UTC 秒 |
| `text`、`lang` | 使用原文和 X 的语言标记，筛选中文或英文 |
| `referenced_tweets` | 使用 `type=replied_to` 的直接父帖编号关联回复，排除 `retweeted`。单独引用其他帖子不会被算作回复 |
| `conversation_id` | 用于识别缺少直接父帖编号的回复。根帖和直接父帖可能不同 |
| `includes.tweets`、`includes.users` | 可选的父帖和作者信息。剔除已知受保护账号及受限内容。父帖只提供上下文，单独列在扩展字段里不会计入样本 |

文件只应包含公开内容。导入器无法独立证明离线文件的来源或可见范围。缺少父帖扩展信息的回复仍可按直接父帖编号核对链接。提供了父帖时，父帖时间必须早于或等于回复时间。请保留查询时的 `referenced_tweets` 等字段，避免丢失回复关系。导入器也接受 `referenced_posts` 和 `includes.posts`。本地文件中的帖子只在本地参与统计，不会复制进联网采集记录。

在项目根目录可单独检查 BTC 文件。此命令只读取本地文件，输出通过筛选的条数。

```bash
python3 -c 'import time; from leek.x_feed import load; print(len(load("data/private-x/BTC.json", "BTC", int(time.time()))))'
```

## 开启在线搜索

先在 X 开发者控制台确认 [近期搜索权限](https://docs.x.com/x-api/posts/search-recent-posts)、[计费方式](https://docs.x.com/x-api/getting-started/pricing) 和消费限额。启动后，后台同步会重复调用已启用的标的，可能产生 X API 费用。程序的 DeepSeek 任务预算只约束模型调用。

| 进程环境变量 | 设置 |
|---|---|
| `LEEK_X_ENABLE` | 只有 `1` 启用联网搜索。关闭时移除该变量并重启程序 |
| `X_BEARER_TOKEN` | 本机提供的 X 应用 Bearer Token，只填令牌值。不要将令牌写进项目、命令历史或聊天 |
| `LEEK_X_SYMBOLS` | 可选。省略时只搜 `BTC`。多个代码用英文逗号分隔，例如 `BTC,PEPE,AAPL`。空名单关闭搜索，未知代码会被忽略 |

例如，Bash 用户可在项目根目录使用下列命令。令牌输入不回显，退出子 shell 后清除该次设置。`--rules` 关闭模型调用，保留显式启用的 X 联网搜索。

```bash
(
  read -r -s -p 'X Bearer Token: ' X_BEARER_TOKEN
  printf '\n'
  export X_BEARER_TOKEN LEEK_X_ENABLE=1 LEEK_X_SYMBOLS=BTC
  python3 run.py --rules
)
```

同一运行数据库对每个标的设置 6 小时冷却期，失败也计入。每次对单个标的只请求一次 `GET https://api.x.com/2/tweets/search/recent`，取按时间排序的第一页，最多 10 条主结果。父帖和用户扩展信息也可能产生费用。令牌仅放在该请求的授权头中。不跟随重定向，不自动重试或翻页，不请求帖内链接。新采集的发言限最近 7 天，后续可在本机积累基线。HTTP 401、403、429 分别提示检查凭据、访问权限和限流。请求失败和有效空结果分开处理。

请求参数沿用 [X 近期搜索示例](https://docs.x.com/x-api/posts/search/quickstart)中的 `tweet.fields` 和[字段扩展说明](https://docs.x.com/x-api/fundamentals/expansions)中的 `referenced_tweets.id`。发布前的接口测试使用模拟响应，未用付费令牌验证在线结果。

## 标的和覆盖限制

[搜索条件](https://docs.x.com/x-api/posts/search/integrate/operators)依赖 X 的语言分类与索引。收到数据后再核对正文中的完整美元符号标签，忽略大小写、排除链接内匹配。回复本身也须带目标标签。

| 标的 | 接受的标签 |
|---|---|
| BTC、PEPE | `$BTC`、`$PEPE`，各自匹配 |
| MU、QQQ、AAPL、KO | 同名美元符号标签，如 `$MU` |
| GOLD | `$XAUUSD`、`$GC_F`。现货讨论仅作参考，剔除可能指向上市公司的 `$GOLD` |
| 3690.HK | `$3690.HK`、`$03690.HK`、`$MPNGY`、`$MPNGF` |
| 0100.HK | `$0100.HK`、`$00100.HK`、`$MNMXF`、`$MMXGY` |

港股公司包含同一公司的境外交易代码。数字、带点或下划线的标签由带引号的搜索词获取候选，实际命中受平台分词影响。只按标签搜索会漏掉自然语言讨论和许多回复。作者散列用于去重，不能核实投资者身份。删除、编辑、索引延迟和抽样都会改变可见结果。零条样本无法证明市场冷清，样本量也不能代替平台发帖总量。
