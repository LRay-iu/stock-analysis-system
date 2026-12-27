/* 多市场股票分析系统前端逻辑 */
(function () {
  'use strict';

  var UP = '#d32f2f';
  var DOWN = '#2e7d32';
  var PRIMARY = '#1e4e79';
  var MUTED = '#6b7280';
  var BAND_LOW = '#16a34a';   // 均值 -1σ：绿色
  var BAND_MEAN = '#eab308';  // 均值：黄色
  var BAND_HIGH = '#d32f2f';  // 均值 +1σ：红色
  var BAND_CURRENT = '#60a5fa'; // 当前值：淡蓝色虚线
  var BAR_BLUE = '#2563eb';   // 业绩 / 负债柱状图：蓝色
  var LINE_ORANGE = '#ea580c';// 市值折线：橙色
  var LINE_GREEN = '#15803d'; // 毛利率折线：绿色
  var CASH_RED = '#d32f2f';   // 现金 / 资产柱状图：红色
  var VAL_METRICS = {
    pe_ttm: { name: 'PE TTM', key: 'pe_ttm', unit: '×' },
    ps_ttm: { name: 'PS TTM（市销率）', key: 'ps_ttm', unit: '×' },
    pb: { name: 'PB MRQ（市净率）', key: 'pb', unit: '×' },
    dividend_yield: { name: '股息率 TTM', key: 'dividend_yield', unit: '%' }
  };
  var charts = {};
  var currentData = null;
  var subIndicator = 'MACD';
  var valMetric = 'pe_ttm';
  var watchlist = loadWatchlist();
  var watchNames = {};

  function loadWatchlist() {
    try {
      var raw = localStorage.getItem('sa_watchlist');
      var arr = raw ? JSON.parse(raw) : ['600519', '00700', 'AAPL'];
      return Array.isArray(arr) ? arr.slice(0, 50) : ['600519', '00700', 'AAPL'];
    } catch (e) {
      return ['600519', '00700', 'AAPL'];
    }
  }
  function saveWatchlistLocal() {
    try { localStorage.setItem('sa_watchlist', JSON.stringify(watchlist)); } catch (e) {}
  }
  function saveWatchlist() {
    saveWatchlistLocal();
    // 同步写入后端统一 SQLite 数据库（自选名单入库）
    fetch('/api/watchlist', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbols: watchlist })
    }).catch(function () {});
  }
  function syncWatchlistFromServer() {
    return api('/api/watchlist').then(function (j) {
      watchNames = {};
      (j && j.items || []).forEach(function (it) {
        if (it && it.symbol && it.name) watchNames[String(it.symbol).toUpperCase()] = it.name;
      });
      var dbSyms = (j && j.symbols) || [];
      var merged = [];
      var seen = {};
      dbSyms.concat(watchlist).forEach(function (s) {
        var k = String(s || '').toUpperCase();
        if (k && !seen[k] && merged.length < 50) { seen[k] = 1; merged.push(s); }
      });
      if (!merged.length) merged = watchlist.slice();
      watchlist = merged;
      saveWatchlistLocal();
      return fetch('/api/watchlist', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbols: watchlist })
      }).then(function (r) { return r.json(); });
    }).then(function (j) {
      if (j && j.symbols && j.symbols.length) watchlist = j.symbols.slice(0, 50);
      saveWatchlistLocal();
    }).catch(function () {});
  }
  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function num(v, d) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return Number(v).toFixed(d === undefined ? 2 : d);
  }
  function pct(v, d) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return (v > 0 ? '+' : '') + Number(v).toFixed(d === undefined ? 2 : d) + '%';
  }
  function cls(v) {
    if (v === null || v === undefined || isNaN(v) || v === 0) return 'flat';
    return v > 0 ? 'up' : 'down';
  }
  function bigMoney(v, currency) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    var cur = currency || '';
    var a = Math.abs(v);
    var s;
    if (a >= 1e12) s = (v / 1e12).toFixed(2) + '万亿';
    else if (a >= 1e8) s = (v / 1e8).toFixed(2) + '亿';
    else if (a >= 1e4) s = (v / 1e4).toFixed(2) + '万';
    else s = v.toFixed(2);
    return cur + (v < 0 ? '-' : '') + s;
  }
  function api(url) {
    return fetch(url).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        return j;
      });
    });
  }
  function chart(id) {
    var el = $(id);
    if (!el) return null;
    if (charts[id]) { charts[id].dispose(); delete charts[id]; }
    charts[id] = echarts.init(el);
    return charts[id];
  }
  function barFill(v) {
    if (v === null || v === undefined) return '<div class="bar-bg"></div><b>—</b>';
    var c = v >= 70 ? 'high' : v < 45 ? 'low' : '';
    return '<div class="bar-bg"><div class="bar-fill ' + c + '" style="width:' + Math.max(0, Math.min(100, v)) + '%"></div></div><b>' + num(v, 1) + '</b>';
  }
  function sigPill(sig) {
    if (sig > 0) return '<span class="sig-pill pos">偏多</span>';
    if (sig < 0) return '<span class="sig-pill neg">偏空</span>';
    return '<span class="sig-pill neu">中性</span>';
  }
  // 均值 ±1σ 三条水平虚线：绿(-1σ) / 黄(均值) / 红(+1σ)，叠加当前值淡蓝色虚线
  function bandMarkLines(band, current, unit) {
    if (!band || band.mean === null || band.mean === undefined) return [];
    var u = unit || '';
    var marks = [
      { yAxis: band.mean_minus_1sd, lineStyle: { color: BAND_LOW, type: 'dashed', width: 1.5 },
        label: { formatter: '-1σ ' + num(band.mean_minus_1sd, 2) + u, fontSize: 10, position: 'start', color: BAND_LOW } },
      { yAxis: band.mean, lineStyle: { color: BAND_MEAN, type: 'dashed', width: 2 },
        label: { formatter: '均值 ' + num(band.mean, 2) + u, fontSize: 10, position: 'start', color: '#a16207' } },
      { yAxis: band.mean_plus_1sd, lineStyle: { color: BAND_HIGH, type: 'dashed', width: 1.5 },
        label: { formatter: '+1σ ' + num(band.mean_plus_1sd, 2) + u, fontSize: 10, position: 'start', color: BAND_HIGH } }
    ];
    if (current !== null && current !== undefined) {
      marks.push({ yAxis: current, lineStyle: { color: BAND_CURRENT, width: 1.8, type: 'dashed' },
        label: { formatter: '当前 ' + num(current, 2) + u, fontSize: 10, position: 'end', color: '#3b82f6' } });
    }
    return marks;
  }
  function bandNote(band, unit) {
    if (!band) return '近8年数据不足';
    return '均值 ' + num(band.mean, 2) + unit + ' · σ ' + num(band.std, 2) +
      ' · ±1σ [' + num(band.mean_minus_1sd, 2) + ', ' + num(band.mean_plus_1sd, 2) + ']' +
      (band.current_z !== null && band.current_z !== undefined ? ' · 当前 z=' + num(band.current_z, 2) : '');
  }

  /* ---------- 导航与自动补全 ---------- */
  document.querySelectorAll('.tab').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('.tab').forEach(function (b) { b.classList.remove('active'); });
      document.querySelectorAll('.view').forEach(function (v) { v.classList.remove('active'); });
      btn.classList.add('active');
      $('view-' + btn.dataset.view).classList.add('active');
      if (btn.dataset.view === 'compare') renderCompare();
      if (btn.dataset.view === 'market') renderMarketValuation();
      if (btn.dataset.view === 'library') renderLibrary();
      window.setTimeout(function () {
        Object.keys(charts).forEach(function (k) { if (charts[k]) charts[k].resize(); });
      }, 50);
    });
  });

  function bindSuggest(inputId, boxId, onPick) {
    var input = $(inputId);
    var box = $(boxId);
    var timer = null;
    function hide() { box.classList.remove('show'); }
    input.addEventListener('input', function () {
      clearTimeout(timer);
      var q = input.value.trim();
      if (!q) return hide();
      timer = setTimeout(function () {
        api('/api/search?q=' + encodeURIComponent(q)).then(function (j) {
          var rows = j.results || [];
          if (!rows.length) return hide();
          box.innerHTML = rows.map(function (r) {
            return '<div class="suggest-item" data-secid="' + esc(r.secid) + '" data-code="' + esc(r.code) + '">' +
              '<span><b>' + esc(r.name) + '</b> <span style="color:#6b7280">' + esc(r.code) + '</span></span>' +
              '<span class="badge">' + esc(r.market_label) + ' · ' + esc(r.exchange) + '</span></div>';
          }).join('');
          box.classList.add('show');
          box.querySelectorAll('.suggest-item').forEach(function (item) {
            item.addEventListener('click', function () {
              input.value = item.dataset.code;
              hide();
              onPick(item.dataset.code);
            });
          });
        }).catch(hide);
      }, 240);
    });
    input.addEventListener('blur', function () { setTimeout(hide, 180); });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { hide(); onPick(input.value.trim()); }
    });
  }

  bindSuggest('symbol-input', 'suggest', function (code) { if (code) loadAnalysis(code); });
  bindSuggest('compare-input', 'compare-suggest', function (code) { if (code) addToCompare(code); });
  $('analyze-btn').addEventListener('click', function () { loadAnalysis($('symbol-input').value.trim()); });
  $('symbol-input').addEventListener('keydown', function (e) { if (e.key === 'Enter') loadAnalysis($('symbol-input').value.trim()); });
  $('add-watch-btn').addEventListener('click', function () {
    if (!currentData) return;
    addToCompare(currentData.symbol.code);
  });
  $('compare-add-btn').addEventListener('click', function () { addToCompare($('compare-input').value.trim()); });
  $('compare-run-btn').addEventListener('click', renderCompare);
  $('market-refresh-btn').addEventListener('click', function () { renderMarketValuation(true); });
  $('market-index-select').addEventListener('change', function () {
    marketIndexKey = this.value;
    try { localStorage.setItem('sa_market_index', marketIndexKey); } catch (e) {}
    compPage = 1; compQuery = '';
    renderMarketValuation(false);
  });
  $('market-years-select').addEventListener('change', function () {
    marketYears = parseInt(this.value, 10) === 10 ? 10 : 5;
    try { localStorage.setItem('sa_market_years', String(marketYears)); } catch (e) {}
    compPage = 1;
    renderMarketValuation(false);
  });
  function renderWatchSwitcher() {
    var box = $('ws-list');
    if (!box) return;
    var active = (currentData && currentData.symbol && currentData.symbol.code) ||
      ($('symbol-input') && $('symbol-input').value.trim()) || watchlist[0] || '';
    var activeUp = String(active).toUpperCase();
    box.innerHTML = watchlist.map(function (s) {
      var nm = watchNames[String(s).toUpperCase()] || '';
      var isActive = String(s).toUpperCase() === activeUp;
      return '<button class="ws-item' + (isActive ? ' active' : '') + '" data-symbol="' + esc(s) + '" title="' + esc(nm || s) + '">' +
        '<span class="ws-code">' + esc(s) + '</span>' +
        (nm ? '<span class="ws-name">' + esc(nm) + '</span>' : '') +
        '</button>';
    }).join('');
    if ($('ws-count')) $('ws-count').textContent = watchlist.length + ' 只';
  }
  var wsList = $('ws-list');
  if (wsList) {
    wsList.addEventListener('click', function (e) {
      var btn = e.target.closest('.ws-item');
      if (!btn) return;
      var sym = btn.dataset.symbol;
      $('symbol-input').value = sym;
      renderWatchSwitcher();
      loadAnalysis(sym);
    });
  }
  $('ws-prev').addEventListener('click', function () { $('ws-list').scrollBy({ left: -260, behavior: 'smooth' }); });
  $('ws-next').addEventListener('click', function () { $('ws-list').scrollBy({ left: 260, behavior: 'smooth' }); });

  function addToCompare(symbol) {
    if (!symbol) return;
    var up = symbol.toUpperCase();
    var idx = watchlist.findIndex(function (x) { return x.toUpperCase() === up; });
    if (idx >= 0) watchlist.splice(idx, 1);
    watchlist.unshift(symbol);
    watchlist = watchlist.slice(0, 50);
    saveWatchlist();
    renderWatchSwitcher();
    $('compare-input').value = '';
    switchTab('compare');
    renderCompare();
  }
  function switchTab(name) {
    document.querySelectorAll('.tab').forEach(function (b) {
      b.classList.toggle('active', b.dataset.view === name);
    });
    document.querySelectorAll('.view').forEach(function (v) {
      v.classList.toggle('active', v.id === 'view-' + name);
    });
  }

  /* ---------- 个股分析 ---------- */
  function loadAnalysis(symbol) {
    if (!symbol) return;
    $('analysis-body').innerHTML = '<div class="loading">正在拉取「' + esc(symbol) + '」的行情、K线、资金流与财务数据…</div>';
    api('/api/analyze?symbol=' + encodeURIComponent(symbol)).then(function (data) {
      currentData = data;
      renderWatchSwitcher();
      renderAnalysis(data);
    }).catch(function (err) {
      $('analysis-body').innerHTML = '<div class="card"><div class="empty">无法获取「' + esc(symbol) + '」数据：' + esc(err.message) + '</div></div>';
    });
  }

  function renderAnalysis(d) {
    var q = d.quote, c = d.composite, dim = d.dimensions;
    var pcls = cls(q.change_pct);
    var dimNames = { fundamental: '基本面', valuation: '估值', technical: '技术面', flow: '资金面', risk: '风险控制' };
    var dimKeys = ['fundamental', 'valuation', 'technical', 'flow', 'risk'];
    var pos52 = dim.risk.metrics ? dim.risk.metrics.price_pos_52w_pct : null;

    var html = '';
    html += '<div class="card"><div class="hero"><div>' +
      '<h2 class="hero-name">' + esc(q.name) + '<span class="badge">' + esc(q.market_label) + ' · ' + esc(q.code) + '</span>' +
      '<span class="badge status">' + esc(q.trading_status.state) + '</span></h2>' +
      '<div class="meta-line">数据源：' + esc(q.source) + ' ｜ 抓取：' + esc(q.fetched_at) +
      (q.quote_time ? ' ｜ 行情时间：' + esc(q.quote_time) : '') + ' ｜ K线：' + esc(d.meta.kline_range) + '</div>' +
      '</div><div style="text-align:right"><div class="price ' + pcls + '">' + esc(q.currency) + num(q.price, q.decimal) + '</div>' +
      '<div class="' + pcls + '" style="font-weight:700;margin-top:4px">' + pct(q.change) + '　' + pct(q.change_pct) + '</div></div></div>';

    html += '<div class="tiles">' +
      tile('PE TTM', q.pe_ttm ? num(q.pe_ttm, 2) + '×' : '—', dim.valuation.pe_percentile_3y !== null && dim.valuation.pe_percentile_3y !== undefined ? '近8年分位 ' + num(dim.valuation.pe_percentile_3y, 1) + '%' : '无历史分位数据') +
      tile('市净率 PB', q.pb ? num(q.pb, 2) + '×' : '—', '行情接口口径') +
      tile('总市值', bigMoney(q.total_mcap, q.currency), '币种：' + esc(q.currency)) +
      tile('52周价格位置', pos52 !== null && pos52 !== undefined ? num(pos52, 1) + '%' : '—', q.low_52w && q.high_52w ? esc(q.currency) + num(q.low_52w, 2) + ' ~ ' + esc(q.currency) + num(q.high_52w, 2) : '未覆盖') +
      tile('量比 / 换手', num(q.volume_ratio, 2) + ' / ' + (q.turnover_pct !== null && q.turnover_pct !== undefined ? num(q.turnover_pct, 2) + '%' : '—'), '成交额 ' + bigMoney(q.amount, q.currency)) +
      '</div></div>';

    html += '<div class="grid grid-2">' +
      '<div class="card"><h3 class="card-title">综合结构评分 <small>权重：' +
        dimKeys.map(function (k) { return dimNames[k] + ' ' + Math.round(d.meta.weights[k] * 100) + '%'; }).join(' · ') + '</small></h3>' +
        '<div class="score-box"><div><div class="score-num">' + (c.score !== null ? num(c.score, 1) : '—') + '</div><div class="score-label">/ 100</div></div>' +
        '<div class="dim-bars">' + dimKeys.map(function (k) {
          var s = dim[k].score;
          return '<div class="dim-row"><span>' + dimNames[k] + '</span>' + barFill(s) + '</div>';
        }).join('') + '</div></div>' +
        '<div class="note"><b>客观信号摘要：</b>' + esc(d.summary) + '<br>' +
        '<span style="color:#6b7280">有效覆盖维度：' + (c.coverage || []).map(function (k) { return dimNames[k]; }).join('、') +
        ((c.missing || []).length ? '；缺失：' + c.missing.map(function (k) { return dimNames[k]; }).join('、') : '（全部覆盖）') +
        '。评分仅用于信息聚合，非买卖信号。</span></div></div>' +
      '<div class="card"><h3 class="card-title">五维画像 <small>缺失维度不参与雷达绘制</small></h3>' +
        '<div id="chart-radar" class="chart sm"></div></div></div>';

    html += '<div class="card"><h3 class="card-title">价格走势与技术指标 <small>前复权日K · 红涨绿跌（中国习惯）· 均线 MA5/20/80</small></h3>' +
      '<div id="chart-kline" class="chart lg"></div>' +
      '<div style="display:flex;justify-content:space-between;align-items:center;margin-top:6px;flex-wrap:wrap;gap:8px">' +
      '<span class="card-title" style="margin:0">副图指标</span>' +
      '<div class="seg" id="sub-seg">' + ['MACD', 'RSI', 'KDJ', 'BOLL'].map(function (x) {
        return '<button data-ind="' + x + '" class="' + (x === subIndicator ? 'active' : '') + '">' + x + '</button>';
      }).join('') + '</div></div>' +
      '<div id="chart-sub" class="chart sm"></div>' +
      '<div class="source-tag">来源：' + esc(d.meta.source) + ' ｜ 时点：' + esc(d.meta.fetched_at) + ' ｜ 指标由本地引擎基于前复权 OHLCV 计算</div></div>';

    html += '<div class="grid grid-3">' +
      '<div class="card"><h3 class="card-title">技术三维投票 <small>趋势优先</small></h3>' +
        '<table><thead><tr><th>维度</th><th>信号</th><th style="text-align:left">依据</th></tr></thead><tbody>' +
        dim.technical.dimensions.map(function (x) {
          return '<tr><td>' + esc(x.name) + '</td><td>' + sigPill(x.signal) + '</td><td style="text-align:left;white-space:normal">' + esc(x.detail) + '</td></tr>';
        }).join('') + '</tbody></table>' +
        '<div class="source-tag">关键值：RSI14=' + num(dim.technical.values.rsi14, 1) + ' · ADX14=' + num(dim.technical.values.adx14, 1) +
        ' · DIF=' + num(dim.technical.values.dif, 3) + ' · BOLL=[' + num(dim.technical.values.boll_lower, 2) + ', ' + num(dim.technical.values.boll_upper, 2) + ']</div></div>' +

      '<div class="card"><h3 class="card-title">主力资金流向 <small>近 20 交易日</small></h3>' +
        (dim.flow.available ?
          '<div class="flow-box">' +
            tile('5日主力净额', bigMoney(dim.flow.main_net_5d, q.currency), '占成交额 ' + pct(dim.flow.main_ratio_5d_pct)) +
            tile('20日主力净额', bigMoney(dim.flow.main_net_20d, q.currency), '占成交额 ' + pct(dim.flow.main_ratio_20d_pct)) +
            tile('资金信号', dim.flow.signal > 0 ? '净流入' : dim.flow.signal < 0 ? '净流出' : '均衡', '阈值 ±0.5%') +
          '</div><div id="chart-flow" class="chart sm"></div>'
          : '<div class="empty">资金流数据源未覆盖</div>') +
        '<div class="source-tag">来源：东方财富资金流向（主力净额口径）｜' + esc(d.meta.fetched_at) + '</div></div>' +

      '<div class="card"><h3 class="card-title">风险度量 <small>基于近 252 交易日</small></h3>' +
        (dim.risk.available ?
          '<div class="tiles" style="grid-template-columns:repeat(2,1fr);margin-top:0">' +
            tile('年化波动率', num(dim.risk.metrics.annual_vol_pct, 2) + '%', '日对数收益标准差×√252') +
            tile('近1年最大回撤', num(dim.risk.metrics.max_drawdown_1y_pct, 2) + '%', '峰值到谷值') +
            tile('历史 VaR 95%', num(dim.risk.metrics.var95_daily_pct, 2) + '%', '单日 5% 分位') +
            tile('CVaR 95%', num(dim.risk.metrics.cvar95_daily_pct, 2) + '%', '尾部均值') +
            tile('ATR(14)', num(dim.risk.metrics.atr14, 3), '占价格 ' + num(dim.risk.metrics.atr_pct, 2) + '%') +
            tile('样本量', dim.risk.metrics.sample_days + ' 日', '前复权收盘价') +
          '</div>'
          : '<div class="empty">风险指标数据不足</div>') +
        '<div class="source-tag">' + esc(dim.risk.detail || '') + '</div></div></div>';

    html += '<div class="grid grid-2" id="extra-panels">' +
      '<div class="card" style="grid-column: 1 / -1"><h3 class="card-title" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px"><span>业绩与市值双坐标 <small>近 8 年年报 + 当年预测 · 下拉切换视图</small></span><label class="val-select-wrap">显示模式：<select id="perf-mode-select" class="val-select"><option value="perf">业绩与市值（归母净利柱 + 市值线）</option><option value="quality">盈利质量（扣非净利 + 净利率/毛利率）</option></select></label></h3>' +
        '<div id="perf-forecast-summary"></div>' +
        ((d.financials_8y && d.financials_8y.length) ? '<div id="chart-perf" class="chart lg"></div>' + finTable(d.financials_8y, q.market === 'CN', (d.balance_sheet && d.balance_sheet.currency_name) || '人民币') :
          '<div class="note">当前标的财报数据暂拉取失败或未覆盖，请稍后点击重新分析；系统不以 0 填充缺失数据。</div>') +
        '<div class="source-tag">' + (q.market === 'CN' ?
          '来源：东方财富近 8 年年报主要指标（归母/扣非净利、净利率、毛利率）、季报单季归母净利（累计差减）+ 个股历史估值日度总市值（本地 SQLite valuation_history）' :
          '来源：东方财富港美股 F10 利润表（年报累计 + 累计差减单季）与月度总市值推算估值（已入本地 SQLite）；注意：港股财报本位币常与交易币种不同（如人民币报表配港元股价），非自然年财年按各公司财年报期列示') +
          ' ｜ 「业绩与市值」模式：归母净利柱（蓝为年报、蓝绿+淡紫为当年预测，图例合并为一项）与市值线；「盈利质量」模式：扣非（港美未单列扣非时以归母替代）净利柱 + 净利率(红)/毛利率(绿)实线与当年预测延伸｜ 当年未完整披露时：蓝绿段为已披露季度归母净利累计，淡紫段按上一年未披露季度估算填补（简单持平假设）</div>' +
        '<div class="source-tag">基本面覆盖：' + esc(dim.fundamental.detail) + ((dim.fundamental.missing || []).length ? '；缺失项：' + esc((dim.fundamental.missing || []).join('、')) : '') + '</div></div></div>';

    html += '<div class="card"><h3 class="card-title"><span>估值指标历史走势</span><small>' +
      ((d.valuation_history || []).length ? (q.market === 'CN' ? '近 8 年折线 · 均值与 ±1σ 水平虚线（绿=-1σ、黄=均值、红=+1σ、淡蓝虚线=当前值）' : '月度估值折线 · 均值±1σ 带') : '历史估值数据未覆盖') +
      '</small><label class="val-select-wrap">切换指标：' +
        '<select id="val-metric-select" class="val-select">' +
          Object.keys(VAL_METRICS).filter(function (k) { return q.market === 'CN' || k !== 'dividend_yield'; }).map(function (k) {
            return '<option value="' + k + '"' + (k === valMetric ? ' selected' : '') + '>' + VAL_METRICS[k].name + '</option>';
          }).join('') +
        '</select></label></h3>' +
      ((d.valuation_history || []).length ? '<div id="chart-val" class="chart"></div><div id="val-band-note" class="source-tag"></div>' :
        '<div class="note">当前数据源仅覆盖 A 股近 8 年 PE_TTM / PB_MRQ / PS_TTM 历史序列。港美股当前 PE TTM=' +
        (q.pe_ttm ? num(q.pe_ttm, 2) + '×' : '—') + '、PB=' + (q.pb ? num(q.pb, 2) + '×' : '—') +
        '，历史序列未覆盖或拉取失败。</div>') +
      '<div class="source-tag">' + esc(dim.valuation.detail) +
      (q.market === 'CN' ? ' ｜ 来源：东方财富历史估值（PE_TTM/PS_TTM/PB_MRQ/收盘价）+ 分红送配（滚动12个月）' : ' ｜ 来源：月度总市值（月线拆股调整）÷ TTM 财务指标推算的月度估值序列') +
      ' ｜ 虚线：绿=-1σ、黄=均值、红=+1σ、淡蓝=当前值；仅作结构化参考，不构成估值结论</div></div>';

    html += balanceCard(d.balance_sheet, d.cash_flow);

    html += '<div class="disclaimer"><strong>免责声明</strong>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。</div>';

    $('analysis-body').innerHTML = html;
    drawRadar(dim, dimNames);
    drawKline(d);
  }

  function tile(k, v, s) {
    return '<div class="tile"><div class="k">' + esc(k) + '</div><div class="v">' + esc(v) + '</div><div class="s">' + esc(s) + '</div></div>';
  }

  function finTable(rows, isCN, ccyName) {
    var colName = isCN ? "扣非归母净利(亿)" : "归母净利(亿)";
    return '<table style="margin-top:10px"><thead><tr><th>报告期</th><th>营收(亿' + esc(ccyName || "人民币") + ')</th><th>' + colName + '</th><th>净利率</th><th>毛利率</th><th>ROE</th><th>营收同比</th></tr></thead><tbody>' +
      rows.slice(0, 8).map(function (r) {
        var npShow = isCN ? r.deduct_net_profit : r.net_profit;
        return '<tr><td>' + esc(r.report_date) + '</td><td>' + num(r.revenue == null ? null : r.revenue / 1e8, 1) + '</td>' +
          '<td>' + num(npShow == null ? null : npShow / 1e8, 1) + '</td>' +
          '<td>' + (r.net_margin_pct != null ? num(r.net_margin_pct, 2) + '%' : '—') + '</td><td>' + (r.gross_margin_pct != null ? num(r.gross_margin_pct, 2) + '%' : '—') + '</td>' +
          '<td>' + (r.roe_pct != null ? num(r.roe_pct, 2) + '%' : '—') + '</td>' +
          '<td class="' + cls(r.revenue_yoy_pct) + '">' + pct(r.revenue_yoy_pct, 1) + '</td></tr>';
      }).join('') + '</tbody></table>';
  }

  function balanceCard(bs, cf) {
    var hasCf = !!(cf && cf.available);
    if (!bs || !bs.available) {
      return '<div class="card"><h3 class="card-title">资产负债表 <small>公司账户 · 最新一期 · 详细科目</small></h3>' +
        '<div class="note">当前数据源未覆盖港美股资产负债表，本模块仅展示 A 股资产负债表；不以 0 填充缺失数据。</div></div>';
    }
    var cur = bs.periods[0];
    var curDate = cur.report_date;
    var yi = function (v) { return num(v === null || v === undefined ? null : v / 1e8, 2); };
    var rowItem = function (it) {
      var css = it.level === 2 ? 'bs-total' : (it.level === 1 ? 'bs-subtotal' : (it.level === 9 ? 'bs-memo' : ''));
      var share = (it.share_pct === null || it.share_pct === undefined) ? '—' : num(it.share_pct, 2) + '%';
      return '<tr' + (css ? ' class="' + css + '"' : '') + '><td>' + esc(it.name) + '</td><td>' + yi(it.value) + '</td><td>' + share + '</td></tr>';
    };
    var rowPlain = function (name, v, shareVal, css) {
      var share = (shareVal === null || shareVal === undefined) ? '—' : num(shareVal, 2) + '%';
      return '<tr class="' + css + '"><td>' + esc(name) + '</td><td>' + yi(v) + '</td><td>' + share + '</td></tr>';
    };
    var assetRows = cur.assets.items.map(rowItem).join('');
    var liabRows = '<tr class="bs-group"><td colspan="3">负债明细</td></tr>' +
      cur.liabilities.items.map(rowItem).join('') +
      '<tr class="bs-group"><td colspan="3">所有者权益明细</td></tr>' +
      cur.equity.items.map(rowItem).join('') +
      rowPlain('负债和所有者权益总计', cur.total_le, (cur.assets.total ? 100 : null), 'bs-total');
    var r = cur.ratios;
    var head = '<thead><tr><th>项目</th><th>金额(亿)</th><th>占总资产</th></tr></thead>';
    var chartA = cur.chart_assets || cur.assets.items.filter(function (x) { return x.level === 0 || x.level === undefined; });
    var chartL = cur.chart_liab || cur.liabilities.items.filter(function (x) { return x.level === 0 || x.level === undefined; });
    var hA = Math.max(290, chartA.length * 30 + 64);
    var hL = Math.max(290, chartL.length * 30 + 64);
    var thirdTile = (r.current_ratio !== null && r.current_ratio !== undefined)
      ? tile('流动比率', num(r.current_ratio, 2), '流动资产 ÷ 流动负债')
      : tile('权益乘数', num(cur.equity.total ? cur.assets.total / cur.equity.total : null, 2), '金融企业无流动比率口径，资产 ÷ 权益');
    return '<div class="card"><h3 class="card-title">资产负债表 <small>公司账户 · 最新报告期 ' + esc(curDate) +
      (cur.report_type ? '（' + esc(cur.report_type) + '）' : '') + ' · ' + (bs.detailed ? esc(bs.region_label || 'A股') + '完整明细报表' + ((bs.region_label && bs.region_label !== 'A股') ? '' : ' · 企业类型：' + esc(bs.org_label)) : 'A股摘要报表') +
      ' · 单位：亿元（' + esc(bs.currency_name || '人民币') + '）</small></h3>' +
      '<div class="bs-cols">' +
        '<div><div class="bs-head">资产构成明细（共 ' + cur.assets.items.length + ' 行，含小计/合计）</div><div class="bs-scroll"><table>' + head + '<tbody>' + assetRows + '</tbody></table></div></div>' +
        '<div><div class="bs-head">负债与所有者权益构成明细（负债 ' + cur.liabilities.items.length + ' 行 / 权益 ' + cur.equity.items.length + ' 行）</div><div class="bs-scroll"><table>' + head + '<tbody>' + liabRows + '</tbody></table></div></div>' +
      '</div>' +
      '<div class="bs-tiles">' +
        tile('资产负债率', num(r.debt_asset_ratio_pct, 2) + '%', '报告期 ' + esc(curDate)) +
        tile('权益占资产比', num(r.equity_ratio_pct, 2) + '%', '报告期 ' + esc(curDate)) +
        thirdTile +
      '</div>' +
      '<h3 class="card-title" style="margin-top:16px">最新一期资产构成与负债构成 <small>合并同类项精简展示 · 不含合计/小计/「其中：」备查项 · 按金额降序 · 单位：亿元</small></h3>' +
      '<div class="bs-charts" style="align-items:start">' +
        '<div><div class="bs-head">资产构成（红）· 合并为 ' + chartA.length + ' 个大类，占比 = 大类金额 ÷ 资产合计</div><div id="chart-bs-assets" style="width:100%;height:' + hA + 'px"></div></div>' +
        '<div><div class="bs-head">负债构成（蓝）· 合并为 ' + chartL.length + ' 个大类，占比 = 大类金额 ÷ 负债合计</div><div id="chart-bs-liab" style="width:100%;height:' + hL + 'px"></div></div>' +
      '</div>' +
      (hasCf ? ('<h3 class="card-title" style="margin-top:16px">资产与现金流 <small>柱状图 · 经营(红)/投资(黄)/筹资(蓝)/现金净增(深红) · ' +
        (cf.fiscal_label ? '近 8 个财年（年报口径）' : '近 8 年（年报口径）') + ' · 单位：亿元（' + esc(cf.currency_name || '人民币') + '）</small></h3>' +
        '<div id="chart-cash" class="chart sm"></div>' + '<div class="source-tag" id="cash-src-note"></div>') :
        '<div class="note" style="margin-top:14px">现金流量表：暂未获取到该股票的年度现金流数据，不以 0 填充。</div>') +
      '<div class="note">' + esc(bs.merge_note) + '</div>' +
      '<div class="source-tag">来源：' + esc(bs.source) + ' ｜ 表格与构成图均为最新报告期 ' + esc(curDate) + ' ｜ 本地已缓存 ' + bs.periods.length + ' 个报告期（表内展示最新一期）</div></div>';
  }

  function drawBalanceBars(bs) {
    var cur = bs.periods[0];
    var yi = function (v) { return v === null || v === undefined ? null : +(v / 1e8).toFixed(2); };
    var draw = function (id, items, color, title, shareLabel) {
      var c = chart(id);
      if (!c || !items || !items.length) return;
      c.setOption({
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
          formatter: function (ps) {
            var it = items[ps[0].dataIndex];
            if (!it) return '';
            var sh = (it.share_pct === null || it.share_pct === undefined) ? '' : '<br>' + shareLabel + '：' + num(it.share_pct, 2) + '%';
            var mtxt = (it.members && it.members.length) ? '<br><span style="color:#6b7280">包含明细（' + it.member_count + ' 项）：' + esc(it.members.join('、')) + '</span>' : '';
            return '<b>' + esc(it.name) + '</b><br>合并金额：' + (it.value === null ? '—' : num(it.value / 1e8, 2) + ' 亿元') + sh + mtxt;
          } },
        grid: { left: 12, right: 58, top: 10, bottom: 30, containLabel: true },
        xAxis: { type: 'value', name: '亿元', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED, fontSize: 10 } },
        yAxis: { type: 'category', inverse: true, data: items.map(function (x) { return x.name; }),
          axisTick: { show: false }, axisLabel: { color: '#374151', fontSize: 11 } },
        series: [{ name: title, type: 'bar', barMaxWidth: 18,
          data: items.map(function (x) { return yi(x.value); }),
          itemStyle: { color: color, borderRadius: [0, 3, 3, 0] },
          label: { show: true, position: 'right', fontSize: 10, color: '#475569',
            formatter: function (p) { return p.value === null ? '' : num(p.value, Math.abs(p.value) < 10 ? 2 : 1); } } }]
      }, true);
    };
    draw('chart-bs-assets', cur.chart_assets || cur.assets.items, CASH_RED, '资产', '占资产合计');
    draw('chart-bs-liab', cur.chart_liab || cur.liabilities.items, BAR_BLUE, '负债', '占负债合计');
  }

  function drawCashFlow(cf) {
    var c = chart('chart-cash');
    if (!c || !cf || !cf.available) return;
    var arr = cf.periods.slice().sort(function (a, b) { return a.report_date < b.report_date ? -1 : 1; });
    var yi = function (v) { return v === null || v === undefined ? null : +(v / 1e8).toFixed(1); };
    c.setOption({
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'shadow' },
        formatter: function (ps) {
          if (!ps || !ps.length) return '';
          var p = arr[ps[0].dataIndex];
          var s = cf.fiscal_label
            ? ('<b>FY' + esc(p.report_date.slice(0, 4)) + ' 财年</b>（' + esc(p.report_date) + ' 止，年度累计）')
            : ('<b>' + esc(p.report_date.slice(0, 4)) + ' 年报（年度累计）</b>');
          ps.forEach(function (x) { s += '<br>' + x.marker + esc(x.seriesName) + '：' + (x.value === null ? '—' : num(x.value, 1) + ' 亿元'); });
          return s;
        }
      },
      legend: { data: ['经营现金流净额', '现金净增加额', '投资现金流净额', '筹资现金流净额'], top: 0 },
      grid: { left: 64, right: 24, top: 48, bottom: 30 },
      xAxis: { type: 'category', data: arr.map(function (p) { return cf.fiscal_label ? ('FY' + p.report_date.slice(0, 4)) : (p.report_date.slice(0, 4) + ' 年'); }),
        axisLabel: { color: '#374151', fontSize: 12, interval: 0 } },
      yAxis: { type: 'value', name: '亿元', scale: true, splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
      series: [
        { name: '经营现金流净额', type: 'bar', barMaxWidth: 34,
          data: arr.map(function (p) { return yi(p.netcash_operate); }), itemStyle: { color: CASH_RED } },
        { name: '现金净增加额', type: 'bar', barMaxWidth: 34,
          data: arr.map(function (p) { return yi(p.cce_add); }), itemStyle: { color: '#991b1b' } },
        { name: '投资现金流净额', type: 'bar', barMaxWidth: 34,
          data: arr.map(function (p) { return yi(p.netcash_invest); }), itemStyle: { color: '#f59e0b' } },
        { name: '筹资现金流净额', type: 'bar', barMaxWidth: 34,
          data: arr.map(function (p) { return yi(p.netcash_finance); }), itemStyle: { color: '#60a5fa' } }
      ]
    }, true);
    var note = $('cash-src-note');
    if (note) note.textContent = '来源：' + (cf.source || '') + ' ｜ ' + (cf.methodology || '近 8 个年度年报累计口径') + ' ｜ 单位：亿元（' + (cf.currency_name || '人民币') + '）｜ 已同步存储至本地 SQLite company_statements 表';
  }

  function drawRadar(dim, dimNames) {
    var keys = ['fundamental', 'valuation', 'technical', 'flow', 'risk'].filter(function (k) {
      return dim[k].available && dim[k].score !== null;
    });
    var c = chart('chart-radar');
    if (!c || !keys.length) return;
    c.setOption({
      tooltip: { trigger: 'item' },
      radar: {
        radius: '66%',
        indicator: keys.map(function (k) { return { name: dimNames[k], max: 100 }; }),
        splitArea: { areaStyle: { color: ['#fbfdff', '#f3f7fb'] } },
        axisName: { color: '#374151', fontSize: 12 }
      },
      series: [{
        type: 'radar',
        data: [{ value: keys.map(function (k) { return dim[k].score; }), name: '五维评分',
          areaStyle: { color: 'rgba(30,78,121,0.16)' },
          lineStyle: { color: PRIMARY, width: 2 },
          itemStyle: { color: PRIMARY } }]
      }]
    });
  }

  function drawKline(d) {
    var bars = d.kline; // 由 renderAnalysis 传入完整数据对象
    var s = d.dimensions.technical.series;
    var dates = s.dates;
    var ohlc = bars.map(function (b) { return [b.open, b.close, b.low, b.high]; });
    var vols = bars.map(function (b) {
      return { value: b.volume, itemStyle: { color: b.close >= b.open ? UP : DOWN } };
    });
    var c = chart('chart-kline');
    if (!c) return;
    var ma5 = s.ma5 !== undefined ? s.ma5 : calcMA(bars, 5);
    var ma20 = s.ma20 !== undefined ? s.ma20 : calcMA(bars, 20);
    var ma80 = s.ma80 !== undefined ? s.ma80 : calcMA(bars, 80);
    c.setOption({
      tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
      legend: { data: ['日K', '成交量', 'MA5', 'MA20', 'MA80'], top: 0 },
      grid: [
        { left: 56, right: 20, top: 34, height: '58%' },
        { left: 56, right: 20, top: '74%', height: '16%' }
      ],
      xAxis: [
        { type: 'category', data: dates, boundaryGap: true, axisLine: { lineStyle: { color: '#cbd5e1' } }, axisLabel: { color: MUTED } },
        { type: 'category', gridIndex: 1, data: dates, axisLabel: { show: false }, axisTick: { show: false } }
      ],
      yAxis: [
        { scale: true, splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        { scale: true, gridIndex: 1, splitNumber: 2, axisLabel: { color: MUTED }, splitLine: { show: false } }
      ],
      dataZoom: [{ type: 'inside', xAxisIndex: [0, 1], start: 45, end: 100 }, { type: 'slider', xAxisIndex: [0, 1], bottom: 0, height: 16 }],
      series: [
        { name: '日K', type: 'candlestick', data: ohlc,
          itemStyle: { color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN } },
        { name: 'MA5', type: 'line', data: ma5, smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#d97706' } },
        { name: 'MA20', type: 'line', data: ma20, smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#2563eb' } },
        { name: 'MA80', type: 'line', data: ma80, smooth: true, showSymbol: false, lineStyle: { width: 1.2, color: '#7c3aed' } },
        { name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: vols }
      ]
    });
    drawSub(s, dates);
    drawFlow(d);
    if (d.financials_8y && d.financials_8y.length) drawPerf(d);
    if ((d.valuation_history || []).length) {
      drawValMetric(d);
      bindValSelect(d);
    }
    if (d.balance_sheet && d.balance_sheet.available) drawBalanceBars(d.balance_sheet);
    if (d.cash_flow && d.cash_flow.available) drawCashFlow(d.cash_flow);
    bindSubSeg(d);
  }

  function calcMA(bars, n) {
    return bars.map(function (_, i) {
      if (i < n - 1) return null;
      var s = 0;
      for (var j = i - n + 1; j <= i; j++) s += bars[j].close;
      return +(s / n).toFixed(3);
    });
  }

  function drawSub(s, dates) {
    var c = chart('chart-sub');
    if (!c) return;
    var opt = {
      tooltip: { trigger: 'axis' },
      legend: { top: 0 },
      grid: { left: 56, right: 20, top: 30, bottom: 26 },
      xAxis: { type: 'category', data: dates, axisLabel: { color: MUTED } },
      yAxis: { scale: true, splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
      dataZoom: [{ type: 'inside', start: 45, end: 100 }],
      series: []
    };
    if (subIndicator === 'MACD') {
      opt.legend.data = ['MACD柱', 'DIF', 'DEA'];
      opt.series = [
        { name: 'MACD柱', type: 'bar', data: (s.hist || []).map(function (v) {
          return { value: v, itemStyle: { color: v >= 0 ? UP : DOWN } };
        }) },
        { name: 'DIF', type: 'line', data: s.dif, showSymbol: false, lineStyle: { color: '#d97706', width: 1.4 } },
        { name: 'DEA', type: 'line', data: s.dea, showSymbol: false, lineStyle: { color: '#2563eb', width: 1.4 } }
      ];
    } else if (subIndicator === 'RSI') {
      opt.legend.data = ['RSI14'];
      opt.series = [{ name: 'RSI14', type: 'line', data: s.rsi14, showSymbol: false, lineStyle: { color: PRIMARY, width: 1.6 },
        markLine: { silent: true, symbol: 'none', label: { fontSize: 10 }, data: [
          { yAxis: 70, lineStyle: { color: UP, type: 'dashed' } },
          { yAxis: 30, lineStyle: { color: DOWN, type: 'dashed' } }
        ] } }];
    } else if (subIndicator === 'KDJ') {
      opt.legend.data = ['K', 'D', 'J'];
      opt.series = [
        { name: 'K', type: 'line', data: s.k, showSymbol: false, lineStyle: { color: '#d97706', width: 1.3 } },
        { name: 'D', type: 'line', data: s.d, showSymbol: false, lineStyle: { color: '#2563eb', width: 1.3 } },
        { name: 'J', type: 'line', data: s.j, showSymbol: false, lineStyle: { color: '#7c3aed', width: 1.3 } }
      ];
    } else {
      opt.legend.data = ['BOLL上轨', 'BOLL中轨', 'BOLL下轨'];
      opt.series = [
        { name: 'BOLL上轨', type: 'line', data: s.upper, showSymbol: false, lineStyle: { color: UP, width: 1.2 } },
        { name: 'BOLL中轨', type: 'line', data: s.mid, showSymbol: false, lineStyle: { color: PRIMARY, width: 1.2 } },
        { name: 'BOLL下轨', type: 'line', data: s.lower, showSymbol: false, lineStyle: { color: DOWN, width: 1.2 } }
      ];
    }
    c.setOption(opt, true);
  }

  function bindSubSeg(d) {
    var box = $('sub-seg');
    if (!box) return;
    box.querySelectorAll('button').forEach(function (b) {
      b.addEventListener('click', function () {
        subIndicator = b.dataset.ind;
        box.querySelectorAll('button').forEach(function (x) { x.classList.toggle('active', x === b); });
        drawSub(d.dimensions.technical.series, d.dimensions.technical.series.dates);
      });
    });
  }

  function drawFlow(d) {
    var c = chart('chart-flow');
    if (!c || !d.dimensions.flow.available) return;
    var arr = d.dimensions.flow.series;
    c.setOption({
      tooltip: { trigger: 'axis', formatter: function (p) {
        return p[0].axisValue + '<br>主力净额：' + bigMoney(p[0].value, d.quote.currency);
      } },
      grid: { left: 56, right: 14, top: 14, bottom: 24 },
      xAxis: { type: 'category', data: arr.map(function (x) { return x.date.slice(5); }), axisLabel: { color: MUTED, fontSize: 10 } },
      yAxis: { type: 'value', axisLabel: { formatter: function (v) { return (v / 1e8).toFixed(1) + '亿'; }, color: MUTED }, splitLine: { lineStyle: { color: '#eef2f7' } } },
      series: [{ type: 'bar', data: arr.map(function (x) {
        return { value: x.main_net, itemStyle: { color: x.main_net >= 0 ? UP : DOWN } };
      }) }]
    });
  }

  var perfChartMode = new URLSearchParams(window.location.search).get('perfMode') === 'quality' ? 'quality' : 'perf';

  function drawPerf(d) {
    var c = chart('chart-perf');
    if (!c) return;
    var sel = $('perf-mode-select');
    if (sel) {
      sel.value = perfChartMode;
      sel.onchange = function () {
        perfChartMode = sel.value;
        drawPerf(currentData || d);
      };
    }
    var mode = perfChartMode;
    var ys = (d.financials_8y || []).filter(function (r) {
      return r.report_date && (r.is_annual || r.report_date.slice(5) === '12-31');
    }).sort(function (a, b) {
      return a.report_date < b.report_date ? -1 : (a.report_date > b.report_date ? 1 : 0);
    }).slice(-8);
    if (!ys.length) return;

    var yi = function (v) { return v === null || v === undefined ? null : +(v / 1e8).toFixed(1); };
    var windowStart = ys[0].report_date.slice(0, 4) + '-01-01';
    var vh = (d.valuation_history || []).filter(function (r) {
      return r.market_cap && r.date && r.date >= windowStart;
    }).map(function (r) { return { date: r.date, ts: new Date(r.date + 'T00:00:00+08:00').getTime(), mcap: yi(r.market_cap) }; });
    if (!vh.length && d.performance_mcap) {
      vh = d.performance_mcap.filter(function (r) { return r.market_cap && r.date >= windowStart; })
        .map(function (r) { return { date: r.date, ts: new Date(r.date + 'T00:00:00+08:00').getTime(), mcap: yi(r.market_cap) }; });
    }

    var lastYear = Number(ys[ys.length - 1].report_date.slice(0, 4));
    var predYear = lastYear + 1;
    var qsAll = (d.quarterly_financials || []).filter(function (q) { return q.report_date && q.net_profit !== null && q.net_profit !== undefined; });
    var curQs = qsAll.filter(function (q) { return Number(q.report_date.slice(0, 4)) === predYear; })
      .sort(function (a, b) { return (a.quarter || 0) - (b.quarter || 0); });
    var fc = null;
    if (curQs.length) {
      var disclosedSet = {};
      curQs.forEach(function (q) { disclosedSet[q.quarter] = true; });
      var prevQs = qsAll.filter(function (q) { return Number(q.report_date.slice(0, 4)) === lastYear; });
      var missingQs = prevQs.filter(function (q) { return !disclosedSet[q.quarter]; })
        .sort(function (a, b) { return (a.quarter || 0) - (b.quarter || 0); });

      var actualSum = curQs.reduce(function (acc, q) { return acc + q.net_profit; }, 0);
      var estSum = missingQs.reduce(function (acc, q) { return acc + q.net_profit; }, 0);
      var estTotal = actualSum + estSum;
      var rLast = ys[ys.length - 1];
      var prevTotal = rLast.net_profit;
      var prevRev = rLast.revenue;

      // 营收预测：与归母净利同一假设（已披露累计 + 上年未披露季度营收）
      var revActual = curQs.reduce(function (acc, q) { return acc + (q.revenue || 0); }, 0);
      var revEst = missingQs.reduce(function (acc, q) { return acc + (q.revenue || 0); }, 0);
      var revTotal = revActual + revEst;
      // 净利率预测：预测归母净利/预测营收，并按上一完整年报口径系数校准（对齐年报 XSMLL 口径避免跳变）
      var kNm = (rLast.net_margin_pct && prevTotal && prevRev) ? ((rLast.net_margin_pct / 100) / (prevTotal / prevRev)) : 1;
      var nmPred = revTotal > 0 ? (estTotal / revTotal) * kNm * 100 : null;
      // 毛利率预测：已披露季度毛利额 + 未披露季度按上年同季毛利率估算的毛利额，再除以预测总营收
      var gpSum = 0, gmOk = true;
      curQs.forEach(function (q) {
        if (q.revenue != null && q.gross_margin_pct != null) gpSum += q.revenue * q.gross_margin_pct / 100;
        else gmOk = false;
      });
      missingQs.forEach(function (q) {
        var gm = (q.gross_margin_pct != null) ? q.gross_margin_pct : rLast.gross_margin_pct;
        if (q.revenue != null && gm != null) gpSum += q.revenue * gm / 100;
      });
      var gmPred = (gmOk && revTotal > 0) ? (gpSum / revTotal * 100) : (rLast.gross_margin_pct != null ? rLast.gross_margin_pct : null);

      // 扣非口径预测（与盈利质量模式柱子同口径）：今年已披露单季扣非累计 + 上年未披露季度扣非
      var dedValOf = function (q) { return (q.deduct_net_profit !== null && q.deduct_net_profit !== undefined) ? q.deduct_net_profit : q.net_profit; };
      var curDedQs = curQs.filter(function (q) { return dedValOf(q) !== null && dedValOf(q) !== undefined; });
      var dedActual = curDedQs.reduce(function (acc, q) { return acc + dedValOf(q); }, 0);
      var dedMissing = missingQs.filter(function (q) { return dedValOf(q) !== null && dedValOf(q) !== undefined; });
      var dedEst = dedMissing.reduce(function (acc, q) { return acc + dedValOf(q); }, 0);
      var hasDedFc = curDedQs.length > 0;

      fc = {
        year: predYear, lastYear: lastYear,
        actual: yi(actualSum), est: yi(estSum), total: yi(estTotal),
        dedActual: hasDedFc ? yi(dedActual) : null, dedEst: hasDedFc ? yi(dedEst) : null,
        dedTotal: hasDedFc ? yi(dedActual + dedEst) : null,
        revActual: yi(revActual), revEst: yi(revEst), revTotal: yi(revTotal),
        prevTotal: yi(prevTotal), prevRev: yi(prevRev),
        nm: nmPred, gm: gmPred,
        prevNm: rLast.net_margin_pct != null ? rLast.net_margin_pct : null,
        prevGm: rLast.gross_margin_pct != null ? rLast.gross_margin_pct : null,
        yoyPct: (prevTotal > 0) ? (estTotal / prevTotal - 1) * 100 : null,
        qsRange: curQs[0].period_label + '–' + curQs[curQs.length - 1].period_label,
        missingLabels: missingQs.map(function (q) { return lastYear + 'Q' + q.quarter; }).join('、') || '无'
      };
    }

    var summaryEl = $('perf-forecast-summary');
    if (summaryEl) {
      if (fc) {
        var yoyTxt = fc.yoyPct !== null ? ('<span class="' + cls(fc.yoyPct) + '" style="font-weight:700">同比 ' + pct(fc.yoyPct) + '</span>') : '';
        summaryEl.innerHTML = '<div style="display:flex;flex-wrap:wrap;align-items:center;gap:16px;padding:10px 14px;margin:6px 0 8px;border-radius:8px;background:#f0fdfa;border:1px solid #99f6e4">' +
          '<div><div style="font-size:12px;color:#0f766e;font-weight:600">' + fc.year + ' 年预测归母净利润（估算）</div>' +
          '<div style="font-size:22px;font-weight:800;color:#0f766e;line-height:1.3">' + num(fc.total, 1) + ' <span style="font-size:13px;font-weight:600">亿元</span></div></div>' +
          '<div style="font-size:12px;color:#374151;line-height:1.7">' +
            '<span style="display:inline-block;width:10px;height:10px;background:#0d9488;border-radius:2px;margin-right:5px"></span>已披露（' + esc(fc.qsRange) + '）：<b>' + num(fc.actual, 1) + '</b>' +
            '<span style="margin:0 5px;color:#9ca3af">+</span>' +
            '<span style="display:inline-block;width:10px;height:10px;background:#c4b5fd;border-radius:2px;margin-right:5px"></span>未公布预估（同上年 ' + esc(fc.missingLabels) + '）：<b>' + num(fc.est, 1) + '</b> ' + yoyTxt +
          '</div>' +
          '<div style="font-size:12px;color:#475569;line-height:1.7;border-left:1px solid #99f6e4;padding-left:14px">' +
            '预测净利率：<b style="color:#dc2626">' + (fc.nm != null ? num(fc.nm, 2) + '%' : '—') + '</b><br>' +
            '预测毛利率：<b style="color:#16a34a">' + (fc.gm != null ? num(fc.gm, 2) + '%' : '—') + '</b>' +
          '</div>' +
        '</div>';
      } else {
        summaryEl.innerHTML = '';
      }
    }

    var markAreas = ys.map(function (r, gi) {
      var yr = r.report_date.slice(0, 4);
      return [
        { xAxis: yr + '-01-01', itemStyle: { color: gi % 2 === 0 ? 'rgba(37,99,235,0.05)' : 'rgba(37,99,235,0)' },
          label: { show: true, position: 'insideTop', distance: 4, formatter: yr + ' 年', fontSize: 11, fontWeight: 'bold', color: '#475569' } },
        { xAxis: yr + '-12-31' }
      ];
    });
    if (fc) {
      markAreas.push([
        { xAxis: predYear + '-01-01', itemStyle: { color: 'rgba(13,148,136,0.07)' },
          label: { show: true, position: 'insideTop', distance: 4, formatter: predYear + ' 年(预测)', fontSize: 11, fontWeight: 'bold', color: '#0f766e' } },
        { xAxis: predYear + '-12-31' }
      ]);
    }

    var lastTsYear = fc ? predYear : lastYear;
    var maxTs = Math.max(Date.UTC(lastTsYear + 1, 0, 1) - 86400000, vh.length ? vh[vh.length - 1].ts : 0);

    function nearestMcap(ts) {
      var lo = 0, hi = vh.length;
      while (lo < hi) {
        var mid = (lo + hi) >> 1;
        if (vh[mid].ts <= ts) lo = mid + 1; else hi = mid;
      }
      return lo > 0 ? vh[lo - 1] : (vh.length ? vh[0] : null);
    }
    function annualTooltip(ts) {
      var yr = new Date(ts).getUTCFullYear();
      if (fc && yr === fc.year) {
        if (mode === 'perf') {
          return '<br><span style="color:#0f766e;font-weight:700">' + fc.year + ' 年度预测归母净利：</span>' +
            '<br><span style="color:#0d9488">已披露（' + esc(fc.qsRange) + '）：</span><b>' + num(fc.actual, 1) + ' 亿元</b>' +
            '<br><span style="color:#7c3aed">未披露预估（同上年 ' + esc(fc.missingLabels) + '）：</span><b>' + num(fc.est, 1) + ' 亿元</b>' +
            '<br>预测合计：<b style="color:#0f766e;font-size:14px">' + num(fc.total, 1) + ' 亿元</b>' +
            (fc.yoyPct !== null ? '（同比 ' + pct(fc.yoyPct) + '）' : '');
        }
        return '<br><span style="color:#0f766e;font-weight:700">' + fc.year + ' 年度盈利质量预测（估算）：</span>' +
          '<br>预测扣非归母净利：<b style="color:#1d4ed8">' + (fc.dedTotal != null ? num(fc.dedTotal, 1) + ' 亿元（已披露 ' + num(fc.dedActual, 1) + ' + 预估 ' + num(fc.dedEst, 1) + '）' : '—') + '</b>' +
          '<br>预测营收：<b>' + num(fc.revTotal, 1) + ' 亿元</b>（已披露 ' + num(fc.revActual, 1) + ' + 上年未披露季 ' + num(fc.revEst, 1) + '）' +
          '<br><span style="color:#dc2626">预测净利率：' + (fc.nm != null ? num(fc.nm, 2) + '%' : '—') + '</span>' + (fc.prevNm != null ? '（上年 ' + num(fc.prevNm, 2) + '%）' : '') +
          '<br><span style="color:#16a34a">预测毛利率：' + (fc.gm != null ? num(fc.gm, 2) + '%' : '—') + '</span>' + (fc.prevGm != null ? '（上年 ' + num(fc.prevGm, 2) + '%）' : '');
      }
      for (var i = 0; i < ys.length; i++) {
        if (Number(ys[i].report_date.slice(0, 4)) === yr) {
          var r = ys[i];
          var out = '<br><span style="color:#6b7280">' + yr + ' 年度（年报口径）：</span>';
          out += '<br>归母净利：<b style="color:#2563eb">' + (r.net_profit != null ? num(r.net_profit / 1e8, 1) + ' 亿元' : '—') + '</b>';
          out += '<br>扣非归母净利：<b>' + (r.deduct_net_profit != null ? num(r.deduct_net_profit / 1e8, 1) + ' 亿元' : '—') + '</b>';
          if (r.net_margin_pct != null) out += '<br><span style="color:#dc2626">净利率：' + num(r.net_margin_pct, 2) + '%</span>';
          if (r.gross_margin_pct != null) out += '<br><span style="color:#16a34a">毛利率：' + num(r.gross_margin_pct, 2) + '%</span>';
          if (r.revenue != null) out += '<br>年度营收：' + bigMoney(r.revenue, '¥');
          return out;
        }
      }
      return '';
    }

    var baseOpt = {
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'cross' },
        formatter: function (ps) {
          if (!ps || !ps.length) return '';
          var ts = ps[0].axisValue;
          if (ts instanceof Array) ts = ts[0];
          var s = '<b>光标日期：' + (new Date(ts).toISOString().slice(0, 10)) + '</b>';
          var m = nearestMcap(ts);
          if (mode === 'perf' && m) s += '<br>' + (d.quote.market === 'CN' ? '日线总市值' : '月末总市值') + '（' + m.date + '）：<b style="color:#ea580c">' + num(m.mcap, 1) + (d.quote.market === 'CN' ? ' 亿元' : (d.quote.currency === 'HK$' ? ' 亿港元' : ' 亿美元')) + '</b>';
          s += annualTooltip(ts);
          return s;
        }
      },
      xAxis: { type: 'time', min: windowStart, max: maxTs,
        axisLabel: { color: '#374151', fontSize: 11, align: 'left', margin: 12, formatter: function (v) {
          return new Date(v).getUTCFullYear() + ' 年';
        } } },
      dataZoom: [{ type: 'inside' }, { type: 'slider', bottom: 6, height: 16 }]
    };

    var option;
    if (mode === 'perf') {
      var barData = [], actualBar = [], estBar = [];
      ys.forEach(function (r) {
        var yr = Number(r.report_date.slice(0, 4));
        var midTs = Math.floor((Date.UTC(yr, 0, 1) + Date.UTC(yr + 1, 0, 1)) / 2);
        barData.push([midTs, yi(r.net_profit)]);
        actualBar.push([midTs, null]);
        estBar.push([midTs, null]);
      });
      var midPred = Math.floor((Date.UTC(predYear, 0, 1) + Date.UTC(predYear + 1, 0, 1)) / 2);
      if (fc) {
        barData.push([midPred, null]);
        actualBar.push([midPred, fc.actual]);
        estBar.push([midPred, fc.est]);
      }
      option = Object.assign({}, baseOpt, {
        legend: { data: ['年归母净利润(亿元)', d.quote.market === 'CN' ? '日线总市值(亿元)' : '月末总市值(亿' + (d.quote.currency === 'HK$' ? '港元' : '美元') + ')'], top: 0 },
        grid: { left: 64, right: 80, top: 42, bottom: 48 },
        yAxis: [
          { type: 'value', name: '归母净利(亿)', position: 'left', scale: true,
            max: function (v) { return Math.ceil(v.max * 1.22 / 10) * 10; },
            splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
          { type: 'value', name: d.quote.market === 'CN' ? '总市值(亿)' : '月末市值(亿)', position: 'right', scale: true, splitLine: { show: false }, axisLabel: { color: '#ea580c' } }
        ],
        series: [
          { name: '年归母净利润(亿元)', type: 'bar', stack: 'annualNp', yAxisIndex: 0, data: barData, barWidth: 40,
            itemStyle: { color: BAR_BLUE, borderRadius: [2, 2, 0, 0] },
            label: { show: true, position: 'top', distance: 4, fontSize: 11, color: '#1e40af', fontWeight: 'bold',
              backgroundColor: 'rgba(255,255,255,0.88)', padding: [1, 4], borderRadius: 2,
              formatter: function (p) { return p.value && p.value[1] != null ? num(p.value[1], 0) : ''; } },
            markArea: { silent: true, data: markAreas } },
          { name: '年归母净利润(亿元)', type: 'bar', stack: 'annualNp', yAxisIndex: 0, data: actualBar, barWidth: 40,
            itemStyle: { color: '#0d9488' },
            label: { show: true, position: 'inside', fontSize: 10, color: '#ffffff', fontWeight: 'bold',
              formatter: function (p) { return p.value && p.value[1] != null ? num(p.value[1], 0) : ''; } } },
          { name: '年归母净利润(亿元)', type: 'bar', stack: 'annualNp', yAxisIndex: 0, data: estBar, barWidth: 40,
            itemStyle: { color: '#c4b5fd', borderRadius: [2, 2, 0, 0] },
            label: { show: true, position: 'top', distance: 4, fontSize: 11, color: '#6d28d9', fontWeight: 'bold',
              backgroundColor: 'rgba(255,255,255,0.92)', padding: [1, 4], borderRadius: 2,
              formatter: function () { return fc ? ('预测 ' + num(fc.total, 1) + ' 亿') : ''; } } },
          { name: d.quote.market === 'CN' ? '日线总市值(亿元)' : '月末总市值(亿' + (d.quote.currency === 'HK$' ? '港元' : '美元') + ')', type: 'line', yAxisIndex: 1,
            data: vh.map(function (r) { return [r.date, r.mcap]; }),
            connectNulls: true, smooth: false, showSymbol: false, symbolSize: 4,
            lineStyle: { color: LINE_ORANGE, width: 1.8 }, itemStyle: { color: LINE_ORANGE } }
        ]
      });
    } else {
      // 盈利质量模式：扣非归母净利柱（往年蓝柱 + 当年蓝绿已披露/淡紫预估堆叠）+ 利润率实线与预测虚线段
      var deductBar = [], dedActualBar = [], dedEstBar = [], nmHist = [], gmHist = [];
      var lastNmPt = null, lastGmPt = null;
      ys.forEach(function (r) {
        var yr = Number(r.report_date.slice(0, 4));
        var midTs = Math.floor((Date.UTC(yr, 0, 1) + Date.UTC(yr + 1, 0, 1)) / 2);
        deductBar.push([midTs, yi(r.deduct_net_profit != null ? r.deduct_net_profit : r.net_profit)]);
        dedActualBar.push([midTs, null]);
        dedEstBar.push([midTs, null]);
        var pnm = (r.net_margin_pct !== null && r.net_margin_pct !== undefined) ? +Number(r.net_margin_pct).toFixed(2) : null;
        var pgm = (r.gross_margin_pct !== null && r.gross_margin_pct !== undefined) ? +Number(r.gross_margin_pct).toFixed(2) : null;
        nmHist.push([midTs, pnm]);
        gmHist.push([midTs, pgm]);
        if (yr === lastYear) { lastNmPt = [midTs, pnm]; lastGmPt = [midTs, pgm]; }
      });
      var predMidTs = Math.floor((Date.UTC(predYear, 0, 1) + Date.UTC(predYear + 1, 0, 1)) / 2);
      if (fc) {
        deductBar.push([predMidTs, null]);
        dedActualBar.push([predMidTs, fc.dedActual]);
        dedEstBar.push([predMidTs, fc.dedEst]);
      }
      var nmSeg = (fc && lastNmPt && lastNmPt[1] !== null && fc.nm != null) ? [lastNmPt, [predMidTs, +fc.nm.toFixed(2)]] : [];
      var gmSeg = (fc && lastGmPt && lastGmPt[1] !== null && fc.gm != null) ? [lastGmPt, [predMidTs, +fc.gm.toFixed(2)]] : [];
      option = Object.assign({}, baseOpt, {
        legend: { data: [(d.quote.market === 'CN' ? '扣非归母净利(亿元)' : '归母净利(亿元·港美未单列扣非)'), '净利率(%)', '毛利率(%)'], top: 0 },
        grid: { left: 64, right: 76, top: 42, bottom: 48 },
        yAxis: [
          { type: 'value', name: '扣非净利(亿)', position: 'left', min: 0,
            max: function (v) { return Math.ceil(v.max * 1.25 / 10) * 10; },
            splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
          { type: 'value', name: '利润率%', position: 'right', min: 0, max: 100, splitLine: { show: false },
            axisLabel: { color: MUTED, formatter: '{value}%' } }
        ],
        series: [
          { name: (d.quote.market === 'CN' ? '扣非归母净利(亿元)' : '归母净利(亿元·港美未单列扣非)'), type: 'bar', stack: 'dedNp', yAxisIndex: 0, data: deductBar, barWidth: 34,
            itemStyle: { color: '#3b82f6', borderRadius: [2, 2, 0, 0] },
            label: { show: true, position: 'top', distance: 4, fontSize: 10, color: '#1e40af',
              formatter: function (p) { return p.value && p.value[1] != null ? num(p.value[1], 0) : ''; } },
            markArea: { silent: true, data: markAreas } },
          { name: (d.quote.market === 'CN' ? '扣非归母净利(亿元)' : '归母净利(亿元·港美未单列扣非)'), type: 'bar', stack: 'dedNp', yAxisIndex: 0, data: dedActualBar, barWidth: 34,
            itemStyle: { color: '#0d9488' },
            label: { show: true, position: 'inside', fontSize: 10, color: '#ffffff', fontWeight: 'bold',
              formatter: function (p) { return p.value && p.value[1] != null ? num(p.value[1], 0) : ''; } } },
          { name: (d.quote.market === 'CN' ? '扣非归母净利(亿元)' : '归母净利(亿元·港美未单列扣非)'), type: 'bar', stack: 'dedNp', yAxisIndex: 0, data: dedEstBar, barWidth: 34,
            itemStyle: { color: '#c4b5fd', borderRadius: [2, 2, 0, 0] },
            label: { show: true, position: 'inside', fontSize: 10, color: '#5b21b6', fontWeight: 'bold',
              formatter: function () { return (fc && fc.dedTotal != null) ? ('预测' + num(fc.dedTotal, 0)) : ''; } } },
          { name: '净利率(%)', type: 'line', yAxisIndex: 1, data: nmHist, connectNulls: false, symbolSize: 6, z: 8,
            lineStyle: { color: UP, width: 2 }, itemStyle: { color: UP } },
          { name: '毛利率(%)', type: 'line', yAxisIndex: 1, data: gmHist, connectNulls: false, symbolSize: 6, z: 8,
            lineStyle: { color: LINE_GREEN, width: 2 }, itemStyle: { color: LINE_GREEN } },
          { name: '__nm_pred_seg', type: 'line', yAxisIndex: 1, data: nmSeg, symbol: 'circle', symbolSize: 10, z: 9,
            lineStyle: { color: UP, width: 2, type: 'dashed' },
            itemStyle: { color: '#ffffff', borderColor: UP, borderWidth: 2.5, shadowColor: 'rgba(0,0,0,0.3)', shadowBlur: 4 },
            label: { show: true, position: 'top', distance: 6, fontSize: 11, fontWeight: 'bold', color: UP,
              backgroundColor: 'rgba(255,255,255,0.9)', padding: [1, 3], borderRadius: 2,
              formatter: function (p) { return (p.dataIndex === 1 && fc && fc.nm != null) ? num(fc.nm, 2) + '%' : ''; } } },
          { name: '__gm_pred_seg', type: 'line', yAxisIndex: 1, data: gmSeg, symbol: 'circle', symbolSize: 10, z: 9,
            lineStyle: { color: LINE_GREEN, width: 2, type: 'dashed' },
            itemStyle: { color: '#ffffff', borderColor: LINE_GREEN, borderWidth: 2.5, shadowColor: 'rgba(0,0,0,0.3)', shadowBlur: 4 },
            label: { show: true, position: 'bottom', distance: 8, fontSize: 11, fontWeight: 'bold', color: LINE_GREEN,
              backgroundColor: 'rgba(255,255,255,0.9)', padding: [1, 3], borderRadius: 2,
              formatter: function (p) { return (p.dataIndex === 1 && fc && fc.gm != null) ? num(fc.gm, 2) + '%' : ''; } } }
        ]
      });
    }
    c.setOption(option, true);
  }

  function drawValMetric(d) {
    var c = chart('chart-val');
    if (!c) return;
    var m = VAL_METRICS[valMetric] || VAL_METRICS.pe_ttm;
    var hist = m.key === 'dividend_yield' ? d.dividend_yield_series : d.valuation_history;
    var vals = hist.map(function (x) { return x[m.key]; });
    var band = d.valuation_bands && d.valuation_bands[m.key];
    var current = vals.length ? vals[vals.length - 1] : null;
    var dates = hist.map(function (x) { return x.date; });
    c.setOption({
      tooltip: { trigger: 'axis' },
      grid: { left: 54, right: 24, top: 16, bottom: 44 },
      xAxis: { type: 'category', data: dates, axisLabel: { color: MUTED, fontSize: 10, formatter: function (v) { return v.slice(0, 7); } } },
      yAxis: { type: 'value', name: m.name, scale: true, splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
      dataZoom: [{ type: 'inside' }, { type: 'slider', bottom: 0, height: 14 }],
      series: [{ name: m.name, type: 'line', data: vals, showSymbol: false,
        lineStyle: { color: PRIMARY, width: 1.6 },
        markLine: { silent: true, symbol: 'none', data: bandMarkLines(band, current, m.unit) } }]
    });
    var note = $('val-band-note');
    if (note) {
      note.textContent = m.name + ' ｜ ' + bandNote(band, m.unit) +
        (d.quote && d.quote.market === 'CN' ? (' ｜ 近 8 年 ' + hist.length + ' 个交易日') : (' ｜ 月度序列 ' + hist.length + ' 个月度点')) +
        (m.key === 'dividend_yield' ? '（近12月累计税前分红 / 收盘价）' : '');
    }
  }

  function bindValSelect(d) {
    var sel = $('val-metric-select');
    if (!sel) return;
    sel.addEventListener('change', function () {
      valMetric = sel.value;
      drawValMetric(d);
    });
  }

  /* ---------- 自选对比 ---------- */
  var compareCache = null;
  var compareSort = { key: 'composite', dir: -1 };
  var COMPARE_COLS = [
    { key: 'name', label: '标的', val: function (it) { return (it.quote.name || '') + ' ' + (it.symbol.code || ''); }, str: true },
    { key: 'market', label: '市场', val: function (it) { return it.quote.market_label || ''; }, str: true },
    { key: 'price', label: '现价', val: function (it) { return it.quote.price; } },
    { key: 'change_pct', label: '涨跌幅', val: function (it) { return it.quote.change_pct; } },
    { key: 'composite', label: '综合分', val: function (it) { return it.composite ? it.composite.score : null; } },
    { key: 'fundamental', label: '基本面', val: function (it) { return it.score_fundamental; } },
    { key: 'valuation', label: '估值', val: function (it) { return it.score_valuation; } },
    { key: 'technical', label: '技术面', val: function (it) { return it.score_technical; } },
    { key: 'flow', label: '资金面', val: function (it) { return it.score_flow; } },
    { key: 'vol', label: '年化波动', val: function (it) { return it.risk ? it.risk.annual_vol_pct : null; } },
    { key: 'pe', label: 'PE TTM', val: function (it) { return it.quote.pe_ttm; } },
    { key: 'pb', label: 'PB', val: function (it) { return it.quote.pb; } }
  ];

  function drawCompareTable() {
    var box = $('compare-content');
    if (!compareCache) return;
    var col = COMPARE_COLS.filter(function (c) { return c.key === compareSort.key; })[0] || COMPARE_COLS[4];
    var indexed = compareCache.items.map(function (it, idx) { return { it: it, idx: idx }; });
    indexed.sort(function (a, b) {
      var va = col.val(a.it), vb = col.val(b.it);
      var na = (va === null || va === undefined || (typeof va === 'number' && isNaN(va)));
      var nb = (vb === null || vb === undefined || (typeof vb === 'number' && isNaN(vb)));
      if (na && nb) return a.idx - b.idx;
      if (na) return 1;  // 缺失值始终排在末尾，不随升降序倒置到首位
      if (nb) return -1;
      var cmp;
      if (col.str) cmp = String(va).localeCompare(String(vb), 'zh');
      else cmp = Number(va) < Number(vb) ? -1 : (Number(va) > Number(vb) ? 1 : 0);
      return cmp * compareSort.dir || (a.idx - b.idx);
    });

    var thead = COMPARE_COLS.map(function (c) {
      var active = c.key === compareSort.key;
      var arrow = active ? (compareSort.dir === 1 ? ' ▲' : ' ▼') : ' <span style="color:#94a3b8;font-size:10px">↕</span>';
      return '<th class="sort-th" data-sort="' + c.key + '" title="点击切换升序/降序排列" style="cursor:pointer;user-select:none;white-space:nowrap">' + esc(c.label) + arrow + '</th>';
    }).join('') + '<th style="white-space:nowrap">操作</th>';

    var html = '<div style="overflow-x:auto"><table><thead><tr>' + thead + '</tr></thead><tbody>';
    indexed.forEach(function (w) {
      var it = w.it, q = it.quote;
      html += '<tr data-open-row="' + esc(it.symbol.code) + '" title="点击查看个股分析"><td class="clickable-symbol"><b>' + esc(q.name) + '</b><br><span style="color:#6b7280">' + esc(q.code) + '</span></td>' +
        '<td>' + esc(q.market_label) + '</td>' +
        '<td>' + esc(q.currency) + num(q.price, q.decimal) + '</td>' +
        '<td class="' + cls(q.change_pct) + '">' + pct(q.change_pct) + '</td>' +
        '<td><b>' + num(it.composite ? it.composite.score : null, 1) + '</b></td>' +
        '<td>' + num(it.score_fundamental, 1) + '</td>' +
        '<td>' + num(it.score_valuation, 1) + '</td>' +
        '<td>' + num(it.score_technical, 1) + '</td>' +
        '<td>' + num(it.score_flow, 1) + '</td>' +
        '<td>' + (it.risk && it.risk.annual_vol_pct != null ? num(it.risk.annual_vol_pct, 1) + '%' : '—') + '</td>' +
        '<td>' + (q.pe_ttm ? num(q.pe_ttm, 1) + '×' : '—') + '</td>' +
        '<td>' + (q.pb ? num(q.pb, 2) + '×' : '—') + '</td>' +
        '<td><button class="btn ghost sm" data-remove="' + esc(it.symbol.code) + '">移除</button></td></tr>';
    });
    html += '</tbody></table></div>' +
      '<div class="source-tag">当前排序：' + esc(col.label) + ' ' + (compareSort.dir === 1 ? '升序 ▲' : '降序 ▼') + ' ｜ 共 ' + compareCache.items.length + ' / ' + watchlist.length + ' 只 ｜ ' + esc(compareCache.meta) + ' ｜ 点击表头可切换升序/降序</div>' +
      '<div class="disclaimer"><strong>免责声明</strong>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。</div>';
    box.innerHTML = html;

    box.querySelectorAll('[data-sort]').forEach(function (th) {
      th.addEventListener('click', function (e) {
        e.stopPropagation();
        var k = th.dataset.sort;
        if (compareSort.key === k) compareSort.dir = -compareSort.dir;
        else compareSort = { key: k, dir: 1 };
        drawCompareTable();
      });
    });
    box.querySelectorAll('[data-remove]').forEach(function (b) {
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        var code = b.dataset.remove;
        watchlist = watchlist.filter(function (x) { return x.toUpperCase() !== code.toUpperCase(); });
        saveWatchlist();
        renderWatchSwitcher();
        renderCompare();
      });
    });
    box.querySelectorAll('[data-open-row]').forEach(function (tr) {
      tr.addEventListener('click', function (e) {
        if (e.target.closest('[data-remove]')) return;
        switchTab('analysis');
        loadAnalysis(tr.dataset.openRow);
      });
    });
  }

  function renderCompare() {
    var box = $('compare-content');
    if (charts['chart-compare']) { charts['chart-compare'].dispose(); delete charts['chart-compare']; }
    if (!watchlist.length) {
      compareCache = null;
      box.innerHTML = '<div class="empty">尚未添加标的。</div>';
      return;
    }
    box.innerHTML = '<div class="loading">正在计算 ' + watchlist.length + ' 只标的的对比数据（并发加载，最多支持 50 只）…</div>';
    api('/api/compare?symbols=' + encodeURIComponent(watchlist.join(','))).then(function (j) {
      var meta = '数据抓取：' + (j.fetched_at || '') + (j.errors.length ? ' ｜ 部分失败：' + j.errors.map(function (e) { return e.symbol; }).join('、') : '');
      $('compare-meta').textContent = '';
      compareCache = { items: j.items || [], meta: meta };
      drawCompareTable();
    }).catch(function (err) {
      box.innerHTML = '<div class="empty">对比数据获取失败：' + esc(err.message) + '</div>';
    });
  }

  /* ---------- 市场估值（7 指数 · 成分股自下而上推算 · 本地+资料库双缓存） ---------- */
  var DEFAULT_INDICES = [
    { key: 'CSI300', name: '沪深300' },
    { key: 'CSI500', name: '中证500' },
    { key: 'CSI1000', name: '中证1000' },
    { key: 'SPHLV50', name: '南方标普红利低波50' },
    { key: 'HSIII', name: '恒生互联网指数' },
    { key: 'SPX', name: '美国标普500' },
    { key: 'NDX100', name: '美国纳斯达克100' }
  ];
  var marketIndexKey = 'CSI300';
  var marketYears = 5;
  var marketMetric = 'pe';
  var marketIndicesMeta = null;
  var marketFolderUrl = '';
  var marketData = null;
  var marketPollTimer = null;
  var marketReqSeq = 0;
  var compPage = 1;
  var compQuery = '';
  var compPageSize = 20;
  var YEAR_COLORS = ['#1e4e79', '#2b6cb0', '#0d9488', '#0891b2', '#4f46e5', '#7c3aed', '#b45309', '#be185d', '#15803d', '#475569'];

  try {
    var savedK = localStorage.getItem('sa_market_index');
    if (savedK) marketIndexKey = savedK;
    var savedY = parseInt(localStorage.getItem('sa_market_years') || '5', 10);
    marketYears = savedY === 10 ? 10 : 5;
  } catch (e) {}

  function fmtNum0(v) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 0 });
  }
  function fmtPctPlain(v, d) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return Number(v).toFixed(d === undefined ? 1 : d) + '%';
  }
  function fmtWan(v) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  }

  function clearMarketPoll() {
    if (marketPollTimer) { clearTimeout(marketPollTimer); marketPollTimer = null; }
  }

  function fillIndexSelect(items) {
    var sel = $('market-index-select');
    var cur = marketIndexKey;
    sel.innerHTML = items.map(function (x) {
      return '<option value="' + esc(x.key) + '">' + esc(x.name) + '</option>';
    }).join('');
    if (items.some(function (x) { return x.key === cur; })) sel.value = cur;
    else { marketIndexKey = items[0].key; sel.value = marketIndexKey; }
  }

  function renderMarketValuation(forceRefresh) {
    clearMarketPoll();
    fillIndexSelect(DEFAULT_INDICES);
    $('market-years-select').value = String(marketYears);
    api('/api/market-indices').then(function (j) {
      marketIndicesMeta = j.indices || [];
      marketFolderUrl = j.folder_url || '';
      fillIndexSelect(marketIndicesMeta.length ? marketIndicesMeta : DEFAULT_INDICES);
      $('market-index-select').value = marketIndexKey;
    }).catch(function () {}).then(function () {
      loadMarketIndex(forceRefresh, false);
    });
  }

  function loadMarketIndex(forceRefresh, keepDom) {
    var seq = ++marketReqSeq;
    var box = $('market-content');
    if (!keepDom) {
      box.innerHTML = '<div class="loading">正在加载「' + esc($('market-index-select').selectedOptions[0] ? $('market-index-select').selectedOptions[0].textContent : marketIndexKey) + '」近 ' + marketYears + ' 年估值与季度营收数据…</div>';
    }
    var url = '/api/market-index?key=' + encodeURIComponent(marketIndexKey) + '&years=' + marketYears + (forceRefresh ? '&refresh=1' : '');
    api(url).then(function (d) {
      if (seq !== marketReqSeq) return;
      if (d.building) {
        $('market-cache-info').textContent = '本地缓存生成中（完成后自动同步资料库）';
        box.innerHTML = '<div class="card"><h3 class="card-title">' + esc(d.name || marketIndexKey) + ' <small>正在后台构建指数估值缓存</small></h3>' +
          '<div class="empty" style="padding:28px 12px">正在自下而上拉取成分股的历史估值与季度财报并计算分位…<br>' +
          '<span style="font-size:12px">首次生成可能需要数十秒到数分钟，页面每 4 秒自动检查一次；完成后同时写入本地缓存与资料库 7 张表。</span></div>' +
          (d.build_error ? '<div class="note">最近一次构建报错：' + esc(d.build_error) + '（正在重试中）</div>' : '') +
          (d.library && d.library.folder_id ? libLinksHtml(d.library) : '') + '</div>';
        clearMarketPoll();
        marketPollTimer = setTimeout(function () { loadMarketIndex(false, true); }, 4000);
        return;
      }
      marketData = d;
      var cacheInfo = '缓存生成：' + (d.fetched_at || '—');
      $('market-cache-info').textContent = cacheInfo;
      if (keepDom && d.refreshing) {
        var b = $('market-status-banner');
        if (b) b.innerHTML = '<span class="badge warn">后台刷新中</span> 正在重新拉取最新成分股数据并同步资料库（已等待页面内容不中断，完成后自动更新）。';
      } else {
        drawMarketDashboard(d);
      }
      clearMarketPoll();
      if (d.refreshing) {
        marketPollTimer = setTimeout(function () { loadMarketIndex(false, true); }, 8000);
      }
    }).catch(function (err) {
      if (seq !== marketReqSeq) return;
      box.innerHTML = '<div class="card"><div class="empty">市场估值数据获取失败：' + esc(err.message) + '</div></div>';
    });
  }

  function libLinksHtml(lib) {
    lib = lib || {};
    var h = '<div class="lib-links" style="margin-top:10px">';
    h += '<span style="color:#6b7280">资料库同步位置：</span>';
    var fUrl = lib.folder_url || marketFolderUrl;
    if (fUrl) h += '<a href="' + esc(fUrl) + '" target="_blank" rel="noopener">资料库【市场估值分析】文件夹 ↗</a>';
    if (lib.url) h += '<a href="' + esc(lib.url) + '" target="_blank" rel="noopener">本指数数据表「' + esc(lib.title || '') + '」 ↗</a>';
    h += '</div>';
    return h;
  }

  function pctTag(v) {
    if (v === null || v === undefined || isNaN(v)) return '<span class="badge muted">分位不足</span>';
    if (v <= 20) return '<span class="badge ok">偏低</span>';
    if (v >= 80) return '<span class="badge warn">偏高</span>';
    return '<span class="badge muted">中性区间</span>';
  }

  function drawMarketDashboard(d) {
    var years = d.years;
    var unit = d.revenue_unit || '亿元';
    var s = d.summary || {};
    var lastPt = (d.series && d.series.length) ? d.series[d.series.length - 1] : {};
    var metrics = [
      { key: 'pe', name: 'PE（市盈率 TTM）', val: s.pe, p5: lastPt.pe_pct5 != null ? lastPt.pe_pct5 : (years === 5 ? (s.pct || {}).pe : null), p10: lastPt.pe_pct10 != null ? lastPt.pe_pct10 : (years === 10 ? (s.pct || {}).pe : null), med: s.pe_med },
      { key: 'pb', name: 'PB（市净率 MRQ）', val: s.pb, p5: lastPt.pb_pct5 != null ? lastPt.pb_pct5 : (years === 5 ? (s.pct || {}).pb : null), p10: lastPt.pb_pct10 != null ? lastPt.pb_pct10 : (years === 10 ? (s.pct || {}).pb : null), med: s.pb_med },
      { key: 'ps', name: 'PS（市销率 TTM）', val: s.ps, p5: lastPt.ps_pct5 != null ? lastPt.ps_pct5 : (years === 5 ? (s.pct || {}).ps : null), p10: lastPt.ps_pct10 != null ? lastPt.ps_pct10 : (years === 10 ? (s.pct || {}).ps : null), med: s.ps_med }
    ];
    var html = '';
    html += '<div class="card" style="margin-top:12px">' +
      '<div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:10px">' +
      '<div><h3 style="margin:0;font-size:18px;color:#1e4e79">' + esc(d.name) + '</h3>' +
      '<div class="meta-line" style="margin-top:6px">成分口径样本 ' + (d.constituent_count || '—') + ' 只 ｜ 估值数据截至 ' + esc(s.as_of_date || '—') +
      ' ｜ 本版缓存构建耗时 ' + (d.build_seconds || 0) + ' 秒 ｜ 缓存有效期 24 小时（超期自动后台刷新）</div></div>' +
      '<div style="font-size:12px;text-align:right">' +
      (d.refreshing ? '<span class="badge warn">后台刷新中</span> ' : '<span class="badge ok">SQLite 缓存可用</span> ') +
      (d.library_sync && d.library_sync.ok === false ? '<span class="badge warn">资料库同步失败</span>' : '<span class="badge muted">已同步资料库机制</span>') +
      '</div></div>' +
      '<div id="market-status-banner" style="font-size:12px;color:#6b7280;margin-top:8px">' +
      (d.refreshing ? '正在后台重新拉取成分股最新数据并同步资料库，当前先展示上一版缓存，完成后自动刷新页面。' : '') + '</div>' +
      libLinksHtml(d.library) +
      '<details class="method-details"><summary>查看成分近似口径、估值推算与营收统计方法说明</summary>' +
      '<p><b>成分范围：</b>' + esc(d.universe_note || '—') + '</p>' +
      '<p><b>估值口径：</b>' + esc(d.val_methodology || '—') + '</p>' +
      '<p><b>营收口径：</b>' + esc(d.rev_methodology || '—') + '</p>' +
      '<p><b>数据来源：</b>' + esc(d.source || '—') + '</p></details></div>';

    html += '<div class="val-cards">' + metrics.map(function (m) {
      return '<div class="val-card' + (m.key === marketMetric ? ' active' : '') + '" data-metric-card="' + m.key + '" title="点击切换下方历史图指标">' +
        '<div class="vc-head"><span>' + esc(m.name) + '</span>' + pctTag(years === 10 ? m.p10 : m.p5) + '</div>' +
        '<div class="vc-val">' + (m.val != null ? num(m.val, 2) + '×' : '—') + '</div>' +
        '<div class="vc-grid">' +
        '<div>近5年分位<b>' + fmtPctPlain(m.p5) + '</b></div>' +
        '<div>近10年分位<b>' + fmtPctPlain(m.p10) + '</b></div>' +
        '<div>成分中位数<b>' + (m.med != null ? num(m.med, 2) + '×' : '—') + '</b></div>' +
        '</div></div>';
    }).join('') + '</div>';

    html += '<div class="card"><h3 class="card-title"><span>估值与历史分位走势（月度整体法）</span><span class="seg" id="mkt-val-seg">' +
      [['pe', 'PE'], ['pb', 'PB'], ['ps', 'PS']].map(function (x) {
        return '<button data-metric="' + x[0] + '" class="' + (x[0] === marketMetric ? 'active' : '') + '">' + x[1] + '</button>';
      }).join('') + '</span></h3>' +
      '<div id="chart-idx-val" class="chart lg"></div>' +
      '<div class="source-tag">左轴实线：指数整体法估值（倍）；右轴虚线：截至当月的滚动 ' + years + ' 年分位（0–100%，越高越接近历史最贵区间）。点击上方卡片或按钮切换 PE/PB/PS。' +
      (years === 10 && d.series.length < 115 ? ' <b>注：</b>A股估值明细数据源起始月为 ' + esc((d.series[0] || {}).month || '2018-01') + '，估值折线当前覆盖 ' + d.series.length + ' 个月度点；下方季度营收仍覆盖所选周期。' : '') +
      '</div></div>';

    html += '<div class="card"><h3 class="card-title">指数季度营收与增长率（单季营收 · 按年同比） <small>柱色统一蓝色，同年 Q1~Q4 贴近分组，年份之间留间隔 · 单位：' + esc(unit) + '</small></h3>' +
      '<div id="chart-idx-rev" class="chart lg"></div>' +
      '<div class="source-tag">左轴蓝柱：指数成分股单季营收合计；右轴折线：营收同比（按年口径，即滚动12个月 TTM 营收 ÷ 上年同期滚动12个月营收 − 1，消除季末 Q4 与次年 Q1 的季节/披露口径跳变），按可比成分池计算，不受成分增减扰动。</div></div>';

    html += '<div class="card"><h3 class="card-title">季度营收汇总表 <small>时间倒序横向排列（左滑查看历史），单位：' + esc(unit) + '</small></h3><div id="mkt-rev-table"></div></div>';

    html += '<div class="card"><h3 class="card-title">成分公司季度营收明细（精确到单季） <small>单位：' + esc(unit) + ' · 按最近季度可得营收规模排序 · 点击名称查看个股分析</small></h3>' +
      '<div class="pager">' +
      '<input id="comp-search-input" type="text" placeholder="搜索公司代码或名称…" value="' + esc(compQuery) + '">' +
      '<label>每页 <select id="comp-page-size" class="val-select" style="padding:3px 6px">' +
      [10, 20, 50, 100].map(function (n) { return '<option value="' + n + '"' + (n === compPageSize ? ' selected' : '') + '>' + n + '</option>'; }).join('') +
      '</select> 家</label>' +
      '<button class="btn ghost sm" id="comp-prev-btn">上一页</button>' +
      '<button class="btn ghost sm" id="comp-next-btn">下一页</button>' +
      '<span id="comp-page-info"></span>' +
      '<span style="flex:1"></span>' +
      '<button class="btn ghost sm" id="comp-csv-btn">导出当前跨度 CSV</button>' +
      '</div>' +
      '<div class="table-wrap" id="comp-rev-table"></div>' +
      '<div class="disclaimer"><strong>免责声明</strong>：以上内容基于公开数据和量化分析推算，仅供参考，不构成投资建议。市场有风险，投资需谨慎。</div></div>';

    $('market-content').innerHTML = html;

    document.querySelectorAll('[data-metric-card]').forEach(function (el) {
      el.addEventListener('click', function () {
        marketMetric = el.dataset.metricCard;
        document.querySelectorAll('.val-card').forEach(function (c) { c.classList.toggle('active', c.dataset.metricCard === marketMetric); });
        document.querySelectorAll('#mkt-val-seg button').forEach(function (b) { b.classList.toggle('active', b.dataset.metric === marketMetric); });
        drawValuationHistoryChart(d);
      });
    });
    $('mkt-val-seg').querySelectorAll('button').forEach(function (b) {
      b.addEventListener('click', function () {
        marketMetric = b.dataset.metric;
        document.querySelectorAll('.val-card').forEach(function (c) { c.classList.toggle('active', c.dataset.metricCard === marketMetric); });
        $('mkt-val-seg').querySelectorAll('button').forEach(function (x) { x.classList.toggle('active', x === b); });
        drawValuationHistoryChart(d);
      });
    });

    drawValuationHistoryChart(d);
    drawIndexRevenueChart(d);
    drawRevenueSummaryTable(d);
    bindCompanyRevEvents(d);
    renderCompanyRevTable();
  }

  function drawValuationHistoryChart(d) {
    var c = chart('chart-idx-val');
    if (!c || !d.series) return;
    var key = marketMetric;
    var names = { pe: 'PE TTM', pb: 'PB MRQ', ps: 'PS TTM' };
    var pctKey = key + '_pct' + d.years;
    var dates = d.series.map(function (p) { return p.month; });
    var vals = d.series.map(function (p) { return p[key]; });
    var pcts = d.series.map(function (p) { return p[pctKey]; });
    var valid = vals.filter(function (v) { return v !== null && v !== undefined; });
    var mean = valid.length ? valid.reduce(function (a, b) { return a + b; }, 0) / valid.length : null;
    c.setOption({
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
        formatter: function (params) {
          var idx = params[0].dataIndex;
          var p = d.series[idx];
          return '<b>' + esc(p.month) + '（' + esc(p.date || '') + '）</b><br>' +
            names[key] + '：' + (p[key] != null ? num(p[key], 2) + '×' : '—') + '<br>' +
            '滚动' + d.years + '年分位：' + fmtPctPlain(p[pctKey]) + '<br>' +
            '中位数参考：' + (p[key + '_med'] != null ? num(p[key + '_med'], 2) + '×' : '—') + '<br>' +
            '纳入统计成分数：' + (p.count || 0);
        }
      },
      legend: { data: [names[key] + '（整体法）', '滚动' + d.years + '年历史分位'], top: 0 },
      grid: { left: 56, right: 60, top: 38, bottom: 58 },
      xAxis: { type: 'category', data: dates, axisLabel: { color: MUTED, fontSize: 10 } },
      yAxis: [
        { type: 'value', name: names[key] + '（倍）', scale: true, splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        { type: 'value', name: '分位%', min: 0, max: 100, splitLine: { show: false }, axisLabel: { color: '#b45309', formatter: '{value}%' } }
      ],
      dataZoom: [{ type: 'inside' }, { type: 'slider', height: 18, bottom: 8 }],
      series: [
        {
          name: names[key] + '（整体法）', type: 'line', yAxisIndex: 0, data: vals, showSymbol: false, connectNulls: true,
          lineStyle: { color: PRIMARY, width: 2.4 }, itemStyle: { color: PRIMARY },
          areaStyle: { color: 'rgba(30,78,121,0.07)' },
          markLine: mean != null ? {
            silent: true, symbol: 'none',
            data: [{ yAxis: +mean.toFixed(2), lineStyle: { color: '#2e7d32', type: 'dashed' }, label: { formatter: '均值 ' + mean.toFixed(2) + '×', position: 'insideEndTop', color: '#2e7d32', fontSize: 10 } }]
          } : undefined
        },
        {
          name: '滚动' + d.years + '年历史分位', type: 'line', yAxisIndex: 1, data: pcts, showSymbol: false, connectNulls: true,
          lineStyle: { color: '#d97706', width: 1.6, type: 'dashed' }, itemStyle: { color: '#d97706' }
        }
      ]
    }, true);
  }

  function drawIndexRevenueChart(d) {
    var c = chart('chart-idx-rev');
    if (!c) return;
    var rs = d.revenue_summary || { periods: [] };
    var unit = d.revenue_unit || '亿元';
    var cats = [];
    var metaIdx = []; // 对应 rs.periods 下标，间隔位为 -1
    var barData = [];
    var yoyData = [];
    var yearGroups = {};
    rs.periods.forEach(function (p, i) {
      var yr = p.slice(0, 4);
      if (!yearGroups[yr]) {
        if (cats.length > 0) {
          cats.push('__gap_' + yr); // 年份之间的空白间隔槽，使上一年 Q4 与下一年 Q1 拉开距离
          metaIdx.push(-1);
          barData.push(null);
          yoyData.push(null);
        }
        yearGroups[yr] = { start: cats.length };
      }
      yearGroups[yr].end = cats.length;
      cats.push(p);
      metaIdx.push(i);
      barData.push({
        value: rs.revenue[i],
        itemStyle: { color: BAR_BLUE, borderRadius: [2, 2, 0, 0] }
      });
      yoyData.push(rs.yoy[i]);
    });
    var markAreas = Object.keys(yearGroups).map(function (yr, gi) {
      var g = yearGroups[yr];
      return [
        { xAxis: g.start - 0.46, itemStyle: { color: gi % 2 === 0 ? 'rgba(30,78,121,0.04)' : 'rgba(30,78,121,0)' },
          label: { show: true, position: 'insideTop', distance: 4, formatter: yr + ' 年', fontSize: 11, fontWeight: 'bold', color: '#475569' } },
        { xAxis: g.end + 0.46 }
      ];
    });
    c.setOption({
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        formatter: function (params) {
          var cat = params[0].axisValue;
          var gi = metaIdx[params[0].dataIndex];
          if (gi < 0) return '';
          var p = rs.periods[gi];
          return '<b>' + esc(p) + ' 单季</b><br>' +
            '单季营业收入：' + fmtWan(rs.revenue[gi]) + ' ' + esc(unit) + '<br>' +
            '近12个月营收(TTM)：' + fmtWan((rs.ttm_revenue || [])[gi]) + ' ' + esc(unit) + '<br>' +
            '<b>营收同比（按年TTM）：' + pct(rs.yoy[gi]) + '</b><br>' +
            '单季同比（参考）：' + pct((rs.yoy_single || [])[gi]) + '<br>' +
            '可比统计成分数：' + (rs.count && rs.count[gi] != null ? rs.count[gi] : '—');
        }
      },
      legend: { data: ['季度营收', '营收同比（按年TTM）'], top: 0 },
      grid: { left: 72, right: 64, top: 56, bottom: 46 },
      xAxis: {
        type: 'category', data: cats, axisTick: { show: false },
        axisLabel: {
          color: '#374151', fontSize: 11, interval: 0,
          formatter: function (v) { return v.length === 6 ? v.slice(4) : ''; }
        }
      },
      yAxis: [
        { type: 'value', name: '营收(' + unit + ')', scale: true, splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        { type: 'value', name: '同比(按年)%', scale: true, splitLine: { show: false }, axisLabel: { color: MUTED, formatter: '{value}%' } }
      ],
      series: [
        { name: '季度营收', type: 'bar', yAxisIndex: 0, data: barData, barCategoryGap: '8%', barMaxWidth: 34,
          itemStyle: { color: BAR_BLUE }, markArea: { silent: true, data: markAreas } },
        { name: '营收同比（按年TTM）', type: 'line', yAxisIndex: 1, data: yoyData, connectNulls: true, symbolSize: 5,
          lineStyle: { color: UP, width: 2 }, itemStyle: { color: UP } }
      ]
    }, true);
  }

  function drawRevenueSummaryTable(d) {
    var rs = d.revenue_summary || { periods: [] };
    var unit = d.revenue_unit || '亿元';
    var idxs = rs.periods.map(function (_, i) { return i; }).reverse();
    var html = '<div style="overflow-x:auto;border:1px solid #e3e8f0;border-radius:7px"><table><thead><tr>' +
      '<th class="sticky-col" style="min-width:130px;background:#f8fafc">指标 \\ 季度</th>' +
      idxs.map(function (i) { return '<th>' + esc(rs.periods[i]) + '</th>'; }).join('') + '</tr></thead><tbody>' +
      '<tr><td class="sticky-col" style="font-weight:700">营业收入（单季，' + esc(unit) + '）</td>' +
      idxs.map(function (i) { return '<td style="font-weight:600">' + fmtNum0(rs.revenue[i]) + '</td>'; }).join('') + '</tr>' +
      '<tr><td class="sticky-col">近12个月营收 TTM（' + esc(unit) + '）</td>' +
      idxs.map(function (i) { return '<td>' + fmtNum0((rs.ttm_revenue || [])[i]) + '</td>'; }).join('') + '</tr>' +
      '<tr><td class="sticky-col" style="font-weight:700">营收同比（按年 TTM）</td>' +
      idxs.map(function (i) { return '<td class="' + cls(rs.yoy[i]) + '" style="font-weight:600">' + pct(rs.yoy[i]) + '</td>'; }).join('') + '</tr>' +
      '<tr><td class="sticky-col">单季同比（参考）</td>' +
      idxs.map(function (i) { return '<td class="' + cls((rs.yoy_single || [])[i]) + '">' + pct((rs.yoy_single || [])[i]) + '</td>'; }).join('') + '</tr>' +
      '<tr><td class="sticky-col">营收环比（参考）</td>' +
      idxs.map(function (i) { return '<td class="' + cls(rs.qoq[i]) + '">' + pct(rs.qoq[i]) + '</td>'; }).join('') + '</tr>' +
      '<tr><td class="sticky-col">纳入统计成分数</td>' +
      idxs.map(function (i) { return '<td>' + (rs.count && rs.count[i] != null ? rs.count[i] : '—') + '</td>'; }).join('') + '</tr>' +
      '</tbody></table></div>';
    $('mkt-rev-table').innerHTML = html;
  }

  function bindCompanyRevEvents(d) {
    var input = $('comp-search-input');
    var timer = null;
    input.addEventListener('input', function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        compQuery = input.value.trim();
        compPage = 1;
        renderCompanyRevTable();
      }, 200);
    });
    $('comp-page-size').addEventListener('change', function () {
      compPageSize = parseInt(this.value, 10) || 20;
      compPage = 1;
      renderCompanyRevTable();
    });
    $('comp-prev-btn').addEventListener('click', function () {
      if (compPage > 1) { compPage--; renderCompanyRevTable(); }
    });
    $('comp-next-btn').addEventListener('click', function () {
      compPage++; renderCompanyRevTable();
    });
    $('comp-csv-btn').addEventListener('click', function () { exportCompanyCsv(d); });
  }

  function filteredCompanies() {
    if (!marketData || !marketData.company_revenue) return [];
    var q = compQuery.toLowerCase();
    if (!q) return marketData.company_revenue.companies || [];
    return (marketData.company_revenue.companies || []).filter(function (c) {
      return String(c.code).toLowerCase().indexOf(q) >= 0 || String(c.name).toLowerCase().indexOf(q) >= 0;
    });
  }

  function renderCompanyRevTable() {
    var box = $('comp-rev-table');
    if (!box || !marketData) return;
    var cr = marketData.company_revenue || { periods: [], companies: [] };
    var periods = cr.periods || [];
    var pIdx = {};
    periods.forEach(function (p, i) { pIdx[p] = i; });
    var rows = filteredCompanies();
    var totalPages = Math.max(1, Math.ceil(rows.length / compPageSize));
    if (compPage > totalPages) compPage = totalPages;
    if (compPage < 1) compPage = 1;
    var start = (compPage - 1) * compPageSize;
    var pageRows = rows.slice(start, start + compPageSize);
    var unit = marketData.revenue_unit || '亿元';

    // 汇总行对齐到 company_revenue 的 periods
    var rs = marketData.revenue_summary || {};
    var rsIdx = {};
    (rs.periods || []).forEach(function (p, i) { rsIdx[p] = i; });
    var sumVals = periods.map(function (p) {
      var j = rsIdx[p];
      return j === undefined ? null : rs.revenue[j];
    });

    var html = '<table><thead><tr><th class="sticky-col">代码 / 名称</th>' +
      periods.map(function (p) { return '<th>' + esc(p) + '</th>'; }).join('') +
      '</tr></thead><tbody>' +
      '<tr class="row-total"><td class="sticky-col">指数汇总（' + esc(unit) + '）</td>' +
      sumVals.map(function (v) { return '<td title="' + (v != null ? v : '') + '">' + fmtWan(v) + '</td>'; }).join('') + '</tr>' +
      pageRows.map(function (c) {
        var vals = periods.map(function (p) {
          var i = pIdx[p];
          return i !== undefined ? c.revenue[i] : null;
        });
        return '<tr><td class="sticky-col clickable-symbol" data-open-comp="' + esc(c.code) + '" title="' + esc(c.code + ' ' + c.name) + '">' +
          esc(c.name) + ' <span style="color:#9ca3af;font-size:11px">' + esc(c.code) + '</span></td>' +
          vals.map(function (v) { return '<td title="' + (v != null ? v : '') + '">' + (v != null ? fmtNum0(v) : '—') + '</td>'; }).join('') + '</tr>';
      }).join('') +
      '</tbody></table>';

    if (!pageRows.length) {
      html = '<div class="empty">没有匹配「' + esc(compQuery) + '」的成分公司营收记录</div>';
    }
    box.innerHTML = html;
    box.querySelectorAll('[data-open-comp]').forEach(function (td) {
      td.addEventListener('click', function () {
        switchTab('analysis');
        loadAnalysis(td.dataset.openComp);
      });
    });
    var info = $('comp-page-info');
    if (info) info.textContent = '第 ' + compPage + ' / ' + totalPages + ' 页（筛选出 ' + rows.length + ' 家，共 ' + cr.companies.length + ' 家；每格保留整数，悬停看精确值）';
    var prev = $('comp-prev-btn');
    var next = $('comp-next-btn');
    if (prev) prev.disabled = compPage <= 1;
    if (next) next.disabled = compPage >= totalPages;
  }

  function exportCompanyCsv(d) {
    var cr = d.company_revenue || { periods: [], companies: [] };
    var periods = cr.periods || [];
    var pIdx = {};
    periods.forEach(function (p, i) { pIdx[p] = i; });
    var rows = filteredCompanies();
    var lines = [['代码', '名称'].concat(periods).join(',')];
    rows.forEach(function (c) {
      var name = String(c.name).replace(/"/g, '""');
      lines.push([c.code, '"' + name + '"'].concat(periods.map(function (p) {
        var i = pIdx[p];
        var v = i !== undefined ? c.revenue[i] : null;
        return v === null || v === undefined ? '' : v;
      })).join(','));
    });
    var blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = d.key + '_成分公司季度营收_近' + d.years + '年_' + d.revenue_unit + '.csv';
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  }

  /* ---------- 资料库同步（手动触发 + 结果可见） ---------- */
  var libPollTimer = null;
  function renderLibrary() {
    api('/api/library/status').then(function (j) {
      var badge = $('lib-status-badge');
      badge.className = 'badge ' + (j.available ? 'ok' : 'warn');
      badge.textContent = j.available ? 'WorkBuddy 已连接' : '未检测到 WorkBuddy（同步不可用）';
      var st = j.state || {};
      var tasks = st.tasks || {};
      var taskRows = Object.keys(tasks).map(function (k) {
        var t = tasks[k] || {};
        return '<tr><td>' + esc(k) + '</td><td>' +
          (t.ok ? '<span class="badge ok">成功</span>' : '<span class="badge warn">失败</span>') +
          '</td><td>' + esc(t.seconds != null ? t.seconds + 's' : '—') + '</td>' +
          '<td style="font-size:12px;color:#6b7280;word-break:break-all">' + esc((t.detail || '').split('\n').pop().slice(0, 160)) + '</td></tr>';
      }).join('');
      var summary = st.started_at
        ? '<span class="badge ' + (st.ok ? 'ok' : 'warn') + '">' + (st.ok ? '上次同步成功' : (st.running ? '同步进行中' : '上次同步失败')) + '</span>' +
          ' 开始 ' + esc(st.started_at) + (st.finished_at ? ' · 结束 ' + esc(st.finished_at) : '')
        : '<span class="badge muted">尚未执行过同步</span>';
      var html = '<div class="card">' +
        '<h3 class="card-title"><span>当前账号与映射</span></h3>' +
        '<div style="font-size:13px;line-height:2">' +
          '空间：<code>' + esc(j.space_id || '未连接') + '</code>　' +
          '文件夹：<b>' + esc(j.folders) + '</b> 个　' +
          '数据表：<b>' + esc(j.tables) + '</b> 张<br>' +
          '说明：同步依赖 WorkBuddy 客户端后台登录；切账号后点「检查/补建目录与表」自动适配。' +
        '</div></div>' +
        '<div class="card">' +
        '<h3 class="card-title"><span>最近一次同步结果</span><small>' + (j.running ? '运行中…' : '') + '</small></h3>' +
        '<div style="font-size:13px;margin-bottom:10px">' + summary + '</div>' +
        (taskRows ? '<div class="table-wrap"><table><thead><tr><th>任务</th><th>状态</th><th>耗时</th><th>结果</th></tr></thead><tbody>' + taskRows + '</tbody></table></div>'
                  : '<div class="empty">暂无任务记录，点击上方按钮手动执行。</div>') +
        '</div>' +
        '<div class="card">' +
        '<h3 class="card-title"><span>同步日志（最近 40 行）</span></h3>' +
        '<pre class="lib-log">' + esc((j.logs || []).join('\n') || '暂无日志') + '</pre>' +
        '</div>';
      $('lib-content').innerHTML = html;
      if (j.running) {
        if (!libPollTimer) libPollTimer = setInterval(renderLibrary, 3000);
      } else if (libPollTimer) {
        clearInterval(libPollTimer); libPollTimer = null;
      }
    }).catch(function (err) {
      $('lib-content').innerHTML = '<div class="card"><div class="empty">读取同步状态失败：' + esc(err.message) + '</div></div>';
    });
  }
  function triggerLibSync(mode) {
    fetch('/api/library/sync', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: mode })
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        return j;
      });
    }).then(function () {
      renderLibrary();
    }).catch(function (err) {
      $('lib-status-badge').className = 'badge warn';
      $('lib-status-badge').textContent = '触发失败：' + err.message;
    });
  }
  $('lib-sync-full').addEventListener('click', function () { triggerLibSync('full'); });
  $('lib-sync-watch').addEventListener('click', function () { triggerLibSync('watchlist'); });
  $('lib-boot').addEventListener('click', function () { triggerLibSync('bootstrap'); });
  $('lib-refresh').addEventListener('click', renderLibrary);

  /* ---------- 启动 ---------- */
  api('/api/health').then(function (j) {
    $('health-text').textContent = '数据源已连接 · ' + j.time;
  }).catch(function () {
    $('health-dot').classList.add('off');
    $('health-text').textContent = '后端服务未连接';
  });
  var initialParams = new URLSearchParams(window.location.search);
  var initialView = initialParams.get('view');
  var qIndex = initialParams.get('index');
  var qYears = parseInt(initialParams.get('years') || '', 10);
  if (qIndex && DEFAULT_INDICES.some(function (x) { return x.key === qIndex; })) marketIndexKey = qIndex;
  if (qYears === 10 || qYears === 5) marketYears = qYears;
  if (initialView === 'compare' || initialView === 'market') {
    switchTab(initialView);
    if (initialView === 'market') renderMarketValuation();
  }
  syncWatchlistFromServer().then(function () {
    renderWatchSwitcher();
    if (initialView === 'compare') renderCompare();
    var startSymbol = initialParams.get('symbol') || watchlist[0] || '600519';
    $('symbol-input').value = startSymbol;
    loadAnalysis(startSymbol);
  });
  window.addEventListener('resize', function () {
    Object.keys(charts).forEach(function (k) { if (charts[k]) charts[k].resize(); });
  });
})();
