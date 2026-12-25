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

  function loadWatchlist() {
    try {
      var raw = localStorage.getItem('sa_watchlist');
      var arr = raw ? JSON.parse(raw) : ['600519', '00700', 'AAPL'];
      return Array.isArray(arr) ? arr.slice(0, 6) : ['600519', '00700', 'AAPL'];
    } catch (e) {
      return ['600519', '00700', 'AAPL'];
    }
  }
  function saveWatchlist() {
    try { localStorage.setItem('sa_watchlist', JSON.stringify(watchlist)); } catch (e) {}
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
  $('market-refresh-btn').addEventListener('click', renderMarketValuation);
  $('market-top').addEventListener('change', renderMarketValuation);
  document.querySelectorAll('.chip[data-symbol]').forEach(function (chip) {
    chip.addEventListener('click', function () {
      $('symbol-input').value = chip.dataset.symbol;
      loadAnalysis(chip.dataset.symbol);
    });
  });

  function addToCompare(symbol) {
    if (!symbol) return;
    var up = symbol.toUpperCase();
    var idx = watchlist.findIndex(function (x) { return x.toUpperCase() === up; });
    if (idx >= 0) watchlist.splice(idx, 1);
    watchlist.unshift(symbol);
    watchlist = watchlist.slice(0, 6);
    saveWatchlist();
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
        '<span style="color:#6b7280">有效覆盖维度：' + c.coverage.map(function (k) { return dimNames[k]; }).join('、') +
        (c.missing.length ? '；缺失：' + c.missing.map(function (k) { return dimNames[k]; }).join('、') : '（全部覆盖）') +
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
      '<div class="card"><h3 class="card-title">业绩与市值双坐标 <small>近 8 年 · 单季结算业绩(蓝柱) / 周线总市值(橙线) · 年份从小到大</small></h3>' +
        (d.performance_mcap.length ? '<div id="chart-perf" class="chart"></div>' :
          '<div class="note">当前数据源未覆盖港美股季度业绩与历史市值序列。</div>') +
        '<div class="source-tag">来源：东方财富季报主要指标（累计值按季差减为单季）+ 历史估值日度市值按周采样 ｜ 横轴为每周最后一个交易日，业绩柱落在报告日所在周或之后首个周线点</div></div>' +

      '<div class="card"><h3 class="card-title">基本面与财报趋势 <small>近 8 年年报 · 扣非归母净利(蓝柱) / 净利率(红线) / 毛利率(绿线)</small></h3>' +
        (d.financials_8y.length ? '<div id="chart-fin" class="chart sm"></div>' + finTable(d.financials_8y) :
          '<div class="note">当前数据源未覆盖港美股多期财报。行情接口提供 ROE=' + (q.roe_pct !== null && q.roe_pct !== undefined ? num(q.roe_pct, 2) + '%' : '—') +
          '，扣非归母净利润、净利率与毛利率需接入港美股财报数据源后补充；系统不以 0 填充。</div>') +
        '<div class="source-tag">基本面覆盖：' + esc(dim.fundamental.detail) + (dim.fundamental.missing.length ? '；缺失项：' + esc(dim.fundamental.missing.join('、')) : '') + '</div></div></div>';

    html += '<div class="card"><h3 class="card-title">估值指标历史走势 <small>' +
      (q.market === 'CN' ? '近 8 年折线 · 均值与 ±1σ 水平虚线（绿=-1σ、黄=均值、红=+1σ、淡蓝虚线=当前值）' : '港美股历史估值未覆盖') +
      '</small><label class="val-select-wrap">切换指标：' +
        '<select id="val-metric-select" class="val-select">' +
          Object.keys(VAL_METRICS).map(function (k) {
            return '<option value="' + k + '"' + (k === valMetric ? ' selected' : '') + '>' + VAL_METRICS[k].name + '</option>';
          }).join('') +
        '</select></label></h3>' +
      (d.valuation_history.length ? '<div id="chart-val" class="chart"></div><div id="val-band-note" class="source-tag"></div>' :
        '<div class="note">当前数据源仅覆盖 A 股近 8 年 PE_TTM / PB_MRQ / PS_TTM 历史序列。港美股当前 PE TTM=' +
        (q.pe_ttm ? num(q.pe_ttm, 2) + '×' : '—') + '、PB=' + (q.pb ? num(q.pb, 2) + '×' : '—') +
        '，仅作横截面参考，不计算历史估值带。</div>') +
      '<div class="source-tag">' + esc(dim.valuation.detail) +
      ' ｜ 来源：东方财富历史估值（PE_TTM/PS_TTM/PB_MRQ/收盘价）+ 分红送配（每10股税前分红按除权除息日滚动12个月）' +
      ' ｜ 虚线：绿=-1σ、黄=均值、红=+1σ、淡蓝=当前值；仅作结构化参考，不构成估值结论</div></div>';

    html += balanceCard(d.balance_sheet);

    html += '<div class="disclaimer"><strong>免责声明</strong>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。</div>';

    $('analysis-body').innerHTML = html;
    drawRadar(dim, dimNames);
    drawKline(d);
  }

  function tile(k, v, s) {
    return '<div class="tile"><div class="k">' + esc(k) + '</div><div class="v">' + esc(v) + '</div><div class="s">' + esc(s) + '</div></div>';
  }

  function finTable(rows) {
    return '<table style="margin-top:10px"><thead><tr><th>报告期</th><th>营收(亿)</th><th>扣非归母净利(亿)</th><th>净利率</th><th>毛利率</th><th>ROE</th><th>营收同比</th></tr></thead><tbody>' +
      rows.slice(0, 8).map(function (r) {
        return '<tr><td>' + esc(r.report_date) + '</td><td>' + num(r.revenue === null || r.revenue === undefined ? null : r.revenue / 1e8, 1) + '</td>' +
          '<td>' + num(r.deduct_net_profit === null || r.deduct_net_profit === undefined ? null : r.deduct_net_profit / 1e8, 1) + '</td>' +
          '<td>' + num(r.net_margin_pct, 2) + '%</td><td>' + num(r.gross_margin_pct, 2) + '%</td>' +
          '<td>' + num(r.roe_pct, 2) + '%</td>' +
          '<td class="' + cls(r.revenue_yoy_pct) + '">' + pct(r.revenue_yoy_pct, 1) + '</td></tr>';
      }).join('') + '</tbody></table>';
  }

  function balanceCard(bs) {
    if (!bs || !bs.available) {
      return '<div class="card"><h3 class="card-title">资产负债表 <small>公司账户 · 最新一期 · 合并同类项</small></h3>' +
        '<div class="note">当前数据源未覆盖港美股资产负债表，本模块仅展示 A 股摘要资产负债表；不以 0 填充缺失数据。</div></div>';
    }
    var ps = bs.periods;
    var cur = ps[0];
    var curDate = cur.report_date;
    var yi = function (v) { return num(v === null || v === undefined ? null : v / 1e8, 1); };
    var row = function (name, cv, css) {
      return '<tr' + (css ? ' class="' + css + '"' : '') + '><td>' + esc(name) + '</td><td>' + yi(cv) + '</td></tr>';
    };
    var assetRows = cur.assets.items.map(function (it) { return row(it.name, it.value); }).join('');
    var liabRows = cur.liabilities.items.map(function (it) { return row(it.name, it.value); }).join('');
    var r = cur.ratios;
    var head = '<thead><tr><th>项目（亿元）</th><th>' + esc(curDate) + '</th></tr></thead>';
    return '<div class="card"><h3 class="card-title">资产负债表 <small>公司账户 · 最新一期 · A股摘要报表合并同类项 · 单位：亿元（人民币）</small></h3>' +
      '<div class="bs-cols">' +
        '<div><div class="bs-head">资产</div><table>' + head + '<tbody>' + assetRows +
          row('资产合计', cur.assets.total, 'bs-total') + '</tbody></table></div>' +
        '<div><div class="bs-head">负债与所有者权益</div><table>' + head + '<tbody>' + liabRows +
          row('负债合计', cur.liabilities.total, 'bs-total') +
          row('所有者权益合计（含少数股东权益）', cur.equity.total) +
          row('负债与权益合计', (cur.liabilities.total || 0) + (cur.equity.total || 0), 'bs-total') +
        '</tbody></table></div>' +
      '</div>' +
      '<div class="bs-tiles">' +
        tile('资产负债率', num(r.debt_asset_ratio_pct, 2) + '%', '报告期 ' + esc(curDate)) +
        tile('权益占资产比', num(r.equity_ratio_pct, 2) + '%', '报告期 ' + esc(curDate)) +
        tile('流动比率', num(r.current_ratio, 2), '报告期 ' + esc(curDate)) +
      '</div>' +
      '<h3 class="card-title" style="margin-top:16px">最新一期资产与负债柱状图 <small>资产(红) / 负债(蓝) · 分科目 · 单位：亿元</small></h3>' +
      '<div class="bs-charts">' +
        '<div><div class="bs-head">资产构成（红）</div><div id="chart-bs-assets" class="chart sm"></div></div>' +
        '<div><div class="bs-head">负债构成（蓝）</div><div id="chart-bs-liab" class="chart sm"></div></div>' +
      '</div>' +
      '<h3 class="card-title" style="margin-top:16px">资产与现金流 <small>柱状图 · 经营/投资/筹资/现金净增(红) · 近 8 期</small></h3>' +
      '<div id="chart-cash" class="chart sm"></div>' +
      '<div class="note">' + esc(bs.merge_note) + '</div>' +
      '<div class="source-tag">来源：' + esc(bs.source) + ' ｜ 资产负债表仅展示最新报告期 ' + esc(curDate) + '</div></div>';
  }

  function drawBalanceBars(bs) {
    var cur = bs.periods[0];
    var yi = function (v) { return v === null || v === undefined ? null : +(v / 1e8).toFixed(1); };
    var draw = function (id, items, color, title) {
      var c = chart(id);
      if (!c) return;
      c.setOption({
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' },
          formatter: function (ps) {
            return ps[0].axisValue + '<br>' + title + '：' + (ps[0].value === null ? '—' : num(ps[0].value, 1) + ' 亿元');
          } },
        grid: { left: 56, right: 16, top: 16, bottom: 56 },
        xAxis: { type: 'category', data: items.map(function (x) { return x.name; }),
          axisLabel: { color: MUTED, fontSize: 10, interval: 0, rotate: 24 } },
        yAxis: { type: 'value', name: '亿元', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        series: [{ name: title, type: 'bar', barMaxWidth: 42,
          data: items.map(function (x) { return yi(x.value); }),
          itemStyle: { color: color } }]
      });
    };
    draw('chart-bs-assets', cur.assets.items, CASH_RED, '资产');
    draw('chart-bs-liab', cur.liabilities.items, BAR_BLUE, '负债');
  }

  function drawCashFlow(cf) {
    var c = chart('chart-cash');
    if (!c || !cf || !cf.available) return;
    var arr = cf.periods.slice().reverse();
    var yi = function (v) { return v === null || v === undefined ? null : +(v / 1e8).toFixed(1); };
    c.setOption({
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { data: ['经营现金流净额(红)', '现金净增加额(红)', '投资现金流净额', '筹资现金流净额'], top: 0 },
      grid: { left: 56, right: 20, top: 32, bottom: 26 },
      xAxis: { type: 'category', data: arr.map(function (p) { return p.report_date; }), axisLabel: { color: MUTED, fontSize: 10 } },
      yAxis: { type: 'value', name: '亿元', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
      series: [
        { name: '经营现金流净额(红)', type: 'bar', barMaxWidth: 30,
          data: arr.map(function (p) { return yi(p.netcash_operate); }), itemStyle: { color: CASH_RED } },
        { name: '现金净增加额(红)', type: 'bar', barMaxWidth: 30,
          data: arr.map(function (p) { return yi(p.cce_add); }), itemStyle: { color: '#991b1b' } },
        { name: '投资现金流净额', type: 'bar', barMaxWidth: 30,
          data: arr.map(function (p) { return yi(p.netcash_invest); }), itemStyle: { color: '#f59e0b' } },
        { name: '筹资现金流净额', type: 'bar', barMaxWidth: 30,
          data: arr.map(function (p) { return yi(p.netcash_finance); }), itemStyle: { color: '#60a5fa' } }
      ]
    });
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
    if (d.performance_mcap && d.performance_mcap.length) drawPerf(d.performance_mcap);
    if (d.financials_8y && d.financials_8y.length) drawFin(d.financials_8y);
    if (d.valuation_history.length) {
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

  function drawPerf(rows) {
    var c = chart('chart-perf');
    if (!c) return;
    var dates = rows.map(function (r) { return r.date; });
    var yi = function (v) { return v === null || v === undefined ? null : +(v / 1e8).toFixed(1); };
    c.setOption({
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, formatter: function (ps) {
        var r = rows[ps[0].dataIndex];
        var s = r.date + (r.period_label ? '（' + r.period_label + ' 报告期 ' + r.report_date + '）' : '（周线）');
        if (r.net_profit !== null && r.net_profit !== undefined) s += '<br>单季归母净利：' + bigMoney(r.net_profit, '¥');
        if (r.revenue !== null && r.revenue !== undefined) s += '<br>单季营收：' + bigMoney(r.revenue, '¥');
        if (r.market_cap) s += '<br>总市值：' + bigMoney(r.market_cap, '¥');
        return s;
      } },
      legend: { data: ['单季归母净利(亿元)', '总市值(亿元)'], top: 0 },
      grid: { left: 56, right: 62, top: 30, bottom: 44 },
      xAxis: { type: 'category', data: dates, axisTick: { show: false },
        axisLabel: { color: MUTED, fontSize: 10, formatter: function (v, idx) {
          return (idx === 0 || v.slice(0, 4) !== dates[idx - 1].slice(0, 4)) ? v.slice(0, 4) : '';
        } } },
      yAxis: [
        { type: 'value', name: '单季净利(亿)', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        { type: 'value', name: '总市值(亿)', splitLine: { show: false }, axisLabel: { color: MUTED } }
      ],
      dataZoom: [{ type: 'inside' }, { type: 'slider', bottom: 0, height: 14 }],
      series: [
        { name: '单季归母净利(亿元)', type: 'bar', barMaxWidth: 18,
          data: rows.map(function (r) { return yi(r.net_profit); }),
          itemStyle: { color: BAR_BLUE } },
        { name: '总市值(亿元)', type: 'line', yAxisIndex: 1, smooth: true, showSymbol: false, symbolSize: 5,
          data: rows.map(function (r) { return yi(r.market_cap); }),
          lineStyle: { color: LINE_ORANGE, width: 2.2 }, itemStyle: { color: LINE_ORANGE } }
      ]
    });
  }

  function drawFin(rows) {
    var c = chart('chart-fin');
    if (!c) return;
    var arr = rows.slice(0, 8).reverse();
    c.setOption({
      tooltip: { trigger: 'axis' },
      legend: { data: ['扣非归母净利(亿)', '净利率(%)', '毛利率(%)'], top: 0 },
      grid: { left: 56, right: 48, top: 30, bottom: 26 },
      xAxis: { type: 'category', data: arr.map(function (r) { return r.report_date.slice(0, 4); }), axisLabel: { color: MUTED, fontSize: 10 } },
      yAxis: [
        { type: 'value', name: '亿元', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        { type: 'value', name: '利润率%', splitLine: { show: false }, axisLabel: { color: MUTED } }
      ],
      series: [
        { name: '扣非归母净利(亿)', type: 'bar', barMaxWidth: 36,
          data: arr.map(function (r) { return r.deduct_net_profit ? +(r.deduct_net_profit / 1e8).toFixed(1) : null; }),
          itemStyle: { color: BAR_BLUE } },
        { name: '净利率(%)', type: 'line', yAxisIndex: 1, symbolSize: 5,
          data: arr.map(function (r) { return r.net_margin_pct !== null ? +r.net_margin_pct.toFixed(2) : null; }),
          lineStyle: { color: UP, width: 2 }, itemStyle: { color: UP } },
        { name: '毛利率(%)', type: 'line', yAxisIndex: 1, symbolSize: 5,
          data: arr.map(function (r) { return r.gross_margin_pct !== null ? +r.gross_margin_pct.toFixed(2) : null; }),
          lineStyle: { color: LINE_GREEN, width: 2 }, itemStyle: { color: LINE_GREEN } }
      ]
    });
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
        ' ｜ 近 8 年 ' + hist.length + ' 个交易日' +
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
  function renderCompare() {
    var box = $('compare-content');
    if (!watchlist.length) {
      box.innerHTML = '<div class="empty">尚未添加标的。</div>';
      return;
    }
    box.innerHTML = '<div class="loading">正在计算 ' + watchlist.length + ' 只标的的对比数据…</div>';
    api('/api/compare?symbols=' + encodeURIComponent(watchlist.join(','))).then(function (j) {
      var items = j.items || [];
      var meta = '数据抓取：' + esc(j.fetched_at) + (j.errors.length ? ' ｜ 失败：' + esc(j.errors.map(function (e) { return e.symbol; }).join('、')) : '');
      $('compare-meta').textContent = '';
      var html = '<table><thead><tr><th>标的</th><th>市场</th><th>现价</th><th>涨跌幅</th><th>综合分</th><th>基本面</th><th>估值</th><th>技术面</th><th>资金面</th><th>年化波动</th><th>PE TTM</th><th>PB</th><th>操作</th></tr></thead><tbody>';
      items.forEach(function (it) {
        var q = it.quote;
        html += '<tr data-open-row="' + esc(it.symbol.code) + '" title="点击查看个股分析"><td class="clickable-symbol"><b>' + esc(q.name) + '</b><br><span style="color:#6b7280">' + esc(q.code) + '</span></td>' +
          '<td>' + esc(q.market_label) + '</td>' +
          '<td>' + esc(q.currency) + num(q.price, q.decimal) + '</td>' +
          '<td class="' + cls(q.change_pct) + '">' + pct(q.change_pct) + '</td>' +
          '<td><b>' + num(it.composite.score, 1) + '</b></td>' +
          '<td>' + num(it.score_fundamental, 1) + '</td>' +
          '<td>' + num(it.score_valuation, 1) + '</td>' +
          '<td>' + num(it.score_technical, 1) + '</td>' +
          '<td>' + num(it.score_flow, 1) + '</td>' +
          '<td>' + (it.risk && it.risk.annual_vol_pct != null ? num(it.risk.annual_vol_pct, 1) + '%' : '—') + '</td>' +
          '<td>' + (q.pe_ttm ? num(q.pe_ttm, 1) + '×' : '—') + '</td>' +
          '<td>' + (q.pb ? num(q.pb, 2) + '×' : '—') + '</td>' +
          '<td><button class="btn ghost sm" data-remove="' + esc(it.symbol.code) + '">移除</button></td></tr>';
      });
      html += '</tbody></table><div id="chart-compare" class="chart sm" style="margin-top:14px"></div>' +
        '<div class="source-tag">' + meta + ' ｜ 来源：东方财富公开行情接口</div>' +
        '<div class="disclaimer"><strong>免责声明</strong>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。</div>';
      box.innerHTML = html;
      box.querySelectorAll('[data-remove]').forEach(function (b) {
        b.addEventListener('click', function () {
          var code = b.dataset.remove;
          watchlist = watchlist.filter(function (x) { return x.toUpperCase() !== code.toUpperCase(); });
          saveWatchlist();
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
      var c = chart('chart-compare');
      if (c) {
        c.setOption({
          tooltip: { trigger: 'axis' },
          grid: { left: 50, right: 20, top: 20, bottom: 30 },
          xAxis: { type: 'category', data: items.map(function (i) { return i.symbol.name + '(' + i.symbol.code + ')'; }), axisLabel: { color: MUTED } },
          yAxis: { type: 'value', max: 100, splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
          series: [{ type: 'bar', barMaxWidth: 56, data: items.map(function (i) {
            return { value: i.composite.score, itemStyle: { color: PRIMARY } };
          }), label: { show: true, position: 'top', formatter: '{c}' } }]
        });
      }
    }).catch(function (err) {
      box.innerHTML = '<div class="empty">对比数据获取失败：' + esc(err.message) + '</div>';
    });
  }

  /* ---------- 市场估值 ---------- */
  var marketData = null;
  var marketTab = 'CN';
  var marketHistoryData = null;
  var marketHistMetric = 'pe_median';

  function renderMarketValuation() {
    var box = $('market-content');
    var top = $('market-top').value;
    box.innerHTML = '<div class="loading">正在拉取三市场各前 ' + esc(top) + ' 大市值样本的估值数据…</div>';
    api('/api/market-valuation?top=' + encodeURIComponent(top)).then(function (d) {
      marketData = d;
      drawMarketPage(d);
      api('/api/market-history?top=' + encodeURIComponent(top)).then(function (h) {
        marketHistoryData = h;
        drawMarketHistoryChart();
      }).catch(function (err) {
        var el = $('mkt-hist-note');
        if (el) el.textContent = '市场历史估值折线暂不可用：' + err.message;
      });
    }).catch(function (err) {
      box.innerHTML = '<div class="card"><div class="empty">市场估值数据获取失败：' + esc(err.message) + '</div></div>';
    });
  }

  function drawMarketPage(d) {
    var keys = ['CN', 'HK', 'US'];
    var m = d.markets;
    var html = '';
    html += '<div class="card"><h3 class="card-title">三市场整体估值对照 <small>各市场总市值前 ' + d.top + ' 只样本 · 红涨绿跌，币种按本地市场</small></h3>' +
      '<table><thead><tr><th>市场</th><th>样本数</th><th>PE 有效覆盖</th><th>PE 中位数</th><th>PE 均值(截尾)</th><th>PE 市值加权</th><th>PB 中位数</th><th>PB 市值加权</th></tr></thead><tbody>' +
      keys.map(function (k) {
        var x = m[k];
        return '<tr><td><b>' + esc(x.label) + '</b></td><td>' + x.sample_count + '</td><td>' + num(x.pe_coverage_pct, 1) + '%</td>' +
          '<td><b>' + num(x.pe_median, 2) + '×</b></td><td>' + num(x.pe_mean_trimmed, 2) + '×</td><td>' + num(x.pe_weighted, 2) + '×</td>' +
          '<td><b>' + num(x.pb_median, 2) + '×</b></td><td>' + num(x.pb_weighted, 2) + '×</td></tr>';
      }).join('') + '</tbody></table>' +
      '<div class="source-tag">来源：' + esc(d.source) + ' ｜ 抓取时点：' + esc(d.fetched_at) + ' ｜ 币种：A股 ¥、港股 HK$、美股 US$（未做汇率换算）</div></div>';

    html += '<div class="card"><h3 class="card-title">A股市场估值历史折线与营收 <small>近 8 年 · 估值折线 + 均值±1σ 虚线(绿/黄/红) + 淡蓝虚线当前值 + 市场年度营收柱状图</small></h3>' +
      '<div class="seg" id="mkt-hist-seg" style="margin-bottom:8px">' +
        [['pe_median', 'PE 中位数'], ['pe_weighted', 'PE 市值加权'], ['pb_median', 'PB 中位数'], ['ps_median', 'PS 中位数']].map(function (x) {
          return '<button data-metric="' + x[0] + '" class="' + (x[0] === marketHistMetric ? 'active' : '') + '">' + x[1] + '</button>';
        }).join('') + '</div>' +
      '<div id="chart-mkt-hist" class="chart md"><div class="loading">正在聚合 8 年市场历史估值与营收…</div></div>' +
      '<div id="mkt-hist-note" class="source-tag">来源：东方财富历史估值与年报利润表；港美股该历史序列未覆盖。</div></div>';

    html += '<div class="grid grid-2">' +
      '<div class="card"><h3 class="card-title">PE TTM 集中趋势对比 <small>中位数 / 截尾均值 / 市值加权</small></h3><div id="chart-mkt-pe" class="chart sm"></div>' +
      '<div class="source-tag">市值加权 PE = Σ市值 / Σ(市值/PE)，接近整体盈利口径；截尾均值仅含 0&lt;PE≤150 样本。</div></div>' +
      '<div class="card"><h3 class="card-title">PB 集中趋势对比 <small>中位数 / 市值加权</small></h3><div id="chart-mkt-pb" class="chart sm"></div>' +
      '<div class="source-tag">不同市场行业结构差异显著（如金融/科技权重不同），PB 横向对比需结合行业构成解读。</div></div></div>';

    html += '<div class="grid grid-2">' +
      '<div class="card"><h3 class="card-title">PE TTM 区间分布 <small>各市场样本占比 %</small></h3><div id="chart-mkt-pe-dist" class="chart sm"></div></div>' +
      '<div class="card"><h3 class="card-title">PB 区间分布 <small>各市场样本占比 %</small></h3><div id="chart-mkt-pb-dist" class="chart sm"></div></div></div>';

    html += '<div class="card"><h3 class="card-title">样本明细 <small>点击任意行切换到个股分析</small></h3>' +
      '<div style="margin-bottom:10px" class="seg" id="mkt-seg">' + keys.map(function (k) {
        return '<button data-mkt="' + k + '" class="' + (k === marketTab ? 'active' : '') + '">' + esc(m[k].label) + '</button>';
      }).join('') + '</div>' +
      '<div id="mkt-samples"></div>' +
      '<div class="note"><b>统计口径：</b>' + esc(d.methodology) + '</div>' +
      '<div class="disclaimer"><strong>免责声明</strong>：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。</div></div>';

    $('market-content').innerHTML = html;
    drawMarketCharts(d, keys);
    bindMarketEvents(d);
    drawMarketSamples(d);
  }

  function drawMarketCharts(d, keys) {
    var labels = keys.map(function (k) { return d.markets[k].label; });
    var c1 = chart('chart-mkt-pe');
    if (c1) {
      c1.setOption({
        tooltip: { trigger: 'axis' },
        legend: { data: ['PE 中位数', 'PE 均值(截尾)', 'PE 市值加权'], top: 0 },
        grid: { left: 50, right: 20, top: 32, bottom: 26 },
        xAxis: { type: 'category', data: labels, axisLabel: { color: MUTED } },
        yAxis: { type: 'value', name: '倍', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        series: [
          { name: 'PE 中位数', type: 'bar', data: keys.map(function (k) { return d.markets[k].pe_median; }), itemStyle: { color: PRIMARY } },
          { name: 'PE 均值(截尾)', type: 'bar', data: keys.map(function (k) { return d.markets[k].pe_mean_trimmed; }), itemStyle: { color: '#60a5fa' } },
          { name: 'PE 市值加权', type: 'bar', data: keys.map(function (k) { return d.markets[k].pe_weighted; }), itemStyle: { color: '#d97706' } }
        ]
      });
    }
    var c2 = chart('chart-mkt-pb');
    if (c2) {
      c2.setOption({
        tooltip: { trigger: 'axis' },
        legend: { data: ['PB 中位数', 'PB 市值加权'], top: 0 },
        grid: { left: 50, right: 20, top: 32, bottom: 26 },
        xAxis: { type: 'category', data: labels, axisLabel: { color: MUTED } },
        yAxis: { type: 'value', name: '倍', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        series: [
          { name: 'PB 中位数', type: 'bar', data: keys.map(function (k) { return d.markets[k].pb_median; }), itemStyle: { color: PRIMARY } },
          { name: 'PB 市值加权', type: 'bar', data: keys.map(function (k) { return d.markets[k].pb_weighted; }), itemStyle: { color: '#0d9488' } }
        ]
      });
    }
    var c3 = chart('chart-mkt-pe-dist');
    if (c3) {
      var peKeys = ['<15', '15-25', '25-40', '40-60', '>60', '亏损/无PE'];
      c3.setOption({
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
        legend: { data: labels, top: 0 },
        grid: { left: 44, right: 16, top: 32, bottom: 26 },
        xAxis: { type: 'category', data: peKeys, axisLabel: { color: MUTED } },
        yAxis: { type: 'value', name: '占比%', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        series: keys.map(function (k, i) {
          return { name: labels[i], type: 'bar', data: peKeys.map(function (b) { return d.markets[k].pe_buckets[b].pct; }),
            itemStyle: { color: [PRIMARY, '#d97706', '#0d9488'][i] } };
        })
      });
    }
    var c4 = chart('chart-mkt-pb-dist');
    if (c4) {
      var pbKeys = ['<1', '1-3', '3-6', '6-10', '>10', '无PB'];
      c4.setOption({
        tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
        legend: { data: labels, top: 0 },
        grid: { left: 44, right: 16, top: 32, bottom: 26 },
        xAxis: { type: 'category', data: pbKeys, axisLabel: { color: MUTED } },
        yAxis: { type: 'value', name: '占比%', splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        series: keys.map(function (k, i) {
          return { name: labels[i], type: 'bar', data: pbKeys.map(function (b) { return d.markets[k].pb_buckets[b].pct; }),
            itemStyle: { color: [PRIMARY, '#d97706', '#0d9488'][i] } };
        })
      });
    }
  }

  function bindMarketEvents(d) {
    $('mkt-seg').querySelectorAll('button').forEach(function (b) {
      b.addEventListener('click', function () {
        marketTab = b.dataset.mkt;
        $('mkt-seg').querySelectorAll('button').forEach(function (x) { x.classList.toggle('active', x === b); });
        drawMarketSamples(d);
      });
    });
    $('mkt-hist-seg').querySelectorAll('button').forEach(function (b) {
      b.addEventListener('click', function () {
        marketHistMetric = b.dataset.metric;
        $('mkt-hist-seg').querySelectorAll('button').forEach(function (x) { x.classList.toggle('active', x === b); });
        drawMarketHistoryChart();
      });
    });
  }

  function drawMarketHistoryChart() {
    var c = chart('chart-mkt-hist');
    if (!c || !marketHistoryData) return;
    var h = marketHistoryData;
    var dates = h.points.map(function (p) { return p.date; });
    var key = marketHistMetric;
    var unit = '×';
    var label = ({ pe_median: 'PE 中位数', pe_weighted: 'PE 市值加权',
      pb_median: 'PB 中位数', pb_weighted: 'PB 市值加权',
      ps_median: 'PS 中位数', ps_weighted: 'PS 市值加权' })[key] || key;
    var vals = h.points.map(function (p) { return p[key]; });
    var band = h.bands && h.bands[key];
    var current = vals.length ? vals[vals.length - 1] : null;
    // 年度营收柱状图：对齐到该年最后一个采样月份
    var revMap = {};
    (h.revenue || []).forEach(function (r) {
      for (var i = dates.length - 1; i >= 0; i--) {
        if (dates[i].slice(0, 4) === r.year) {
          revMap[dates[i]] = +(r.revenue / 1e12).toFixed(2);
          break;
        }
      }
    });
    c.setOption({
      tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
      legend: { data: [label, '市场营收(万亿元)'], top: 0 },
      grid: { left: 54, right: 66, top: 34, bottom: 30 },
      xAxis: { type: 'category', data: dates, axisLabel: { color: MUTED, fontSize: 10, formatter: function (v) { return v.slice(0, 7); } } },
      yAxis: [
        { type: 'value', name: label, scale: true, splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED } },
        { type: 'value', name: '营收(万亿)', scale: true, splitLine: { show: false }, axisLabel: { color: MUTED } }
      ],
      series: [
        { name: '市场营收(万亿元)', type: 'bar', yAxisIndex: 1, barMaxWidth: 26,
          data: dates.map(function (d) { return revMap[d] === undefined ? null : revMap[d]; }),
          itemStyle: { color: '#93c5fd' } },
        { name: label, type: 'line', yAxisIndex: 0, data: vals, showSymbol: false,
          lineStyle: { color: PRIMARY, width: 2.2 },
          markLine: { silent: true, symbol: 'none', data: bandMarkLines(band, current, unit) } }
      ]
    });
    var note = $('mkt-hist-note');
    if (note) {
      note.textContent = '来源：' + h.source + ' ｜ 抓取：' + h.fetched_at +
        ' ｜ ' + esc(bandNote(band, unit)) +
        ' ｜ 月度采样 ' + h.points.length + ' 期，年度营收 ' + (h.revenue || []).length + ' 期（右轴蓝色柱）' +
        ' ｜ ' + h.methodology;
    }
  }

  function drawMarketSamples(d) {
    var x = d.markets[marketTab];
    var cur = x.currency;
    var rows = x.samples.slice(0, 25);
    var html = '<table><thead><tr><th>代码</th><th>名称</th><th>总市值(' + esc(cur) + ')</th><th>PE TTM</th><th>PB</th><th>涨跌幅</th></tr></thead><tbody>' +
      rows.map(function (s) {
        return '<tr data-open-row="' + esc(s.code) + '" title="点击查看个股分析">' +
          '<td class="clickable-symbol">' + esc(s.code) + '</td><td class="clickable-symbol">' + esc(s.name) + '</td>' +
          '<td>' + bigMoney(s.mcap, '') + '</td><td>' + (s.pe_ttm ? num(s.pe_ttm, 2) + '×' : '—') + '</td>' +
          '<td>' + (s.pb ? num(s.pb, 2) + '×' : '—') + '</td>' +
          '<td class="' + cls(s.change_pct) + '">' + pct(s.change_pct) + '</td></tr>';
      }).join('') + '</tbody></table>' +
      '<div class="source-tag">显示 ' + esc(x.label) + ' 市值前 ' + rows.length + ' / ' + x.sample_count + ' 只（总市值单位 ' + esc(cur) + '，未做汇率换算）｜' + esc(x.fetched_at) + '</div>';
    var box = $('mkt-samples');
    box.innerHTML = html;
    box.querySelectorAll('[data-open-row]').forEach(function (tr) {
      tr.addEventListener('click', function () {
        switchTab('analysis');
        loadAnalysis(tr.dataset.openRow);
      });
    });
  }

  /* ---------- 启动 ---------- */
  api('/api/health').then(function (j) {
    $('health-text').textContent = '数据源已连接 · ' + j.time;
  }).catch(function () {
    $('health-dot').classList.add('off');
    $('health-text').textContent = '后端服务未连接';
  });
  var initialView = new URLSearchParams(window.location.search).get('view');
  if (initialView === 'compare' || initialView === 'market' || initialView === 'architecture') {
    switchTab(initialView);
    if (initialView === 'compare') renderCompare();
    if (initialView === 'market') renderMarketValuation();
  }
  loadAnalysis('600519');
  window.addEventListener('resize', function () {
    Object.keys(charts).forEach(function (k) { if (charts[k]) charts[k].resize(); });
  });
})();
