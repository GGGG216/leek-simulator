/* Long swings use their own time scale. The tape and the evidence remain inspectable. */
(()=>{
  'use strict';
  const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num=n=>Number.isFinite(n)?n:'—';
  const side=s=>s==='up'?'上行':s==='down'?'下行':'未定向';
  const color=s=>s==='up'?'up':s==='down'?'dn':'hold';
  const percent=(n,d)=>d?((n/d)*100).toFixed(1)+'%':'—';
  const move=n=>Number.isFinite(n)?(n>0?'+':'')+n.toFixed(2)+'%':'—';
  const tabs={live:'实时跟踪',years:'年度次数',test:'信号检验',audit:'历史讨论'};
  function spark(a){
    const values=(a.bars||[]).filter(r=>r.complete).slice(-40).map(r=>r.close);
    if(values.length<2)return '';
    const hi=Math.max(...values),lo=Math.min(...values);
    const line=values.map((n,i)=> (i*94/(values.length-1)).toFixed(1)+','+(28-26*(n-lo)/(hi-lo||1)).toFixed(1)).join(' ');
    return `<svg aria-hidden="true" viewBox="0 0 94 30"><polyline vector-effect="non-scaling-stroke" stroke="currentColor" fill="none" stroke-linejoin="round" stroke-width="1.6" points="${line}"/></svg>`;
  }
  function live(state,chosen){
    const a=state.assets.find(x=>x.symbol===chosen)||state.assets[0],p=a?.major;
    const shortlist=state.assets.filter(r=>r.major?.ready);
    const line=shortlist.reduce((n,x)=>n+x.major.count365,0);
    const intro=`<p class="mj-help">每个标的按最近收盘日回看 365 天，已同步的 ${shortlist.length} 个标的合计启动 ${line} 次。同向 40 根内恢复时合并，反向另计。历史不足一年时仅统计可见区间。</p>`;
    return intro+`<div class="mj-row"><div class="mj-select">${state.assets.map(x=>{
      const t=x.major;
      return `<button data-act="major-symbol" data-v="${esc(x.symbol)}" data-mj-symbol="${esc(x.symbol)}" aria-pressed="${a===x}" title="查看${esc(x.name)}">
        <b>${esc(x.symbol==='0100.HK'?'MiniMax':x.symbol)}</b>
        <span class="${color(t?.direction)}">${esc(t?.label||(x.stale?'待同步':'预热中'))}</span>
        <small>${t?.ready?`${t.historyDays<365?t.historyDays+'天':'近一年'} ${num(t.count365)} 次`:'暂无计数'}</small>
        <i class="${color(t?.direction)}">${spark(x)}</i></button>`;
    }).join('')}</div>
    <div class="mj-detail">${p?.ready?`<div class="mj-line"><h3>${esc(a.name)} · <span class="${color(p.direction)}">${esc(p.label)}</span></h3><small>${esc(p.date)} 收盘${p.historyDays<365?' · 仅覆盖 '+num(p.historyDays)+' 天':''}</small></div>
    <div class="mj-facts">
       <span>近 40 根涨跌<b class="${p.ret40>0?'up':'dn'}">${move(p.ret40)}</b></span>
       <span>本轮首次确认<b>${esc(p.eventDate||'—')}</b></span>
       <span>本轮有效日线<b>${num(p.activeDays)} 根</b></span>
    </div>
    <p>${esc(p.detail)}</p>
    <p class="mj-sub">中期${side(p.medium)} · ${esc(a.trend?.label)}。 ${esc(a.social?.contrast)}</p>
    <div class="mj-links"><a href="#social">查看${esc(a.name)}情绪</a><a href="#board">查看 K 线</a></div>
    <div class="mj-history">${p.recent.slice(0,4).map(t=>`<small class="${color(t.direction)}">${esc(t.date.slice(2).replaceAll('-','/'))} ${side(t.direction)}</small>`).join('')}</div>`:
    '<p>等待足够的已收盘日线。历史检验页可离线查看。</p>'}</div></div>`;
  }
  function years(r){
    const peaks=r.symbols.map(s=>r.bySymbol[s].major.max365);
    return `<p class="mj-help">${esc(r.first)} 至 ${esc(r.asof)}。单标的滚动一年峰值 ${Math.max(...peaks)} 次，九个标的合计峰值 ${r.summary.major.max365} 次。年度按首次确认日统计，“—”表示数据不足，首尾年份可能不完整。</p>
    <div class="mj-scroll" tabindex="0"><table><thead><tr><th>年份</th>${r.symbols.map(s=>`<th>${esc(s)}</th>`).join('')}<th>合计</th></tr></thead><tbody>
    ${r.years.slice().reverse().map(y=>`<tr><th>${num(y.year)}</th>${r.symbols.map(s=>`<td><span class="mj-cell" style="--heat:${Math.min(95,(y.counts[s]||0)*8)}%">${num(y.counts[s])}</span></td>`).join('')}<td>${num(y.major.events)}</td></tr>`).join('')}
    <tr><th>滚动峰值</th>${peaks.map(n=>`<td>${num(n)}</td>`).join('')}<td>${num(r.summary.major.max365)}</td></tr>
    </tbody></table></div>`;
  }
  function test(r){
    return `<p class="mj-help">九个标的 · ${num(r.bars)} 根日线。单边窗口在事后筛选，前半程同向可能来自前一段，所以单列新启动。中期与均线为同样本对照。</p>
    <div class="mj-scroll" tabindex="0"><table><thead><tr><th>方法</th><th>启动次数</th><th>持续中位数</th><th>前半程同向</th><th>前半程新启动</th><th>全段漏报</th><th>顺向 / 反向 / 未决</th><th>尾部排除</th><th>反向占比</th></tr></thead><tbody>
    ${Object.entries({major:'40 根大趋势',medium:'中期趋势',baseline:'仅 MA20'}).map(([k,label])=>{
      const m=r.summary[k];
      return `<tr><th>${label}</th><td>${num(m.events)}</td><td>${num(m.medianDuration)} 根</td><td>${num(m.early)} / ${num(m.windows)}</td><td>${num(m.earlyStarts)} / ${num(m.windows)}</td><td>${num(m.missed)}</td><td>${num(m.follow)} / ${num(m.reverse)} / ${num(m.pending)}</td><td>${num(m.excluded)}</td><td>${percent(m.reverse,m.follow+m.reverse+m.pending)}</td></tr>`;
    }).join('')}</tbody></table></div>
    <p class="mj-help">按每个新启动日收盘上下 3 ATR 划界，随后 40 根内按收盘价首次触及的方向计数，未触及记未决，尾部不足 40 根排除。主样本仅 ${num(r.summary.major.downWindows)} 段下行。下方的分时段检验使用另一套 10 根随访口径。</p>`;
  }
  function audit(state){
    const rows=state.discussionAudit?.records||[];
    const compare=state.semanticReport?.records||[];
    const labels=['bullish','bearish','dip','fear','wait','pullback','abandon','plan','bought','unfilled'];
    return `<p class="mj-help">只按可核实的发布时间回看，各来源仅抽取截断前 24 小时内有限页数的公开讨论。历史回补可能漏掉删帖或后续编辑，统计仅作事后对照，未进入原有模型。无样本不能推断冷清。情绪列为命中相应标签的独立账号数，标签可重叠。</p>
    <div class="mj-scroll" tabindex="0"><table><thead><tr><th>标的</th><th>交易日</th><th>来源</th><th>状态</th><th>原帖 / 回复</th><th>账号</th><th>有标签</th><th>看涨</th><th>看跌</th><th>抄底</th><th>担忧</th><th>观望</th><th>等回调</th><th>淡出</th><th>想买</th><th>自述已买</th><th>自述未买成</th></tr></thead><tbody>
    ${rows.map(t=>`<tr><th>${esc(t.symbol)}</th><td>${esc(t.date)}</td><td>${esc(t.sources?.map(x=>x.source).join('、')||'—')}</td><td>${esc(t.status)}</td><td>${num(t.posts)} / ${num(t.replies)}</td><td>${num(t.authors)}</td><td>${num(t.classified)}</td>${labels.map(k=>`<td>${t.authors?num(t.counts?.[k]):'—'}</td>`).join('')}</tr>`).join('')}
    </tbody></table></div>
    ${compare.length?`<div class="mj-line"><h3>DeepSeek 复读 · BTC</h3></div>
    <p class="mj-help">独立抽取另一批 Stocktwits 正文，每个日期每个账号只留一条，不给模型看作者涨跌标签。仅保留能逐字定位原文的标注。分歧反映两种方法识别范围不同，不能据此推算准确率。</p>
    <div class="mj-scroll" tabindex="0"><table><thead><tr><th>交易日</th><th>账号</th><th>词典命中</th><th>模型命中</th><th>至少一个相同标签</th><th>模型看涨 / 看跌</th></tr></thead><tbody>
    ${compare.map(t=>`<tr><th>${esc(t.date)}</th><td>${num(t.n)}</td><td>${num(t.rules.authors)}</td><td>${num(t.model.authors)}</td><td>${num(t.sameLabel.authors)}</td><td>${num(t.model.counts.bullish||0)} / ${num(t.model.counts.bearish||0)}</td></tr>`).join('')}
    </tbody></table></div>`:''}`;
  }
  function render(state,chosen='BTC',mode='live'){
    if(!state.majorReport)return '';
    return `<section class="panel mj" id="mj">
      <div class="head"><h2>大趋势 <small>40 根日线</small></h2>
        <div class="mj-nav">${Object.entries(tabs).map(([key,title])=>`<button data-act="major-mode" data-v="${key}" data-mj-mode="${key}" aria-pressed="${mode===key}">${title}</button>`).join('')}</div></div>
      ${mode==='years'?years(state.majorReport):mode==='test'?test(state.majorReport):mode==='audit'?audit(state):live(state,chosen)}
    </section>`;
  }
  window.MajorPanel={render};
})();
