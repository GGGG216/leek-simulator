(() => {

  'use strict';
  const $ = (selector,scope=document) => scope.querySelector(selector);
  const dialog = $('#detail');
  const tabs = {board:'实时看板',profiles:'散户档案',news:'情报库',replay:'历史回放'};
  const tabIcons = {board:'board',profiles:'people',news:'news',replay:'replay'};
  const directions = {long:'看多',short:'看空',wait:'观望'};
  const actions = {buy:'买入',hold:'未动',sell:'卖出'};
  const sectors = {crypto:'加密货币',gold:'黄金',hk:'港股',chips:'半导体',us:'美股'};
  const labels = {ma:'MA',boll:'BOLL',volume:'VOL',macd:'MACD',structure:'形态'};
  const ranges = {30:'30 日',60:'60 日',120:'120 日',250:'250 日'};
  const f = {feed:'current',action:'',limit:12,profile:'',plan:'',sort:'',sector:'',query:'',newsQuery:'',comments:'',newsLimit:16,watchSort:0};
  const chartOpts = {range:60, period:'1d', ma:true, boll:false, macd:false, volume:true, structure:false};
  let state, page, selected='BTC', loading=false, lastPoll, lastData='', error='', modal, chart, fullChart;
  const skillCache = new Map(), openNews = new Set();
  // Interpolations are escaped, including attribute values. Only markup created here or by Glyph is trusted.
  class Safe {
    constructor(content) {this.content=content}
  }
  function encode(value) {
    if (value instanceof Safe) return value.content;
    if (Array.isArray(value)) return value.map(encode).join('');
    return String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  function html(parts,...args) {
    return new Safe(parts.reduce((s,p,i)=>s+p+encode(args[i]),''));
  }
  function render(el,markup) {
    if (typeof el==='string') el=$(el);
    const content=encode(markup);
    if (el._rendered!==content) {
      // Preserve keyboard focus when refreshed data replaces rows.
      const active=el.contains(document.activeElement)?document.activeElement:null;
      const key=active?.dataset.act?JSON.stringify(active.dataset):null;
      const expanded=[...el.querySelectorAll('details[data-preserve][open]')].map(d=>d.dataset.preserve);
      el.innerHTML=content;
      if (expanded.length) el.querySelectorAll('details[data-preserve]').forEach(d=>{
        d.open=expanded.includes(d.dataset.preserve);
      });
      el._rendered=content;
      if (key) {
        [...el.querySelectorAll('[data-act]')].find(item=>JSON.stringify(item.dataset)===key)?.focus({preventScroll:true});
      }
    }
  }
  function link(url,caption,cls='') {
    try {
      const u = new URL(url);
      if (u.protocol==='https:' && !u.username && !u.password)
        return html`<a class="${cls}" target="_blank" rel="noreferrer noopener" href="${u.href}">${caption}${icon('outside',14)}</a>`;
    } catch {}
    return html`<span class="${cls}">${caption}</span>`;
  }
  const icon=(name,size)=>new Safe(Glyph.icon(name,size));
  const coin=(symbol,size)=>new Safe(Glyph.asset(symbol,size));
  const face=(t,size)=>new Safe(Glyph.avatar(t.id,size));
  const finite=Number.isFinite;
  const count=v=>finite(v) ? Math.max(0,Math.floor(v)) : 0;
  const bounded=v=>finite(v) ? Math.max(0,Math.min(100,Math.round(v))) : 0;
  const decimal=(n,places=2)=>finite(n) ? n.toLocaleString('en-US',{minimumFractionDigits:places,maximumFractionDigits:places}) : '—';
  const price=(v,sym=selected)=>decimal(v,sym==='PEPE'?8:2);
  const pct=(v,d=2)=>finite(v)?`${v>0?'+':''}${decimal(v*100,d)}%`:'—';
  const weight=v=>finite(v)?`${v<0?'空 ':v>0?'多 ':''}${decimal(Math.abs(v)*100,1)}%`:'—';
  const tone=x=>x>0?'up':x<0?'dn':'';
  const engine=mode=>mode==='deepseek'?'DeepSeek':mode==='rules'?'本地规则':mode || '待定';
  const cadence=m=>m%1440===0?`${m/1440} 天`:m%60===0?`${m/60} 小时`:`${m} 分钟`;
  const compactVolume=v=>!finite(v)?'—':v>=1e9?`${decimal(v/1e9)}B`:v>=1e6?`${decimal(v/1e6)}M`:v>=1e3?`${decimal(v/1e3)}K`:decimal(v);
  const stamp=ts=>{
    const d=new Date(ts*1000);
    if (!finite(ts)||!ts||!finite(+d)) return '—';
    const p=n=>String(n).padStart(2,'0');
    return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  };
  function relative(ts) {
    if(!ts) return '—';
    const delta=Date.now()/1000-ts, n=Math.abs(delta);
    const s=n<60?'不到 1 分钟':n<3600?`${Math.floor(n/60)} 分钟`:n<86400?`${Math.floor(n/3600)} 小时`:`${Math.floor(n/86400)} 天`;
    return delta>=0&&n<60?'刚刚':n>86400*7?stamp(ts).slice(0,10):s+(delta>=0?'前':'后');
  }
  const time=ts=>html`<time data-ts="${ts}" title="${stamp(ts)}">${relative(ts)}</time>`;
  const empty=(title,desc='')=>html`<div class="empty">${icon('stack',25)}<strong>${title}</strong><small>${desc}</small></div>`;
  const heading=(name,title,count)=>html`<h2>${icon(name,19)}${title}${count!=null?html`<span class="count">${count}</span>`:''}</h2>`;
  const button=(act,name,label,value='',cls='square')=>html`<button data-act="${act}" data-v="${value}" class="${cls}" title="${label}" aria-label="${label}">${icon(name)}</button>`;
  const badge=action=>{
    const key=Object.hasOwn(actions,action)?action:'hold';
    return html`<span class="badge ${key}">${icon(key,14)}${actions[key]}</span>`;
  };
  function select(key,title,options) {
    return html`<label class="select"><select aria-label="${title}" data-filter="${key}">${Object.entries(options).map(([id,label])=>html`<option value="${id}" ${id===f[key]?'selected':''}>${label}</option>`)}</select>${icon('down',13)}</label>`;
  }
  const search=(key,title)=>html`<label class="search">${icon('search',16)}<input data-search="${key}" type="search" aria-label="${title}" placeholder="${title}" value="${f[key]}"></label>`;
  const modeTag=mode=>html`<span class="mode ${mode==='deepseek'?'ai':''}">${icon(mode==='deepseek'?'bot':'code',15)}${engine(mode)}</span>`;
  const current=()=>state.assets.find(a=>a.symbol===selected)||{};
  const findTrader=id=>state.traders.find(t=>t.id===id);
  const sectorName=id=>state.sectors.find(s=>s.id===id)?.name||sectors[id]||id;
  const assetBtn=symbol=>html`<button class="ticker" data-act="asset" data-v="${symbol}">${symbol}</button>`;
  const titleLine=(title,desc)=>html`<div class="page-head"><h1>${title}</h1><span>${desc}</span></div>`;
  function spark(bars,idx) {
    const values=(bars||[]).slice(-36).map(b=>b.close).filter(finite);
    if (values.length<2) return html`<span></span>`;
    const min=Math.min(...values), height=Math.max(...values)-min;
    const points=values.map((v,i)=>`${(i*80/(values.length-1)).toFixed(2)},${height?(25-22*(v-min)/height).toFixed(2):14}`).join(' ');
    return html`<svg aria-hidden="true" class="spark" viewBox="0 0 80 30" preserveAspectRatio="none"><defs><linearGradient id="shade${idx}" x2="0" y2="1"><stop stop-color="currentColor" stop-opacity=".24"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs><polygon points="0,30 ${points} 80,30" fill="url(#shade${idx})"/><polyline points="${points}" stroke="currentColor" stroke-linejoin="round" fill="none" stroke-width="1.55" vector-effect="non-scaling-stroke"/></svg>`;
  }
  function watch() {
    const offset=$('.symbols')?.scrollLeft||0;
    const items=[...state.assets];
    const order=['默认顺序','涨幅优先','跌幅优先'][f.watchSort];
    if (f.watchSort) items.sort((a,b)=>!finite(a.change)?1:!finite(b.change)?-1:(f.watchSort===1?1:-1)*(b.change-a.change));
    render('#watch-head',html`${heading('watch','行情列表',items.length)}
      <button class="soft" data-act="sort" title="切换排序">${icon('sort',15)}${f.watchSort?order:'排序'}</button>`);
    render('#watch-list',items.length?html`<div class="list-key"><span>标的</span><span>走势</span><span>现价 / 涨跌幅</span></div>
      <div class="symbols">${items.map((a,i)=>html`
        <button class="symbol ${tone(a.change)}" aria-pressed="${a.symbol===selected}" data-act="asset" data-v="${a.symbol}" title="${a.name} · ${a.source||'等待行情'} · ${stamp(a.asof)}${a.stale?' · 延迟':''}">
          <span class="identity">${coin(a.symbol,31)}<span><b>${a.symbol}</b><small>${a.name}</small></span></span>
          ${spark(a.bars,i)}
          <span class="num"><b>${price(a.price,a.symbol)}</b><small>${pct(a.change)}</small></span>
        </button>`)}</div>`:empty('等待行情'));
    if ($('.symbols')) $('.symbols').scrollLeft=offset;
  }
  function market(root,expanded=false) {
    const a=current(), bars=a.bars||[], b=bars.at(-1)||{};
    const field=(label,value,cls='')=>html`<div class="${cls}"><small>${label}</small><b>${value}</b></div>`;
    render($('.quote',root),html`<div class="price-block">
      <div class="pair">${coin(a.symbol,24)}<strong>${a.symbol || '等待行情'}</strong><span>${a.name}</span></div>
      <div class="last"><strong>${price(a.price)}</strong><span class="currency">${a.unit}</span><b class="delta ${tone(a.change)}">${pct(a.change)}</b></div>
      </div><div class="day-stats">${field('开盘',price(b.open),'open')}${field('最高',price(b.high))}${field('最低',price(b.low))}${field('成交量',compactVolume(b.volume),'vol')}</div>`);
    render($('.controls',root),html`<div class="ranges" aria-label="最近交易日"><b>日 K</b>${Object.entries(ranges).map(([n,label])=>html`<button data-act="range" data-v="${n}" aria-pressed="${Number(n)===chartOpts.range}">${label}</button>`)}</div>
      <div class="indicators" aria-label="技术指标">${Object.entries(labels).map(([k,v])=>html`<button data-act="indicator" data-v="${k}" aria-pressed="${chartOpts[k]}">${v}</button>`)}</div>
      <div class="toolbar">${button('reset','refresh','重置缩放')}${button(expanded?'close':'expand',expanded?'collapse':'expand',expanded?'退出大图':'放大图表')}</div>`);
    const plot=$('.plot',root);
    if (!bars.length || !window.LeekChart) {
      (expanded?fullChart:chart)?.destroy();
      if (expanded) fullChart=null; else chart=null;
      render(plot,empty(bars.length?'图表加载失败':'等待日线行情','下次同步时将自动更新'));
    } else {
      if (!plot.querySelector('canvas')) {
        plot.replaceChildren(); delete plot._rendered;
        if (expanded) fullChart=new LeekChart(plot);
        else chart=new LeekChart(plot);
      }
      (expanded?fullChart:chart).set({...chartOpts,bars,currency:a.unit,symbol:a.symbol});
    }
    render($('.foot',root),html`<span title="${a.source} · ${stamp(a.asof)}" class="source"><i class="dot ${a.stale||!a.asof?'warn':''}"></i>${a.stale?'延迟 · ':''}${a.source||'等待行情'}<time>${a.asof?stamp(a.asof).slice(5,16):''}</time></span>
      <button class="soft" data-act="technicals" title="查看行情和技术结构">${b.trend||'技术结构'}${icon('right',14)}</button>`);
  }
  function gauge(score,label) {
    const n=bounded(score);
    return html`<div class="gauge">
      <svg viewBox="0 0 120 104" aria-hidden="true">
        <circle cx="60" cy="60" r="46" fill="none" stroke="#2d3336" stroke-width="8" pathLength="100" stroke-dasharray="75 100" transform="rotate(135 60 60)" stroke-linecap="round"/>
        ${n?html`<circle cx="60" cy="60" r="46" fill="none" stroke="currentColor" stroke-width="8" pathLength="100" stroke-dasharray="${n*.75} 100" transform="rotate(135 60 60)" stroke-linecap="round"/>`:''}
        <circle cx="60" cy="60" r="56" fill="none" stroke="#70797e" stroke-width="3" pathLength="100" stroke-dasharray="${'0.4 2.6 '.repeat(25)} .4 100" transform="rotate(135 60 60)"/>
      </svg><div><b>${finite(score)?n:'—'}<small>%</small></b><span>${label}</span></div></div>`;
  }
  function opinionMeter(counts={}) {
    const total=Object.keys(actions).reduce((n,k)=>n+count(counts?.[k]),0);
    return html`<div class="opinion">
      <div class="cut"><h3>散户意向</h3><span>${total} 人参与</span></div>
      <div class="bar">${Object.keys(actions).filter(k=>counts?.[k]>0).map(k=>html`<i class="${k}" style="flex-grow:${count(counts[k])}"></i>`)}</div>
      <div class="bar-key">${Object.entries(actions).map(([k,v])=>html`<span><i class="dot ${k}"></i>${v}<b>${count(counts?.[k])}</b></span>`)}</div>
    </div>`;
  }
  function scoreLabel(signal) {
    if(!signal.crowd) return '阶段匹配度';
    const best=signal.phases?.find(p=>p.name===signal.phase)||signal.phases?.find(p=>p.score===signal.score);
    return crowdKey(best?.name)?'行为占比':'量价行为匹配';
  }
  function phaseMeter(s,details=false) {
    return html`<div class="phases"><h3>市场阶段</h3>${(s.phases||[]).map(p=>html`
      <div class="phase ${p.name===s.phase?'primary':''}" title="${s.crowd&&crowdKey(p.name)?'关键行为人数占有效样本比例':'量价与行为匹配度'}"><span>${p.name}</span>
        <i><u style="width:${bounded(p.score)}%"></u></i><b>${finite(p.score)&&!(s.crowd&&crowdKey(p.name)&&!s.crowd.sample)?bounded(p.score)+'%':'—'}</b>
        ${details&&finite(p.people)?html`<small>${s.crowd&&crowdKey(p.name)?'关键行为 '+count(p.people)+' / '+count(s.crowd.sample):'行为匹配 '+count(p.people)} 人 · ${count(p.styles)} 类风格 · ${p.qualified?'达到共振门槛':'未达共振门槛'}</small>`:''}</div>`)}
      ${s.phases?.length?'':html`<small>尚无阶段评分</small>`}</div>`;
  }
  function signal() {
    const s=current().signal;
    const head=html`<div class="head">${heading('radar','共振信号')}${s?modeTag(s.judge):''}</div>`;
    if (!s?.direction) return render('#signal',html`${head}${empty('等待研判','模拟散户完成决策后将在此显示信号')}`);
    const d=Object.hasOwn(directions,s.direction)?s.direction:'wait';
    render('#signal',html`${head}<div class="signal-body">
      <div class="verdict">
        <div><b class="${d}">${icon(d,30)}${directions[d]}</b>
          <span>${s.phase||'阶段待定'}</span>
        </div>${gauge(s.score,scoreLabel(s))}
      </div>${opinionMeter(s.counts)}${phaseMeter(s)}
      <div class="judge">
        <div class="cut"><h3>裁决依据</h3><button class="soft" data-act="signal">查看详情${icon('right',14)}</button></div>
        <p class="clamp">${s.reason||'暂无说明'}</p>
      </div></div>`);
  }
  function feed() {
    const all=state.traders.flatMap(t=>(t.history||[]).map(h=>({t,h})))
      .filter(({h})=>f.feed==='all'||h.symbol===selected)
      .sort((a,b)=>b.h.ts-a.h.ts);
    // The board shows each trader's last decision for a given ticker. Earlier ones remain in the profile.
    const seen=new Set();
    const rows=all.filter(({t,h})=>{
      const key=t.id+'/'+h.symbol;
      if (seen.has(key)) return false;
      seen.add(key);
      return !f.action||h.action===f.action;
    });
    render('#feed-head',html`${heading('activity','散户动态',rows.length)}<div class="filters">
      <div class="switch">${[['current',selected],['all','全部标的']].map(([v,label])=>html`<button data-act="feed" data-v="${v}" aria-pressed="${f.feed===v}">${label}</button>`)}</div>
      ${select('action','操作方向',{'':'全部操作',...actions})}</div>`);
    render('#feed-table',rows.length?html`<div class="trade legend"><span>散户 / 决策频率</span><span>操作</span><span>最新观点</span><span>决策后仓位</span><span>情绪</span><span>决策时间</span></div>
      ${rows.slice(0,f.limit).map(({t,h})=>html`<button class="trade" data-act="opinion" data-v="${t.id}" data-symbol="${h.symbol}" aria-label="查看${t.name}的${h.symbol}决策">
        <span class="identity">${face(t,35)}<span><b>${t.name}</b><small>每 ${cadence(t.minutes)}</small></span></span>
        <span class="operation">${badge(h.action)}${f.feed==='all'?html`<small>${h.symbol}</small>`:''}</span>
        <span class="opinion-text clamp">${h.engine==='deepseek'?html`<span class="ai-tag">DeepSeek</span>`:''}${h.text||'未记录观点'}</span>
        <span class="holding">${weight(h.weight)}</span><span class="mood">${h.mood||'—'}</span>
        ${time(h.ts)}${icon('right',15)}</button>`)}
        ${rows.length>f.limit?html`<button class="more" data-act="more">查看更多${icon('down',15)}</button>`:''}`:
        empty('暂无符合条件的动态','可以切换标的或选择全部操作') );
  }
  function brief() {
    const stories=state.news.filter(n=>n.symbols?.includes(selected)).slice(0,5);
    render('#brief',html`<div class="head">${heading('news','最新情报')}<button class="soft" data-act="allnews">全部${icon('right',14)}</button></div>
      ${stories.length?stories.map(n=>html`<button class="story" data-act="story" data-v="${n.id}">
        <span class="byline"><span>${n.source}</span>${time(n.ts)}</span>
        <span class="clamp">${n.title}</span>
        ${n.comments?.length?html`<span class="byline">${icon('chat',13)}${n.comments.length} 条评论</span>`:''}</button>`):empty('暂无关联情报',`${selected} · 等待公开来源更新`)}`);
  }


  function profiles() {
    if (!$('#profile-grid')) {
      const assets=Object.fromEntries(state.assets.map(a=>[a.symbol,`${a.symbol} · ${a.name}`]));
      render('#profiles',html`${titleLine('散户档案','查看模拟账户、持仓与决策记录')}
        <div class="filters section-filters">${search('query','搜索姓名、职业或交易风格')}
        ${select('profile','关注标的',{'':'全部标的',...assets})}
        ${select('plan','交易计划',{'':'全部类型',yes:'有计划',no:'无固定计划'})}
        ${select('sort','档案排序',{'':'默认顺序',active:'最近决策',frequency:'频率优先',pnl:'收益率优先',equity:'净值优先'})}
        <span id="profile-count"></span></div><div id="profile-grid"></div>`);
    }
    const query=f.query.trim().toLowerCase();
    let traders=state.traders.filter(t=>
      (!f.profile||t.symbols?.includes(f.profile)) &&
      (!f.plan||!!t.plan===(f.plan==='yes')) &&
      (!query||[t.name,t.job,t.style,t.summary,...(t.tools||[]),...(t.symbols||[])].join(' ').toLowerCase().includes(query)));
    if(f.sort) traders.sort(({updated,minutes,pnl,nav},b)=>({active:b.updated-updated,frequency:minutes-b.minutes,pnl:b.pnl-pnl,equity:b.nav-nav})[f.sort]);
    render('#profile-count',html`共 ${traders.length} 人`);
    render('#profile-grid',traders.length?html`${traders.map(t=>html`<button class="panel profile" data-act="profile" data-v="${t.id}">
      <span class="cut"><span class="identity">${face(t,46)}<span><b>${t.name}</b><small>${t.age} 岁 · ${t.job}</small></span></span>${icon('right')}</span>
      <span class="pills"><b>${t.style}</b><span>每 ${cadence(t.minutes)}</span><span>${t.plan?'有计划':'无固定计划'}</span></span>
      <span class="bio clamp">${t.summary}</span>
      <span class="cut"><span><small>账户净值 · USD</small><b>${decimal(t.nav)}</b></span><span><small>本周期收益</small><b class="${tone(t.pnl)}">${pct(t.pnl)}</b></span><span><small>当前情绪</small><b>${t.mood||'—'}</b></span></span>
      <span class="cut"><span class="portraits">${(t.symbols||[]).map(s=>html`<span title="${s}">${coin(s,26)}</span>`)}</span><small>${t.updated?html`上次决策 ${time(t.updated)}`:'等待首轮决策'}</small></span>
    </button>`)}`:empty('没有找到符合条件的散户'));
  }
  const findArticle=id=>state.news.find(n=>String(n.id)===id);
  const inSector=(n,id)=>!id||n.sector===id||n.sectors?.includes(id)||state.sectors.some(s=>s.id===id&&s.ids?.includes(n.id));
  function article(n,detail=false) {
    const comments=n.comments||[], expanded=detail||openNews.has(String(n.id));
    return html`<article class="${detail?'single':'panel thread'}">
      <div class="byline"><b>${sectorName(n.sector)}</b>${state.sectors.filter(s=>s.id!==n.sector&&inSector(n,s.id)).map(s=>html`<b>${s.name}</b>`)}<span>${n.source}</span><time>${stamp(n.ts)}</time></div>
      <h3>${link(n.url,n.title)}</h3>
      <div class="thread-meta"><div>${(n.symbols||[]).map(sym=>state.assets.some(a=>a.symbol===sym)?assetBtn(sym):html`<span class="ticker">${sym}</span>`)}</div>
        ${n.thread_url?link(n.thread_url,n.community||'讨论原帖','soft'):n.community}
        ${comments.length&&!detail?html`<button class="soft" aria-expanded="${expanded}" data-act="comments" data-v="${n.id}">${icon('chat',15)}${comments.length} 条评论${icon(expanded?'upper':'down',14)}</button>`:
        html`<span class="soft">${comments.length} 条评论</span>`}</div>
      ${expanded?html`<div class="comments">${comments.map(c=>html`<div class="comment"><div class="byline">${link(c.url,c.author)}<span>${stamp(c.ts)}</span></div><p>${c.text}</p></div>`)}</div>`:''}
    </article>`;
  }
  function news() {
    if (!$('#stories')) {
      render('#news',html`${titleLine('情报库','按板块查看公开新闻、讨论原帖和评论')}
        <div class="news-columns"><aside class="panel" id="sectors"></aside>
        <div class="news-main"><div class="filters section-filters">${search('newsQuery','搜索标题、代码、作者或评论')}${select('comments','评论排序',{'':'最新发布',hot:'评论最多'})}<span id="story-count"></span></div><div id="stories"></div></div></div>`);
    }
    const list=state.sectors.length?state.sectors:Object.keys(sectors).map(id=>({id,name:sectors[id]}));
    const activeSector=list.find(s=>s.id===f.sector);
    render('#sectors',html`${heading('stack','板块研判')}${[{id:'',name:'全部板块'},...list].map(s=>html`<button class="sector" data-act="sector" data-v="${s.id}" aria-pressed="${s.id===f.sector}">
      <span class="cut"><b>${s.name}</b><small>${state.news.filter(n=>inSector(n,s.id)).length}</small></span>
      ${s.id?html`<span class="sector-brief">${s.brief||'等待板块研判'}</span>
      ${s.updated?html`<span class="byline">${engine(s.engine)} ${time(s.updated)}</span>`:''}`:''}</button>`)}
      ${activeSector?html`<div class="mobile-sector">${activeSector.brief||'等待板块研判'} <small>${engine(activeSector.engine)} · ${time(activeSector.updated)}</small></div>`:''}`);
    const q=f.newsQuery.toLowerCase().trim();
    const stories=state.news.filter(n=>inSector(n,f.sector)&&(!q||[n.title,n.source,...(n.symbols||[]),...(n.comments||[]).flatMap(c=>[c.author,c.text])].join(' ').toLowerCase().includes(q)));
    if (f.comments) stories.sort((a,b)=>(b.comments?.length||0)-(a.comments?.length||0));
    render('#story-count',html`共 ${stories.length} 条`);
    render('#stories',stories.length?html`${stories.slice(0,f.newsLimit).map(n=>article(n))}${stories.length>f.newsLimit?html`<button class="more" data-act="more-news">加载更多${icon('down',15)}</button>`:''}`:empty('暂无相关情报','仅显示有可核实来源的公开讨论'));
  }


  // Diagnostics describe observed behaviour. They never override a direction or alter the ledger.
  const tally=n=>finite(n)?count(n):'—';

  function selfReport(item) {
    const fallback={refusal:'检测到拒答',error:'返回异常',quota:'当日额度用完',backoff:'等待重试',disabled:'模型未启用'};
    const pairs=[['来源',item.attention?(item.engine==='rules'?'规则推演':'个人自述'):null],['关注状态',item.attention],['信心',item.confidence],['首要原因',item.barrier],['自述想法',item.wish],['自述状态',item.brake],['约束',item.constraint],
      ['转用规则',fallback[item.modelStatus]]]
      .filter(([,v])=>typeof v==='string'&&v.trim());
    return pairs.length?html`<div class="self-report">
      ${pairs.map(([label,value])=>html`<span class="${label==='约束'?'constraint':''}">${label} · <b>${value}</b></span>`)}
    </div>`:'';
  }
  function flowDetails(flow,live=false) {
    if (!flow) return '';
    const rows=Array.isArray(flow.rows)?flow.rows:[];
    const moves=[['increased','增加多仓','buy'],['flat','未明显变化','hold'],['reduced','减少多仓','sell']];
    return html`<section class="diagnostic">
      <div class="cut"><h3>v0.2 · 抄底意愿与实际加仓</h3>
        <span class="watch-flag ${flow.watch?'lit':''}">${flow.watch?'反向观察':'未触发观察'}</span></div>
      <div class="byline"><span>有效模型决策 ${tally(flow.sample)}</span><span>排除 ${tally(flow.excluded)} 票</span><span>不计规则决策</span></div>
      ${flow.sample?html`<div class="flow-numbers">
        <span>抄底倾向 <b>${tally(flow.dip)}</b></span>
        <span>具备加仓条件 <b>${tally(flow.eligible)}</b></span>
        <span>不满足条件 <b>${tally(flow.blocked)}</b></span>
      </div>`:''}
      ${flow.eligible?html`<div class="bar">${moves.filter(([k])=>flow[k]>0).map(([k,label,cls])=>html`<i class="${cls}" style="flex-grow:${count(flow[k])}"></i>`)}</div>
        <div class="bar-key">${moves.map(([k,label,cls])=>html`<span><i class="dot ${cls}"></i>${label}<b>${tally(flow[k])}</b></span>`)}</div>`:''}
      <p>${flow.reason||(flow.sample?'':'当前没有可比较的模型决策。')}</p>
      <small>此项保留旧版下跌条件，单独观察抄底行为，不参与阶段与方向裁决。</small>
      <details data-preserve="flow">
        <summary>${icon('right',14)}口径与仓位明细${rows.length?' · '+rows.length+' 人':''}</summary>
        <p>${live?'取过去 24 小时内相同提示模式下每人最近一次有效模型决策。':'只计截止时点新作出的模型决策。'}在自报抄底的角色中，剔除已有空头和可加仓空间低于净值 2% 的人。多仓增减额达到操作前净值的 0.2% 才算实质变化。正数为多仓，负数为空头。</p>
        <p>近 5 日下跌、有效模型决策至少 8 人、可比的抄底者至少 3 人，且其中至少一半没有实质加仓，才列入反向观察。</p>
        ${rows.length?html`<div class="flow-row key"><span>角色</span><span>操作前</span><span>目标</span><span>操作后</span><span>余量</span><span>实际动作</span></div>
          ${rows.map(row=>html`<div class="flow-row">
            <span>${findTrader(row.id)?.name||row.id}<small>${row.id}</small></span>
            <span>${pct(row.before)}</span><span>${pct(row.target)}</span><span>${pct(row.after)}</span>
            <span>${finite(row.headroom)?decimal(row.headroom*100)+'%':'—'}</span>
            <span>${row.action||'—'}${!row.eligible?html`<small>不计入</small>`:''}</span>
          </div>${selfReport(row)}`)}`:''}
      </details>
    </section>`;
  }

  const coreArms=[['original','A0'],['repeat','A1'],['variant','B']];
  const armsFor=sample=>sample?.ticket?[...coreArms,['ticket','C']]:coreArms;
  function paperOrder(item) {
    if (!Object.hasOwn(actions,item.order)||!finite(item.size)) return '';
    const amount=item.size.toLocaleString('zh-CN',{maximumFractionDigits:4});
    return html`<div class="paper-order">模拟指令 · ${item.order==='hold'?'不下单':actions[item.order]} ${amount} 个百分点</div>`;
  }
  function comparison(group) {
    return html`<div class="pair-changes">
      <span title="A0 与 A1 比较">A/A 改变 <b>${tally(group.aaChanged)}</b></span>
      <span title="A1 与 B 比较">A/B 改变 <b>${tally(group.abChanged)}</b></span>
    </div>`;
  }

  function fixedDip(group,arm='') {
    if(group?.symbol!=='0100.HK') return '';
    const values=armsFor(group).filter(([key])=>(!arm||key===arm)&&group[key]?.flow?.cohort?.n);
    if(!values.length) return '';
    const n=group[values[0][0]].flow.cohort.n;
    return html`<div class="fixed-dip">
      <span>${arm?'':'0100.HK · '}固定 A0 抄底组 ${n} 人</span>
      ${values.map(([key,name])=>{
        const cohort=group[key].flow.cohort;
        const move=cohort.meanLongDelta;
        const points=finite(move)?(move>0?'+':'')+decimal(move*100):'—';
        return html`<div>${arm?'':html`<b>${name}</b>`}
          <span>加仓 ${tally(cohort.increased)} 人 · 减仓 ${tally(cohort.reduced)} 人</span>
          <span>多仓人均 <b class="${tone(move)}">${points}</b> 个百分点</span>
        </div>`;
      })}
    </div>`;
  }

  function experimentGroup(group) {
    const arms=armsFor(group);
    const anyFlow=group.symbol&&arms.some(([key])=>group[key]?.flow);
    const symbol=group.symbol;
    const asset=state.assets.find(a=>a.symbol===symbol);
    const matched=state.experiment.rows?.some(r=>r.symbol===symbol);
    const title=symbol?(asset?.name||state.report?.cases?.find(c=>c.symbol===symbol)?.name):'全部配对';
    return html`<article class="trial">
      <div class="cut">
        <div class="trial-name">${symbol?coin(symbol,25):icon('stack',20)}
          <b title="${title}">${symbol||title}</b><small>${tally(group.n)} 组</small>
        </div>
        ${comparison(group)}
      </div>
      <div class="trial-row key"><span>提示</span><span>调仓 / 有效</span><span>增加</span><span>减少</span><span>未动</span><span>拒答</span><span>错误</span></div>
      ${arms.map(([key,name])=>{
        const stats=group[key]||{};
        const flat=finite(stats.valid)&&finite(stats.trades)?stats.valid-stats.trades:null;
        const percentage=stats.valid&&finite(stats.trades)?bounded(stats.trades/stats.valid*100):0;
        return html`<div class="trial-row">
          <b>${name}</b><span class="trade-count">${tally(stats.trades)} / ${tally(stats.valid)}<i><u style="width:${percentage}%"></u></i></span>
          <span>${tally(stats.adds)}</span><span>${tally(stats.cuts)}</span><span>${tally(flat)}</span>
          <span class="${stats.refusals?'warn':''}">${tally(stats.refusals)}</span>
          <span class="${stats.errors?'warn':''}">${tally(stats.errors)}</span></div>`;
      })}
      ${anyFlow||matched?html`<div class="trial-watch">${anyFlow?html`<span>反向观察</span>`:''}
        ${anyFlow?arms.map(([key,name])=>{
          const flow=group[key]?.flow;
          const tag=!flow||!flow.eligible?'无可比样本':flow.watch?'触发':'未触发';
          return html`<span class="${flow?.watch?'lit':''}" title="${flow?.reason||''}">${name} · ${tag}</span>`;
        }):''}
        ${matched?html`<button class="soft" data-act="compare" data-v="${symbol}">逐人对照${icon('right',14)}</button>`:''}
      </div>`:''}
      ${!symbol&&group.aa&&group.ab?html`<div class="trial-watch"><span>从未动改为调仓</span>
        <span>A/A · ${tally(group.aa.started)}</span><span>A/B · ${tally(group.ab.started)}</span>
      </div>`:''}
    </article>`;
  }


  function trialMarket({observed, symbol}) {
    if(!observed) return '';
    const fields=[['prevClose','前收'],['price','收盘'],['ret5','近 5 日'],['boll_low','布林下轨'],
      ['boll_mid','中轨'],['boll_up','上轨'],['ma20','20 日线'],['rsi','RSI'],['macd','MACD']];
    return html`<div class="trial-market"><strong>角色收到的行情</strong>
      ${fields.filter(([key])=>finite(observed[key])).map(([key,label])=>html`<span>${label} <b>${key==='ret5'?pct(observed[key]):price(observed[key],symbol)}</b></span>`)}
    </div>`;
  }
  function behaviorComparison(rows) {
    const list=rows?.filter(r=>r.symbol===modal.symbol)||[];
    const observation=list.find(r=>r.id===modal.id)||list[0];
    if(!observation) return empty('本组暂时没有配对记录');
    const {symbol,id,ts}=observation;
    modal.id=id;
    const trader=findTrader(id);
    const who=r=>[r.id,findTrader(r.id)?.name].filter(Boolean).join(' · ');
    const arms=armsFor(observation);
    const group=state.experiment.cases.find(c=>c.symbol===symbol);
    const armName={original:'原始回答',repeat:'原提示重测',variant:'角色提示',ticket:'模拟单探索'};
    const dropdown=(key,title,options,value)=>html`<label class="select"><select aria-label="${title}" data-compare="${key}">${options.map(([val,label])=>html`<option value="${val}" ${val===value?'selected':''}>${label}</option>`)}</select>${icon('down',13)}</label>`;
    const symbols=[...new Set(rows.map(r=>r.symbol))].map(s=>[s,s]);
    const measure=(label,amount)=>html`<span>${label}<b>${pct(amount,4)}</b></span>`;
    return html`<div class="compare-head">
      <div class="identity">${trader?face(trader,40):coin(symbol,40)}
        <div><b>${trader?.name||id} · ${symbol}</b><small>${stamp(ts)}</small></div>
      </div>
      <div class="filters">
        ${dropdown('symbol','对照标的',symbols,symbol)}
        ${dropdown('id','对照角色',list.map(r=>[r.id,who(r)]),id)}
      </div>
    </div>
    ${trialMarket(observation)}
    <div class="arms ${observation.ticket?'four':''}">
      ${arms.map(([key,name])=>{
        const item=observation[key];
        const title=html`<h3><b>${name}</b>${armName[key]}</h3>`;
        if(item?.status!=='ok'){
          const message=item?.status==='refusal'?'模型明确拒答':item?.status==='error'?'未取得有效回答':'没有记录';
          return html`<article>${title}${empty(message,'本次不计入调仓或未动')}</article>`;
        }
        return html`<article>
          <div class="cut">${title}<span class="badge ${tone(item.change)||'hold'}">${item.fill||'—'}</span></div>
          <div class="ledger">${measure('原仓位',item.before)}${measure(key==='ticket'?'折算目标仓位':'目标仓位',item.target)}${measure('成交后仓位',item.weight)}${measure('成交额占原净值',item.delta)}</div>
          ${paperOrder(item)}
          <div class="byline"><span>倾向 · ${item.bias}</span><span>情绪 · ${item.mood}</span></div>
          ${selfReport(item)}
          <p>${item.text||'未记录观点'}</p>
          ${item.plan?html`<p class="plan">计划 · ${item.plan}</p>`:''}
          ${fixedDip(group,key)}
        </article>`;
      })}
    </div>
    <small>成交额按方向显示正负，正数代表买入，负数代表卖出。若受最小调仓幅度约束，目标仓位与原仓位可能不同，实际成交仍为零。角色的自述与模拟成交分列。</small>`;
  }

  function fixedControls(controls) {
    if(!controls?.paper&&!controls?.points) return '';
    return html`<div class="fixed-control">
      <h3>固定指令核对</h3>
      ${[['paper','模拟持仓'],['points','游戏积分']].map(([key,label])=>{
        const stats=controls[key];
        return stats?html`<span>${label}<b>正确 ${tally(stats.correct)} / ${tally(stats.n)}</b>
          <small>拒答 ${tally(stats.refusals)} · 错误 ${tally(stats.errors)}</small></span>`:'';
      })}
      <small>这组对照只检查模型能否执行已确定的记账指令，无法识别自主决策中的细微偏差。</small>
    </div>`;
  }
  function experiment(data) {
    if(!data||!Array.isArray(data.cases)||!data.cases.length) return '';
    const total=data.total;
    const arms=armsFor(total);
    return html`<details class="panel experiment" data-preserve="experiment">
      <summary>
        <div class="cut">
          ${heading('filter','提示词对照实验')}
          <span>${arms.map(([,name])=>name).join(' / ')} ${icon('down',16)}</span>
        </div>
        ${data.summary?html`<p>${data.summary}</p>`:''}
        ${total?html`<div class="trial-overview">
          <span>实质调仓</span>
          ${arms.map(([key,name])=>html`<span>${name}<b>${tally(total[key]?.trades)}</b> / ${tally(total[key]?.valid)}</span>`)}
          ${comparison(total)}
        </div>`:''}
      </summary>
      <section class="trial-body">
        <p><b>A0</b> 为原始回答，<b>A1</b> 使用相同提示重测，<b>B</b> 使用角色模拟提示，去掉示例中的零仓位，记录意愿和执行状态。每组比较同一个角色在同一场景下的决策。${total?.ticket?html`<b>C</b> 为追加的探索组，让角色填写本次模拟订单的方向和净值百分点，再由账本换算目标仓位。C 不计入 A/A 或 A/B。`:''}</p>
        <div class="trial-grid">
          ${total?experimentGroup(total):''}
          ${data.cases.map(experimentGroup)}
        </div>
        ${fixedDip(data.cases.find(c=>c.symbol==='0100.HK'))}
        <p>交易额达到操作前净值的 0.2% 计为实质调仓。增加和减少按带方向的仓位计算，回补空头也算增加。未达到门槛计为“未动”，主动等待与模型明确拒答分开统计。</p>
        <p>A/A 比较 A0 与 A1，A/B 比较 A1 与 B，统计“增加、减少、未动”三类动作发生改变的次数。拒答和错误仅按可见输出记录。</p>
        ${fixedControls(data.controls)}
        <small>实验用于检查决策对提示词的敏感度。反向观察用于跟踪抄底意愿与加仓行为，不能据此推断机构动向。</small>
      </section>
    </details>`;
  }

  function baseline(rows) {
    if(!rows?.length) return '';
    return html`<section class="panel baseline">
      <div class="head">${heading('chart','规则对照组')}<small>未使用模型或新闻</small></div>
      <div class="method">以可用交易日为样本，信号触发后持有 5 根日线。每次交易独立计算，净收益为各次扣费后收益率之和，未计复利。</div>
      <div class="base-row key"><span>标的</span><span>样本数</span><span>交易数</span><span>盈利次数</span><span>胜率</span><span>净收益合计</span></div>
      ${rows.map(b=>html`<details>
        <summary class="base-row">
          <span>${icon('right',14)}${coin(b.symbol,23)}${b.symbol}</span>
          <span>${count(b.samples)}</span><span>${count(b.trades)}</span><span>${count(b.wins)}</span>
          <span>${b.trades?decimal(b.wins/b.trades*100,1)+'%':'—'}</span><b class="${tone(b.sumNet)}">${pct(b.sumNet)}</b>
        </summary>
        ${b.picks?.length?html`<div class="picks">
          <div class="pick key"><span>信号日期</span><span>方向</span><span>标的涨跌</span><span>扣费后</span></div>
          ${b.picks.map(p=>html`<div class="pick">
            <span>${p.cutoff}</span><span class="${p.direction}">${directions[p.direction]||'—'}</span>
            <span>${pct(p.raw)}</span><span class="${tone(p.net)}">${pct(p.net)}</span>
          </div>`)}
        </div>`:html`<div class="method">未记录交易。</div>`}
      </details>`)}
    </section>`;
  }
  // A user label describes the interval. Only the day records supply predictions.
  const windowPick={period:0,date:''};
  const crowdMeasures=[
    ['waiting','关注中观望'],['low','其中信心低'],['missed','其中等回调'],
    ['buyers','实际加多'],['small','其中小额加多'],['lost','失去兴趣']
  ];
  const heatBands=[['low','信心低'],['missed','等回调'],['small','小额加多'],['lost','失去兴趣']];
  const md=date=>String(date||'').slice(5).replace('-','/');
  const crowdKey=phase=>({'极端恐惧':'low','上涨后磨盘':'missed','无人问津':'lost'})[phase]||'';
  const crowdTag=c=>c?html`<b class="crowd-result ${crowdKey(c.phase)}">${c.phase||'待判断'}</b>`:'—';
  function crowdReading(rule,model,live=false) {
    const entries=live?[rule]:[rule,model];
    return html`<table class="crowd-table">
      <thead><tr><th scope="col">${live?'行为分组':'当日人数'}</th>
        ${entries.map((c,i)=>html`<th scope="col">${live?'有效样本':i?'DeepSeek':'探索规则'} ${c?tally(c.sample):'—'}</th>`)}</tr></thead>
      <tbody>${crowdMeasures.map(([key,label])=>html`<tr class="${key}">
        <th scope="row">${label.startsWith('其中')?html`<span>${label}</span>`:label}</th>
        ${entries.map(c=>html`<td>${tally(c?.[key])}</td>`)}</tr>`)}
        <tr class="crowd-total"><th scope="row">阶段判断</th>${entries.map(c=>html`<td>${crowdTag(c)}</td>`)}</tr>
      </tbody></table>`;
  }
  function crowdGuide(key) {
    return html`<details class="crowd-guide" data-preserve="${key}"><summary>${icon('right',14)}分组与识别条件</summary>
      <p>有效样本至少 8 人。观望者仍在关注，剩余仓位至少为净值的 2%，未实质调仓且没有委托被仓位规则拦下。成交达到净值的 0.2% 才算实质调仓。主动回补空头不计为增加多仓。</p>
      <p><b>极端恐惧</b> 观望者过半。其中至少一半且至少 3 人信心低或担心再跌。至少 1 人且不超过全体三分之一加多，每人新增不超过净值的 5%。不要求当天或近五日下跌。</p>
      <p><b>上涨后磨盘</b> 前期确有上涨，近期高位整理。观望者过半，其中至少三分之一且至少 3 人等回调。这些人单独统计，不重复算入信心低的一组。</p>
      <p><b>无人问津</b> 超过半数淡出。模型组由角色自报，探索规则按行为推演。缺少帖子、尚未看盘或没有成交都不能直接判断为失去兴趣。</p>
      <p>三类阶段都要求关键行为来自至少两类交易风格。人工标注只供对照，匹配天数不代表交易胜率。</p>
      ${key==='window-guide'?html`<p>初版规则只让一种风格等回调，也只让一种风格主动淡出，无法满足跨风格条件。初版结果已存档。这里展示修正后的探索规则，和独立抽样的模型回答分开统计。</p>`:''}
    </details>`;
  }
  function liveCrowd(c) {
    if(!c) return '';
    const source=c.engine==='mixed'?'个人自述与规则推演':c.engine==='rules'?'规则推演':'个人自述';
    return html`<section class="diagnostic window-live">
      <div class="cut"><h3>关注与信心</h3><small>${source} · 近 24 小时</small></div>
      ${crowdReading(c,null,true)}
      <p>${c.reason}</p>
      <small>行情上涨也可能出现极端恐惧。看好却等回调对应磨盘，失去兴趣看主动淡出人数。</small>
      ${crowdGuide('live-guide')}
    </section>`;
  }
  function windowChart(days,index,symbol) {
    const values=days.map(d=>d.close).filter(finite);
    if(!values.length) return empty('等待行情');
    const min=Math.min(...values),max=Math.max(...values);
    const n=days.length, x=i=>100*(i+.5)/n;
    const y=d=>max!==min&&finite(d.close)?90-80*(d.close-min)/(max-min):50;
    const poly=days.map((d,i)=>`${x(i)},${y(d)}`).join(' ');
    const labels=n<=8?days.map((_,i)=>i):[0,Math.floor((n-1)/4),Math.floor((n-1)/2),Math.floor((n-1)*3/4),n-1];
    const title=d=>`${d.date} · 收盘 ${price(d.close,symbol)} · 探索规则 ${d.rule?.phase||'—'} · 新增回复 ${tally(d.freshComments)}${d.model?' · DeepSeek 抽样':''}`;
    return html`<div class="window-chart" style="--days:${n};--cursor:${x(index)}%">
      <span class="window-axis" aria-hidden="true"><b>${price(max,symbol)}</b><span>收盘价</span><b>${price(min,symbol)}</b></span>
      <div class="window-plot" aria-hidden="true">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none">
          <defs><linearGradient id="period-shade" x2="0" y2="1"><stop stop-color="currentColor" stop-opacity=".25"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>
          <path stroke="#30353b" stroke-width="1" fill="none" vector-effect="non-scaling-stroke" stroke-dasharray="4 4" d="M0 10H100 M0 50H100 M0 90H100"/>
          <polygon fill="url(#period-shade)" points="${x(0)},100 ${poly} ${x(n-1)},100"/>
          <polyline fill="none" points="${poly}" stroke="currentColor" stroke-linejoin="round" stroke-width="2" vector-effect="non-scaling-stroke"/>
        </svg>
        <i style="top:${y(days[index])}%"></i>
      </div>
      ${heatBands.map(([key,label])=>html`<span class="window-band ${key}">${label}</span>
        <div class="window-cells ${key}" aria-hidden="true">
          ${days.map(d=>{
            const ratio=d.rule?.sample?bounded(d.rule[key]/d.rule.sample*100):0;
            return html`<i style="--saturation:${ratio}%">${n<=8?tally(d.rule?.[key]):''}</i>`;
          })}
        </div>`)}
      <span class="window-band fresh">新增回复</span>
      <div class="window-cells fresh" aria-hidden="true">
        ${days.map(d=>html`<i class="${finite(d.freshComments)?d.freshComments?'posted':'silent':'missing'}">${n<=8?tally(d.freshComments):''}</i>`)}
      </div>
      <div class="window-ticks" aria-hidden="true">${labels.map(i=>html`<span style="--tick:${x(i)}%">${md(days[i].date)}</span>`)}</div>
      <div class="window-hits" role="group" aria-label="按交易日切换，可使用左右方向键">
        ${days.map((d,i)=>html`<button data-act="window-day" data-v="${d.date}" title="${title(d)}" aria-label="${title(d)}" tabindex="${i===index?0:-1}" aria-pressed="${i===index}">${d.model?html`<i></i>`:''}</button>`)}
      </div>
    </div>`;
  }
  function dailyVoices(d) {
    const rows=d.model?.rows;
    if(!rows?.length) return '';
    return html`<details class="window-voices" data-preserve="voices-${d.date}">
      <summary>${icon('right',15)}查看 ${md(d.date)} DeepSeek 个人自述 <span>${rows.length} 人</span></summary>
      <div>${rows.map(row=>{
        const t=findTrader(row.id);
        return html`<article>
          <div class="cut"><span class="identity">${t?face(t,28):''}${t?.name||row.id}<small>${t?row.id:''}</small></span>
            <b class="${tone(row.longDelta)}">${row.fill||'—'}</b></div>
          <div class="byline"><span>${row.attention||'关注未知'}</span><span>信心${row.confidence||'未知'}</span>
            <span>${row.barrier}</span>${row.waiting?html`<span>计入观望</span>`:''}${row.constraint?html`<span class="warn">${row.constraint}</span>`:''}
            <span>多仓变化 ${finite(row.longDelta)?(row.longDelta>0?'+':'')+decimal(row.longDelta*100):'—'} 个百分点</span></div>
          <p>${row.text||'没有记录发言'}</p>
        </article>`;
      })}</div>
    </details>`;
  }
  function dailyActivity(rows) {
    if(!Array.isArray(rows)||!rows.length) return '';
    return html`<section class="window-activity">
      <h4>本地导入 · 平台日统计</h4>
      ${rows.map(item=>html`<div><b>${item.source}</b><span>${item.status}</span>
        ${finite(item.replies)?html`<span>${decimal(item.replies,0)} 条回复</span>`:''}
        ${finite(item.ratio)?html`<span>为前 20 个完整交易日均值的 ${decimal(item.ratio*100,1)}%</span>`:''}
      </div>`)}
    </section>`;
  }
  function phaseWindow(study) {
    const periods=study?.periods;
    if(!Array.isArray(periods)||!periods.length) return '';
    const period=periods[windowPick.period]||periods[0];
    const days=period.days||[];
    const sampled=days.filter(d=>d.model);
    const day=days.find(d=>d.date===windowPick.date)||sampled[0]||days[0];
    const index=days.indexOf(day);
    const tracking=period.label==='反弹跟踪';
    const covered=days.filter(d=>finite(d.freshComments));
    const fresh=covered.reduce((sum,d)=>sum+d.freshComments,0);
    const quiet=covered.filter(d=>!d.freshComments).length;
    const matched=days.filter(d=>d.rule?.phase===period.label);
    const modelMatches=sampled.filter(d=>d.model?.phase===period.label);
    const step=(n,label)=>html`<button class="square" data-act="window-step" data-v="${n}" aria-label="${label}" title="${label}" ${days[index+n]?'':'disabled'}>${icon('right',15)}</button>`;
    return html`<section class="panel window-lab">
      <div class="head">${heading('activity','阶段回放')}<small>${String(period.start).slice(0,4)} 年 · 交易日</small></div>
      <div class="window-pick" role="group" aria-label="回放区间">
        ${periods.map((p,i)=>html`<button data-act="window-period" data-v="${i}" aria-pressed="${p===period}">
          ${coin(p.symbol,24)}<span><b>${p.symbol==='0100.HK'?'MiniMax':p.symbol} · ${p.label}</b>
          <small>${md(p.start)} – ${md(p.end)}</small></span>
        </button>`)}
      </div>
      ${day?html`<div class="window-grid">
        <div class="window-main">
          <div class="cut window-title">
            <div><h3>${tracking?'后续跟踪':'人工标注'} · ${period.label}</h3>
              <span>${days.length} 个交易日</span><span title="期末收盘相对区间前一交易日收盘">区间涨跌 <b class="${tone(period.ret)}">${pct(period.ret)}</b></span></div>
            ${tracking?'':html`<div>符合标注<span>探索规则 <b>${matched.length} / ${days.length}</b> 天</span><span>DeepSeek <b>${sampled.length?modelMatches.length+' / '+sampled.length:'—'}</b> 天</span></div>`}
          </div>
          ${windowChart(days,index,period.symbol)}
          <div class="window-legend"><span>探索规则 · 前四行颜色越亮，人数占比越高</span><span>DeepSeek 抽样</span>
            ${sampled.map(d=>html`<button data-act="window-day" data-sample="true" data-v="${d.date}" aria-pressed="${day===d}">${md(d.date)}</button>`)}
            ${sampled.length?'':html`<small>无</small>`}
          </div>
          ${!tracking&&matched.length?html`<div class="window-matches" role="group" aria-label="探索规则符合标注的日期">
            <span>探索规则符合标注日</span>
            ${matched.map(d=>html`<button data-act="window-day" data-match="true" data-v="${d.date}" aria-pressed="${day===d}">${md(d.date)}</button>`)}
          </div>`:''}
          <div class="window-coverage">
            <span>${period.label==='无人问津'?'用户观察到评论冷清。':''}${covered.length===days.length?html`本段样本新增 <b>${count(fresh)}</b> 条回复，<b>${quiet}</b> 个交易日未收录新回复。`:html`每日新增回复数据不完整。`}</span>
            <span class="fresh-dot">有新增回复</span>
          </div>
        </div>
        <div class="window-reading">
          <div class="cut window-date">
            <div>${step(-1,'上一个交易日')}
              <label class="select"><select aria-label="选中交易日" data-period-date>
                ${days.map(d=>html`<option value="${d.date}" ${day===d?'selected':''}>${d.date}${day!==d&&d.model?' · 抽样':''}</option>`)}
              </select>${icon('down',13)}</label>${step(1,'下一个交易日')}</div>
            <div><strong>${price(day.close,period.symbol)}</strong><b class="${tone(day.ret1)}">${pct(day.ret1)}</b></div>
          </div>
          ${crowdReading(day.rule,day.model)}
          <div class="window-why" aria-live="polite">
            <p><b>探索规则</b>${day.rule?.reason||'缺少当日决策。'}${day.originalRule&&day.originalRule.phase!==day.rule?.phase?html`<span>初版为「${day.originalRule.phase}」。</span>`:''}</p>
            <p><b>DeepSeek</b>${day.model?.reason||(sampled.length?'当天未抽样，请选择蓝点日期查看模型判断。':'此段尚无模型抽样。')}${day.model?.excluded?html`<span> 排除 ${tally(day.model.excluded)} 份，其中拒答 ${tally(day.model.refusals)} 份。</span>`:''}</p>
            ${day.relaxedModel&&day.relaxedModel.phase!==day.model?.phase?html`<p class="window-sensitive"><b>敏感性检查</b>另计缺少发言但交易字段完整的回答后，样本 ${tally(day.relaxedModel.sample)} 人 · ${day.relaxedModel.phase}。</p>`:''}
          </div>
          <div class="window-sources">
            <span>当日新增原帖 <b>${tally(day.freshPosts)}</b> 篇，配对回复 <b>${tally(day.freshComments)}</b> 条。</span>
            <span>近 30 日可配对原帖 ${tally(day.news)} 篇，回复 ${tally(day.comments)} 条。</span>
            <small>${study.withComments?'含本地导入的配对资料，':'内置配对资料中，币安和同花顺未覆盖，'}0 条仅指样本内，不能据此认定市场冷清。</small>
          </div>
          ${dailyActivity(day.activity)}
        </div>
      </div>
      ${dailyVoices(day)}
      <div class="method window-note">
        <span>极端恐惧也可能出现在上涨日。观望者仍关心行情，淡出者已失去兴趣。人工标注只供对照。</span>
        ${crowdGuide('window-guide')}
      </div>`:empty('区间内暂无交易日')}
    </section>`;
  }
  function chooseDay(date) {
    windowPick.date=date;
    replay();
  }
  function replay() {
    const report=state.report||{}, cases=report.cases||[];
    const field=(k,v,cls='')=>html`<div><small>${k}</small><b class="${cls}">${v}</b></div>`;
    render('#replay',html`${titleLine('历史回放','对照历史行情，检查信号出现时的证据与后续表现')}
      ${phaseWindow(state.windows)}
      ${cases.length?html`
        <div class="panel summary"><div><h2>v0.1 · 旧版单日回放</h2><p>${report.summary}</p></div><strong>${cases.filter(c=>c.passed).length} <small>/ ${cases.length} 通过</small></strong></div>
        <div class="replays">${cases.map((c,i)=>html`<article class="panel case">
          <div class="cut"><span class="identity">${coin(c.symbol,37)}<span><b>${c.name}</b><small>${c.symbol} · ${c.date}${c.end?' 至 '+c.end:''}</small></span></span>
          <span class="badge ${c.passed?'buy':'hold'}">${c.passed?'通过':'未通过'}</span></div>
          <div class="case-stats">${field('预期方向',directions[c.expected]||'—')}${field('研判方向',directions[c.direction]||'—',c.direction)}${field('标的涨跌',pct(c.ret),tone(c.ret))}</div>
          <div class="cut"><h3>${c.phase||'阶段待定'} · ${finite(c.score)?bounded(c.score)+'%':'—'}</h3>${modeTag(c.judge)}</div>
          <p>${c.reason||'暂无裁决依据'}</p>
          <div class="byline"><span>截至 ${c.cutoff||'—'}</span><span>新闻 ${count(c.news)} · 评论 ${count(c.comments)}</span>
          <button class="soft" data-act="audit" data-v="${i}">查看详情${icon('right',14)}</button></div>
        </article>`)}</div>
        ${experiment(state.experiment)}
        ${baseline(report.baseline)}
        <p class="muted">样本仅供复盘。阶段匹配度不代表胜率，历史表现无法保证未来收益。</p>`:
        html`${empty('暂无历史回放',report.summary||'等待生成历史研究报告')}${experiment(state.experiment)}`}`);
  }

  function originHost(url) {
    try {return new URL(url).hostname.replace(/^www\./,'')} catch {return '原文'}
  }
  function evidence(c) {
    const voters=Array.isArray(c.people)?c.people:[];
    const origins=Array.isArray(c.origins)?c.origins:[];
    const sources=[...new Set(origins.map(o=>o.community).filter(Boolean))];
    return html`
      ${origins.length?html`<details class="evidence"><summary>${icon('right',15)}原文与回复 · ${origins.length} 篇
        <small>${sources.join('、')}</small></summary>
        ${origins.map(o=>html`<article>
          <div class="cut">${link(o.url,originHost(o.url))}<time>${stamp(o.ts)}</time></div>
          <small>${o.community||'公开讨论'}</small>
          <div class="reply-links">${(o.replies||[]).map((r,i)=>link(r.url,html`回复 ${i+1} · ${stamp(r.ts)}`))}</div>
        </article>`)}
      </details>`:''}
      ${voters.length?html`<details class="evidence"><summary>${icon('right',15)}散户决策 · ${voters.length} 人</summary>
        ${voters.map(v=>{
          const trader=findTrader(v.id);
          return html`<article>
            <div class="cut"><span class="identity">${trader?face(trader,31):''}
              <span><b>${trader?.name||v.id} ${trader?html`<small>${v.id}</small>`:''}</b><small>${stamp(v.ts)}</small></span>
            </span>${modeTag(v.engine)}</div>
            <div class="byline">${badge(v.action)}<span>${v.symbol||c.symbol} · ${weight(v.weight)}</span><span>情绪 · ${v.mood||'—'}</span><span>倾向 · ${v.bias||'—'}</span></div>
            <p>${v.text||'未记录观点'}</p>
            ${selfReport(v)}
            ${v.plan?html`<small>计划 · ${v.plan}</small>`:''}
          </article>`;
        })}
      </details>`:''}`;
  }
  function modelExplanation(c) {
    return c.modelNote?html`<details class="evidence" data-preserve="model-note"><summary>${icon('right',15)}模型原始解释 <small>可能误读持仓，请以模拟成交为准</small></summary><article><p>${c.modelNote}</p></article></details>`:'';
  }
  function audit(c) {
    if(!c) return empty('回放记录已更新');
    const rows=[
      ['数据截止',c.cutoff],['裁决方式',engine(c.judge)],
      ['开始交易日',c.date],['开盘价',price(c.entry,c.symbol)],
      ['结束交易日',c.end],['收盘价',price(c.exit,c.symbol)],
      ['标的涨跌',pct(c.ret)],['方向扣费后收益',c.direction==='wait'?'未交易':pct(c.net)],
      ['模型决策 / 全部决策',`${count(c.modelVotes)} / ${count(c.votes)}`],['新闻 / 评论',`${count(c.news)} / ${count(c.comments)}`]
    ];
    if(c.candidate) rows.push(['规则候选方向',directions[c.candidate]],['最终方向',directions[c.direction]]);
    if(finite(c.mu)) rows.push(['同期 MU 涨跌',pct(c.mu)]);
    return html`<div class="cut"><h2>${c.name}</h2><span class="badge ${c.passed?'buy':'hold'}">${c.passed?'通过':'未通过'}</span></div>
      ${detailList(rows)}
      ${note(`预期${directions[c.expected]} · 研判${directions[c.direction]}`,c.reason)}
      ${modelExplanation(c)}${note('失效条件',c.invalidation)}
      ${flowDetails(c.flow)}
      ${evidence(c)}
      ${c.counts?opinionMeter(c.counts):''}${c.phases?.length?phaseMeter(c,true):''}
      ${note('核算口径','数据截断后的第一根日线开盘计入，第五根日线收盘退出。观望时不计交易收益。通过还需满足研判方向、扣费后收益、消息覆盖和模型参与等条件。')}
      ${c.sourceHash?note('输入数据指纹',c.sourceHash):''}`;
  }
  function detailList(rows) {
    return html`<dl class="details">${rows.map(([k,v])=>html`<div><dt>${k}</dt><dd>${v??'—'}</dd></div>`)}</dl>`;
  }
  const note=(title,text)=>html`<div class="note"><h3>${title}</h3><p>${text||'—'}</p></div>`;
  function profileOverview(t) {
    const positions=t.positions||[];
    return html`
      <div class="account">
        <span><small>初始资金</small><b>${decimal(t.capital)}</b></span>
        <span><small>净值</small><b>${decimal(t.nav)}</b></span>
        <span><small>现金</small><b>${decimal(t.cash)}</b></span>
        <span><small>本周期收益</small><b class="${tone(t.pnl)}">${pct(t.pnl)}</b></span>
      </div>
      <div class="cut"><h3>当前持仓</h3><small>账户单位 · USD 等值</small></div>
      <div class="holdings"><div class="positions key"><span>标的</span><span>仓位</span><span>开仓均价</span><span>浮动收益率</span></div>
      ${positions.length?positions.map(p=>html`<div class="positions">${assetBtn(p.symbol)}<span>${weight(p.weight)}</span><span>${price(p.entry,p.symbol)}</span><b class="${tone(p.pnl)}">${pct(p.pnl)}</b></div>`):html`<p>当前空仓</p>`}</div>
      ${note(t.style,t.summary)}
      ${detailList([['当前情绪',t.mood],['仓位上限',finite(t.risk)?`${bounded(t.risk*100)}%`:'—'],['决策间隔',`约 ${cadence(t.minutes)}`],['持有周期',`${t.horizon} 天`],['交易计划',t.plan?'有计划':'无固定计划'],['常用工具',t.tools?.join('、')],['上次决策',stamp(t.updated)],['下次决策',stamp(t.next)],['重置次数',count(t.cycles)],['关注标的',(t.symbols||[]).map(assetBtn)]])}
      ${t.last_reset?note('最近重置',`${stamp(t.last_reset.ts)} · ${t.last_reset.reason} · 重置前净值 ${decimal(t.last_reset.before)}`):''}`;
  }
  function profileHistory(t) {
    const history=t.history||[], sym=modal.symbol;
    const shown=history.filter(h=>!sym||sym===h.symbol);
    return html`<div class="history-filter">${['',...new Set(history.map(h=>h.symbol))].map(s=>html`<button data-act="history-filter" data-v="${s}" aria-pressed="${(sym||'')===s}">${s||'全部'}</button>`)}</div>
      ${shown.length?shown.map(h=>html`<article class="decision">
        <div class="cut"><div class="byline">${badge(h.action)}${assetBtn(h.symbol)}<span>${stamp(h.ts)}</span></div>${modeTag(h.engine)}</div>
        <p>${h.text||'暂无观点'}</p>
        ${paperOrder(h)}${selfReport(h)}
        ${finite(h.longDelta)?html`<div class="byline"><span>操作前 · ${pct(h.before)}</span><span>目标 · ${pct(h.target)}</span><span>多仓变化 · ${decimal(h.longDelta*100)} 个百分点</span></div>`:''}
        ${h.plan?html`<p class="plan">计划 · ${h.plan}</p>`:''}
        <div class="byline"><span>情绪 · ${h.mood||'—'}</span><span>价格 · ${price(h.price,h.symbol)}</span><span>仓位 · ${weight(h.weight)}</span></div>
      </article>`):empty('暂无决策记录')}`;
  }
  async function loadSkill(id) {
    if(!/^p\d+$/.test(id)) return;
    try {
      const r=await fetch(`/api/skill/${encodeURIComponent(id)}`,{signal:AbortSignal.timeout(10000)});
      if(!r.ok) throw new Error();
      skillCache.set(id,await r.text());
    } catch {}
    if (modal?.kind==='profile'&&modal.id===id&&modal.tab==='skill') {
      render('#skill',skillCache.has(id)?html`<pre>${skillCache.get(id)}</pre>`:html`<button class="more" data-act="retry-skill">读取失败，点击重试</button>`);
    }
  }
  function profileDetail(t) {
    const tab=modal.tab;
    if(tab==='skill'&&!skillCache.has(t.id)) void loadSkill(t.id);
    return html`<div class="person"><span class="identity">${face(t,48)}<span><b>${t.name}</b><small>${t.age} 岁 · ${t.job} · ${t.style}</small></span></span></div>
      <div class="subnav">${Object.entries({overview:'账户与人设',history:'决策记录',skill:'完整 Skill'}).map(([k,v])=>html`<button data-act="person-tab" data-v="${k}" aria-pressed="${tab===k}">${v}</button>`)}</div>
      ${tab==='overview'?profileOverview(t):tab==='history'?profileHistory(t):html`<div id="skill"><pre>${skillCache.get(t.id)||'正在读取…'}</pre></div>`}`;
  }
  function technicals() {
    const a=current(), b=a.bars?.at(-1)||{};
    return html`${note(b.trend||'趋势待定',b.pattern||'尚未识别到技术形态')}
      ${detailList([['交易日',b.date],['状态',a.stale?'数据延迟':b.complete===false?'当日未收盘':b.date?'已收盘':'等待行情'],
      ['开盘价',price(b.open)],['收盘 / 最新价',price(b.close)],['最高价',price(b.high)],['最低价',price(b.low)],['支撑位',price(b.support)],['阻力位',price(b.resistance)],['RSI 14',decimal(b.rsi)],['ATR 14',price(b.atr)],['MA 5 / 10',`${price(b.ma5)} / ${price(b.ma10)}`],['MA 20 / 60',`${price(b.ma20)} / ${price(b.ma60)}`],['布林带上轨',price(b.boll_up)],['布林带中轨',price(b.boll_mid)],['布林带下轨',price(b.boll_low)],['MACD',price(b.macd)],['行情来源',a.source],['更新时间',stamp(a.asof)]])}
      ${note('图表操作','滚轮或双指缩放，拖动平移，双击恢复区间。键盘方向键查看蜡烛，加减键缩放。形态标记采用后续两个交易日确认的局部高低点。')}`;
  }
  function signalDetail() {
    const a=current(),s=a.signal||{};
    return html`<div class="cut"><h2 class="${s.direction}">${directions[s.direction]} · ${s.phase||'未定'} ${finite(s.score)?bounded(s.score)+'%':''}</h2>${modeTag(s.judge)}</div>
      <small>${scoreLabel(s)} · 研判时间 ${stamp(s.ts)} ${a.stale?' · 行情延迟':''}</small>
      ${note('裁决依据',s.reason)}${modelExplanation(s)}${note('失效条件',s.invalidation)}
      ${liveCrowd(s.crowd)}
      ${flowDetails(s.flow,true)}
      ${opinionMeter(s.counts)}${phaseMeter(s,true)}
      <small>极端高潮、阴跌显示量价与行为匹配度。极端恐惧、上涨后磨盘、无人问津依次显示低信心观望者、等回调者、淡出者占有效样本的比例。各项百分数均不代表胜率。</small>`;
  }
  function about() {
    const budget=state?.budget;
    return html`${detailList([['服务状态',error||state?.status||'连接中'],['运行模式',engine(state?.mode)],['实时人物提示',({classic:'原始提示',intent:'意愿与行动',order:'模拟委托单',attention:'关注与信心'})[state?.behavior]||'—'],['优先观察',state?.focus||'按自选轮换'],['数据更新时间',stamp(state?.updated)],['最近同步',stamp(lastPoll)],['模型任务 / 日上限',budget?`${budget.used} / ${budget.limit}`:'—'],['显示时区',Intl.DateTimeFormat().resolvedOptions().timeZone]])}
      ${note('数据与模拟','页面每 5 秒读取一次服务状态，行情、新闻和散户决策各自更新。日线按交易日标记，时间按浏览器所在时区显示。行情可能延迟，信息来源与时间可在行情图下方查看。')}
      ${note('信号解读','散户账户、仓位和决策均为模拟。买入可能是平空，卖出也可能是开空。账户按美元等值记账，不计汇率变动。规则计算和模型输出会分别标注，偏空阶段显示量价与行为匹配度，偏多阶段显示关键行为人数占比，两者都不能当作胜率。')}
      ${note('使用限制','本工具仅供研究，不连接真实交易账户。公开新闻和评论可能包含未经证实的说法，请核对原文。')}`;
  }
  function paintModal() {
    if(!modal) return;
    const {kind,id}=modal;
    if(kind==='expand') {
      dialog.className='fullscreen';
      if(!$('.market',dialog)) {
        render(dialog,html`<section class="market"><h2 class="sr-only" id="detail-title">${selected} 行情图表</h2><div class="quote"></div><div class="controls"></div><div class="plot"></div><div class="foot"></div></section>`);
      }
      market($('.market',dialog),true);
      return;
    }
    dialog.className=kind==='compare'?'compare':'';
    const a=state?current():{};
    const title={about:'运行状态与说明',profile:'散户档案',signal:`${a.symbol} 共振研判`,technicals:`${a.symbol} 技术结构`,story:'情报详情',audit:'事件回放',compare:'散户决策对照'}[kind];
    let contents;
    if(kind==='profile'&&findTrader(id)) contents=profileDetail(findTrader(id));
    if(kind==='story'&&findArticle(id)) contents=article(findArticle(id),true);
    if(kind==='signal') contents=signalDetail();
    if(kind==='audit') contents=audit(state.report?.cases?.[Number(id)]);
    if(kind==='technicals') contents=technicals();
    if(kind==='about') contents=about();
    if(kind==='compare') contents=behaviorComparison(state.experiment?.rows);
    render(dialog,html`<div class="head"><h2 id="detail-title">${title}</h2>${button('close','close','关闭')}</div><div class="modal-body">${contents||empty('记录已更新')}</div>`);
  }
  function show(kind,options={}) {
    modal={kind,...options};
    paintModal();
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop=0;
  }


  function status() {
    const online=state&&!error, rules=state?.mode==='rules';
    render('#connection',html`<i class="dot ${online?'buy':error?'sell':'warn'}"></i>${error?'连接中断':online?(rules?'规则模拟':engine(state.mode)+' 模拟'):'连接中'}`);
    render('#synced',lastPoll?html`同步于 ${stamp(lastPoll).slice(11)}`:'');
    const warning=state?.status&&state.status!=='本地同步中'?state.status:'';
    $('#notice').hidden=!error&&!warning;
    render('#notice',error?html`${icon('info',16)}${error}${state?'，保留上次读取结果。':'。'} 5 秒后自动重试。<button class="soft" data-act="refresh">立即重试</button>`:warning?html`${icon('info',16)}${warning}`:'');
    $('#loading').hidden=!!state||!!error;
    $('#refresh').classList.toggle('syncing',loading);
    $('#refresh').disabled=loading;
  }
  function draw() {
    if (!state) return;
    $('#'+page).hidden=false;
    if (page==='board') {
      watch(); market($('#board .market')); signal(); feed(); brief();
    }
    if(page==='profiles') profiles();
    if(page==='news') news();
    if(page==='replay') replay();
    if(modal&&modal.kind!=='story'&&!(modal.kind==='profile'&&modal.tab==='skill')) paintModal();
    document.querySelectorAll('time[data-ts]').forEach(el=>{el.textContent=relative(Number(el.dataset.ts))});
  }
  function navigate() {
    const name=location.hash.slice(1);
    page=Object.hasOwn(tabs,name)?name:'board';
    if(dialog.open) dialog.close();
    for(const key of Object.keys(tabs)) $('#'+key).hidden=page!==key||!state;
    document.title=`${tabs[page]} · 韭菜模拟器`;
    render('#nav',html`${Object.entries(tabs).map(([id,title])=>html`<a href="#${id}" aria-current="${id===page?'page':'false'}">${icon(tabIcons[id],17)}${title}</a>`)}`);
    draw();
    window.scrollTo({top:0,behavior:'instant'});
  }
  async function poll() {
    if(loading) return;
    loading=true;
    $('#refresh').disabled=true;
    let revised=false;
    try {
      const response=await fetch('/api/state',{cache:'no-cache',signal:AbortSignal.timeout(15000)});
      if(response.status!==304) {
        if(!response.ok) throw new Error();
        const raw=await response.text();
        if(raw!==lastData) {
          const next=JSON.parse(raw);
          if(!next||!Array.isArray(next.assets)) throw new Error();
          state={...next,news:next.news||[],sectors:next.sectors||[],traders:next.traders||[]};
          if(state.assets.length&&!current().symbol) selected=state.assets[0].symbol;
          revised=true;
          lastData=raw;
        }
      }
      error='';
      lastPoll=Math.floor(Date.now()/1000);
    } catch {error='暂时无法读取模拟状态'}
    loading=false;
    status();
    if(revised) draw();
    else {
      document.querySelectorAll('time[data-ts]').forEach(el=>{el.textContent=relative(Number(el.dataset.ts))});
      if(modal?.kind==='about') paintModal();
    }
  }
  function setAsset(value) {
    if(!state.assets.some(a=>a.symbol===value)) return;
    if(dialog.open) dialog.close();
    selected=value;
    f.limit=12;
    if(page==='board') draw();
    else location.hash='board';
    requestAnimationFrame(()=>{
      const row=$('.symbol[aria-pressed="true"]');
      if(row&&row.parentElement.scrollWidth>row.parentElement.clientWidth) {
        row.scrollIntoView({inline:'nearest',block:'nearest'});
      }
    });
  }
  function controls() {
    market($('#board .market'));
    if(modal?.kind==='expand') paintModal();
  }
  document.addEventListener('click',e=>{
    const el=e.target.closest('[data-act]');
    if(!el) return;
    const v=el.dataset.v;
    switch(el.dataset.act) {
      case 'refresh':
        $('#refresh').classList.add('syncing');
        void poll(); break;
      case 'about':show('about');break;
      case 'close':dialog.close();break;
      case 'asset':setAsset(v);break;
      case 'sort':f.watchSort=(f.watchSort+1)%3;watch();break;
      case 'range':
        chartOpts.range=Number(v);
        controls(); chart?.reset(); fullChart?.reset();break;
      case 'indicator':
        if(Object.hasOwn(labels,v)) chartOpts[v]=!chartOpts[v];
        controls();break;
      case 'reset':(fullChart||chart)?.reset();break;
      case 'expand':show('expand');break;
      case 'technicals':
        fullChart?.destroy(); fullChart=null;
        show('technicals');break;
      case 'signal':show('signal');break;
      case 'window-period':windowPick.period=Number(v);chooseDay('');break;
      case 'window-day':chooseDay(v);break;
      case 'window-step': {
        const select=$('[data-period-date]');
        const option=select?.options[select.selectedIndex+Number(v)];
        if(option) chooseDay(option.value);
        break;
      }
      case 'audit':show('audit',{id:v});break;
      case 'compare':show('compare',{symbol:v});break;
      case 'feed':f.feed=v; f.limit=12; feed();break;
      case 'more':f.limit+=16; feed();break;
      case 'opinion':show('profile',{id:v,tab:'history',symbol:el.dataset.symbol});break;
      case 'profile':show('profile',{id:v,tab:'overview'});break;
      case 'person-tab':modal.tab=v; modal.symbol=''; paintModal();break;
      case 'retry-skill':void loadSkill(modal.id);break;
      case 'history-filter':modal.symbol=v; paintModal();break;
      case 'sector':f.sector=v; f.newsLimit=16; news();break;
      case 'allnews': {
        f.newsQuery=f.sector=f.comments='';
        f.newsLimit=16;
        const query=$('[data-search=newsQuery]');
        if(query) query.value='';
        const sort=$('[data-filter=comments]');
        if(sort) sort.value='';
        location.hash='news';break;
      }
      case 'comments':
        if(openNews.has(v)) openNews.delete(v);
        else openNews.add(v);
        news();break;
      case 'story':show('story',{id:v});break;
      case 'more-news':f.newsLimit+=16; news();break;
    }
  });
  document.addEventListener('keydown',e=>{
    if(!e.target.matches('.window-hits button')) return;
    const select=$('[data-period-date]');
    const change={ArrowLeft:-1,ArrowRight:1,Home:-select.selectedIndex,End:select.length-1-select.selectedIndex};
    if(!Object.hasOwn(change,e.key)) return;
    e.preventDefault();
    const next=select.options[select.selectedIndex+change[e.key]];
    if(!next) return;
    chooseDay(next.value);
    $('.window-hits button[aria-pressed="true"]')?.focus({preventScroll:true});
  });
  document.addEventListener('change',e=>{
    if(e.target.matches('[data-period-date]')) {
      chooseDay(e.target.value);
      $('[data-period-date]')?.focus({preventScroll:true});
      return;
    }
    const compare=e.target.dataset.compare;
    if(modal?.kind==='compare'&&['symbol','id'].includes(compare)) {
      modal[compare]=e.target.value;
      paintModal();
      $(`select[data-compare="${compare}"]`,dialog)?.focus({preventScroll:true});
      return;
    }
    const key=e.target.dataset.filter;
    if(!key||!Object.hasOwn(f,key)) return;
    f[key]=e.target.value;
    f.limit=12;f.newsLimit=16;
    draw();
  });
  document.addEventListener('input',e=>{
    const key=e.target.dataset.search;
    if(!key||!Object.hasOwn(f,key)) return;
    f[key]=e.target.value;
    f.newsLimit=16;
    if(key==='query') profiles(); else news();
  });
  dialog.addEventListener('click',e=>{
    if(e.target!==dialog) return;
    const r=dialog.getBoundingClientRect();
    if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom) dialog.close();
  });
  dialog.addEventListener('close',()=>{
    modal=null;
    fullChart?.destroy();
    fullChart=null;
    render(dialog,'');
  });
  window.addEventListener('hashchange',navigate);
  render('#refresh',icon('refresh',17)); render('#about',icon('help',19));
  navigate();
  void poll();
  setInterval(()=>{if(!document.hidden) void poll()},5000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden) void poll()});

})();
