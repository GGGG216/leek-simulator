(() => {

  'use strict';
  const $ = (selector,scope=document) => scope.querySelector(selector);
  const dialog = $('#detail');
  const tabs = {board:'实时看板',profiles:'散户档案',news:'情报库',replay:'历史回放'};
  const tabIcons = {board:'board',profiles:'people',news:'news',replay:'replay'};
  const directions = {long:'看多',short:'看空',wait:'观望'};
  const actions = {buy:'买入',hold:'观望',sell:'卖出'};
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
      el.innerHTML=content;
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
  function gauge(score) {
    const n=bounded(score);
    return html`<div class="gauge">
      <svg viewBox="0 0 120 104" aria-hidden="true">
        <circle cx="60" cy="60" r="46" fill="none" stroke="#2d3336" stroke-width="8" pathLength="100" stroke-dasharray="75 100" transform="rotate(135 60 60)" stroke-linecap="round"/>
        ${n?html`<circle cx="60" cy="60" r="46" fill="none" stroke="currentColor" stroke-width="8" pathLength="100" stroke-dasharray="${n*.75} 100" transform="rotate(135 60 60)" stroke-linecap="round"/>`:''}
        <circle cx="60" cy="60" r="56" fill="none" stroke="#70797e" stroke-width="3" pathLength="100" stroke-dasharray="${'0.4 2.6 '.repeat(25)} .4 100" transform="rotate(135 60 60)"/>
      </svg><div><b>${finite(score)?n:'—'}<small>%</small></b><span>阶段匹配度</span></div></div>`;
  }
  function opinionMeter(counts={}) {
    const total=Object.keys(actions).reduce((n,k)=>n+count(counts?.[k]),0);
    return html`<div class="opinion">
      <div class="cut"><h3>散户意向</h3><span>${total} 人参与</span></div>
      <div class="bar">${Object.keys(actions).filter(k=>counts?.[k]>0).map(k=>html`<i class="${k}" style="flex-grow:${count(counts[k])}"></i>`)}</div>
      <div class="bar-key">${Object.entries(actions).map(([k,v])=>html`<span><i class="dot ${k}"></i>${v}<b>${count(counts?.[k])}</b></span>`)}</div>
    </div>`;
  }
  function phaseMeter(s,details=false) {
    return html`<div class="phases"><h3>市场阶段</h3>${(s.phases||[]).map(p=>html`
      <div class="phase ${p.name===s.phase?'primary':''}"><span>${p.name}</span>
        <i><u style="width:${bounded(p.score)}%"></u></i><b>${finite(p.score)?bounded(p.score)+'%':'—'}</b>
        ${details&&finite(p.people)?html`<small>行为匹配 ${count(p.people)} 人 · ${count(p.styles)} 类风格 · ${p.qualified?'达到共振门槛':'未达共振门槛'}</small>`:''}</div>`)}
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
        </div>${gauge(s.score)}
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
  function replay() {
    const report=state.report||{}, cases=report.cases||[];
    const field=(k,v,cls='')=>html`<div><small>${k}</small><b class="${cls}">${v}</b></div>`;
    render('#replay',html`${titleLine('历史回放','对照历史行情，检查信号出现时的证据与后续表现')}
      ${cases.length?html`
        <div class="panel summary"><div><h2>回放结果</h2><p>${report.summary}</p></div><strong>${cases.filter(c=>c.passed).length} <small>/ ${cases.length} 通过</small></strong></div>
        <div class="replays">${cases.map((c,i)=>html`<article class="panel case">
          <div class="cut"><span class="identity">${coin(c.symbol,37)}<span><b>${c.name}</b><small>${c.symbol} · ${c.date}${c.end?' 至 '+c.end:''}</small></span></span>
          <span class="badge ${c.passed?'buy':'hold'}">${c.passed?'通过':'未通过'}</span></div>
          <div class="case-stats">${field('预期方向',directions[c.expected]||'—')}${field('研判方向',directions[c.direction]||'—',c.direction)}${field('标的涨跌',pct(c.ret),tone(c.ret))}</div>
          <div class="cut"><h3>${c.phase||'阶段待定'} · ${finite(c.score)?bounded(c.score)+'%':'—'}</h3>${modeTag(c.judge)}</div>
          <p>${c.reason||'暂无裁决依据'}</p>
          <div class="byline"><span>截至 ${c.cutoff||'—'}</span><span>新闻 ${count(c.news)} · 评论 ${count(c.comments)}</span>
          <button class="soft" data-act="audit" data-v="${i}">查看详情${icon('right',14)}</button></div>
        </article>`)}</div>
        ${baseline(report.baseline)}
        <p class="muted">样本仅供复盘。阶段匹配度不代表胜率，历史表现无法保证未来收益。</p>`:
        empty('暂无历史回放',report.summary||'等待生成历史研究报告')}`);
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
            ${v.plan?html`<small>计划 · ${v.plan}</small>`:''}
          </article>`;
        })}
      </details>`:''}`;
  }
  function modelExplanation(c) {
    return c.modelNote?html`<details class="evidence"><summary>${icon('right',15)}模型原始解释 <small>可能误读持仓，请以模拟成交为准</small></summary><article><p>${c.modelNote}</p></article></details>`:'';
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
      <small>研判时间 ${stamp(s.ts)} ${a.stale?' · 行情延迟':''}</small>
      ${note('裁决依据',s.reason)}${modelExplanation(s)}${note('失效条件',s.invalidation)}
      ${opinionMeter(s.counts)}${phaseMeter(s,true)}
      <small>各阶段独立评分，匹配度不代表胜率。研判只纳入每名散户在有效期内的最近一次决策，历史动态可能包含更早的记录。</small>`;
  }
  function about() {
    const budget=state?.budget;
    return html`${detailList([['服务状态',error||state?.status||'连接中'],['运行模式',engine(state?.mode)],['数据更新时间',stamp(state?.updated)],['最近同步',stamp(lastPoll)],['模型任务 / 日上限',budget?`${budget.used} / ${budget.limit}`:'—'],['显示时区',Intl.DateTimeFormat().resolvedOptions().timeZone]])}
      ${note('数据与模拟','页面每 5 秒读取一次服务状态，行情、新闻和散户决策各自更新。日线按交易日标记，时间按浏览器所在时区显示。行情可能延迟，信息来源与时间可在行情图下方查看。')}
      ${note('信号解读','散户账户、仓位和决策均为模拟。买入可能是平空，卖出也可能是开空。账户按美元等值记账，不计汇率变动。规则计算和模型输出会分别标注，阶段分数表示匹配程度，不能当作胜率。')}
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
    dialog.className='';
    const a=state?current():{};
    const title={about:'运行状态与说明',profile:'散户档案',signal:`${a.symbol} 共振研判`,technicals:`${a.symbol} 技术结构`,story:'情报详情',audit:'事件回放'}[kind];
    let contents;
    if(kind==='profile'&&findTrader(id)) contents=profileDetail(findTrader(id));
    if(kind==='story'&&findArticle(id)) contents=article(findArticle(id),true);
    if(kind==='signal') contents=signalDetail();
    if(kind==='audit') contents=audit(state.report?.cases?.[Number(id)]);
    if(kind==='technicals') contents=technicals();
    if(kind==='about') contents=about();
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
      case 'audit':show('audit',{id:v});break;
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
  document.addEventListener('change',e=>{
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
