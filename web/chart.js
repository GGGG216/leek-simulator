/* Daily candles. All horizontal navigation is in trading sessions, including gaps
 * between dates. Prices and indicators always refer to the same source bar. */
(() => {
  'use strict';
  const GREEN = '#35d8a2', RED = '#ff6a7f', INK = '#98a1a9', GRID = '#24292d';
  const GOLD = '#f4bd5a', LILAC = '#b598ff', BLUE = '#73b6fa';
  const clamp = (value, low, high) => Math.max(low, Math.min(value, high));
  const valid = Number.isFinite;
  const color = bar => bar.close >= bar.open ? GREEN : RED;
  const digits = n => n >= 1 || !n ? 2 : clamp(2 - Math.floor(Math.log10(Math.abs(n))), 4, 12);
  const formats = new Map();
  function number(value, precision) {
    if (!valid(value)) return '—';
    if (!formats.has(precision)) formats.set(precision, new Intl.NumberFormat('en-US', {
      maximumFractionDigits: precision, minimumFractionDigits: precision,
    }));
    return formats.get(precision).format(value);
  }
  function volume(n) {
    if (!valid(n)) return '—';
    if (n >= 1e12) return number(n / 1e12, 2) + '万亿';
    if (n >= 1e8) return number(n / 1e8, 2) + '亿';
    if (n >= 1e4) return number(n / 1e4, 2) + '万';
    return number(n, 0);
  }
  function stepFor(range, targetTicks) {
    const raw = range / targetTicks, base = 10 ** Math.floor(Math.log10(raw));
    const steps = [1, 2, 2.5, 5, 10];
    const k = steps.find((value, index) => index === steps.length - 1 ||
      Math.sqrt(value * steps[index + 1]) * base >= raw);
    return {step:k * base, places:clamp(-Math.round(Math.log10(base)) + (k === 2.5 ? 1 : k === 10 ? -1 : 0), 0, 12)};
  }

  // Prefer server values. Fallback calculations also support standalone OHLCV
  // feeds and use all earlier bars, including those outside the viewport.
  function series(rows) {
    const bars = [];
    let fast, slow, signal = 0;
    for (const row of rows) {
      if (!row || ![row.low, row.high, row.open, row.close].every(valid) || row.high < row.low) continue;
      const time = row.time ?? row.ts;
      let date = row.date;
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
        if (!valid(time) || Math.abs(time) > 8.64e12) continue;
        date = new Date(time * 1000).toISOString().slice(0, 10);
      }
      const bar = {...row, date};
      const i = bars.length, close = bar.close;
      bars.push(bar);
      fast = i ? fast + (close - fast) * 2 / 13 : close;
      slow = i ? slow + (close - slow) * 2 / 27 : close;
      signal += (fast - slow - signal) / 5;
      bar.dif ??= fast - slow;
      bar.dea ??= signal;
      bar.macd ??= 2 * (bar.dif - bar.dea);
      for (const n of [5, 10, 20]) {
        const key = 'ma' + n;
        if (i + 1 < n || valid(bar[key])) continue;
        let sum = 0;
        for (let j = i - n + 1; j <= i; j++) sum += bars[j].close;
        bar[key] = sum / n;
      }
      if (i >= 19 && !valid(bar.boll_up)) {
        let variance = 0;
        for (let j = i - 19; j <= i; j++) variance += (bars[j].close - bar.ma20) ** 2;
        const width = 2 * Math.sqrt(variance / 20);
        bar.boll_up = bar.ma20 + width;
        bar.boll_mid = bar.ma20;
        bar.boll_low = bar.ma20 - width;
      }
      if (i >= 4 && !('pivot_high' in bar || 'pivot_low' in bar)) {
        const [a, b, m, d, e] = bars.slice(i - 4);
        if (m.high >= Math.max(a.high, b.high) && m.high > Math.max(d.high, e.high)) bar.pivot_high = m.high;
        if (m.low <= Math.min(a.low, b.low) && m.low < Math.min(d.low, e.low)) bar.pivot_low = m.low;
      }
    }
    return bars;
  }

  class LeekChart {
    constructor(container) {
      this.config = {period: '1d', range: 72, ma: true, volume: true};
      this.bars = [];
      this.canvas = document.createElement('canvas');
      const el = this.canvas;
      Object.assign(el.style, {display:'block', width:'100%', height:'100%', touchAction:'pan-y',
        cursor:'crosshair', userSelect:'none'});
      el.tabIndex = 0;
      el.setAttribute('role', 'img');
      el.setAttribute('aria-description', '左右方向键查看每日行情，加减号缩放，Home 和 End 跳转，双击重置。');
      container.replaceChildren(el);
      this.ctx = el.getContext('2d');
      this.watcher = new ResizeObserver(() => this.request());
      this.watcher.observe(container);
      this.events = new AbortController();
      this.bind();
      this.reset();
    }

    set(options) {
      const prev = this.config;
      const anchor = this.tail && this.bars[this.bars.length - this.tail - 1]?.date;
      const {bars, ...config} = options;
      this.config = {...prev, ...config};
      if (Array.isArray(bars)) this.bars = series(bars);
      const n = this.bars.length;
      if (!n || !this.count || ['range', 'symbol', 'period'].some(k => prev[k] !== this.config[k])) {
        this.reset();
        return;
      }
      this.count = Math.min(n, this.zoomed ? this.count : this.config.range || n);
      const index = anchor ? this.bars.findIndex(b => b.date === anchor) : -1;
      this.tail = clamp(index < 0 ? this.tail : n - index - 1, 0, n - this.count);
      this.request();
    }

    reset() {
      this.tail = 0;
      this.zoomed = false;
      this.pointer = null;
      this.count = Math.min(this.bars.length, this.config.range || this.bars.length);
      this.request();
    }

    destroy() {
      this.watcher.disconnect();
      this.events.abort();
      cancelAnimationFrame(this.frame);
      this.canvas.remove();
    }

    request() {
      if (this.frame) return;
      this.frame = requestAnimationFrame(() => {
        this.frame = null;
        this.draw();
      });
    }

    zoom(factor, x) {
      if (!this.count) return;
      const n = this.bars.length;
      const size = clamp(Math.round(this.count * factor), Math.min(10, n), n);
      if (size === this.count) return;
      const share = x == null ? 1 : clamp((x - 8) / (this.count * this.dx), 0, 1);
      this.tail = clamp(this.tail + Math.round((1 - share) * (this.count - size)), 0, n - size);
      this.zoomed = true;
      this.count = size;
      this.request();
    }

    bind() {
      const el = this.canvas;
      const on = (event, fn) => el.addEventListener(event, fn, {signal:this.events.signal});
      const points = new Map();
      let drag, distance;
      const local = e => {
        const rect = el.getBoundingClientRect();
        return {x:e.clientX - rect.left, y:e.clientY - rect.top};
      };
      on('pointerdown', e => {
        if (e.button !== 0 || !this.count) return;
        el.setPointerCapture(e.pointerId);
        const p = local(e);
        points.set(e.pointerId, p);
        drag = {x:p.x, tail:this.tail};
        this.pointer = p;
        this.request();
      });
      on('pointermove', e => {
        if (!this.count || !this.dx) return;
        const p = local(e);
        if (points.has(e.pointerId)) points.set(e.pointerId, p);
        if (points.size >= 2) {
          const [a, b] = points.values();
          const d = Math.hypot(a.x - b.x, a.y - b.y);
          if (distance && d > 5) this.zoom(distance / d, (a.x + b.x) / 2);
          distance = d;
          this.pointer = null;
        } else {
          if (drag) {
            const offset = Math.round((p.x - drag.x) / this.dx);
            this.tail = clamp(drag.tail + offset, 0, this.bars.length - this.count);
            el.style.cursor = 'grabbing';
          }
          this.pointer = p;
        }
        this.request();
      });
      const release = e => {
        points.delete(e.pointerId);
        drag = distance = null;
        el.style.cursor = 'crosshair';
      };
      const clear = () => { this.pointer = null; this.request(); };
      on('pointerup', release);
      on('pointercancel', e => { release(e); clear(); });
      on('pointerleave', e => { if (!drag && e.pointerType !== 'touch') clear(); });
      on('blur', clear);
      on('wheel', e => {
        if (e.ctrlKey || e.metaKey || !e.deltaY || !this.count || !this.dx) return;
        e.preventDefault();
        this.zoom(e.deltaY > 0 ? 1.17 : 1 / 1.17, local(e).x);
      });
      on('dblclick', () => this.reset());
      on('keydown', e => {
        if (!this.count || !this.dx || e.altKey || e.metaKey || e.ctrlKey) return;
        const maxTail = this.bars.length - this.count;
        let i = this.pointer ? this.index(this.pointer.x) : this.count - 1;
        switch (e.key) {
          case 'ArrowLeft': i--; break;
          case 'ArrowRight': i++; break;
          case 'Home': this.tail = maxTail; i = 0; break;
          case 'End': this.tail = 0; i = this.count - 1; break;
          case '+': case '=': this.zoom(0.8); i = this.count - 1; break;
          case '-': this.zoom(1.25); i = this.count - 1; break;
          case 'Escape': clear(); return;
          case '0': this.reset(); return;
          default: return;
        }
        e.preventDefault();
        if (i < 0 && this.tail < maxTail) this.tail++;
        if (i >= this.count && this.tail) this.tail--;
        this.pointer = {index:clamp(i, 0, this.count - 1)};
        this.request();
      });
    }

    index(x) {
      const i = this.pointer?.index ?? Math.floor((x - 8) / this.dx);
      return clamp(i, 0, this.count - 1);
    }

    draw() {
      const {canvas, ctx:c, config:o, bars, count:n, pointer} = this;
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return;
      const scale = window.devicePixelRatio || 1;
      const pw = Math.round(w * scale), ph = Math.round(h * scale);
      if (canvas.width !== pw || canvas.height !== ph) {
        canvas.width = pw; canvas.height = ph;
      }
      c.setTransform(pw / w, 0, 0, ph / h, 0, 0);
      c.clearRect(0, 0, w, h);
      const fontSize = w < 500 ? 10.5 : 11.5;
      c.font = fontSize + 'px "Helvetica Neue",Arial,"Noto Sans CJK SC",sans-serif';
      c.textBaseline = 'middle';
      const text = (str, x, y, fill = INK, align = 'left') => {
        c.fillStyle = fill; c.textAlign = align;
        c.fillText(str, x, y);
      };
      const width = str => c.measureText(str).width;
      const line = (x1, y1, x2, y2, stroke, dash = []) => {
        c.beginPath(); c.setLineDash(dash); c.strokeStyle = stroke;
        c.moveTo(x1, y1); c.lineTo(x2, y2); c.stroke(); c.setLineDash([]);
      };
      const box = (x, y, bw, bh, fill, stroke) => {
        c.fillStyle = fill;
        c.beginPath();
        if (c.roundRect) c.roundRect(x, y, bw, bh, 3);
        else c.rect(x, y, bw, bh);
        c.fill();
        if (stroke) { c.strokeStyle = stroke; c.stroke(); }
      };
      if (!n || w < 160 || h < 120) {
        const message = n ? '图表区域过小' : '暂无 K 线数据';
        text(message, w / 2, h / 2, INK, 'center');
        canvas.setAttribute('aria-label', message);
        return;
      }

      const start = bars.length - this.tail - n;
      const view = bars.slice(start, start + n), last = view[n - 1];
      const plotTop = o.ma && o.boll ? 40 : o.ma || o.boll ? 23 : 6;
      const bottom = h - 24;
      const volH = o.volume ? Math.round(h * (o.macd ? .175 : .206)) : 0;
      const oscH = o.macd ? Math.round(h * .23) : 0;
      const volTop = bottom - volH - oscH;
      const oscTop = bottom - oscH;
      const plotH = volTop - plotTop;
      const layers = [];
      if (o.ma) layers.push([['ma5','MA5',GOLD], ['ma10','MA10',LILAC], ['ma20','MA20',BLUE]]);
      if (o.boll) layers.push([['boll_up','UP','#61cdde'], ['boll_mid','MID',BLUE], ['boll_low','DN','#61cdde']]);

      let high = -Infinity, low = Infinity, highI = 0, lowI = 0, maxVol = 0;
      let oscMin = 0, oscMax = 0;
      view.forEach((bar, i) => {
        if (bar.high >= high) { high = bar.high; highI = i; }
        if (bar.low <= low) { low = bar.low; lowI = i; }
        if (valid(bar.volume)) maxVol = Math.max(maxVol, bar.volume);
        oscMin = Math.min(oscMin, bar.dif, bar.dea, bar.macd);
        oscMax = Math.max(oscMax, bar.dif, bar.dea, bar.macd);
      });
      const hi = high, lo = low;
      for (const [key] of layers.flat()) {
        for (const b of view) if (valid(b[key])) {
          high = Math.max(high, b[key]);
          low = Math.min(low, b[key]);
        }
      }
      const padding = high - low > Math.abs(high) * 1e-12 ? (high - low) * Math.min(.23, 19 / Math.max(1, plotH - 38))
        : Math.abs(high) * .01 || 1;
      high += padding; low -= padding;
      const decimals = digits(last.close);
      const price = value => number(value, decimals);
      const {step, places} = stepFor(high - low, Math.max(2, plotH / 45));
      const axisWidth = Math.ceil(Math.max(44, width(price(high)) + 12, width(price(low)) + 12, width(number(high, places)) + 9));
      const right = w - axisWidth - 4;
      const gap = clamp((right - 8) * 2 / n, 10, 28);
      const dx = this.dx = (right - 8 - gap) / n;
      const X = i => 8 + (i + .5) * dx;
      const Y = value => plotTop + (high - value) * plotH / (high - low);
      const active = pointer ? this.index(pointer.x) : n - 1;
      const selected = view[active];
      const py = pointer?.y ?? Y(selected.close);
      const closeLabel = selected.complete === false ? '最新' : '收盘';
      canvas.setAttribute('aria-label', [o.symbol, o.period, 'K 线', selected.date,
        '开盘 ' + price(selected.open), '最高 ' + price(selected.high), '最低 ' + price(selected.low),
        closeLabel + ' ' + price(selected.close), o.currency, '成交量 ' + volume(selected.volume)].filter(Boolean).join(' '));

      const axis = (str, y, fill, ink) => {
        box(right + 1, y - 9, axisWidth, 18, fill);
        text(str, right + axisWidth / 2 + 1, y, ink, 'center');
      };
      const latestY = Y(last.close);
      const priceHover = pointer && py >= plotTop && py <= volTop;
      const showLatest = !this.tail && (!priceHover || Math.abs(py - latestY) > 18);
      const ticks = Math.floor(high / step) - Math.ceil(low / step);
      for (let k = 0; k <= ticks && k < h; k++) {
        const value = (Math.ceil(low / step) + k) * step;
        const y = Math.floor(Y(value)) + .5;
        line(0, y, right, y, GRID);
        if (y < plotTop + 4 || y > volTop - 5 || (showLatest && Math.abs(y - latestY) < 16)
            || (priceHover && Math.abs(y - py) < 16)) continue;
        text(number(value, places), w - 8, y, INK, 'right');
      }
      const dateWidth = width(selected.date) + 12;
      const dateCenter = clamp(X(active), dateWidth / 2, w - dateWidth / 2);
      const labels = Math.max(2, Math.floor(right / 79) + 1);
      const firstI = Math.min(n - 1, Math.max(0, Math.ceil(14 / dx - .5)));
      const stride = Math.max(1, Math.ceil((n - firstI - 1) / (labels - 1)));
      for (let i = firstI; i < n; i += stride) {
        const x = Math.floor(X(i)) + .5;
        line(x, plotTop, x, bottom, GRID);
        const date = view[i].date;
        const label = n > 300 || o.period !== '1d' && n > 72 ? date.slice(0,7) : date.slice(5);
        const center = Math.max(x, width(label) / 2 + 2);
        if (!pointer || Math.abs(center - dateCenter) > (dateWidth + width(label)) / 2 + 3) {
          text(label, center, bottom + 14, INK, 'center');
        }
      }
      line(0, volTop + .5, w, volTop + .5, GRID);
      if (oscH) line(0, oscTop + .5, w, oscTop + .5, GRID);
      if (oscH || volH) line(0, bottom + .5, w, bottom + .5, GRID);

      const trace = (key, stroke, mapY, lineWidth = 1.27) => {
        c.beginPath();
        let connected = false;
        view.forEach((b, i) => {
          if (!valid(b[key])) { connected = false; return; }
          const y = mapY(b[key]);
          if (connected) c.lineTo(X(i), y); else c.moveTo(X(i), y);
          connected = true;
        });
        c.lineWidth = lineWidth; c.strokeStyle = stroke; c.stroke(); c.lineWidth = 1;
      };
      const bodyWidth = clamp(Math.round(dx * .68), 1, 24);
      const oscY = value => oscTop + 18 + (oscMax - value) / (oscMax - oscMin || 1) * (oscH - 23);
      if (oscH) {
        const mid = Math.floor(oscY(0)) + .5;
        line(0, mid, right, mid, '#454d55');
        text('0', w - 8, mid, INK, 'right');
      }
      view.forEach((bar, i) => {
        const x = Math.round(X(i) - bodyWidth / 2);
        const tone = color(bar);
        c.fillStyle = tone;
        c.fillRect(Math.floor(X(i)), Y(bar.high), 1, Math.max(1, Y(bar.low) - Y(bar.high)));
        c.fillRect(x, Math.min(Y(bar.open), Y(bar.close)), bodyWidth, Math.max(1, Math.abs(Y(bar.open) - Y(bar.close))));
        if (volH && bar.volume > 0 && maxVol) {
          const height = bar.volume / maxVol * (volH - 20);
          c.fillStyle = tone + '9e';
          c.fillRect(x, oscTop - height, bodyWidth, height);
        }
        if (oscH) {
          c.fillStyle = (bar.macd >= 0 ? GREEN : RED) + 'a8';
          c.fillRect(x, oscY(0), bodyWidth, oscY(bar.macd) - oscY(0));
        }
      });
      if (oscH) { trace('dif', GOLD, oscY); trace('dea', LILAC, oscY); }
      for (const [key, , stroke] of layers.flat()) {
        if (key === 'boll_mid' && o.ma) continue;
        trace(key, stroke, Y, key.startsWith('boll_') ? 1 : 1.35);
      }

      // A five-bar pivot is only confirmed two sessions later. Plot it over
      // the original turning point, never over its confirmation candle.
      if (o.structure) {
        view.forEach((_, i) => {
          const confirm = bars[start + i + 2];
          for (const direction of [1, -1]) {
            const value = direction === 1 ? confirm?.pivot_low : confirm?.pivot_high;
            if (!valid(value)) continue;
            const x = X(i), y = Y(value) + 4 * direction;
            c.fillStyle = direction === 1 ? GREEN : RED;
            c.beginPath(); c.moveTo(x, y);
            c.lineTo(x - 3, y + 5 * direction); c.lineTo(x + 3, y + 5 * direction); c.fill();
          }
        });
      }

      const peak = (i, value, direction) => {
        const label = price(value);
        const x = X(i), y = Y(value) + direction * (o.structure ? 14 : 8);
        if (y < plotTop + 4 || y > volTop - 4) return;
        const side = x + width(label) + 21 < right ? 1 : -1;
        line(x, y, x + side * 10, y, '#828b94');
        text(label, x + side * 14, y, '#c6cdd2', side > 0 ? 'left' : 'right');
      };
      if (hi !== lo && !pointer) { peak(highI, hi, -1); peak(lowI, lo, 1); }
      if (!this.tail) {
        line(0, latestY, right, latestY, color(last) + '98', [3, 4]);
        if (showLatest) axis(price(last.close), latestY, color(last), '#101619');
      }

      const legend = (entries, y) => {
        const gap = w < 500 ? 10 : 18;
        const total = entries.reduce((sum, [str]) => sum + width(str) + gap, -gap);
        c.save(); c.translate(8, y); c.scale(Math.min(1, (w - 16) / total), 1);
        let x = 0;
        for (const [str, fill] of entries) { text(str, x, 0, fill); x += width(str) + gap; }
        c.restore();
      };
      layers.forEach((layer, j) => legend(layer.map(([key, name, ink]) =>
        [name + '  ' + price(selected[key]), ink]), 11 + j * 17));
      if (volH) {
        legend([['VOL  ' + volume(selected.volume), color(selected)]], volTop + 11);
        if (maxVol) text(volume(maxVol), w - 8, volTop + 17, INK, 'right');
      }
      if (oscH) {
        const osc = value => number(value, decimals > 2 ? decimals + 1 : decimals);
        legend([['DIF  ' + osc(selected.dif), GOLD], ['DEA  ' + osc(selected.dea), LILAC],
          ['MACD  ' + osc(selected.macd), selected.macd >= 0 ? GREEN : RED]], oscTop + 11);
      }
      if (!pointer) return;
      const cross = '#a4acb5aa';
      line(X(active), plotTop, X(active), bottom, cross, [4, 3]);
      if (py >= plotTop && py <= bottom) line(0, py, right, py, cross, [4, 3]);
      if (priceHover) axis(price(high - (py - plotTop) / plotH * (high - low)), py, '#424b55', '#fff');
      box(dateCenter - dateWidth / 2, bottom + 4, dateWidth, 19, '#424b55');
      text(selected.date, dateCenter, bottom + 14, '#fff', 'center');
      const previous = bars[start + active - 1]?.close;
      const change = previous ? (selected.close / previous - 1) * 100 : null;
      const values = [
        ['开盘', price(selected.open)], ['最高', price(selected.high)],
        ['最低', price(selected.low)], [closeLabel, price(selected.close), color(selected)],
        ['涨跌幅', change == null ? '—' : (change > 0 ? '+' : '') + number(change, 2) + '%',
          change == null ? INK : change >= 0 ? GREEN : RED],
      ];
      const tipW = 65 + Math.max(...values.map(([,str]) => width(str)));
      const left = X(active) > right / 2 ? 6 : right - tipW - 5;
      const top = plotTop + 4;
      const rowH = clamp((plotH - 15) / 5, 12, 19);
      box(left, top, tipW, rowH * 5 + 9, '#1b2025f5', '#3a434c');
      values.forEach(([name, value, fill], j) => {
        const y = top + 5 + (j + .5) * rowH;
        text(name, left + 9, y);
        text(value, left + tipW - 9, y, fill || '#e0e4e8', 'right');
      });
    }
  }
  window.LeekChart = LeekChart;
})();
