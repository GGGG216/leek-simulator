'use strict';
// Persistent alerts live alongside the dashboard. They do not depend on the selected market.
window.SignalCenter = function({
  $,html,render,link,icon,coin,face,stamp,points,price,pct,tone,decimal,weight,
  heading,empty,detailList,gradeBreakdown,phaseMeter,opinionMeter,modeTag,badge,selfReport,article
}) {
  const labels = {
    active:'持续有效',weakened:'已减弱',invalid:'已失效',reversed:'已反转',
    paused:'监控暂停',legacy:'旧版记录',upgraded:'已升级'
  };
  const phases = {'极端高潮':'极端高潮','阴跌':'阴跌（不给解套）','极端恐惧':'极端恐惧','上涨后磨盘':'上涨后磨盘','无人问津':'市场无人问津'};
  const sources = {deepseek:'DeepSeek',rules:'规则推演',trend:'价格规则',backfill:'历史回补',legacy:'旧版记录'};
  const levels = ['强','中','弱','无','趋势'];
  const directions = {long:'偏多',short:'偏空',wait:'观望'};
  const trendLabel = {long:'上行',short:'下行',wait:'未定向'};
  const source = e => sources[e.source] || '来源缺失';
  const phase = e => e.kind==='trend'?'40 日趋势':phases[e.phase] || e.phase || '阶段缺失';
  const side = e => (e.kind==='trend'?trendLabel:directions)[e.direction] || '方向缺失';
  const direction = e => html`<b class="alert-direction ${e.direction}">${icon(e.direction==='long'?'long':e.direction==='short'?'short':'wait',16)}${side(e)}</b>`;
  const strength = e => {
    const label=e.kind==='trend'?'价格趋势':e.level==='无'?'观察':'逆向共振 · 首次'+(e.level || '—')+'信号';
    return label+(e.action==='reversal'?' · 反转':e.action==='upgrade'?' · 升级':'');
  };
  const finite = Number.isFinite;
  const modal = $('#alert-detail');
  const compact = matchMedia('(max-width: 720px)');
  const tablet = matchMedia('(max-width: 1150px)');
  const filters = {status:'',symbol:'',direction:'',phase:'',level:'',from:'',to:''};
  let page,assets=[],data,disconnected=false,expanded=false,limit=30,feedbackTimer,requestId=0;
  let selected,chart,config,configId=0,dirty=false,saving=false,updating=false;
  const locked = () => !data || data.offline || disconnected;
  const unavailable = () => disconnected?'信号服务中断，正在重连。以下为上次读取的记录。':
    !data?'正在读取信号记录…':data.offline?'离线查看，已暂停监控、推送和修改。':'';
  const sorted = (a,b) => b.ts-a.ts || b.id-a.id;
  const majorUnread = e => e.major && !e.read && !e.archived;
  const stampShort = ts => stamp(ts).slice(0,16);
  const dateOf = ts => stamp(ts).slice(0,10);
  const value = (x,e) => finite(x)?price(x,e.symbol):'—';
  const inCurrency = (x,e) => finite(x)?value(x,e)+' '+e.unit:'缺失';
  const delta = e => html`<b class="${tone(e.change)}">${pct(e.change)}</b>`;
  const isStale = e => e.stale || disconnected || data?.offline;
  const quoteLabel = e => isStale(e)?'缓存价':'当前价';
  const scoreLabel = e => ['invalid','reversed','upgraded','legacy'].includes(e.status)||isStale(e)||e.status==='paused'?'末次':'当前';
  const status = e => {
    const key=isStale(e)&&['active','weakened'].includes(e.status)?'paused':e.status;
    return html`<span class="alert-status ${key}">${labels[key]||'状态未知'}</span>${isStale(e)?html`<span class="alert-status stale" title="上次行情 ${stamp(e.asof)}">行情过期</span>`:''}`;
  };
  const readFlag = e => html`<span class="alert-read ${e.read?'':'unread'}">${e.read?'已读':html`<i class="dot"></i>未读`}</span>`;
  const field = (k,v) => html`<div><small>${k}</small><strong>${v}</strong></div>`;
  const emptyField = label => html`<small class="alert-missing">${label}缺失</small>`;
  const title = (e,size=26) => html`<span class="alert-name">${coin(e.symbol,size)}<b>${e.symbol}${e.unit==='USDT'?'/USDT':''}</b><span>${e.name}</span></span>`;
  const button = (action,label,glyph,id='',disabled=false,cls='') => html`<button type="button" data-act="alert-${action}" data-v="${id}" class="alert-btn ${cls}" ${disabled?'disabled':''}>${glyph?icon(glyph,15):''}${label}</button>`;
  const actions = e => html`<div class="alert-actions">
    ${button('detail','查看详情','',e.id,false,'accent')}
    ${e.read?'':button('read','标记已读','check',e.id,locked()||updating)}
    ${button(e.archived?'restore':'archive',e.archived?'取消归档':'归档',e.archived?'replay':'archive',e.id,locked()||updating)}
  </div>`;

  async function api(path,body) {
    let r,res;
    try {
      r=await fetch('/api/'+path,{cache:'no-store',signal:AbortSignal.timeout(12000),
        ...(body===undefined?{}:{method:'POST',redirect:'error',headers:{'Content-Type':'application/json','X-CSRF-Token':data.csrf},body:JSON.stringify(body)})});
      res=await r.json();
    } catch {
      throw new Error(body===undefined?'本地服务暂不可用，请稍后重试。':'未能确认操作结果，请先刷新并检查记录。');
    }
    if(!r.ok||res.error) throw new Error(res.error||'操作失败，请刷新重试。');
    return res;
  }
  function feedback(message,bad=false) {
    const box=$('#alert-feedback');
    clearTimeout(feedbackTimer);
    box.classList.toggle('bad',bad);
    box.textContent=message;
    box.hidden=false;
    feedbackTimer=setTimeout(()=>{box.hidden=true},bad?7000:3200);
  }
  function bell() {
    const n=data?.unread;
    const el=$('#unread-alerts');
    el.classList.toggle('unread',n>0);
    el.setAttribute('aria-label','未读重大信号 '+(n??'读取中'));
    render(el,html`${icon('bell',18)}${n?html`<b>${n>99?'99+':n}</b>`:''}`);
  }
  function summary(e) {
    return html`<div class="alert-figures">
      ${field('触发价 · '+e.unit,value(e.price,e))}
      ${field(quoteLabel(e),value(e.currentPrice,e))}
      ${field('触发后涨跌',delta(e))}
    </div>`;
  }
  function scores(e) {
    return e.kind==='trend'?html`<div class="alert-scores"><small>收盘确认 · 不计共振评分</small></div>`:
      html`<div class="alert-scores">${[['首次',e.score],['最高',e.peak],[scoreLabel(e),e.currentScore]].map(([k,v])=>html`<span>${k} <b>${points(v)}</b></span>`)}<small>分</small></div>`;
  }
  function card(e) {
    return html`<article class="alert-card ${e.read?'':'unread'}">
      <div class="alert-first">${title(e)}${readFlag(e)}</div>
      <div class="alert-line">${direction(e)}<strong>${phase(e)}</strong>${status(e)}</div>
      <div class="alert-line metadata"><span>${strength(e)}</span><span>${source(e)}</span>
        <time title="首次触发 ${stamp(e.ts)}">${stampShort(e.ts)}</time></div>
      ${summary(e)}${scores(e)}
      <p class="clamp">${e.reason||'触发原因缺失'}</p>
      ${actions(e)}
    </article>`;
  }
  function home() {
    const rows=(data?.events||[]).filter(e=>e.major&&!e.archived)
      .sort((a,b)=>Number(a.read)-Number(b.read)||sorted(a,b));
    const columns=compact.matches?1:tablet.matches?2:3;
    const shown=expanded?rows:rows.slice(0,columns);
    render('#highlights',html`<div class="head">
      ${heading('lightning','重大信号',rows.length)}
      ${data?.unread?html`<button data-act="alert-unread" class="alert-read unread">${data.unread} 未读</button>`:''}
      ${data&&!rows.length?html`<small>暂无未归档的重大信号</small>`:''}
      <div class="alert-links">
        ${rows.length>columns?html`<button data-act="alert-expand" aria-expanded="${expanded}">${expanded?'收起':'展开全部 '+rows.length}${icon(expanded?'upper':'down',14)}</button>`:''}
        <a href="#signals">信号中心${icon('right',14)}</a>
      </div>
    </div>
    ${unavailable()?html`<p class="alert-warning">${unavailable()}</p>`:''}
    ${shown.length?html`<div class="alert-cards" data-total="${shown.length}">${shown.map(card)}</div>`:''}`);
  }

  function select(key,title,choices) {
    return html`<label class="select"><select aria-label="${title}" data-alert-filter="${key}">
      ${Object.entries({'':title,...choices}).map(([v,l])=>html`<option value="${v}" ${filters[key]===v?'selected':''}>${l}</option>`)}
    </select>${icon('down',13)}</label>`;
  }
  function filterBar() {
    const names=Object.fromEntries(assets.map(a=>[a.symbol,a.symbol+' · '+a.name]));
    const days=(key,name)=>html`<label class="alert-date">${name}<input type="date" data-alert-filter="${key}" value="${filters[key]}" aria-label="${name}日期"></label>`;
    return html`<div class="filters">
      ${select('symbol','全部标的',names)}
      ${select('direction','全部方向',{long:'偏多 / 上行',short:'偏空 / 下行',wait:'观望'})}
      ${select('phase','全部类型',{...phases,'40日趋势':'40 日趋势','观察中':'观察中'})}
      ${select('level','首次强度',Object.fromEntries(levels.map(l=>[l,l==='无'?'未定向':l==='趋势'?'价格趋势':l+'信号'])))}
      ${days('from','从')}${days('to','至')}
      ${button('clear','清除筛选','','',false,'plain')}
    </div>`;
  }
  function matches(e) {
    return ['symbol','direction','phase','level'].every(k=>!filters[k]||filters[k]===e[k]) &&
      (!filters.from||dateOf(e.ts)>=filters.from)&&(!filters.to||dateOf(e.ts)<=filters.to);
  }
  function statusMatch(e,v=filters.status) {
    if(v==='unread') return !e.read;
    if(v==='major') return majorUnread(e);
    if(v==='archived') return e.archived;
    return !v || e.status===v;
  }
  const rowsFor = () => (data?.events||[]).filter(e=>matches(e)&&statusMatch(e)).sort(sorted);
  function row(e) {
    return html`<article class="alert-row ${e.read?'':'unread'}">
      <button data-act="alert-detail" data-v="${e.id}" class="alert-record" aria-label="查看 ${e.symbol} ${phase(e)} ${stamp(e.ts)} 的快照">
        <span>${title(e,23)}<time>${stampShort(e.ts)}</time></span>
        <span><span class="alert-line">${direction(e)}<b>${phase(e)}</b></span><small>${strength(e)} · ${source(e)}</small></span>
        <span><span class="alert-line"><b>${value(e.price,e)}</b>${icon('arrow',14)}<b>${value(e.currentPrice,e)}</b></span>
          <small>${e.unit} · ${quoteLabel(e)} ${delta(e)}</small></span>
        <span>${e.kind==='trend'?html`<small>不计分</small>`:html`<b>${points(e.score)}</b> / ${points(e.peak)} / ${points(e.currentScore)}`}
          <small>${e.kind==='trend'?'40 根日线':'首次 / 最高 / '+scoreLabel(e)}</small></span>
        <span><span class="alert-line">${status(e)}</span><span class="alert-line">${readFlag(e)}${e.archived?html`<small>已归档</small>`:''}</span></span>
      </button>${actions(e)}
    </article>`;
  }
  function gaps() {
    const records=data?.gaps||[];
    if(!records.length) return '';
    return html`<details class="panel alert-gaps" data-preserve="gaps">
      <summary>${icon('clock',15)}监控空缺 · ${records.length} 条${icon('down',14)}</summary>
      <p>监控中断时没有新的模拟决策。历史回补仅依据已收盘日线，已保存的提醒可在恢复后继续处理。</p>
      <div>${records.map(g=>html`<div><b>${g.symbol||'全部标的'}</b><time>${stamp(g.start)} — ${g.end?stamp(g.end):'尚未恢复'}</time></div>`)}</div>
    </details>`;
  }
  function center() {
    if(!$('#alert-list')) {
      render('#signals',html`<div class="page-head"><h1>信号中心</h1><span>按首次触发时间排列 · 本地时间</span>
        <a href="#settings" class="alert-btn">${icon('settings',16)}微信提醒</a></div>
        <div id="alert-gaps"></div>
        <section class="panel alert-center">
          <div id="alert-tabs" role="group" aria-label="按状态筛选"></div>
          <div id="alert-filters"></div>
          <div id="alert-list"></div>
        </section>`);
    }
    render('#alert-gaps',gaps());
    render('#alert-filters',filterBar());
    const base=(data?.events||[]).filter(matches);
    const groups={'':'全部信号',major:'未读重大',unread:'未读',active:'持续有效',weakened:'已减弱',invalid:'已失效',reversed:'已反转',paused:'监控暂停',upgraded:'已升级',legacy:'旧版',archived:'已归档'};
    render('#alert-tabs',html`${Object.entries(groups).map(([v,name])=>{
      const n=base.filter(e=>statusMatch(e,v)).length;
      if(['upgraded','legacy'].includes(v)&&!n&&filters.status!==v) return '';
      return html`<button data-act="alert-filter" data-v="${v}" aria-pressed="${filters.status===v}">${name}<b>${n}</b></button>`;
    })}`);
    const rows=rowsFor(), n=rows.filter(e=>!e.read).length;
    const invalidDates=filters.from&&filters.to&&filters.to<filters.from;
    render('#alert-list',html`
      ${unavailable()?html`<p class="alert-warning">${unavailable()}</p>`:''}
      <div class="alert-bulk"><span role="status">${invalidDates?'结束日期早于开始日期':html`共 <b>${rows.length}</b> 条 · ${n} 未读`}</span>
        ${button('batch','筛选结果标记已读','check','',!n||locked()||updating)}
      </div>
      ${rows.length?html`<div class="alert-header"><div><span>标的 / 触发时间</span><span>信号 / 来源</span><span>触发价 → 最新价</span><span>共振评分</span><span>当前状态</span></div><span>操作</span></div>
        ${rows.slice(0,limit).map(row)}
        ${rows.length>limit?html`<button data-act="alert-more" class="more">查看更多 · 还剩 ${rows.length-limit} 条${icon('down',14)}</button>`:''}`:
        data?empty(data.events.length?'未找到匹配的信号':'还没有信号记录',data.events.length?'可以清除筛选或切换状态。':'模拟器运行期间触发的共振与价格趋势会保存在这里。'):''}
    `);
  }
  function reset(status='') {
    for(const key in filters) filters[key]='';
    filters.status=status;
    limit=30;
    // Form controls retain their own state. Force defaults even if markup is unchanged.
    if($('#alert-filters')) delete $('#alert-filters')._rendered;
  }
  async function mark(action,id) {
    if(locked()||updating) return;
    const ids=id?[id]:rowsFor().filter(e=>!e.read).map(e=>e.id);
    if(!ids.length) return;
    if(!id&&!confirm('将筛选结果中全部 '+ids.length+' 条未读信号标为已读？包含尚未展开的记录。')) return;
    updating=true;
    repaint();
    try {
      for(let i=0;i<ids.length;i+=500) await api('alerts',{action,ids:ids.slice(i,i+500)});
      feedback(action==='read'?'已标记 '+ids.length+' 条已读':action==='archive'?'已归档，可在信号中心恢复。':'已取消归档。');
    } catch(err) {feedback(err.message,true)}
    finally {updating=false; await refresh()}
  }

  // Only the response for this id may populate a detail window. In particular,
  // a missing field must never fall back to an account or a chart from /api/state.
  function marketSnapshot(e,bars) {
    const b=bars?.at(-1);
    if(!b) return emptyField('触发时 K 线与技术指标');
    const p=n=>value(n,e);
    return html`<section class="alert-market">
      <div class="cut"><h3>${icon('watch',16)} 日 K 快照</h3><small>${b.date} · ${b.complete?'已收盘':'尚未收盘'}</small></div>
      <div id="alert-candles"></div>
      <div class="alert-facts">${field('开盘',p(b.open))}${field('最高',p(b.high))}${field('最低',p(b.low))}${field(b.complete?'收盘':'最新',p(b.close))}</div>
      <details class="evidence"><summary>${icon('right',14)}技术指标<small>RSI ${decimal(b.rsi)} · ATR ${p(b.atr)}</small></summary>
        ${detailList([['MA 5 / 10',p(b.ma5)+' / '+p(b.ma10)],['MA 20 / 60',p(b.ma20)+' / '+p(b.ma60)],['BOLL 上轨',p(b.boll_up)],['BOLL 下轨',p(b.boll_low)],
          ['MACD',p(b.macd)],['RSI 14',decimal(b.rsi)],['ATR 14',p(b.atr)],['量比',decimal(b.vol_ratio)],['支撑位',p(b.support)],['阻力位',p(b.resistance)],
          ['近 5 日',pct(b.ret5)],['近 20 日',pct(b.ret20)],['形态',b.pattern||'—'],['行情来源',b.source]])}
      </details>
    </section>`;
  }
  function evidence({event:e,snapshot:s={}}) {
    const v=s.signal,m=s.major,g=v?.crowd?.grade;
    const t=m?.direction==='up'?'上行':m?.direction==='down'?'下行':'未定向';
    const conflict=m&&((t==='上行'&&v?.direction==='short')||(t==='下行'&&v?.direction==='long'));
    return html`<div class="alert-overview">
      ${marketSnapshot(e,s.bars)}
      <section class="alert-reason">
        <h3>触发依据 · ${source(e)}</h3>
        <p>${e.reason||'原始说明缺失。'}</p>
        ${m?html`<div><h3>40 日趋势 · ${t}</h3><p>${m.detail}</p></div>`:emptyField('40 日趋势')}
        ${v?html`<div><h3>逆向共振 · ${directions[v.direction]||'缺失'} ${v.phase||''} ${modeTag(v.judge)}</h3>
          ${v.reason&&v.reason!==e.reason?html`<p>${v.reason}</p>`:''}
          ${conflict?html`<p class="warn">价格趋势和逆向共振方向不同，尚不能据此确认反转。</p>`:''}
          ${v.modelNote?html`<p>DeepSeek 原话 · ${v.modelNote}</p>`:v.judge==='deepseek'?emptyField('DeepSeek 原话'):html`<small>没有 DeepSeek 复核记录</small>`}
          ${v.invalidation?html`<p>失效条件 · ${v.invalidation}</p>`:''}
        </div>`:emptyField('散户裁决与理由')}
      </section>
    </div>
    ${v?.phases?.length?html`<div class="alert-overview">
      <section>${phaseMeter(v,true)}
        ${v.phases.some(p=>finite(p.riskOn))?html`<p>极端高潮与阴跌分别按量价 55%、行为 45% 加权。实质增持多仓人数分别为 ${v.phases[0]?.riskOn??'—'}、${v.phases[1]?.riskOn??'—'} 人。</p>`:''}
        ${s.components?.length?s.components.map(c=>html`<p>${c.phase} · 量价 ${decimal(c.market,1)} / 55 · 行为 ${decimal(c.behavior,1)} / 45<br>价格条件${c.priceGate?'通过':'未通过'} · 人群条件${c.crowdGate?'通过':'未通过'}</p>`):emptyField('偏空分项评分')}
      </section>
      <section><h3>偏多阶段评分 · 独立于裁决</h3>${g?gradeBreakdown(g):emptyField('分项评分')}</section>
    </div>`:emptyField('共振评分依据')}`;
  }
  function traders({event:e,snapshot:s={}}) {
    const people=s.traders||[], votes=s.votes||[], moods=new Map();
    for(const v of votes) if(v.mood) moods.set(v.mood,1+(moods.get(v.mood)||0));
    const positions=people.filter(p=>p.positions?.some(x=>x.symbol===e.symbol));
    return html`<section class="alert-evidence">
      ${s.signal?.counts?opinionMeter(s.signal.counts):emptyField('操作统计')}
      ${s.removed?.length?html`<p>仍在自选移除期 · ${s.removed.map(v=>people.find(p=>p.id===v.id)?.name||v.id).join('、')}。已参与决策者不会重复计入。</p>`:''}
      ${moods.size?html`<h3>决策时情绪分布</h3><div class="alert-facts">${[...moods].map(([k,v])=>field(k,v+' 人'))}</div>`:emptyField('情绪分布')}
      ${people.length?html`<details class="evidence">
        <summary>${icon('right',14)}触发时持仓 · ${e.symbol}<small>${positions.length} 人持仓 / ${people.length} 个账户</small></summary>
        <div class="alert-holdings">${people.map(p=>{
          const pos=p.positions?.find(x=>x.symbol===e.symbol);
          return html`<div>${face(p,22)}<b>${p.name||p.id}</b><small>${p.mood}</small><span>${pos?weight(pos.weight):p.positions?'空仓':'缺失'}</span></div>`;
        })}</div>
      </details>`:emptyField('账户仓位')}
      <h3>参与本次判断的决策</h3>
      ${votes.length?votes.map(v=>{
        const p=people.find(p=>p.id===v.id);
        return html`<article class="decision">
          <div class="cut"><div class="byline">${face(v,26)}<b>${p?.name||v.id}</b>${badge(v.action)}<span>${stamp(v.ts)}</span></div>${modeTag(v.engine)}</div>
          <p>${v.text||'发言缺失'}</p>${selfReport(v)}
          <div class="byline"><span>情绪 · ${v.mood||'—'}</span><span>决策前 · ${weight(v.before)}</span><span>决策后 · ${weight(v.weight)}</span><span>多仓变化 · ${pct(v.longDelta)}</span><span>模拟成交额 · ${decimal(v.turnover)} USD</span></div>
        </article>`;
      }):emptyField('散户决策')}
    </section>`;
  }
  function discussion({snapshot:s={}}) {
    const info=s.social, rows=s.comments?.length?s.comments:info?.examples||[];
    return html`<section class="alert-evidence">
      ${info?html`<h3>${info.status||'公开市场情绪'} · ${stampShort(info.cutoff)} 前 72 小时</h3>
        <p>${info.quality||info.summary}</p>
        <div class="alert-facts">${field('有效消息',info.sample)}${field('独立账号',info.authors)}${field('原帖',info.posts)}${field('回复',info.replies)}</div>
        ${info.metrics?.length?html`<div class="alert-metrics">${info.metrics.map(m=>html`<div class="social-measure">
          <span>${m.label}</span><span class="social-track"><i style="width:${finite(m.pct)?Math.min(100,Math.max(0,m.pct)):0}%"></i></span>
          <span>${m.count} 人</span><b>${finite(m.pct)?decimal(m.pct,1)+'%':'—'}</b>
        </div>`)}</div>`:''}
      `:emptyField('公开市场情绪统计')}
      <h3>已保存的公开原帖和回复 · ${rows.length} 条</h3>
      ${rows.length?html`<div id="alert-comments"></div>`:emptyField('公开讨论原文')}
      ${s.news?.length?html`<details class="evidence"><summary>${icon('right',14)}同期情报与评论 · ${s.news.length} 篇</summary>
        ${s.news.map(n=>article(n,true))}</details>`:emptyField('同期情报')}
    </section>`;
  }
  function moreComments() {
    const s=selected.data.snapshot||{},rows=s.comments?.length?s.comments:s.social?.examples||[];
    if(!rows.length) return;
    selected.n+=20;
    render('#alert-comments',html`${rows.slice(0,selected.n).map(r=>html`<article class="decision">
      <div class="byline">${link(r.url,r.source)}<span>${r.kind==='reply'?'回复':'原帖'}</span>
        <span>${r.timeBasis==='observed'?'首次采集':'发布'} · ${stamp(r.ts)}</span></div>
      <p dir="auto">${r.text||'原文缺失'}</p></article>`)}
      ${rows.length>selected.n?button('comments','继续查看原文','down'):''}`);
  }
  function follow({event:e,timeline,performance}) {
    return html`<section class="alert-evidence">
      <h3>触发后价格表现 · ${inCurrency(e.price,e)} 起算</h3>
      ${performance?.length?html`<div class="alert-scroll"><table>
        <thead><tr><th>日线</th><th>截至</th><th>价格涨跌</th><th>最大有利变动</th><th>最大不利变动</th></tr></thead>
        <tbody>${performance.map(p=>html`<tr><td>${p.days} 根</td><td>${p.date||'—'}</td>
          ${[p.change,p.favorable,p.adverse].map(v=>html`<td class="${tone(v)}">${pct(v)}</td>`)}</tr>`)}</tbody></table></div>
        <small>从触发日之后的第一根完整日线开始计算。涨跌按标的收盘价计算，有利与不利按触发方向统计期间最高价和最低价。缺少行情、尚未走完的周期或不适用的指标以「—」显示。</small>`:emptyField('收盘记录')}
      <h3>事件时间线</h3>
      ${timeline?.length?html`<ol class="alert-timeline">${timeline.map(t=>html`<li>
        <div class="byline"><b>${t.action||labels[t.status]}</b><time>${stamp(t.ts)}</time>
          ${finite(t.score)?html`<span>${points(t.score)} 分</span>`:''}${finite(t.price)?html`<span>${inCurrency(t.price,e)}</span>`:''}
        </div><p>${t.reason}</p></li>`)}</ol>`:emptyField('事件时间线')}
    </section>`;
  }
  function detailTab(tab) {
    const sections={evidence:['触发快照',evidence],traders:['散户与仓位',traders],social:['公开情绪',discussion],follow:['时间线与表现',follow]};
    if(!selected?.data||!Object.hasOwn(sections,tab)) return;
    chart?.destroy();
    chart=null;
    render('#alert-section-tabs',html`${Object.entries(sections).map(([k,[label]])=>html`<button data-act="alert-tab" data-v="${k}" aria-pressed="${tab===k}">${label}</button>`)}`);
    render('#alert-section',sections[tab][1](selected.data));
    if(tab==='social') {selected.n=0;moreComments()}
    if(tab==='evidence'&&$('#alert-candles')&&window.LeekChart) {
      const {snapshot:{bars},event:e}=selected.data;
      chart=new LeekChart($('#alert-candles'));
      chart.set({bars,symbol:e.symbol,currency:e.unit,range:60,ma:finite(bars.at(-1).ma5),macd:finite(bars.at(-1).macd),volume:true});
    }
    modal.scrollTop=0;
  }
  async function detail(id) {
    const job={id};
    selected=job;
    render(modal,html`<div class="head"><h2 id="alert-title">${icon('lightning',18)}信号详情</h2>
      ${button('close','关闭','close')}</div><div class="modal-body" id="alert-body">正在读取触发快照…</div>`);
    if(!modal.open) modal.showModal();
    try {
      const result=await api('alerts/'+id);
      if(selected!==job||!modal.open) return;
      const e=result.event;
      job.data=result;
      if(!result.snapshot) result.snapshot={};
      render('#alert-body',html`<div class="alert-first">${title(e,30)}
        <div class="alert-line">${direction(e)}<b>${phase(e)}</b>${status(e)}</div></div>
        <div class="alert-meta"><span>首次触发 ${stamp(e.ts)}</span><span>${strength(e)}</span><span>${source(e)}</span>${scores(e)}</div>
        ${result.snapshot.observedAt&&result.snapshot.observedAt!==e.ts?html`<small>快照采集于 ${stamp(result.snapshot.observedAt)}。散户与公开讨论均按采集时刻记录。</small>`:''}
        <div class="alert-detail-prices">${summary(e)}
          <div><small>详情读取时行情 · ${stamp(e.asof)}</small><small>记录更新 · ${stamp(e.updated)}</small></div></div>
        ${e.source==='legacy'||e.status==='legacy'?html`<p class="alert-warning">旧版仅保存部分字段，缺失的证据没有补算。</p>`:''}
        ${e.source==='backfill'?html`<p class="alert-warning">根据历史收盘价回补，没有补写散户决策。</p>`:''}
        <div id="alert-section-tabs" class="subnav"></div><div id="alert-section"></div>
      `);
      detailTab('evidence');
    } catch {
      if(job===selected) render('#alert-body',html`记录读取失败。${button('detail','重试','refresh',id)}`);
    }
  }
  modal.addEventListener('close',()=>{
    chart?.destroy();
    chart=null;
    selected=null;
    render(modal,'');
  });
  modal.addEventListener('click',event=>{
    if(event.target!==modal) return;
    const r=modal.getBoundingClientRect();
    if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom) modal.close();
  });

  // WeChat form and delivery history refresh separately. An unsaved key exists
  // only in the password input and the body of the explicit save request.
  function scope(name,items,c) {
    return html`<div class="notify-choices">${Object.entries(items).map(([v,l])=>html`<label>
      <input type="checkbox" name="${name}" value="${v}" ${c[name].includes(v)?'checked':''}>
      ${name==='symbols'?coin(v,20):''}<span>${l}</span>
    </label>`)}</div>`;
  }
  function form(c) {
    const toggle=(k,label)=>html`<label class="notify-toggle">${label}<input type="checkbox" role="switch" name="${k}" ${c[k]?'checked':''}></label>`;
    const names=Object.fromEntries(assets.map(a=>[a.symbol,a.symbol+' · '+a.name]));
    return html`<fieldset id="notify-fields">
      <section>
        <div class="notify-lead">${toggle('enabled','开启微信提醒')}</div>
        <p>通过 Server酱 Turbo 发送。只要模拟器在运行，关闭网页后也会继续监控。</p>
        <div class="cut"><label for="notify-key">SendKey</label>
          ${c.hasKey?html`<small>已保存 · ${c.maskedKey}</small>`:link('https://sct.ftqq.com/sendkey/','获取 SendKey','notify-link')}</div>
        <div class="notify-key"><input id="notify-key" type="password" autocomplete="new-password" spellcheck="false" autocapitalize="none" maxlength="128" placeholder="${c.hasKey?'输入新密钥以更换，留空保留原密钥':'填写以 SCT 开头的 SendKey'}">
          ${c.hasKey?button('remove-key','移除密钥','','',false,'danger'):''}
          ${button('test','发送测试通知','chat','',!c.hasKey||c.keyInvalid)}
        </div>
        <small>先保存密钥再测试。测试会真实发送，忽略开关和免打扰时间。</small>
      </section>
      <section>
        <div class="cut"><h3>提醒标的</h3>${button('all','全选 / 清空','','symbols',false,'plain')}</div>
        ${scope('symbols',names,c)}
        <div class="cut"><h3>逆向共振类型</h3>${button('all','全选 / 清空','','phases',false,'plain')}</div>
        ${scope('phases',phases,c)}
        <label class="notify-score">最低共振评分 <small>80 – 100 分</small>
          <input type="number" name="minScore" required min="80" max="100" step="0.1" value="${c.minScore}">
        </label>
        <small>提醒有效强方向和中弱升级。观望或方向冲突时不推送。</small>
        <div class="notify-flags">
          ${toggle('trend','40 日价格趋势启动')}${toggle('reversal','重大方向反转')}
          ${toggle('invalidation','重大信号失效')}${toggle('rules','允许规则推演共振')}
        </div>
        <small>40 日趋势独立于共振评分。使用规则模式时，需允许规则推演才能收到共振提醒。</small>
      </section>
      <section>
        <div class="cut"><h3>免打扰时间 <small>北京时间</small></h3>${button('quiet','清空','','',false,'plain')}</div>
        <div class="notify-quiet"><input type="time" name="quietStart" aria-label="免打扰开始" value="${c.quietStart}">至
          <input type="time" name="quietEnd" aria-label="免打扰结束" value="${c.quietEnd}"></div>
        <small>支持跨夜，期间收到的提醒延后发送。两项留空表示全天接收。</small>
        <label for="notify-dashboard">看板地址 <small>可选</small></label>
        <input type="url" name="dashboard" id="notify-dashboard" placeholder="https://example.com/#signals" autocomplete="off" maxlength="300" value="${c.dashboard}">
        <small>仅填写手机可安全访问的 HTTPS 公网域名地址，无账号和查询参数。留空时不附链接。</small>
      </section>
      <div class="notify-save"><span id="notify-dirty" role="status"></span><button class="alert-btn primary" type="submit">保存设置</button></div>
    </fieldset>`;
  }
  function records(c) {
    const states={pending:'待发送',retry:'等待重试',sending:'发送中',sent:'已受理',failed:'发送失败',uncertain:'结果不确定',cancelled:'已取消'};
    return html`<div class="head">${heading('clock','最近推送',c.records.length)}${button('reload','刷新','refresh','',false,'plain')}</div>
      <p>最近 50 条任务。已受理表示 Server酱接受请求，请在微信核对送达情况。</p>
      ${c.records.length?html`<div class="notify-records">${c.records.map(r=>html`<article>
        <div class="cut"><span class="badge ${r.state==='sent'?'up':r.state==='failed'?'dn':r.state==='cancelled'?'muted':'warn'}">${states[r.state]||r.state}</span><time>${stamp(r.ts)}</time></div>
        <h3>${r.title}</h3>
        ${r.reason?html`<p>${r.reason}</p>`:''}
        ${r.nextAt?html`<small>下次尝试 · ${stamp(r.nextAt)}</small>`:''}
        <div class="byline"><span>尝试 ${r.attempts} 次</span>
          ${finite(r.http)?html`<span>HTTP ${r.http}</span>`:''}${finite(r.code)?html`<span>code ${r.code}</span>`:''}${r.pushid?html`<span>pushid ${r.pushid}</span>`:''}
          ${['failed','uncertain'].includes(r.state)?button('retry','手动重试','refresh',r.id,locked()||saving||dirty||!c.hasKey||c.keyInvalid):''}
        </div>
      </article>`)}</div>`:empty('暂无推送记录','保存 SendKey 后，可先发送一条测试通知。')}`;
  }
  function settings() {
    if(!$('#notify-form')) {
      render('#settings',html`<div class="page-head"><h1>微信提醒</h1><span id="notify-state"></span>
        <a class="alert-btn" href="#signals">${icon('lightning',16)}信号中心</a></div>
        <div id="notify-message" role="status"></div>
        <div class="notify-layout"><form class="panel" method="post" autocomplete="off" id="notify-form"></form>
          <aside class="panel" id="notify-history"></aside></div>`);
      $('#notify-form').addEventListener('submit',save);
      $('#notify-form').addEventListener('input',edit);
      void loadSettings();
    }
    const fields=$('#notify-fields');
    if(fields) fields.disabled=locked()||saving;
    if(config) render('#notify-history',records(config));
  }
  function edit() {
    dirty=true;
    $('#notify-dirty').textContent='有未保存的更改';
    $('[data-act="alert-test"]').disabled=true;
    if(config) render('#notify-history',records(config));
  }
  async function loadSettings() {
    const id=++configId;
    try {
      const next=await api('notify');
      if(page!=='settings'||id!==configId) return;
      config=next;
      const status=next.keyInvalid?'密钥无效，请更换':!next.hasKey?'未配置 SendKey':next.enabled?'提醒已开启':'提醒已关闭';
      render('#notify-state',html`<span class="badge ${next.keyInvalid?'warn':next.enabled?'up':'muted'}">${status}</span>`);
      render('#notify-message',unavailable()?html`<p class="alert-warning">${unavailable()}</p>`:'');
      if(!dirty&&!saving) render('#notify-form',form(next));
      settings();
    } catch {
      if(page!=='settings'||id!==configId) return;
      render('#notify-message',html`<p class="alert-warning">设置读取失败。${button('reload','重试','refresh')}</p>`);
    }
  }
  async function request(action,body,msg,reset=false) {
    if(locked()||saving) return;
    saving=true;
    settings();
    try {
      await api('notify'+action,body);
      if(reset&&page==='settings') {
        dirty=false;
        $('#notify-dirty').textContent='';
        delete $('#notify-form')._rendered;
      }
      feedback(msg);
    } catch(err) {feedback(err.message,true)}
    finally {
      saving=false;
      if(page==='settings') {settings();await loadSettings()}
    }
  }
  function save(event) {
    event.preventDefault();
    if(locked()||saving) return;
    const body={},fields=new FormData(event.target);
    for(const k of ['enabled','invalidation','reversal','trend','rules']) body[k]=fields.has(k);
    for(const k of ['symbols','phases']) body[k]=fields.getAll(k);
    for(const k of ['quietStart','quietEnd','dashboard']) body[k]=fields.get(k).trim();
    body.minScore=Number(fields.get('minScore'));
    const key=$('#notify-key');
    body.sendKey=key.value.trim();
    key.value='';
    if(body.enabled&&!body.sendKey&&!config.hasKey) {
      $('#notify-key').focus();
      return feedback('开启前请先填写 SendKey。',true);
    }
    void request('',body,'微信提醒设置已保存。',true);
  }
  function repaint() {
    bell();
    if(page==='board') home();
    if(page==='signals') center();
    if(page==='settings') settings();
  }
  async function refresh() {
    const id=++requestId;
    try {
      const next=await api('alerts');
      if(requestId!==id) return;
      if(!Array.isArray(next.events)||!next.csrf) throw new Error();
      disconnected=false;
      data=next;
    } catch {
      if(requestId!==id) return;
      disconnected=true;
    }
    repaint();
    if(page==='settings') void loadSettings();
  }
  function clearKey() {
    const input=$('#notify-key');
    if(input) input.value='';
  }
  window.addEventListener('pagehide',clearKey);
  function route(next,list) {
    const changed=next!==page;
    if(page==='settings'&&changed) {
      clearKey();
      configId++;
      config=null;
      dirty=false;
      render('#settings','');
    }
    page=next;
    assets=list;
    if(changed) repaint();
  }

  document.addEventListener('change',event=>{
    const key=event.target.dataset.alertFilter;
    if(!key||!Object.hasOwn(filters,key)) return;
    filters[key]=event.target.value;
    limit=30;
    center();
    $('[data-alert-filter="'+key+'"]')?.focus({preventScroll:true});
  });
  document.addEventListener('click',event=>{
    const el=event.target.closest('[data-act^="alert-"]');
    if(!el) return;
    const v=el.dataset.v,id=Number(v),name=el.dataset.act.slice(6);
    switch(name) {
      case 'unread':
        reset('major');
        if(page==='signals') {center();window.scrollTo(0,0)}
        else location.hash='signals';
        break;
      case 'expand':expanded=!expanded;home();break;
      case 'filter':filters.status=v;limit=30;center();break;
      case 'clear':reset();center();break;
      case 'more':limit+=30;center();break;
      case 'detail':void detail(id);break;
      case 'close':modal.close();break;
      case 'comments':moreComments();break;
      case 'tab':detailTab(v);break;
      case 'batch':void mark('read');break;
      case 'read':case 'archive':case 'restore':void mark(name,id);break;
      case 'reload':void loadSettings();break;
      case 'all': {
        const choices=$('#notify-form').elements.namedItem(v);
        const inputs=choices?.tagName?[choices]:[...choices];
        const check=inputs.some(input=>!input.checked);
        inputs.forEach(input=>input.checked=check);
        edit();break;
      }
      case 'quiet':{
        for(const k of ['quietStart','quietEnd']) $('#notify-form').elements[k].value='';
        edit();break;
      }
      case 'remove-key':
        if(confirm('移除已保存的 SendKey 并关闭微信提醒？待发送任务会取消，未保存的修改会丢弃。')) {
          clearKey();
          void request('',{removeKey:true},'密钥已移除，微信提醒已关闭。',true);
        }
        break;
      case 'test':
        if(!dirty) void request('/test',{},'测试任务已加入队列，请查看最近推送。');
        break;
      case 'retry': {
        const r=config.records.find(r=>r.id===id);
        if(!dirty&&r&&(r.state!=='uncertain'||confirm('服务商可能已经收到上一次请求，再试可能产生重复消息。仍要重试吗？')))
          void request('/retry',{id},'已加入重试队列。');
        break;
      }
    }
  });
  compact.addEventListener('change',()=>{if(page==='board') home()});
  tablet.addEventListener('change',()=>{if(page==='board') home()});
  render('#alert-settings',icon('settings',19));
  bell();
  return {route,refresh};
};
