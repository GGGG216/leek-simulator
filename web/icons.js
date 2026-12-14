// All graphic fragments are produced from static paths and palettes.
(() => {
  const shapes = {
    bell:'<path d="M18 9a6 6 0 0 0-12 0c0 5-2 6-2 8h16c0-2-2-3-2-8M10 20q2 2 4 0"/>',
    settings:'<path d="m9.6 3 .6-1h3.6l.6 2.4 2.1 1.2 2.4-.6 1.9 3.2-1.7 1.9v3.8l1.7 1.9-1.9 3.2-2.4-.6-2.1 1.2-.6 2.4h-3.6l-.6-2.4-2.1-1.2-2.4.6-1.9-3.2 1.7-1.9v-3.8L3.2 8.2 5.1 5l2.4.6 2.1-1.2Z"/><circle cx="12" cy="12" r="3.2"/>',
    archive:'<path d="M3 4h18v5H3zM5 9v11h14V9m-9 4h4"/>',
    board:'<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/>',
    people:'<circle cx="9" cy="8" r="3.5"/><path d="M2 20v-1a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v1M16 5a3 3 0 0 1 0 6M18 14a5 5 0 0 1 4 5v1"/>',
    news:'<rect x="3" y="3" width="15" height="18" rx="2"/><path d="M18 8h3v11a2 2 0 0 1-2 2h-3M7 7h7M7 11h7M7 15h4"/>',
    replay:'<path d="M3 10a9 9 0 1 1 2 8M3 4v6h6M12 7v5l3 2"/>',
    refresh:'<path d="M20 9a8.5 8.5 0 0 0-15-3L3 9m0-5v5h5M4 15a8.5 8.5 0 0 0 15 3l2-3m0 5v-5h-5"/>',
    info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.25"/>',
    help:'<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.6 2.4 0 1 1 4 2.4Q12 12 12 14m0 2.5v.15"/>',
    sort:'<path d="M7 20V4m-4 4 4-4 4 4m6-4v16m4-4-4 4-4-4"/>',
    search:'<circle cx="10.5" cy="10.5" r="7"/><path d="m16 16 5 5"/>',
    watch:'<path d="M5 5v4m0 9v2M2.8 9h4.4v9H2.8zM12 2v4m0 8v4M9.8 6h4.4v8H9.8zM19 6v4m0 8v4m-2.2-12h4.4v8h-4.4z"/>',
    radar:'<path d="M21 12a9 9 0 1 1-7-8.8M17 12a5 5 0 1 1-5-5m.5 4.5 6-6"/><circle cx="19" cy="5" r="1.5"/><circle cx="12" cy="12" r="1"/>',
    activity:'<path d="M2 12h5l3-9 4 18 3-9h5"/>',
    clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    plus:'<path d="M5 12h14M12 5v14"/>',
    minus:'<path d="M5 12h14"/>',
    close:'<path d="m6 6 12 12M18 6 6 18"/>',
    right:'<path d="m9 6 6 6-6 6"/>',
    down:'<path d="m6 9 6 6 6-6"/>',
    upper:'<path d="m6 15 6-6 6 6"/>',
    arrow:'<path d="M4 12h16m-6-6 6 6-6 6"/>',
    long:'<path d="M2 18 10 10l4 4 8-9m-7 0h7v7"/>',
    short:'<path d="m2 6 8 8 4-4 8 9m-7 0h7v-7"/>',
    wait:'<path d="M2 13h4l3-4 5 6 3-4h5m-4-4 4 4-4 4"/>',
    buy:'<path d="m6 18 12-12M7 6h11v11"/>',
    sell:'<path d="m6 6 12 12M7 18h11V7"/>',
    hold:'<path d="M4 12h16"/>',
    expand:'<path d="M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6"/>',
    collapse:'<path d="M10 4v6H4m10-6v6h6m-6 10v-6h6m-10 6v-6H4"/>',
    outside:'<path d="M14 4h6v6m0-6L10 14m-1-9H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
    chat:'<path d="M20 12a8 8 0 0 1-8 8q-2.5 0-4-1l-5 1 1.5-4A8.5 8.5 0 1 1 20 12Z"/>',
    code:'<path d="m7 7-5 5 5 5M17 7l5 5-5 5M14 4l-4 16"/>',
    chart:'<path d="M4 19h16M6 15v-5m6 5V4m6 11V8"/>',
    filter:'<path d="M3 7h4m4 0h10M3 17h10m4 0h4"/><circle cx="9" cy="7" r="2"/><circle cx="15" cy="17" r="2"/>',
    globe:'<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
    lightning:'<path d="M14 2 4 14h7l-1 8 10-12h-7z"/>',
    bot:'<rect x="4" y="7" width="16" height="13" rx="3"/><path d="M12 7V3M10 3h4M9 12v3m6-3v3m5-4h2M2 11h2"/>',
    stack:'<path d="m2 8 10-5 10 5-10 5Zm0 4.5 10 5 10-5M2 17l10 5 10-5"/>',
    book:'<path d="M5 20V6q0-3 3-3h11v14H8q-3 0-3 3t3 2h11M9 8h6m-6 4h4"/>',
    check:'<path d="m4 12 5 5L20 6"/>',
  };
  function icon(name,size=18) {
    return `<svg aria-hidden="true" class="ico" width="${Number(size)}" height="${Number(size)}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${shapes[name] || ''}</svg>`;
  }
  const coins = {
    BTC:['#f89a1d','<g fill="#fff" transform="rotate(14 16 16)"><path d="M9 8h9.5C25 8 25 15 21 16c5.5 1 5 9-2 9H9v-2l2-1V11L9 10zm6 2.5v4.2h2c4 0 4-4.2 0-4.2zm0 6.6v5.1h2c5 0 5-5.1 0-5.1Z" fill-rule="evenodd"/><path d="M13 5h2v4h-2zm4 0h2v4h-2zm-4 19h2v4h-2zm4 0h2v4h-2z"/></g>'],
    GOLD:['#3a321e','<path fill="#f2ba45" d="M4.5 16.5h9l2 7h-13zm14 0h9l2 7h-13zm-7-8h9l2 7h-13z"/><path fill="#ffe49d" d="M4.5 16.5h9l-1.5 2H4zm14 0h9l-1.5 2h-8zm-7-8h9l-1.5 2h-8z"/>'],
    '3690.HK':['#ffd60f','<path fill="#16191a" d="M7 15c0-5 5-8 10-8l4-3-1 5 5 1-3 4-4-1 1 5 5 5-7-2-4-5-2 2 1 4-6 3 2-7-4-3z"/><circle cx="18" cy="10" r="1" fill="#ffd60f"/>'],
    '0100.HK':['#f3f4f9','<g fill="none" stroke-width="3" stroke-linecap="round"><path d="M6 17v-2m4 6V9" stroke="#6961ff"/><path d="M14 24V7m4 15V10" stroke="#ea4b9b"/><path d="M22 19v-7m4 5v-2" stroke="#ff854c"/></g>'],
    MU:['#1460b8','<g fill="none" stroke="white"><ellipse stroke-width="1.4" cx="16" cy="16" rx="15" ry="6" transform="rotate(-34 16 16)"/><path stroke-width="2.3" d="M9 21v-7q3-5 7 0 4-5 7 0v7m-7-7v7"/></g>'],
    QQQ:['#4137ae','<path d="m5 21 8-13 3 5-5 8zm8 0 7-11 7 11h-5l-2-4-2.5 4z" fill="#f4f2ff"/>'],
    AAPL:['#e6e8ec','<path fill="#141719" d="M22.9 16.2c0-2.7 2.1-4.1 2.2-4.2-1.3-1.9-3.3-2.1-4-2.2-1.8-.2-3.3 1-4.3 1s-2.3-.9-3.9-.9c-3 0-5.8 2.3-5.8 6.6 0 4.6 3.3 10 5.6 10 1.3 0 2.3-.9 4.1-.9s2.7.9 4.2.9c2.6 0 4.9-5.4 5-5.7-.1 0-3.1-1.1-3.1-4.6M20.9 4.5c-2 .1-4.7 2.3-4.5 5.1 2.4.2 4.9-2.5 4.5-5.1"/>'],
    KO:['#e82939','<path fill="#fff" d="M2 21Q10 14 17 16T30 12Q24 21 17 19T2 21"/><path fill="none" stroke="#fff" stroke-width="2" d="M15 10c4-4 0-5-5 1s0 6 4 2m1 11q5-4 10-3"/>'],
    PEPE:['#387448','<path fill="#86b849" d="M4 18Q4 8 13 10 22 4 25 14q6 9-3 10L10 25q-7-1-6-7"/><g fill="#faf8eb" stroke="#1c341b" stroke-width="1"><ellipse cx="11" cy="14" rx="5" ry="3"/><ellipse cx="21" cy="13" rx="5" ry="3"/></g><circle cx="13" cy="14" r="2"/><circle cx="23" cy="13" r="2"/><path fill="none" d="M8 20q6 3 17-1" stroke="#b75138" stroke-width="3" stroke-linecap="round"/>'],
  };
  function asset(symbol,size=32){
    const [bg,body] = Object.hasOwn(coins,symbol) ? coins[symbol] : ['#42505a','<path fill="#fff" d="M8 20h4v5H8zm6-6h4v11h-4zm6-6h4v17h-4z"/>'];
    return `<svg aria-hidden="true" class="coin" width="${Number(size)}" height="${Number(size)}" viewBox="0 0 32 32"><circle cx="16" cy="16" r="16" fill="${bg}"/>${body}</svg>`;
  }
  const colors=['#bcd9fa','#e9b88b','#a8b1e4','#f1b4b7','#adcec3','#d1aee0','#c3dc8e','#93cdd9','#e7cf8c'];
  const cuts=[
    'M13 29Q5 9 26 8q13-7 20 6 5 6 1 16l-4-10-6-3q-2 6-18 4l-3 9Z',
    'M12 28Q7 6 31 6q20 0 17 25l-4-3q1-8-13-11-6 8-16 8l1 5-3 1Z',
    'M12 29Q7 18 13 11l-2-5 9 2 4-5 7 4 12-2-1 4q9 5 6 18l-3 2-4-12Q29 23 20 17l-5 13Z',
    'M12 32Q9 6 31 6q18 0 18 23l-4 2q-1-18-15-17-12-1-15 16Z',
    'M13 30Q6 18 16 8q9-7 16-1 19-2 16 24l-3-2-4-12Q36 26 19 24l-3 6Z'
  ];
  function avatar(id,size=36){
    let n=0;
    for (const ch of String(id)) n=(n*31+ch.codePointAt(0))%100000;
    const bg=colors[n%colors.length], shirt=['#35496d','#49755a','#80516c','#395060','#684d42'][(n*3)%5];
    const hair=['#42302b','#24252c','#3c2d35','#4c4242','#544034','#32323c','#28242e'][n%7];
    const skin=['#f7bf91','#facda6','#e7ac83','#f8d8b5'][n%4];
    const glasses=n%3===1?'<g fill="none" stroke="#20242b" stroke-width="2.3"><rect x="17" y="26" width="11" height="9" rx="4"/><rect x="32" y="26" width="11" height="9" rx="4"/><path d="M28 29h4"/></g>':'';
    const long=n%5===1?`<path d="M11 45V24h37l2 21H11Z" fill="${hair}"/>`:'';
    return `<svg aria-hidden="true" class="avatar" width="${Number(size)}" height="${Number(size)}" viewBox="0 0 60 60"><rect width="60" height="60" fill="${bg}"/>${long}
      <path d="M6 64Q9 44 30 44t24 20Z" fill="${shirt}"/><g fill="${skin}"><rect x="24" y="36" width="12" height="14" rx="6"/><circle cx="14" cy="31" r="4"/><circle cx="46" cy="31" r="4"/><rect x="14" y="10" width="32" height="35" rx="15"/></g>
      <path d="${cuts[n%5]}" fill="${hair}"/><g fill="#2e252b"><ellipse cx="23" cy="30" rx="1.6" ry="2.1"/><ellipse cx="37" cy="30" rx="1.6" ry="2.1"/></g>${glasses}
      <path d="M26 37q4 ${n%4===0?'0':'4'} 8 0" stroke="#804f44" stroke-width="2" stroke-linecap="round" fill="none"/></svg>`;
  }
  window.Glyph={icon,asset,avatar};
})();
