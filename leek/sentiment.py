"""Auditable public discussion counts, independent of prices and simulated orders."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict

DAY = 86400
WINDOW = 3 * DAY
LABELS = {
    "bullish": "看涨",
    "bearish": "看跌",
    "chase": "追涨",
    "dip": "抄底",
    "technicalDip": "技术抄底",
    "fear": "恐惧或低信心",
    "wait": "观望",
    "pullback": "嫌贵或等回调",
    "exit": "卖出或离场",
    "abandon": "不再关注",
    "plan": "计划买入",
    "bought": "自述已买",
    "unfilled": "自述未买成",
}
SPAM = re.compile(
    r"加(?:我?\s*(?:微信|好友|[v薇])|群|微号)|进群|带[单單]|喊单群|跟单群|扫码|私信(?:我|领取|进群)|"
    r"保本保收益|稳赚不赔|返佣|邀请码|推荐码|注册领|免费领(?:取)?(?:币|空投)|"
    r"带你(?:翻倍|赚钱)|扫码领|加我进|私聊领|主页看群|跟我下单|领福利|进群领|"
    r"(?:t\.me|wa\.me|discord\.gg)/|\b(?:whatsapp|telegram|referral code|promo code|"
    r"guaranteed (?:returns?|profits?)|dm me|join (?:my|our) (?:vip|group|channel|discord)|"
    r"free (?:signals?|airdrop)|claim (?:your )?airdrop|copy my trades|signal group|"
    r"join (?:our |my )?private (?:group|chat|channel)|use my (?:link|code))\b"
)
ANONYMOUS = re.compile(
    r"(?:匿名(?:用户|作者)?|游客|佚名|未知|未署名|[\[<]?(?:deleted|removed|anonymous|anon|unknown|null|n/a)[\]>]?|-+)?"
)
# A local negation suppresses the match only. It never votes for the opposite direction.
NEGATION = re.compile(
    r"(?:不要|不再|不敢|不宜|不愿|不打算|不肯|不会|不能|不想|不建议|不应该|不是|不必|不去|没打算|没能|没有|别|不|没|未|勿|拒绝|放弃|唔|冇)"
    r"(?:再|继续|去|很|太|要|想|考虑|准备|打算|盲目|真的|急着|轻易|随便|随意|那么|觉得|认为|是|会|敢|能|还|已|已经){0,3}\s*$|"
    r"(?:\b(?:not|no|never|avoid|stop|hardly|without|cannot|dont|cant|wont|isnt|didnt|havent|wouldnt)|n't)"
    r"(?: (?:a|the|any|so|to|going|that|very|yet|really|too|even|be|been|feel|still|longer|at all|particularly|want|plan|intend|ready|would|think|i|i'll|will|ever)){0,5}\s*$"
)


# Match English words even when they touch a Chinese character, e.g. RSI超卖.
def _rule(zh, en):
    return re.compile(f"(?:{zh})|(?<![a-z])(?:{en})(?![a-z])")


RULES = {
    "bullish": _rule(
        r"看(?:好|多|涨)|做多|唱多|多头行情|大牛市|要起飞|将上涨|会(?:继续|再|大)?涨|还能涨|要大涨|必涨|目标翻倍|冲新高|底部已确认|已经见底|继续走高|向上突破",
        r"bullish|long and strong|going long|going (?:up|higher)|(?:going to|gonna|will) (?:rise|rally|moon|pump|go up)|to the moon|"
        r"long setup|(?:head(?:ing|ed)|shoot(?:ing)?|straight) (?:back )?(?:up|higher)|"
        r"(?:in|called|entering) a bull market|buy buy buy|(?:the )?bottom (?:is |looks |seems )?in(?! [a-z])",
    ),
    "bearish": _rule(
        r"看(?:空|跌|衰)|做空|唱空|空头行情|熊市来了|还要跌|会(?:继续|再|大)?跌|继续下跌|要暴跌|必跌|要崩盘|要归零|要破位|继续走低|还得跌|向下破位|下跌趋势",
        r"bearish|going (?:short|down|lower|to zero)|(?:going to|gonna|will) (?:fall|drop|crash|dump|bleed|go down)|"
        r"(?:head(?:ing|ed)|shoot(?:ing)?|straight) (?:right )?(?:back )?(?:down|lower)|"
        r"short setup|(?:in|called|entering) a bear market|(?:gonna|going to|will) (?:go )?to \$0(?!\d)|"
        r"(?:expect(?:ing)?|head(?:ed|ing) for) (?:a |another )?(?:(?:big|massive|significant) )?(?:crash|sell-?off|pull-?back|drop)|"
        r"(?:expect|see) (?:another )?\d+% down|more downside|going lower|downtrend|bull trap confirmed|top signal",
    ),
    "chase": _rule(
        r"追涨|追高|追进去|追进场|追了一?点|追了进去|怕踏空|怕错过|冲进去|涨了就买|突破(?:就|再)?买",
        r"fomo|fear of missing out|chas(?:e|ing|ed) (?:it|this|the (?:rally|pump|breakout|price))|buy(?:ing)? the breakout",
    ),
    "dip": _rule(
        r"抄底|摸底买|接飞刀|逢低(?:买|加|吸|入|补)|低吸|越跌越(?:买|加)|逢跌(?:买|加)|跌了就补|跌了就买|跌了加仓|补仓摊|左侧买|底部建仓|捡便宜|跌下来接",
        r"(?:buy(?:ing)?|bought|add(?:ed|ing)? (?:on|into))(?: the| this| that| every| on the)? dips?|btfd|catch(?:ing)? (?:a |the )?falling knife|averag(?:e|ing|ed) down",
    ),
    "fear": _rule(
        r"恐慌|害怕|恐惧|心慌|慌了|吓坏|心里没底|没(?:有|啥|什么)?(?:信心|底气|把握)|失去信心|失去.{1,6}信心|信心(?:不足|不够|很低|偏低|全无)|缺乏信心|"
        r"不敢(?:再|去|轻易)?(?:下单|买|入|进|动|出手|加仓|接|抄底|上车|碰)|(?:担心|怕)(?:还会|继续|又|再|会|要)?(?:跌|被套|接飞刀|崩)|"
        r"怕了|跌怕|信心崩|不抱希望|不敢碰|绝望了|拿不住了|心态崩|被套怕|唔敢(?:买|入|加仓|接)|冇信心",
        r"(?:don't|do not) have (?:any )?confidence|panic(?:king|ked)?|scared|terrified|afraid|fearful|no confidence|lost (?:all )?confidence|low confidence|worried (?:about|it)|dare not buy|"
        r"(?:i(?:'m| am)|we(?:'re| are)) (?:so |really )?(?:cooked|screwed|doomed|losing (?:hope|confidence)|nervous)|"
        r"(?:i(?:'ve| have)?|we(?:'ve| have)?) (?:lost|have no) (?:all )?(?:hope|faith|conviction)|too risky (?:for me|to buy)",
    ),
    "wait": _rule(
        r"观望|等等看|等一等|再等[等看一几]|不敢追|先等|再看看|先看看|暂时不买|先不买|空仓等|等企稳|等确认|持币待购|只看不买|不急着买|(?:不|唔)敢(?:再|去|轻易)?(?:下单|买|入|进|动|出手|加仓|接|抄底|上车|碰)",
        r"wait and see|wait(?:ing)? (?:for (?:a |the |another )?(?:price|signal|confirmation|entry|bounce|better|breakout)|until|till|to buy|to see)|on the sidelines|watching (?:only|for now|from)|sitting (?:it |this )?out|holding off|too (?:scared|afraid|risky) to buy|"
        r"staying (?:in cash|out for now)|waiting it out|watch and wait|not buying (?:yet|here|at these prices)|no position yet",
    ),
    "pullback": _rule(
        r"嫌贵|太贵|涨太多|价格太高|等(?:待|它|个|一波|一次|下次|着|价格)?(?:回[踩撤落调]|跌[回到下]|低点|调整|便宜)|"
        r"(?:回[踩撤落调]|便宜点|低一点|跌回来)(?:之后|以后|了|到位|一点)?(?:再|才)(?:考虑|看|买|加|进|入|上车|接)",
        r"too (?:expensive|high|pricey)|over-?priced|wait(?:ing)? for (?:the |a |another )?(?:dip|pull-?back|retracement|lower price|retest)|(?:buy|add|enter) (?:after|on) (?:a |the )?pull-?back",
    ),
    "exit": _rule(
        r"清仓|割肉|止损(?:了|离场|出局|走人)|减仓|平仓|(?<!超)卖(?:出|了|掉|光|完|飞)|出货了|离场|跑路了|全撤了|全出了|兑现了(?:利润|一部分|部分)|止盈了|落袋为安了",
        r"cash(?:ed|ing) out|(?:^|i |i just |just |already |have )sold|selling (?:my|all|out)|cut (?:my )?losses|closed my position|got out|(?:i'm|i am) (?:all |the f )?out|"
        r"took (?:some )?profits?|exited my position|sold out|trimmed (?:my|some)",
    ),
    "abandon": _rule(
        r"(?:移出|移除|删[掉了]?|取消)(?:了)?自选|从自选(?:股)?(?:里|中)?(?:删|移)|取消关注|取关|不关注了|(?<!暂时)(?<!先)不看了|"
        r"不再(?:关注|看(?![涨跌多空衰好])[了盘]?|碰|关心|跟踪)|再也不(?:看|碰|关注)|懒得(?:再)?看|没(?:有)?兴趣了|失去兴趣|不想再看",
        r"unfollow(?:ed|ing)|(?:removed|removing|deleted|dropping) .{0,30}?(?:from |off )(?:my |the )?watchlist|"
        r"off my watchlist|lost interest|no longer (?:interested|following|watching)|done (?:with|watching) (?:this|it)|"
        r"(?:i|we) (?:don't|do not) care (?:about (?:it|this) )?anymore|out of here never to return",
    ),
    "plan": _rule(
        r"(?:想要?|打算|计划|考虑|准备|拟|决定|明天|到时候|到时|等会|再|才|就|会|将|挂单)(?:再|去|继续|分批|小仓|少量|尝试|试着|开始|择机|逢低|慢慢|点|逐步|买点)?(?:买|加仓|补仓|建仓|入场|上车|抄底|低吸|接货|接飞刀|做多)|已挂买单",
        r"(?:i(?:'ll| will| might| may| would)|(?:want|intend|plan|planning|looking|going|ready|wait|waiting|hoping) to|gonna|will) (?:buy|purchase|add|enter|go long|average down|accumulate|load up)|buy limit order|buy order placed|(?:i'm|i am) buying|"
        r"planning on (?:buying|loading|adding|accumulating)|buying (?:at|below|around|under|this dip|the dip)|set (?:my )?buys at",
    ),
    "bought": _rule(
        r"(?:已(?:经)?|刚刚?|成功|确实|今天|昨天|又)(?:小仓|少量|分批|低位|偷偷|经|先|试探性|逢低)?(?:买入|买到|补仓|加仓|建仓|入手|上车|进场|抄底|买进|买了?|买完)|"
        r"(?:我|本人|咱)(?:也|刚|又|才|已经|刚刚|今天|昨天)?(?:买入|加仓|补仓|建仓|买到|买进)\s*\d|"
        r"(?:买入?|加仓|补仓|建仓|低吸|抄底|上车|入手|买到|买进)了|买单(?:已|刚)?成交",
        r"^(?:just |already |finally |also |actually )?(?:bought|added (?:more |some )?shares|averaged down)|"
        r"i(?:'ve| have)? (?:just |already |finally |also |actually )?(?:bought|added (?:more|some|shares|to my position|\d+)|loaded up|entered (?:a long|a position)|averaged down|picked up (?:more|some|shares|\d+)|opened a long)|my buy order (?:was |got )?filled",
    ),
    "unfilled": _rule(
        r"(?:没有|没能?|未能?|没来得及|来不及)(?:成功|敢|有)?(?:买到|买成|买上|成交|上车|进场|下单|加上仓)|买不到|买不进|没有买成|挂单未成|没钱买|买不起|资金不够买|错过买点|(?<!怕)(?<!担心)踏空了",
        r"(?:couldn't|could not|didn't|did not|failed to) (?:get filled|buy|get in)|unfilled|order (?:is |was |has )?(?:not|never|didn't|hasn't) (?:get |been )?filled|missed (?:my|the) (?:entry|buy)",
    ),
}
TECHNICAL = _rule(
    r"技术(?:派|面|性|指标)?|均线|布林(?:带|线)|金叉|成交量|缩量|放量|斐波那契",
    r"rsi|macd|kdj|(?:sma|ema|ma)\s*\d*|bollinger|moving average|bullish divergence|fibonacci",
)
DIP_SIGNAL = _rule(
    r"支撑(?:位|线|区)?|超卖|底背离|下轨|前低|双底|回踩(?:均线|ma|ema)|(?:rsi|kdj)\s*(?:<|低于|跌破)\s*30",
    r"oversold|support|double bottom|rsi (?:below|under|<) 30",
)
CONDITIONAL = re.compile(
    r"(?:如果|假如|要是|万一|假设|等到|等我|打算|计划|准备|考虑|想|希望|明天|下周|听说|他说|有人|主力|机构|巨鲸|庄家|散户|他们|别人|外资|公司|基金|大户)"
    r".{0,20}$|\b(?:if|wish|would have|should have|could have|might have|he|she|they|whales?|institutions?|people|someone|everyone)\b.{0,28}$"
)
SENTENCES = re.compile(r"[^。!?！？;；\n.]+[。!?！？;；\n.]?")
CASHTAG = re.compile(r"\$[a-z]+(?:\.[a-z]+)?")
CLAUSES = re.compile(r"[,，]|但是?|而是|不过|\b(?:but|however)\b")
LINK = re.compile(r"(?:https?://|www\.)[^\s，。！？]+|@[\w.-]+")
QUOTE = re.compile(r'(?m)^\s*>[^\n]*|[“”][^”]*”|「[^」]*」|"[^"]*"')
OTHER_CONTRACT = _rule(
    r"期权|认购证|认沽证|期货",
    r"puts|calls|options?|futures|derivatives?|perps?|(?:a|the|my|\d+) (?:put|call)",
)
TRADITIONAL = str.maketrans(
    "買賣漲倉觀貴調價盤場沒點進輕單還備續動損關註氣補機術確證興刪選錢虧資權貨絕態會號飛車經計劃離從棄穩幣",
    "买卖涨仓观贵调价盘场没点进轻单还备续动损关注气补机术确证兴删选钱亏资权货绝态会号飞车经计划离从弃稳币",
)


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold().replace("’", "'").replace("\u200b", "")


def _positive(pattern, clause, *, execution=False):
    for match in pattern.finditer(clause):
        prefix = clause[max(0, match.start() - 60) : match.start()]
        if NEGATION.search(prefix):
            continue
        if execution and (
            CONDITIONAL.search(prefix)
            or clause[match.end() :].startswith(("吗", "么", "没", "不到", "不进", "不起"))
        ):
            continue
        return True
    return False


def _classify(body):
    tags = set()
    body = LINK.sub(" ", QUOTE.sub(" ", body)).translate(TRADITIONAL)
    # A company or token tag alone does not identify the target of a multi-asset opinion.
    if len(set(CASHTAG.findall(body))) > 1:
        return []
    body = CASHTAG.sub(" ", body)
    body = re.sub(r"(?<=\d)[.,](?=\d)", "_", body)
    for sentence in SENTENCES.findall(body):
        # Buying puts and selling calls do not establish an underlying fill.
        if sentence.endswith(("?", "？")) or OTHER_CONTRACT.search(sentence):
            continue
        technical = signal = False
        actions = set()
        for clause in CLAUSES.split(sentence):
            clause = " ".join(clause.split())
            for key, pattern in RULES.items():
                if _positive(pattern, clause, execution=key == "bought"):
                    actions.add(key)
            technical |= _positive(TECHNICAL, clause)
            signal |= _positive(DIP_SIGNAL, clause)
        if ("dip" in actions and (technical or signal)) or (
            signal and {"plan", "bought"} & actions and "chase" not in actions
        ):
            actions.update(("technicalDip", "dip"))
        if "pullback" in actions:
            actions.add("wait")
        tags.update(actions)
    return [key for key in LABELS if key in tags]


def classify(text: str) -> list[str]:
    """Multi-label mentions, not verified trades, intentions or a sentiment score."""
    body = _normalize(text)
    return [] if SPAM.search(body) else _classify(body)


def _account(row):
    return row["source"], _normalize(row["author"]).lstrip("@")


def _visible(row, symbol, cutoff):
    """Check availability before reading any content or deduplicating."""
    if row.get("symbol") != symbol or row.get("timeBasis", "published") not in ("observed", "published"):
        return False
    if type(row.get("ts")) is not int or row["ts"] > cutoff:
        return False
    for field in ("observedAt", "parentTs", "parentObservedAt"):
        ts = row.get(field)
        if ts is not None and (type(ts) is not int or ts > cutoff):
            return False
    return row.get("parentTs") is None or row["parentTs"] <= row["ts"]


def _message(row, ts):
    item = {
        k: str(row.get(k) or "").strip()
        for k in ("source", "author", "url", "text", "parentUrl", "parentTitle")
    }
    item.update(ts=ts, kind=row.get("kind", "post"), timeBasis=row.get("timeBasis", "published"))
    if item["source"] == "Stocktwits" and row.get("declared") in ("bullish", "bearish"):
        item["declared"] = row["declared"]
    if row.get("linkBasis") == "thread":
        item.update(linkBasis="thread", commentId=str(row.get("commentId", "")))
    return item


def _clean(rows):
    """Prefer published originals, then the earliest copy. Never weight by reactions."""
    rows.sort(
        key=lambda r: (
            r["timeBasis"] == "observed",
            r["ts"],
            r["source"],
            r["url"],
            r["author"],
            r["text"],
        )
    )
    kept = []
    rejected = Counter()
    links, texts = set(), set()
    for row in rows:
        account = _account(row)
        if ANONYMOUS.fullmatch(account[1]):
            rejected["anonymous"] += 1
            continue
        body = _normalize(row["text"])
        if SPAM.search(body):
            rejected["spam"] += 1
            continue
        # Short, identical reactions from different authors are common, especially in Chinese.
        content = re.sub(r"[\W_]+", "", LINK.sub("", body)) or body
        fingerprint = (account if len(content) < 8 else None, content)
        link = row["url"]
        repeated = (link and link in links) or fingerprint in texts
        links.add(link)
        if repeated:
            rejected["duplicates"] += 1
            continue
        texts.add(fingerprint)
        row["tags"] = _classify(body)
        if row.get("declared") and row["declared"] not in row["tags"]:
            row["tags"].append(row["declared"])
        kept.append(row)
    return kept, rejected


def _authors(messages):
    accounts = defaultdict(set)
    for row in messages:
        accounts[_account(row)].update(row["tags"])
    return accounts


def _enough(accounts):
    return len(accounts) >= 8 and sum(bool(tags) for tags in accounts.values()) >= 3


def _source_stats(messages, accounts):
    samples = Counter(r["source"] for r in messages)
    posts = Counter(r["source"] for r in messages if r["kind"] == "post")
    authors = Counter(s for s, _ in accounts)
    tagged = Counter(s for (s, _), tags in accounts.items() if tags)
    return [
        dict(
            source=s,
            sample=n,
            authors=authors[s],
            posts=posts[s],
            replies=n - posts[s],
            classified=tagged[s],
        )
        for s, n in sorted(samples.items())
    ]


def _reference(batches, published, start):
    """Compare equal 72-hour windows, matching the current published sample's source mix."""
    mix = Counter(s for s, _ in published)
    days, rates = set(), []
    if not mix:
        return 0, {}
    for batch in batches:
        messages, _ = _clean([r for r in batch if r["source"] in mix])
        accounts = _authors(messages)
        n = Counter(s for s, _ in accounts)
        if n.keys() != mix.keys() or not _enough(accounts):
            continue
        days.update((start - r["ts"]) // DAY for r in messages)
        # An unusually busy source or period must not dominate the baseline.
        counts = Counter()
        for (source, _), tags in accounts.items():
            for tag in tags:
                counts[tag] += mix[source] / n[source]
        rates.append(counts)
    if not _enough(published) or len(days) < 7 or len(rates) < 3:
        return len(days), {}
    return len(days), {
        key: round(100 * sum(r[key] for r in rates) / (len(rates) * len(published)), 1) for key in LABELS
    }


def _metrics(accounts, published, reference):
    counts = Counter(key for tags in accounts.values() for key in tags)
    known = Counter(key for tags in published.values() for key in tags)
    metrics = []
    for key, label in LABELS.items():
        current = round(100 * known[key] / len(published), 1) if published else None
        base = reference.get(key)
        metrics.append(
            dict(
                key=key,
                label=label,
                count=counts[key],
                pct=round(100 * counts[key] / len(accounts), 1) if accounts else None,
                publishedPct=current,
                baseline=base,
                delta=round(current - base, 1) if base is not None else None,
            )
        )
    return metrics


def _examples(messages, limit):
    """Cover platforms, scarce labels and replies before filling by author recency."""
    limit = max(0, min(80, limit))
    if not limit:
        return []
    newest = sorted(messages, key=lambda r: -r["ts"])
    buckets = defaultdict(list)
    for i, row in enumerate(newest):
        buckets["source", row["source"]].append(i)
        buckets["kind", row["source"], row["kind"]].append(i)
        for tag in row["tags"] or ["unknown"]:
            buckets["tag", tag].append(i)
    selected, seen = set(), set()
    for group in ("source", "tag", "kind"):
        for bucket in sorted((v for k, v in buckets.items() if k[0] == group), key=len):
            if len(selected) == limit or not selected.isdisjoint(bucket):
                continue
            i = next((i for i in bucket if _account(newest[i]) not in seen), bucket[0])
            seen.add(_account(newest[i]))
            selected.add(i)
    for unique in (True, False):
        for i, row in enumerate(newest):
            if len(selected) == limit:
                break
            if unique and _account(row) in seen:
                continue
            selected.add(i)
            seen.add(_account(row))
    return [newest[i] for i in sorted(selected)]


def measure(rows, symbol, cutoff, *, limit=80):
    """Summarize (cutoff - 72h, cutoff] in UTC seconds. No raw text enters summary."""
    start = cutoff - WINDOW
    now, past = [], [[] for _ in range(7)]
    for row in rows:
        if not _visible(row, symbol, cutoff):
            continue
        observed = row.get("timeBasis") == "observed"
        ts = row.get("observedAt") if observed and row.get("observedAt") is not None else row["ts"]
        if ts <= start and (observed or ts <= start - 7 * WINDOW):
            continue
        item = _message(row, ts)
        if not item["source"] or not item["text"] or item["kind"] not in ("post", "reply"):
            continue
        if ts > start:
            now.append(item)
        else:
            past[(start - ts) // WINDOW].append(item)

    messages, rejected = _clean(now)
    accounts = _authors(messages)
    published = _authors(r for r in messages if r["timeBasis"] == "published")
    observed = sum(r["timeBasis"] == "observed" for r in messages)
    sources = _source_stats(messages, accounts)
    days, reference = _reference(past, published, start)
    metrics = _metrics(accounts, published, reference)
    n = len(accounts)
    tagged = sum(bool(tags) for tags in accounts.values())
    posts = sum(r["kind"] == "post" for r in messages)
    if not n:
        status, quality = "缺测", "没有可统计的公开发言，无法判断关注度。"
    elif not _enough(accounts):
        status, quality = "样本不足", "不足 8 个账号或不足 3 个命中账号，仅供逐条核对。"
    elif len(sources) == 1:
        status, quality = "单一来源", "仅覆盖一个平台，结论限于该样本。"
    else:
        status, quality = "多源样本", "跨平台同一人可能重复计数，样本不代表全市场。"
    if observed:
        quality += f"其中 {observed} 条仅知首见时间，不参与历史对比。"
    summary = f"近72小时公开讨论{status}，{n}个账号中{tagged}个命中。"
    marked = sum("declared" in r for r in messages)
    if _enough(accounts):
        if marked:
            summary += f"其中{marked}条有作者自选涨跌标签。"
        summary += "各项账号数可重叠，" + "、".join(f"{m['label']}{m['count']}" for m in metrics) + "。"
        summary += "自述未经核实。"
        if observed:
            summary += f"{observed}条仅知首见时间。"
    summary += "不可据缺帖推断冷清。"
    return dict(
        symbol=symbol,
        cutoff=cutoff,
        start=start,
        status=status,
        quality=quality,
        summary=summary,
        raw=len(now),
        sample=len(messages),
        authors=n,
        classified=tagged,
        declared=marked,
        posts=posts,
        replies=len(messages) - posts,
        duplicates=rejected["duplicates"],
        spam=rejected["spam"],
        anonymous=rejected["anonymous"],
        unknown=n - tagged,
        sources=sources,
        metrics=metrics,
        examples=_examples(messages, limit),
        baselineDays=days,
    )
