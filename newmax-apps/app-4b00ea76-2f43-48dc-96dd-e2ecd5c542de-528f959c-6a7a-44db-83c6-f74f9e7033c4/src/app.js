/* 医生运营看板 · 前端逻辑（无构建依赖，原生 DOM + SVG） */
(function () {
  'use strict';

  const sdk = window.newmaxApp || null;
  const $ = (id) => document.getElementById(id);

  const S = {
    baseUrl: null,
    token: null,
    webMode: false,
    dbInfo: null,
    configured: false,
    tab: 'eff',
    latestDay: null,
    minDay: null,
    eff: { preset: '7d', from: '', to: '', mode: '先医后药', org: 'ALL', channel: 'ALL' },
    cost: { month: '', orderType: '先医后药', threshold: '0.6', dim: 'byChannel' },
    effData: null,
    costData: null,
    effLoading: false,
    costLoading: false,
    effRefreshing: false,
    costRefreshing: false,
    effPending: false,
    effPendingRefresh: false,
    costPending: false,
    costPendingRefresh: false,
    docSort: { key: 'n', dir: -1 },
    docQuery: '',
    docView: 'all',
    webState: null,
    webBusy: false,
    webPanelOpen: false,
    webError: '',
    webMsg: '',
  };

  const MODE_LABELS = {
    ALL: '全部模式',
    '先医后药': '先医后药（人工问诊）',
    '便捷用药': '便捷用药（秒接类）',
    '组合': '组合（秒接类）',
  };
  const COST_OT_LABELS = {
    ALL: '全部订单类型',
    '先医后药': '先医后药',
    '组合商品': '组合商品',
    '便捷用药': '便捷用药',
    '新福利商城': '新福利商城',
    '选药问诊': '选药问诊',
    '商城魔方': '商城魔方',
    '未分类': '未分类',
  };
  const ORG_ORDER = ['桃子', '睿择', '一线'];
  const ORG_COLORS = { '桃子': '#0e6f69', '睿择': '#3c6e9f', '一线': '#b47a1f' };
  const DIM_LABELS = {
    byChannel: ['渠道', '渠道'],
    byProject: ['项目', '项目'],
    byHospital: ['医院', '医院'],
    byRisk: ['风险类型', '风险类型'],
  };
  const DOC_VIEW_LABELS = { all: '全部', down: '较上期下滑', lowrx: '开方率偏低', slow: '时长偏高' };

  /* ==================== 基础工具 ==================== */
  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function fmtInt(n) {
    if (n == null) return '—';
    return Math.round(Number(n)).toLocaleString('zh-CN');
  }
  function fmtPct(v) {
    if (v == null) return '—';
    return Number(v).toFixed(1) + '%';
  }
  function fmtYuan(v) {
    if (v == null) return '—';
    return '¥' + Number(v).toFixed(1);
  }
  function fmtWan(v) {
    if (v == null) return '—';
    return (Number(v) / 10000).toFixed(1) + ' 万';
  }
  function fmtDurShort(s) {
    if (s == null) return '—';
    return Number(s) >= 60 ? (Number(s) / 60).toFixed(1) + ' 分' : Math.round(Number(s)) + ' 秒';
  }
  function fmtAxis(v) {
    if (Math.abs(v) >= 1e8) return (v / 1e8).toFixed(1) + '亿';
    if (Math.abs(v) >= 1e4) return (v / 1e4).toFixed(v >= 1e5 ? 0 : 1) + '万';
    return Math.abs(v - Math.round(v)) < 0.05 ? String(Math.round(v)) : v.toFixed(1);
  }
  function fmtTime(epoch) {
    if (!epoch) return '—';
    const d = new Date(epoch * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }
  function signed(v, digits, suffix) {
    if (v == null) return '—';
    const n = Number(v);
    const dgt = digits == null ? 1 : digits;
    return (n > 0 ? '+' : '') + n.toFixed(dgt) + (suffix || '');
  }
  function fmtMonth(m) {
    const s = String(m);
    return s.slice(0, 4) + '-' + s.slice(4, 6);
  }
  function addDays(dstr, delta) {
    const parts = dstr.split('-').map(Number);
    const dt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    dt.setUTCDate(dt.getUTCDate() + delta);
    return dt.toISOString().slice(0, 10);
  }
  function niceMax(v) {
    if (!(v > 0)) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    const n = v / p;
    const m = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10;
    return m * p;
  }

  /* ==================== 服务发现与请求 ==================== */
  async function discoverService() {
    // NewMax 应用窗口：通过 sdk 读取宿主发布的 connection.json（127.0.0.1 + Bearer token）
    if (sdk && sdk.files && typeof sdk.files.readText === 'function') {
      let raw;
      try {
        raw = await sdk.files.readText('connection.json');
      } catch (err) {
        throw new Error('尚未读取到本地数据服务连接信息，请通过 NewMax 重新打开本应用');
      }
      let info = null;
      try {
        const text = typeof raw === 'string' ? raw : (raw && (raw.text || raw.content)) || JSON.stringify(raw);
        info = JSON.parse(text);
      } catch (err) {
        info = null;
      }
      if (!info || !info.baseUrl || !info.token) {
        throw new Error('本地数据服务连接信息无效，请重新打开应用');
      }
      S.baseUrl = info.baseUrl;
      S.token = info.token;
      S.webMode = false;
      return;
    }
    // 局域网 Web 模式：页面由 backend/server.py --web 同源托管，使用 HttpOnly 会话 Cookie 访问同源 /api/*
    if (location.protocol === 'http:' || location.protocol === 'https:') {
      S.baseUrl = '';
      S.token = null;
      S.webMode = true;
      return;
    }
    throw new Error('未检测到 NewMax 应用运行环境，请在 NewMax 应用窗口或局域网服务地址中打开');
  }

  async function api(path, opts) {
    opts = opts || {};
    const headers = {};
    if (S.token) headers.Authorization = 'Bearer ' + S.token;
    const init = {
      method: opts.method || 'GET',
      headers: headers,
      credentials: S.webMode ? 'same-origin' : 'omit',
    };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    let resp;
    try {
      resp = await fetch((S.webMode ? '' : S.baseUrl) + path, init);
    } catch (err) {
      throw new Error('无法连接' + (S.webMode ? '局域网数据服务' : '本地数据服务') + '（' + (err && err.message ? err.message : err) + '），请重新打开应用');
    }
    if (resp.status === 401 && !S.webMode && opts.retry !== false) {
      await discoverService();
      return api(path, Object.assign({}, opts, { retry: false }));
    }
    let data = null;
    try {
      data = await resp.json();
    } catch (err) {
      throw new Error('数据服务返回了无法解析的内容');
    }
    if (resp.status === 401 && S.webMode) {
      const e = new Error((data && data.error) || '需要输入访问口令');
      e.code = 'unauthorized';
      if (!opts.noLogin && path !== '/api/login') showLogin('登录已失效，请重新输入访问口令');
      throw e;
    }
    if (!resp.ok) {
      throw new Error((data && (data.error || data.message)) || ('请求失败（HTTP ' + resp.status + '）'));
    }
    return data;
  }

  /* ==================== 提示 / 浮层 ==================== */
  function showBanner(msg, retryLabel, retryFn, kind) {
    const el = $('banner');
    el.className = 'banner ' + (kind || 'error');
    el.hidden = false;
    el.innerHTML = '<span>' + esc(msg) + '</span>' +
      (retryFn ? '<button type="button" class="btn small" id="banner-retry">' + esc(retryLabel || '重试') + '</button>' : '');
    const rb = $('banner-retry');
    if (rb) rb.addEventListener('click', function () { hideBanner(); retryFn(); });
  }
  function hideBanner() {
    $('banner').hidden = true;
    $('banner').innerHTML = '';
  }

  function showOverlayForm(first) {
    $('cfg-form-wrap').hidden = false;
    $('cfg-fatal').hidden = true;
    $('cfg-login').hidden = true;
    $('cfg-cancel').hidden = !!first;
    $('cfg-error').textContent = '';
    $('cfg-submit').disabled = false;
    $('cfg-submit').textContent = '测试并保存';
    if (S.dbInfo) {
      $('cfg-host').value = S.dbInfo.host || '';
      $('cfg-port').value = S.dbInfo.port || 3306;
      $('cfg-user').value = S.dbInfo.user || '';
      $('cfg-db').value = S.dbInfo.database || '';
    }
    $('cfg-pass').value = '';
    $('overlay').hidden = false;
    setTimeout(function () { (S.dbInfo ? $('cfg-pass') : $('cfg-host')).focus(); }, 30);
  }
  function hideOverlay() { $('overlay').hidden = true; }
  function showFatal(title, msg) {
    $('cfg-form-wrap').hidden = true;
    $('cfg-fatal').hidden = false;
    $('cfg-login').hidden = true;
    $('cfg-cancel').hidden = true;
    $('fatal-title').textContent = title || '无法启动数据看板';
    $('fatal-desc').textContent = msg || '';
    $('overlay').hidden = false;
  }
  function showLogin(msg) {
    $('cfg-form-wrap').hidden = true;
    $('cfg-fatal').hidden = true;
    $('cfg-login').hidden = false;
    $('cfg-cancel').hidden = true;
    $('login-error').textContent = msg || '';
    $('login-submit').disabled = false;
    $('login-submit').textContent = '进入看板';
    $('overlay').hidden = false;
    setTimeout(function () { $('login-pass').focus(); }, 30);
  }
  async function submitLogin() {
    const pass = ($('login-pass').value || '').trim();
    if (!pass) { $('login-error').textContent = '请输入访问口令'; return; }
    const btn = $('login-submit');
    btn.disabled = true;
    btn.textContent = '验证中…';
    $('login-error').textContent = '';
    try {
      await api('/api/login', { method: 'POST', body: { passcode: pass }, noLogin: true });
      $('login-pass').value = '';
      hideOverlay();
      await boot();
    } catch (err) {
      $('login-error').textContent = (err && err.message) ? err.message : String(err);
    } finally {
      btn.disabled = false;
      btn.textContent = '进入看板';
    }
  }

  /* ==================== 图表（内联 SVG） ==================== */
  function barLineSvg(items, o) {
    o = o || {};
    if (!items || !items.length) return '<div class="empty">当前筛选无数据</div>';
    const W = 640, H = o.h || 210, L = 46, R = 40, T = 12, B = 24;
    const n = items.length;
    const iw = W - L - R, ih = H - T - B;
    const bars = items.map(function (it) { return it.bar == null ? 0 : Number(it.bar); });
    const lines = items.map(function (it) { return it.line == null ? null : Number(it.line); });
    const hasLine = lines.some(function (v) { return v != null; });
    const bmax = niceMax(Math.max(1, Math.max.apply(null, bars)));
    let lmin = 0, lmax = 100;
    if (hasLine) {
      const lv = lines.filter(function (v) { return v != null; });
      if (lv.length && o.lineAuto !== false) {
        lmin = Math.max(0, Math.floor(Math.min.apply(null, lv) - 4));
        lmax = Math.min(100, Math.ceil(Math.max.apply(null, lv) + 4));
        if (lmax - lmin < 8) {
          lmax = Math.min(100, lmin + 8);
          lmin = Math.max(0, lmax - 8);
        }
      }
    }
    const step = iw / n;
    const bw = Math.max(3, Math.min(30, step * (n > 40 ? 0.74 : 0.56)));
    const yBar = function (v) { return T + ih * (1 - v / bmax); };
    const yLine = function (v) { return T + ih * (1 - (v - lmin) / Math.max(1e-9, lmax - lmin)); };
    const xLine = function (i) { return L + step * (i + 0.5); };

    const lc = o.lineColor || '#b45309';
    let s = '<div class="chart-legend">';
    if (o.legendParts && o.legendParts.length) {
      s += '<span>单量（柱，按互联网医院堆叠）：</span>';
      o.legendParts.forEach(function (p) {
        s += '<span><i class="legend-swatch" style="background:' + p.color + '"></i>' + esc(p.name) + '</span>';
      });
    } else if (o.barName) {
      s += '<span><i class="legend-swatch" style="background:var(--accent)"></i>' + esc(o.barName) + '（柱）</span>';
    }
    if (hasLine && o.lineName) s += '<span><i class="legend-line" style="background:' + lc + '"></i>' + esc(o.lineName) + '（线，右轴 %）</span>';
    s += '</div>';
    s += '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + esc(o.aria || '图表') + '" preserveAspectRatio="xMidYMid meet">';

    [0, 0.5, 1].forEach(function (f) {
      const y = T + ih * (1 - f);
      s += '<line class="svg-grid" x1="' + L + '" y1="' + y.toFixed(1) + '" x2="' + (W - R) + '" y2="' + y.toFixed(1) + '"/>';
      s += '<text class="svg-axis" x="' + (L - 5) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="end">' + esc(fmtAxis(bmax * f)) + '</text>';
    });
    if (hasLine) {
      [0, 0.5, 1].forEach(function (f) {
        const y = T + ih * (1 - f);
        const v = lmin + (lmax - lmin) * f;
        s += '<text class="svg-axis" x="' + (W - R + 5) + '" y="' + (y + 3.5).toFixed(1) + '" text-anchor="start">' + Math.round(v) + '%</text>';
      });
    }

    items.forEach(function (it, i) {
      const cx = xLine(i);
      const x = (cx - bw / 2).toFixed(1);
      if (it.parts && it.parts.length) {
        let acc = 0;
        it.parts.forEach(function (p) {
          const pv = Number(p.value) || 0;
          if (pv <= 0) return;
          const y0 = yBar(acc + pv);
          const y1 = yBar(acc);
          const hh = Math.max(0.6, y1 - y0);
          s += '<rect class="svg-bar" style="fill:' + (p.color || 'var(--accent)') + ';opacity:.9" x="' + x +
            '" y="' + y0.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + hh.toFixed(1) + '">' +
            '<title>' + esc((it.label || '') + ' · ' + p.name + ' ' + fmtInt(pv) + ' 单') + '</title></rect>';
          acc += pv;
        });
      } else {
        const v = bars[i];
        const y = yBar(v);
        const h = Math.max(0, T + ih - y);
        s += '<rect class="svg-bar" x="' + x + '" y="' + y.toFixed(1) + '" width="' + bw.toFixed(1) +
          '" height="' + h.toFixed(1) + '" rx="1"><title>' + esc(it.tip || it.label || '') + '</title></rect>';
      }
    });

    if (hasLine) {
      const pts = [];
      items.forEach(function (it, i) { if (lines[i] != null) pts.push(xLine(i).toFixed(1) + ',' + yLine(lines[i]).toFixed(1)); });
      if (pts.length > 1) s += '<polyline class="svg-line" style="stroke:' + lc + '" points="' + pts.join(' ') + '"/>';
      items.forEach(function (it, i) {
        if (lines[i] != null) {
          s += '<circle class="svg-dot" style="fill:' + lc + '" cx="' + xLine(i).toFixed(1) + '" cy="' + yLine(lines[i]).toFixed(1) + '" r="' + (n > 30 ? 2 : 3) + '"><title>' + esc(it.tip || it.label || '') + '</title></circle>';
        }
      });
    }

    const every = Math.max(1, Math.ceil(n / 8));
    items.forEach(function (it, i) {
      if (i % every !== 0) return;
      s += '<text class="svg-axis" x="' + xLine(i).toFixed(1) + '" y="' + (H - 7) + '" text-anchor="middle">' + esc(it.label) + '</text>';
    });

    items.forEach(function (it, i) {
      const cx = xLine(i);
      s += '<rect class="svg-hit" x="' + (cx - step / 2).toFixed(1) + '" y="' + T + '" width="' + step.toFixed(1) + '" height="' + ih + '"><title>' + esc(it.tip || it.label || '') + '</title></rect>';
    });

    s += '</svg>';
    return s;
  }

  /* ==================== 接诊效率看板 ==================== */
  function kpiHtml(label, value, unit, sub, cls) {
    return '<div class="kpi ' + (cls || '') + '">' +
      '<div class="kpi-label">' + esc(label) + '</div>' +
      '<div class="kpi-value">' + esc(value) + (unit ? '<span class="unit">' + esc(unit) + '</span>' : '') + '</div>' +
      '<div class="kpi-sub">' + (sub ? esc(sub) : '&nbsp;') + '</div></div>';
  }

  function rangeForPreset(p) {
    const L = S.latestDay;
    if (!L) return null;
    if (p === 'latest') return { from: L, to: L };
    if (p === '7d') return { from: addDays(L, -6), to: L };
    if (p === '30d') return { from: addDays(L, -29), to: L };
    if (p === 'month') return { from: L.slice(0, 7) + '-01', to: L };
    return null;
  }

  function syncEffInputs() {
    $('eff-from').value = S.eff.from || '';
    $('eff-to').value = S.eff.to || '';
    if (S.minDay) {
      $('eff-from').min = S.minDay;
      $('eff-to').min = S.minDay;
    }
  }

  function fillEffOptions(options) {
    const modeSel = $('eff-mode');
    const modes = ['ALL'].concat(options.modes);
    if (modes.indexOf(S.eff.mode) === -1) {
      S.eff.mode = options.modes.indexOf('先医后药') !== -1 ? '先医后药' : 'ALL';
    }
    modeSel.innerHTML = modes.map(function (m) {
      return '<option value="' + esc(m) + '">' + esc(MODE_LABELS[m] || m) + '</option>';
    }).join('');
    modeSel.value = S.eff.mode;

    const orgSel = $('eff-org');
    orgSel.innerHTML = '<option value="ALL">全部互联网医院</option>' + options.orgs.map(function (o) {
      return '<option value="' + esc(o) + '">' + esc(o) + '</option>';
    }).join('');
    if (S.eff.org !== 'ALL' && options.orgs.indexOf(S.eff.org) === -1) S.eff.org = 'ALL';
    orgSel.value = S.eff.org;

    const chSel = $('eff-ch');
    const chs = options.channels.slice(0, 22);
    if (S.eff.channel !== 'ALL' && chs.indexOf(S.eff.channel) === -1) {
      if (options.channels.indexOf(S.eff.channel) !== -1) chs.unshift(S.eff.channel);
      else S.eff.channel = 'ALL';
    }
    chSel.innerHTML = '<option value="ALL">全部渠道</option>' + chs.map(function (c) {
      return '<option value="' + esc(c) + '">' + esc(c) + '</option>';
    }).join('');
    chSel.value = S.eff.channel;
  }

  async function loadEff(refresh) {
    if (S.effLoading) { S.effPending = true; if (refresh) S.effPendingRefresh = true; return; }
    if (!S.configured) { showOverlayForm(true); return; }
    S.effLoading = true;
    S.effRefreshing = !!refresh;
    syncLoadingUi();
    hideBanner();
    let again = false;
    try {
      const q = new URLSearchParams();
      if (S.latestDay && S.eff.from) q.set('from', S.eff.from);
      if (S.latestDay && S.eff.to) q.set('to', S.eff.to);
      if (S.eff.mode) q.set('mode', S.eff.mode);
      if (S.eff.org) q.set('org', S.eff.org);
      if (S.eff.channel) q.set('channel', S.eff.channel);
      if (refresh) q.set('refresh', '1');
      const d = await api('/api/efficiency?' + q.toString());
      if (!d.ok) { handleNotOk(d, 'eff', refresh); return; }
      if (!S.latestDay) {
        S.latestDay = d.meta.latestDay;
        S.minDay = (d.meta.dataMinStart || '').slice(0, 10);
        const r = rangeForPreset(S.eff.preset) || { from: S.latestDay, to: S.latestDay };
        S.eff.from = r.from;
        S.eff.to = r.to;
        syncEffInputs();
        again = true;
        return;
      }
      S.effData = d;
      fillEffOptions(d.options);
      syncEffInputs();
      renderEff();
      updateFreshChip();
      // 医生 × 成本率联动：按需静默加载成本率数据（doctorLink 供医生榜并列展示）；已加载则不重复请求
      if (!S.costData && !S.costLoading) loadCost(false, true);
    } catch (err) {
      showBanner('加载接诊效率数据失败：' + (err && err.message ? err.message : err), '重试', function () { loadEff(refresh); });
    } finally {
      S.effLoading = false;
      S.effRefreshing = false;
      syncLoadingUi();
      if (again) loadEff(false);
      else if (S.effPending) { const p = !!S.effPendingRefresh; S.effPending = false; S.effPendingRefresh = false; loadEff(p); }
    }
  }

  function renderEff() {
    const d = S.effData;
    if (!d) return;
    const f = d.filters, k = d.kpi;
    const modeTxt = MODE_LABELS[f.mode] || f.mode;
    $('eff-scope').textContent = '口径：' + modeTxt + ' · ' + (f.org === 'ALL' ? '全部互联网医院' : f.org) + ' · ' +
      (f.channel === 'ALL' ? '全部渠道' : f.channel) + ' · ' + f.from + ' ~ ' + f.to;

    const kpis = $('eff-kpis');
    if (!k.total) {
      kpis.innerHTML = '<div class="kpi-empty">当前筛选下没有问诊数据。可以放宽日期范围，或把问诊模式切换为「全部模式」。</div>';
      $('eff-daily-chart').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('eff-daily-meta').textContent = '';
      $('eff-org-table').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('eff-hour-chart').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('eff-hour-meta').textContent = '';
      $('eff-abn-table').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('eff-abn-meta').textContent = '';
      $('eff-funnel').innerHTML = '<div class="empty">当前筛选下没有问诊数据</div>';
      $('eff-funnel-meta').textContent = '';
      $('eff-actions').innerHTML = '<div class="empty">当前筛选下没有问诊数据</div>';
      $('eff-actions-meta').textContent = '';
      $('eff-quadrant').innerHTML = '<div class="empty">当前筛选下没有问诊数据</div>';
      $('eff-quad-meta').textContent = '';
      $('eff-doc-table').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('eff-doc-meta').textContent = '';
      $('eff-note').textContent = d.note || '';
      return;
    }

    // KPI
    let durVal, durUnit, durSub;
    if (k.avgDur == null) { durVal = '—'; durUnit = ''; durSub = '无完诊时间记录'; }
    else if (k.avgDur >= 60) { durVal = (k.avgDur / 60).toFixed(1); durUnit = '分'; durSub = fmtInt(k.avgDur) + ' 秒 · 完诊−开始'; }
    else { durVal = String(Math.round(k.avgDur)); durUnit = '秒'; durSub = '完诊−开始'; }
    const abnSub = '互联网医院口径（不含固生堂）';
    const kd = d.kpiDelta;
    const cLabel = cmpLabel(d); // 较上周同期 / 较上月同期
    const cmp = kd ? ' · ' + cLabel + ' ' : '';
    const totalSub = (f.from === f.to ? f.from : f.from + ' ~ ' + f.to) +
      (kd ? cmp + signed(kd.dTotalPct, 1, '%') : '');
    const durSub2 = durSub + (kd && kd.dAvgDur != null
      ? cmp + (kd.dAvgDur >= 0 ? '+' : '') + (kd.dAvgDur / 60).toFixed(1) + ' 分' : '');
    kpis.innerHTML = [
      kpiHtml('总单量', fmtInt(k.total), '单', totalSub),
      kpiHtml('医生数', fmtInt(k.docs), '人', '有接诊记录的医生' + (kd ? cmp + signed(kd.dDocs, 0) + ' 人' : '')),
      kpiHtml('平均问诊时长', durVal, durUnit, durSub2),
      kpiHtml('开方率', k.rxRate == null ? '—' : Number(k.rxRate).toFixed(1), '%', '已开方 ÷ 总单量' + (kd ? cmp + signed(kd.dRxRate, 1, 'pp') : '')),
      kpiHtml('下单率', k.orderRate == null ? '—' : Number(k.orderRate).toFixed(1), '%', '已下单 ÷ 总单量' + (kd ? cmp + signed(kd.dOrderRate, 1, 'pp') : '')),
      kpiHtml('均单额', k.avgAmt == null ? '—' : '¥' + Number(k.avgAmt).toFixed(1), '', '商品总金额 ÷ 总单量' + (kd ? cmp + signed(kd.dAvgAmt, 1, ' 元') : '')),
      kpiHtml('超时未接诊', fmtInt(k.abnormal), '单', abnSub + (kd ? cmp + signed(kd.dAbnormal, 0) : ''), k.abnormal > 0 ? 'alert' : ''),
    ].join('');

    renderFunnel(d);
    renderEffActions(d);
    renderQuadrant(d);

    // 每日趋势（单量柱按互联网医院堆叠 + 开方率线）
    const dailyOrgs = ORG_ORDER.filter(function (og) {
      return d.daily.some(function (x) { return x.byOrg && x.byOrg[og] > 0; });
    });
    const dailyItems = d.daily.map(function (x) {
      return {
        label: x.d.slice(5),
        bar: x.n,
        line: x.rxRate,
        parts: dailyOrgs.map(function (og) {
          return { name: og, value: (x.byOrg && x.byOrg[og]) || 0, color: ORG_COLORS[og] };
        }),
        tip: x.d + ' · 单量 ' + fmtInt(x.n) + '（' + dailyOrgs.map(function (og) {
          return og + ' ' + fmtInt((x.byOrg && x.byOrg[og]) || 0);
        }).join(' / ') + '） · 开方率 ' + fmtPct(x.rxRate) + ' · 下单率 ' + fmtPct(x.orderRate) + ' · 平均时长 ' + fmtDurShort(x.avgDur),
      };
    });
    $('eff-daily-chart').innerHTML = barLineSvg(dailyItems, {
      h: 220, lineName: '开方率', lineAuto: true, lineColor: '#6b4a8a',
      aria: '每日单量（按互联网医院堆叠）与开方率趋势',
      legendParts: dailyOrgs.map(function (og) { return { name: og, color: ORG_COLORS[og] }; }),
    });
    $('eff-daily-meta').textContent = '（' + d.daily.length + ' 天 · 柱按互联网医院堆叠）';

    // 互联网医院对比
    const orgRows = d.byOrg.map(function (o) {
      return '<tr>' +
        '<td>' + esc(o.org) + '</td>' +
        '<td class="num">' + fmtInt(o.docs) + '</td>' +
        '<td class="num">' + fmtInt(o.n) + '</td>' +
        '<td class="num">' + fmtDurShort(o.avgDur) + '</td>' +
        '<td class="num">' + fmtPct(o.rxRate) + '</td>' +
        '<td class="num">' + fmtPct(o.orderRate) + '</td>' +
        '<td class="num">' + fmtYuan(o.avgAmt) + '</td>' +
        '<td class="num">' + (o.abnormal ? fmtInt(o.abnormal) : '<span class="muted">0</span>') + '</td>' +
        '</tr>';
    }).join('');
    $('eff-org-table').innerHTML = '<table><thead><tr>' +
      '<th>互联网医院</th><th class="num">医生</th><th class="num">单量</th><th class="num">平均时长</th>' +
      '<th class="num">开方率</th><th class="num">下单率</th><th class="num">均单额</th><th class="num">超时未接诊</th>' +
      '</tr></thead><tbody>' + orgRows + '</tbody></table>';

    // 时段分布（单量柱按互联网医院堆叠）
    const hourOrgs = ORG_ORDER.filter(function (og) {
      return d.byHour.some(function (x) { return x.byOrg && x.byOrg[og] > 0; });
    });
    const hourItems = d.byHour.map(function (x) {
      return {
        label: String(x.h),
        bar: x.n,
        line: null,
        parts: hourOrgs.map(function (og) {
          return { name: og, value: (x.byOrg && x.byOrg[og]) || 0, color: ORG_COLORS[og] };
        }),
        tip: x.h + ':00–' + (x.h + 1) + ':00 · 单量 ' + fmtInt(x.n) + '（' + hourOrgs.map(function (og) {
          return og + ' ' + fmtInt((x.byOrg && x.byOrg[og]) || 0);
        }).join(' / ') + '）',
      };
    });
    $('eff-hour-chart').innerHTML = barLineSvg(hourItems, {
      h: 170, lineName: '', aria: '0–23 时接诊量分布（按互联网医院堆叠）',
      legendParts: hourOrgs.map(function (og) { return { name: og, color: ORG_COLORS[og] }; }),
    });
    $('eff-hour-meta').textContent = '（0–23 时 · ' + d.byHourScope + '）';

    // 超时未接诊（互联网医院口径，已排除固生堂）
    $('eff-abn-meta').textContent = '· 共 ' + fmtInt(k.abnormal) + ' 单';
    if (!d.abnormalDetail.length) {
      $('eff-abn-table').innerHTML = '<div class="empty">当前筛选下没有超时未接诊单。</div>';
    } else {
      $('eff-abn-table').innerHTML = '<table><thead><tr>' +
        '<th>互联网医院</th><th>渠道</th><th>问诊模式</th><th class="num">单数</th>' +
        '</tr></thead><tbody>' + d.abnormalDetail.map(function (a) {
          return '<tr><td>' + esc(a.org) + '</td><td>' + esc(a.channel) + '</td><td>' + esc(a.mode) +
            '</td><td class="num">' + fmtInt(a.n) + '</td></tr>';
        }).join('') + '</tbody></table>';
    }

    $('eff-note').textContent = (d.note || '') + ' 数据来源：业务库 inquiry / inquiry_rx / orders（只读实时聚合）。';
    renderDocTable();
  }

  // 阈值：由后端 /api/efficiency 的 thresholds 提供；后端 _build_eff_actions 与前端视角过滤、标记列共用同一组阈值
  // （fallback 与 server.THRESHOLDS 一致）。
  function effThresholds(d) {
    const t = (d && d.thresholds) || {};
    return {
      minDoctorN: t.minDoctorN != null ? t.minDoctorN : 10,
      lowRxPp: t.lowRxPp != null ? t.lowRxPp : 5,
      slowDurFactor: t.slowDurFactor != null ? t.slowDurFactor : 1.5,
      slipPp: t.slipPp != null ? t.slipPp : 8,
      abnormalMin: t.abnormalMin != null ? t.abnormalMin : 3,
      volumeDropPct: t.volumeDropPct != null ? t.volumeDropPct : 15,
    };
  }

  // 低开方率判定：医生单量 ≥ minDoctorN 且开方率低于当前整体开方率 lowRxPp 个百分点以上。
  // 视角过滤（docViewPred）与表格「标记」列共用同一函数，避免两处口径不一致。
  function isLowRx(r, kpi, th) {
    return kpi.rxRate != null && r.rxRate != null && r.n >= th.minDoctorN && r.rxRate <= kpi.rxRate - th.lowRxPp;
  }

  // 较同期开方率下滑判定（与后端 slip 抓手指同一阈值与样本门槛）
  function isSlipDoc(r, th) {
    return r.isNew === false && r.dRxRate != null && !r.fast && r.dRxRate <= -th.slipPp
      && r.n >= th.minDoctorN && (r.prevN || 0) >= th.minDoctorN;
  }

  // 对比基准文案：≤7 天为上周同期，>7 天为上月同期（与后端 _prev_range 一致）
  function cmpLabel(d) {
    return (d && d.compare && d.compare.kind === 'month') ? '较上月同期' : '较上周同期';
  }

  function docViewPred(view, d) {
    const k = d.kpi;
    const th = effThresholds(d);
    if (view === 'down') {
      return function (x) { return isSlipDoc(x, th); };
    }
    if (view === 'lowrx') {
      return function (x) { return isLowRx(x, k, th); };
    }
    if (view === 'slow') {
      return function (x) {
        return k.avgDur != null && x.avgDur != null && x.n >= th.minDoctorN
          && x.avgDur >= k.avgDur * th.slowDurFactor && !x.fast;
      };
    }
    return null;
  }

  function renderDocTable() {
    const d = S.effData;
    if (!d) return;
    const th = effThresholds(d);
    const q = S.docQuery.trim().toLowerCase();
    const view = S.docView || 'all';
    // 医生 × 成本率联动（来自成本率接口的 doctorLink：最新月 · 先医后药；旧缓存 available=false）
    const dl = (S.costData && S.costData.doctorLink) || null;
    const costMap = {};
    let showCost = false;
    if (dl && dl.available && dl.doctors && dl.doctors.length) {
      dl.doctors.forEach(function (x) { costMap[x.doc] = x; });
      showCost = true;
    }
    let list = d.doctors.slice();
    const pred = docViewPred(view, d);
    if (pred) list = list.filter(pred);
    if (q) {
      list = list.filter(function (x) {
        return (String(x.doc) + ' ' + String(x.org)).toLowerCase().indexOf(q) !== -1;
      });
    }
    const key = S.docSort.key, dir = S.docSort.dir;
    const sortVal = function (x) {
      if (key === 'costRate') { const c = costMap[x.doc]; return c ? c.cost : null; }
      return x[key];
    };
    list.sort(function (a, b) {
      const av = sortVal(a), bv = sortVal(b);
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      if (typeof av === 'string' || typeof bv === 'string') {
        return String(av).localeCompare(String(bv), 'zh-CN') * dir;
      }
      return (av - bv) * dir;
    });
    const hasCmp = !!d.compare;
    const cLabel = cmpLabel(d);
    $('eff-doc-meta').textContent = '（' + (MODE_LABELS[d.filters.mode] || d.filters.mode) + ' · ' + list.length + ' 人' +
      (view !== 'all' ? ' · 视角：' + (DOC_VIEW_LABELS[view] || view) : '') +
      (hasCmp ? ' · ' + cLabel + ' ' + d.compare.from + '~' + d.compare.to : ' · 当前范围无同期可比数据') +
      (showCost ? ' · 成本率列取自 ' + fmtMonth(dl.month) + ' ' + (COST_OT_LABELS[dl.orderType] || dl.orderType)
        : (dl && !dl.available ? ' · 医生成本率待刷新数据补齐' : '')) + '）';
    if (!list.length) {
      $('eff-doc-table').innerHTML = '<div class="empty">' +
        (view !== 'all' && !q ? '该视角下没有符合条件的医生（要求单量 ≥ ' + th.minDoctorN + '）。可切换「全部」或调整筛选。'
          : '没有匹配的医生，试试更换搜索词或筛选条件。') + '</div>';
      return;
    }
    const cols = [
      ['doc', '医生', false], ['org', '互联网医院', false], ['n', '单量', true],
      ['dN', hasCmp ? cLabel + '单量' : '较同期单量', true],
      ['avgDur', '平均时长', true], ['rxRate', '开方率', true], ['orderRate', '下单率', true],
    ];
    if (showCost) cols.push(['costRate', (dl.month % 100) + '月成本率', true]);
    cols.push(['avgAmt', '均单额', true], ['abnormal', '超时未接诊', true]);
    let html = '<table><thead><tr>';
    cols.forEach(function (c) {
      const ck = c[0], label = c[1], num = c[2];
      const active = S.docSort.key === ck;
      const ind = active ? (dir === 1 ? '▲' : '▼') : '';
      const ariaSort = active ? (dir === 1 ? 'ascending' : 'descending') : 'none';
      const title = ck === 'costRate'
        ? ' title="来自业务库 orders / order_item ' + esc(fmtMonth(dl.month)) + ' · ' + esc(COST_OT_LABELS[dl.orderType] || dl.orderType) + '（按医生姓名匹配）"'
        : '';
      html += '<th class="' + (num ? 'num' : '') + '" aria-sort="' + ariaSort + '"' + title + '>' +
        '<button type="button" class="sort-btn" data-sort="' + ck + '">' + esc(label) + '<span class="sort-ind">' + ind + '</span></button></th>';
    });
    html += '<th>标记</th></tr></thead><tbody>';
    list.forEach(function (r) {
      let dNCell = '<span class="muted">—</span>';
      if (r.isNew === true) dNCell = '<span class="badge ok">新</span>';
      else if (r.dN != null) dNCell = '<span class="' + (r.dN > 0 ? 'delta-pos' : (r.dN < 0 ? 'delta-neg' : 'muted')) + '">' + signed(r.dN, 0) + '</span>';
      const durCell = fmtDurShort(r.avgDur) + (r.dAvgDur != null
        ? '<span class="sub ' + (r.dAvgDur > 0 ? 'delta-neg' : 'delta-pos') + '">' + cLabel + ' ' + signed(r.dAvgDur / 60, 1, ' 分') + '</span>' : '');
      const rxCell = fmtPct(r.rxRate) + (r.dRxRate != null
        ? '<span class="sub ' + (r.dRxRate >= 0 ? 'delta-pos' : 'delta-neg') + '">' + cLabel + ' ' + signed(r.dRxRate, 1, 'pp') + '</span>' : '');
      const ordCell = fmtPct(r.orderRate) + (r.dOrderRate != null
        ? '<span class="sub ' + (r.dOrderRate >= 0 ? 'delta-pos' : 'delta-neg') + '">' + cLabel + ' ' + signed(r.dOrderRate, 1, 'pp') + '</span>' : '');
      const marks = [];
      if (r.fast) marks.push('<span class="badge warn">秒接类</span>');
      if (isSlipDoc(r, th)) marks.push('<span class="badge danger">下滑</span>');
      if (isLowRx(r, d.kpi, th)) marks.push('<span class="badge warn">低开方</span>');
      const mark = marks.length ? marks.join(' ') : '<span class="muted">—</span>';
      const cellMap = {
        doc: esc(r.doc),
        org: esc(r.org || '—'),
        n: fmtInt(r.n),
        dN: dNCell,
        avgDur: durCell,
        rxRate: rxCell,
        orderRate: ordCell,
        avgAmt: fmtYuan(r.avgAmt),
        abnormal: r.abnormal ? fmtInt(r.abnormal) : '<span class="muted">0</span>',
      };
      if (showCost) {
        const c = costMap[r.doc];
        cellMap.costRate = c
          ? '<span class="' + (c.cost >= 60 ? 'delta-neg' : '') + '">' + fmtPct(c.cost) + '</span>' +
            '<span class="sub">销售 ' + fmtWan(c.sales) + '</span>'
          : '<span class="muted">—</span>';
      }
      html += '<tr>' + cols.map(function (c) {
        return '<td class="' + (c[2] ? 'num' : '') + '">' + cellMap[c[0]] + '</td>';
      }).join('') + '<td>' + mark + '</td></tr>';
    });
    html += '</tbody></table>';
    $('eff-doc-table').innerHTML = html;
  }

  /* ---- 问诊转化漏斗 ---- */
  function renderFunnel(d) {
    const box = $('eff-funnel');
    const meta = $('eff-funnel-meta');
    const f = d.funnel;
    if (!f || !f.steps || !f.steps.length) {
      box.innerHTML = '<div class="empty">当前筛选下没有问诊数据</div>';
      meta.textContent = '';
      return;
    }
    meta.textContent = f.hasPaid
      ? '（总单量 → 已开方 → 支付成功（已下单）；已开方后订单状态含 待支付 / 已取消；环节转化率 = 本环节 ÷ 上一环节）'
      : '（总单量 → 已开方 → 已下单；支付环节与待支付/已取消需点「刷新数据」重建缓存后补齐）';
    const max = f.steps[0].value || 1;
    let html = f.steps.map(function (s, i) {
      const w = Math.max(3, Math.round(100 * s.value / max));
      const arrow = i === 0 ? '' : '<span class="funnel-arrow" aria-hidden="true">→</span>';
      const stepTxt = i === 0 ? '基准' : '环节转化 ' + fmtPct(s.stepRate);
      const dropTxt = i === 0 ? '' : ' · 流失 ' + fmtInt(s.drop || 0) + ' 单';
      return arrow +
        '<div class="funnel-step" data-key="' + esc(s.key) + '">' +
        '<div class="funnel-label">' + esc(s.label) + '</div>' +
        '<div class="funnel-value">' + fmtInt(s.value) + '<span class="unit">单</span></div>' +
        '<div class="funnel-bar"><i style="width:' + w + '%"></i></div>' +
        '<div class="funnel-sub">占总量 ' + fmtPct(s.rate) + ' · ' + stepTxt + dropTxt + '</div>' +
        '</div>';
    }).join('');
    if (f.extra) {
      const ex = f.extra;
      html += '<div class="funnel-extra">已开方后订单状态（占已开方 ' + fmtInt(f.steps[1].value) + ' 单）：支付成功 ' +
        fmtInt(ex.paid) + ' 单（' + fmtPct(ex.paidRate) + '）· 待支付 ' + fmtInt(ex.waitpay) + ' 单（' + fmtPct(ex.waitpayRate) +
        '）· 已取消 ' + fmtInt(ex.cancel) + ' 单（占已开方 ' + fmtPct(ex.cancelRate) +
        '）——已下单后仍可能取消或待支付，均未计入支付成功</div>';
    } else {
      html += '<div class="funnel-extra">已开方后订单状态（支付成功 / 待支付 / 已取消）需刷新数据重建缓存后展示；当前为旧缓存口径。</div>';
    }
    box.innerHTML = html;
  }

  /* ---- 运营抓手（通用列表渲染） ---- */
  function renderActionsList(el, actions, emptyMsg) {
    if (!actions || !actions.length) {
      el.innerHTML = '<div class="empty">' + esc(emptyMsg) + '</div>';
      return;
    }
    el.innerHTML = actions.map(function (a) {
      const lvl = a.level === 'high' ? 'danger' : (a.level === 'medium' ? 'warn' : '');
      const lvlTxt = a.level === 'high' ? '高优先' : (a.level === 'medium' ? '关注' : '提示');
      return '<article class="action-card ' + esc(a.level || '') + '">' +
        '<div class="action-head"><span class="badge ' + lvl + '">' + lvlTxt + '</span>' +
        '<strong>' + esc(a.title) + '</strong></div>' +
        '<p class="action-detail">' + esc(a.detail || '') + '</p>' +
        '<p class="action-tip"><span>建议动作</span>' + esc(a.suggestion || '') + '</p>' +
        '</article>';
    }).join('');
  }

  function renderEffActions(d) {
    const th = effThresholds(d);
    $('eff-actions-meta').textContent = d.compare
      ? '（基于当前筛选；' + cmpLabel(d) + ' ' + d.compare.from + ' ~ ' + d.compare.to + '；阈值：单量 ≥' + th.minDoctorN +
        '、开方率低于整体 ' + th.lowRxPp + 'pp、时长 ≥ 整体 ' + th.slowDurFactor + ' 倍、下滑 ≥ ' + th.slipPp + 'pp）'
      : '（基于当前筛选；当前范围无同期可比数据）';
    renderActionsList($('eff-actions'), d.actions || [],
      '当前筛选下未发现需要干预的异常项（超时未接诊 <' + th.abnormalMin + ' 单、无低开方率/长时长/较同期下滑医生）。');
  }

  /* ---- 医生四象限：平均时长 × 开方率，气泡=单量 ---- */
  function renderQuadrant(d) {
    const box = $('eff-quadrant');
    const k = d.kpi;
    const pts = (d.doctors || []).filter(function (x) {
      return x.avgDur != null && x.rxRate != null && x.n > 0 && !x.fast;
    });
    if (!pts.length || k.avgDur == null || k.rxRate == null) {
      box.innerHTML = '<div class="empty">当前筛选下没有可用于四象限的医生（已排除秒接类，需同时有平均时长与开方率）。</div>';
      $('eff-quad-meta').textContent = '';
      return;
    }
    $('eff-quad-meta').textContent = '（横轴 平均问诊时长 · 纵轴 开方率 · 气泡=单量 · 虚线=整体均值，共 ' + pts.length + ' 名医生）';
    const W = 900, H = 300, L = 46, R = 16, T = 14, B = 30;
    const iw = W - L - R, ih = H - T - B;
    const mx = k.avgDur / 60, my = k.rxRate;
    const xs = pts.map(function (p) { return p.avgDur / 60; });
    const ys = pts.map(function (p) { return p.rxRate; });
    const maxX = Math.max(mx * 2, Math.max.apply(null, xs) * 1.08, 5);
    const loY = Math.max(0, Math.min(my, Math.min.apply(null, ys)));
    const hiY = Math.min(100, Math.max(my, Math.max.apply(null, ys)));
    const minY = Math.max(0, Math.floor((loY - 4) / 5) * 5);
    const maxY = Math.min(100, Math.ceil((hiY + 4) / 5) * 5);
    const x = function (v) { return L + iw * Math.max(0, Math.min(1, v / maxX)); };
    const y = function (v) { return T + ih * (1 - (v - minY) / Math.max(1e-9, maxY - minY)); };
    const x0 = x(mx), y0 = y(my);
    const maxN = Math.max.apply(null, pts.map(function (p) { return p.n; }));
    const rad = function (n) { return 3 + Math.sqrt(n / maxN) * 9; };

    const orgs = ORG_ORDER.filter(function (og) { return pts.some(function (p) { return p.org === og; }); });
    let s = '<div class="chart-legend"><span>互联网医院：</span>' + orgs.map(function (og) {
      return '<span><i class="legend-swatch" style="background:' + ORG_COLORS[og] + '"></i>' + esc(og) + '</span>';
    }).join('') + '<span>虚线 = 整体平均时长 ' + mx.toFixed(1) + ' 分 / 开方率 ' + fmtPct(my) + '</span></div>';
    s += '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="医生四象限：平均问诊时长与开方率" preserveAspectRatio="xMidYMid meet">';
    s += '<line class="svg-grid" x1="' + L + '" y1="' + (T + ih) + '" x2="' + (W - R) + '" y2="' + (T + ih) + '"/>';
    s += '<line class="svg-grid" x1="' + L + '" y1="' + T + '" x2="' + L + '" y2="' + (T + ih) + '"/>';
    [minY, (minY + maxY) / 2, maxY].forEach(function (v) {
      s += '<text class="svg-axis" x="' + (L - 5) + '" y="' + (y(v) + 3.5).toFixed(1) + '" text-anchor="end">' + Math.round(v) + '%</text>';
    });
    [0, 0.25, 0.5, 0.75, 1].forEach(function (f) {
      const v = maxX * f;
      s += '<text class="svg-axis" x="' + x(v).toFixed(1) + '" y="' + (H - 10) + '" text-anchor="middle">' + (v >= 10 ? Math.round(v) : v.toFixed(1)) + (f === 0.5 || f === 1 ? ' 分' : '') + '</text>';
    });
    s += '<line class="quad-mean" x1="' + x0.toFixed(1) + '" y1="' + T + '" x2="' + x0.toFixed(1) + '" y2="' + (T + ih) + '"/>';
    s += '<line class="quad-mean" x1="' + L + '" y1="' + y0.toFixed(1) + '" x2="' + (W - R) + '" y2="' + y0.toFixed(1) + '"/>';
    s += '<text class="quad-label" x="' + (L + 6) + '" y="' + (T + 13) + '">快 · 高开方（标杆）</text>';
    s += '<text class="quad-label" x="' + (W - R - 6) + '" y="' + (T + 13) + '" text-anchor="end">慢 · 高开方（精细型）</text>';
    s += '<text class="quad-label" x="' + (L + 6) + '" y="' + (T + ih - 6) + '">快 · 低开方（核查话术）</text>';
    s += '<text class="quad-label alert" x="' + (W - R - 6) + '" y="' + (T + ih - 6) + '" text-anchor="end">慢 · 低开方（重点辅导）</text>';

    const sorted = pts.slice().sort(function (a, b) { return a.n - b.n; });
    sorted.forEach(function (p) {
      const cx = x(p.avgDur / 60), cy = y(p.rxRate), r = rad(p.n);
      const tip = p.doc + ' · ' + (p.org || '—') + ' · 单量 ' + fmtInt(p.n) +
        ' · 平均时长 ' + (p.avgDur / 60).toFixed(1) + ' 分 · 开方率 ' + fmtPct(p.rxRate) +
        ' · 下单率 ' + fmtPct(p.orderRate) +
        (p.dRxRate != null ? ' · 较上期开方率 ' + signed(p.dRxRate, 1, 'pp') : '');
      s += '<circle class="quad-dot" cx="' + cx.toFixed(1) + '" cy="' + cy.toFixed(1) + '" r="' + r.toFixed(1) +
        '" style="fill:' + (ORG_COLORS[p.org] || '#5b6672') + '"><title>' + esc(tip) + '</title></circle>';
    });
    const placed = [];
    function overlaps(x1, y1, x2, y2) {
      for (let i = 0; i < placed.length; i++) {
        const r = placed[i];
        if (x1 < r.x2 && x2 > r.x1 && y1 < r.y2 && y2 > r.y1) return true;
      }
      return false;
    }
    function label(list, anchorRight) {
      list.slice(0, 5).forEach(function (p) {
        const cx = x(p.avgDur / 60), cy = y(p.rxRate), r = rad(p.n);
        const w = String(p.doc).length * 11 + 6;
        const lx = anchorRight ? cx - r - 3 : cx + r + 3;
        const x1 = anchorRight ? lx - w : lx, x2 = anchorRight ? lx : lx + w;
        const y1 = cy - 8.5, y2 = cy + 8.5;
        if (x1 < 2 || x2 > W - 2 || overlaps(x1, y1, x2, y2)) return;
        placed.push({ x1: x1, y1: y1, x2: x2, y2: y2 });
        s += '<text class="quad-name" x="' + lx.toFixed(1) + '" y="' + (cy + 3).toFixed(1) +
          '" text-anchor="' + (anchorRight ? 'end' : 'start') + '">' + esc(p.doc) + '</text>';
      });
    }
    const slowLow = pts.filter(function (p) { return p.avgDur / 60 >= mx && p.rxRate <= my; })
      .sort(function (a, b) { return b.n - a.n; });
    const fastHigh = pts.filter(function (p) { return p.avgDur / 60 < mx && p.rxRate > my; })
      .sort(function (a, b) { return b.n - a.n; });
    label(slowLow, true);
    label(fastHigh, false);
    s += '</svg>';
    box.innerHTML = s;
  }

  function onDocSortClick(e) {
    const btn = e.target.closest ? e.target.closest('button[data-sort]') : null;
    if (!btn) return;
    const key = btn.getAttribute('data-sort');
    if (S.docSort.key === key) S.docSort.dir = -S.docSort.dir;
    else S.docSort = { key: key, dir: (key === 'doc' || key === 'org' || key === 'avgDur') ? 1 : -1 };
    renderDocTable();
  }

  /* ==================== 成本率看板 ==================== */
  function fillCostOptions(d) {
    const months = d.options.months || d.meta.months || [];
    if (!S.cost.month || months.indexOf(Number(S.cost.month)) === -1) {
      S.cost.month = String(d.meta.latestMonth);
    }
    $('cost-month').innerHTML = months.map(function (m) {
      return '<option value="' + m + '">' + fmtMonth(m) + '</option>';
    }).join('');
    $('cost-month').value = S.cost.month;

    const ots = ['ALL'].concat(d.options.orderTypes || []);
    if (ots.indexOf(S.cost.orderType) === -1) {
      S.cost.orderType = (d.options.orderTypes || []).indexOf('先医后药') !== -1 ? '先医后药' : 'ALL';
    }
    $('cost-ot').innerHTML = ots.map(function (o) {
      return '<option value="' + esc(o) + '">' + esc(COST_OT_LABELS[o] || o) + '</option>';
    }).join('');
    $('cost-ot').value = S.cost.orderType;
    $('cost-thr').value = S.cost.threshold;
  }

  async function loadCost(refresh, silent) {
    if (S.costLoading) { S.costPending = true; if (refresh) S.costPendingRefresh = true; return; }
    if (!S.configured) { showOverlayForm(true); return; }
    S.costLoading = true;
    S.costRefreshing = !!refresh;
    syncLoadingUi();
    if (!silent) hideBanner();
    try {
      const q = new URLSearchParams();
      if (S.cost.month) q.set('month', S.cost.month);
      if (S.cost.orderType) q.set('orderType', S.cost.orderType);
      if (S.cost.threshold) q.set('threshold', S.cost.threshold);
      if (refresh) q.set('refresh', '1');
      const d = await api('/api/cost?' + q.toString());
      if (!d.ok) { if (!silent) handleNotOk(d, 'cost', refresh); return; }
      if (!S.cost.month) S.cost.month = String(d.meta.latestMonth);
      S.costData = d;
      fillCostOptions(d);
      renderCost();
      updateFreshChip();
      if (S.effData) renderDocTable(); // 成本率数据到位后刷新医生榜（医生 × 成本率联动列）
    } catch (err) {
      if (!silent) showBanner('加载成本率数据失败：' + (err && err.message ? err.message : err), '重试', function () { loadCost(refresh); });
    } finally {
      S.costLoading = false;
      S.costRefreshing = false;
      syncLoadingUi();
      if (S.costPending) { const p = !!S.costPendingRefresh; S.costPending = false; S.costPendingRefresh = false; loadCost(p); }
    }
  }

  function renderCost() {
    const d = S.costData;
    if (!d) return;
    const k = d.kpi, f = d.filters;
    const otTxt = COST_OT_LABELS[f.orderType] || f.orderType;
    const thrTxt = Number(f.threshold).toFixed(0);
    $('cost-scope').textContent = '口径：' + otTxt + ' · ' + fmtMonth(f.month) + ' · 成本率 = Σ采购额 ÷ Σ商品总金额（金额加权）· 高成本阈值 ≥ ' + thrTxt + '%';

    const kpis = $('cost-kpis');
    if (!k.n || !k.sales) {
      kpis.innerHTML = '<div class="kpi-empty">当前月份「' + esc(otTxt) + '」没有动销数据。可以切换订单类型或月份。</div>';
      $('cost-trend-chart').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('cost-daily-chart').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('cost-trend-meta').textContent = '';
      $('cost-daily-meta').textContent = '';
      $('cost-ot-table').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('cost-dim-table').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('cost-high-table').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('cost-high-count').textContent = '';
      $('cost-high-title').textContent = '';
      $('cost-anomaly-table').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('cost-anomaly-meta').textContent = '';
      $('cost-actions').innerHTML = '<div class="empty">当前筛选下没有动销数据</div>';
      $('cost-actions-meta').textContent = '';
      $('cost-contrib').innerHTML = '';
      $('cost-note').textContent = d.note || '';
      return;
    }

    kpis.innerHTML = [
      kpiHtml('销售额', (k.sales / 10000).toFixed(1), '万', fmtInt(k.n) + ' 行明细'),
      kpiHtml('加权成本率', k.cost == null ? '—' : Number(k.cost).toFixed(1), '%', 'Σ采购额 ÷ Σ商品总金额',
        k.cost != null && k.cost >= 60 ? 'warn' : ''),
      kpiHtml('采购额', (k.purchase / 10000).toFixed(1), '万', '商品明细采购额合计'),
      kpiHtml('销量', fmtInt(k.qty), '件', '商品明细数量合计'),
      kpiHtml('品规数', fmtInt(k.products), '个', '高成本 ' + fmtInt(k.highCount) + ' 个（≥' + thrTxt + '%）'),
      kpiHtml('高成本销售额占比', k.highSalesShare == null ? '—' : Number(k.highSalesShare).toFixed(1), '%',
        '≥' + thrTxt + '% 品规销售额 ' + fmtWan(k.highSales)),
      kpiHtml('>100% 异常行', fmtInt(k.gt1n), '行', '涉及 ' + fmtInt(k.anomalyProducts) + ' 个品规 · ' + fmtWan(k.gt1sales),
        k.gt1n > 0 ? 'alert' : ''),
    ].join('');
    renderCostActions(d);

    // 月度趋势
    const trendItems = d.trend.map(function (t) {
      return {
        label: Number(String(t.month).slice(4)) + '月',
        bar: t.sales,
        line: t.cost,
        tip: fmtMonth(t.month) + ' · 销售额 ' + fmtWan(t.sales) + ' · 加权成本率 ' + fmtPct(t.cost) + '（' + fmtInt(t.n) + ' 行）',
      };
    });
    $('cost-trend-chart').innerHTML = barLineSvg(trendItems, {
      h: 200, barName: '销售额', lineName: '加权成本率', lineAuto: true, aria: '月度销售额与加权成本率趋势',
    });
    $('cost-trend-meta').textContent = '（' + fmtMonth(d.trend[0].month) + ' ~ ' + fmtMonth(d.trend[d.trend.length - 1].month) + ' · ' + otTxt + '）';

    // 当月每日
    const dailyItems = d.daily.map(function (x) {
      return {
        label: x.d.slice(5),
        bar: x.sales,
        line: x.cost,
        tip: x.d + ' · 销售额 ' + fmtWan(x.sales) + ' · 加权成本率 ' + fmtPct(x.cost) + '（' + fmtInt(x.n) + ' 行）',
      };
    });
    $('cost-daily-chart').innerHTML = barLineSvg(dailyItems, {
      h: 200, barName: '销售额', lineName: '加权成本率', lineAuto: true, aria: '当月每日销售额与加权成本率',
    });
    const lastDay = d.daily.length ? d.daily[d.daily.length - 1].d.slice(5) : '';
    $('cost-daily-meta').textContent = '（' + fmtMonth(f.month) + (lastDay ? ' · 截至 ' + lastDay : '') + '）';

    // 订单类型对比
    $('cost-ot-table').innerHTML = '<table><thead><tr>' +
      '<th>订单类型</th><th class="num">销售额</th><th class="num">加权成本率</th><th class="num">行数</th><th class="num">&gt;100% 行</th>' +
      '</tr></thead><tbody>' + d.orderTypes.map(function (o) {
        const cls = (o.orderType === f.orderType ? 'highlight ' : '') + 'clickable';
        const mark = o.orderType === '先医后药' ? ' <span class="badge">关注</span>' : '';
        return '<tr class="' + cls + '" data-ot="' + esc(o.orderType) + '" title="点击按此订单类型查看">' +
          '<td>' + esc(COST_OT_LABELS[o.orderType] || o.orderType) + mark + '</td>' +
          '<td class="num">' + fmtWan(o.sales) + '</td>' +
          '<td class="num">' + fmtPct(o.cost) + '</td>' +
          '<td class="num">' + fmtInt(o.n) + '</td>' +
          '<td class="num">' + (o.gt1n ? fmtInt(o.gt1n) : '<span class="muted">0</span>') + '</td>' +
          '</tr>';
      }).join('') + '</tbody></table>';

    renderDimTable();

    // 高成本品规榜
    $('cost-high-title').textContent = '（加权成本率 ≥ ' + thrTxt + '% · ' + otTxt + ' · ' + fmtMonth(f.month) + '）';
    $('cost-high-count').textContent = '共 ' + fmtInt(d.highTotal) + ' 个品规' +
      (d.highTotal > d.highProducts.length ? '，按销售额展示前 ' + d.highProducts.length + ' 个' : '');
    if (!d.highProducts.length) {
      $('cost-high-table').innerHTML = '<div class="empty">没有加权成本率达到 ' + thrTxt + '% 的品规。可降低阈值再查看。</div>';
    } else {
      $('cost-high-table').innerHTML = '<table><thead><tr>' +
        '<th>品规</th><th>风险</th><th class="num">销售额</th><th class="num">销量</th><th class="num">加权成本率</th><th class="num">&gt;100% 行</th>' +
        '</tr></thead><tbody>' + d.highProducts.map(function (p) {
          const riskCls = p.risk && p.risk !== '非风险品' && p.risk !== '未知' ? 'badge warn' : 'badge';
          const costTxt = '<span' + (p.cost >= 80 ? ' style="color:var(--danger);font-weight:600"' : '') + '>' + fmtPct(p.cost) + '</span>';
          return '<tr>' +
            '<td class="name" title="' + esc(p.name + (p.spec ? ' · ' + p.spec : '')) + '">' + esc(p.name) +
            (p.spec ? '<span class="sub">' + esc(p.spec) + '</span>' : '') + '</td>' +
            '<td><span class="' + riskCls + '">' + esc(p.risk || '未知') + '</span></td>' +
            '<td class="num">' + fmtWan(p.sales) + '</td>' +
            '<td class="num">' + fmtInt(p.qty) + '</td>' +
            '<td class="num">' + costTxt + '</td>' +
            '<td class="num">' + (p.gt1n ? fmtInt(p.gt1n) : '<span class="muted">0</span>') + '</td>' +
            '</tr>';
        }).join('') + '</tbody></table>';
    }

    // >100% 异常品规
    $('cost-anomaly-meta').textContent = '（共 ' + fmtInt(d.anomalyTotal) + ' 个品规' +
      (d.anomalyTotal > d.anomalies.length ? '，按影响展示前 ' + d.anomalies.length + ' 个' : '') + '）';
    if (!d.anomalies.length) {
      $('cost-anomaly-table').innerHTML = '<div class="empty">当月没有行级成本率 &gt;100% 的品规。</div>';
    } else {
      $('cost-anomaly-table').innerHTML = '<table><thead><tr>' +
        '<th>品规</th><th class="num">加权成本率</th><th class="num">&gt;100% 行</th><th class="num">&gt;100% 行销售额</th>' +
        '</tr></thead><tbody>' + d.anomalies.map(function (p) {
          return '<tr>' +
            '<td class="name" title="' + esc(p.name + (p.spec ? ' · ' + p.spec : '')) + '">' + esc(p.name) +
            (p.spec ? '<span class="sub">' + esc(p.spec) + '</span>' : '') + '</td>' +
            '<td class="num">' + fmtPct(p.cost) + '</td>' +
            '<td class="num">' + fmtInt(p.gt1n) + '</td>' +
            '<td class="num">' + fmtYuan(p.gt1sales) + '</td>' +
            '</tr>';
        }).join('') + '</tbody></table>';
    }

    $('cost-note').textContent = (d.note || '') + ' 数据来源：业务库 orders / order_item / inquiry（只读实时聚合，最近 6 个自然月）。';
  }

  function renderCostActions(d) {
    $('cost-actions-meta').textContent = '（' + (COST_OT_LABELS[d.filters.orderType] || d.filters.orderType) + ' · ' +
      fmtMonth(d.filters.month) + ' · 阈值 ≥' + Number(d.filters.threshold).toFixed(0) + '%）';
    renderActionsList($('cost-actions'), d.actions || [], '当前筛选下没有需要干预的成本率项。');
  }

  function renderDimTable() {
    const d = S.costData;
    if (!d || !d.kpi || !d.kpi.n) return;
    const key = S.cost.dim;
    const rows = d[key] || [];
    const label = (DIM_LABELS[key] || ['维度'])[0];
    if (!rows.length) {
      $('cost-dim-table').innerHTML = '<div class="empty">当前筛选无数据</div>';
      $('cost-contrib').innerHTML = '';
      return;
    }
    renderContrib(rows, label, d.kpi.cost);
    $('cost-dim-table').innerHTML = '<table><thead><tr>' +
      '<th>' + esc(label) + '</th><th class="num">销售额</th><th class="num">加权成本率</th>' +
      '<th class="num" title="组销售额占比 ×（组成本率 − 整体成本率），正值拉高整体、负值拉低">贡献度(pp)</th>' +
      '<th class="num">行数</th><th class="num">&gt;100% 行</th>' +
      '</tr></thead><tbody>' + rows.map(function (r) {
        const c = r.contrib;
        const cTxt = c == null ? '<span class="muted">—</span>'
          : '<span class="' + (c > 0 ? 'delta-neg' : (c < 0 ? 'delta-pos' : 'muted')) + '">' + signed(c, 2) + '</span>';
        return '<tr>' +
          '<td class="name" title="' + esc(r.name) + '">' + esc(r.name) + '</td>' +
          '<td class="num">' + fmtWan(r.sales) + '</td>' +
          '<td class="num">' + fmtPct(r.cost) + '</td>' +
          '<td class="num">' + cTxt + '</td>' +
          '<td class="num">' + fmtInt(r.n) + '</td>' +
          '<td class="num">' + (r.gt1n ? fmtInt(r.gt1n) : '<span class="muted">0</span>') + '</td>' +
          '</tr>';
      }).join('') + '</tbody></table>';
  }

  function renderContrib(rows, label, kpiCost) {
    const box = $('cost-contrib');
    if (!rows || !rows.length) { box.innerHTML = ''; return; }
    const items = rows.filter(function (r) { return r.contrib != null && Math.abs(r.contrib) >= 0.005; })
      .sort(function (a, b) { return Math.abs(b.contrib) - Math.abs(a.contrib); }).slice(0, 8);
    if (!items.length) {
      box.innerHTML = '<div class="muted contrib-empty">该维度各组对整体成本率的贡献接近 0。</div>';
      return;
    }
    const maxAbs = Math.max.apply(null, items.map(function (r) { return Math.abs(r.contrib); })) || 1;
    let html = '<div class="contrib-title">按「' + esc(label) + '」看对整体成本率（' + fmtPct(kpiCost) +
      '）的贡献：正值拉高、负值拉低（pp = 销售额占比 ×（组成本率 − 整体成本率））</div>';
    html += items.map(function (r) {
      const w = Math.max(4, Math.round(100 * Math.abs(r.contrib) / maxAbs));
      const pos = r.contrib > 0;
      return '<div class="contrib-row">' +
        '<span class="contrib-name" title="' + esc(r.name) + '">' + esc(r.name) + '</span>' +
        '<div class="contrib-track"><i class="' + (pos ? 'pos' : 'neg') + '" style="width:' + w + '%"></i></div>' +
        '<span class="contrib-val ' + (pos ? 'delta-neg' : 'delta-pos') + '">' + signed(r.contrib, 2) + ' pp</span>' +
        '<span class="contrib-meta">成本率 ' + fmtPct(r.cost) + ' · 销售额 ' + fmtWan(r.sales) + '</span>' +
        '</div>';
    }).join('');
    box.innerHTML = html;
  }

  function handleNotOk(d, which, refresh) {
    if (d.code === 'unconfigured') {
      S.configured = false;
      showOverlayForm(true);
      return;
    }
    showBanner(d.error || '请求失败', '重试', function () {
      if (which === 'eff') loadEff(refresh); else loadCost(refresh);
    });
  }

  /* ==================== 日报文本（复制到飞书群） ==================== */
  function buildEffReport() {
    const d = S.effData;
    if (!d) return '';
    const f = d.filters, k = d.kpi;
    if (!k.total) return '【接诊效率日报】' + f.from + ' ~ ' + f.to + '\n当前筛选下没有问诊数据。';
    const lines = [];
    lines.push('【接诊效率日报】' + f.from + ' ~ ' + f.to);
    lines.push('口径：' + (MODE_LABELS[f.mode] || f.mode) + ' · ' + (f.org === 'ALL' ? '全部互联网医院' : f.org) +
      ' · ' + (f.channel === 'ALL' ? '全部渠道' : f.channel));
    let kLine = '总单量 ' + fmtInt(k.total) + ' 单';
    if (d.kpiDelta) kLine += '（' + cmpLabel(d) + ' ' + signed(d.kpiDelta.dTotalPct, 1, '%') + '）';
    kLine += '；医生 ' + fmtInt(k.docs) + ' 人；平均问诊时长 ' + fmtDurShort(k.avgDur) +
      '；开方率 ' + fmtPct(k.rxRate) + '；下单率 ' + fmtPct(k.orderRate) +
      '；均单额 ' + fmtYuan(k.avgAmt) + '；超时未接诊 ' + fmtInt(k.abnormal) + ' 单';
    lines.push(kLine);
    if (d.funnel && d.funnel.steps && d.funnel.steps.length) {
      lines.push('漏斗：' + d.funnel.steps.map(function (s, i) {
        return s.label + ' ' + fmtInt(s.value) + (i ? '（环节转化 ' + fmtPct(s.stepRate) + '）' : '');
      }).join(' → ') + (d.funnel.hasPaid ? '' : '（支付环节待刷新数据补齐）'));
      if (d.funnel.extra) {
        const ex = d.funnel.extra;
        lines.push('订单状态（占已开方）：支付成功 ' + fmtPct(ex.paidRate) + ' · 待支付 ' + fmtPct(ex.waitpayRate) +
          ' · 已取消 ' + fmtPct(ex.cancelRate) + '（' + fmtInt(ex.cancel) + ' 单）');
      }
    }
    if (d.byOrg && d.byOrg.length) {
      lines.push('互联网医院：' + d.byOrg.map(function (o) {
        return o.org + ' ' + fmtInt(o.n) + ' 单（开方率 ' + fmtPct(o.rxRate) + '，超时 ' + fmtInt(o.abnormal) + '）';
      }).join('；'));
    }
    if (d.compare) {
      lines.push(cmpLabel(d) + '（' + d.compare.from + ' ~ ' + d.compare.to + '）：总单量 ' + fmtInt(d.compare.kpi.total) +
        '、开方率 ' + fmtPct(d.compare.kpi.rxRate) + '、平均时长 ' + fmtDurShort(d.compare.kpi.avgDur));
    }
    if (d.actions && d.actions.length) {
      lines.push('抓手（' + d.actions.length + ' 项）：');
      d.actions.forEach(function (a, i) {
        lines.push((i + 1) + '. ' + a.title + '：' + a.detail + ' → ' + a.suggestion);
      });
    }
    return lines.join('\n');
  }

  function buildCostReport() {
    const d = S.costData;
    if (!d) return '';
    const f = d.filters, k = d.kpi;
    const otTxt = COST_OT_LABELS[f.orderType] || f.orderType;
    if (!k.n || !k.sales) return '【先医后药成本率播报】' + fmtMonth(f.month) + ' · ' + otTxt + '\n当前筛选下没有动销数据。';
    const lines = [];
    lines.push('【先医后药成本率播报】' + fmtMonth(f.month) + ' · ' + otTxt);
    lines.push('销售额 ' + fmtWan(k.sales) + '；加权成本率 ' + fmtPct(k.cost) + '；采购额 ' + fmtWan(k.purchase) +
      '；品规 ' + fmtInt(k.products) + ' 个；高成本品规（≥' + Number(f.threshold).toFixed(0) + '%）' + fmtInt(k.highCount) +
      ' 个（销售额占比 ' + fmtPct(k.highSalesShare) + '）；>100% 异常 ' + fmtInt(k.gt1n) + ' 行');
    if (d.trend && d.trend.length) {
      lines.push('月度趋势：' + d.trend.map(function (t) { return fmtMonth(t.month) + ' ' + fmtPct(t.cost); }).join(' → '));
    }
    const chs = (d.byChannel || []).filter(function (r) { return r.contrib != null; });
    const pos = chs.filter(function (r) { return r.contrib > 0; }).sort(function (a, b) { return b.contrib - a.contrib; }).slice(0, 3);
    const neg = chs.filter(function (r) { return r.contrib < 0; }).sort(function (a, b) { return a.contrib - b.contrib; }).slice(0, 1);
    if (pos.length) {
      lines.push('渠道贡献：拉高 ' + pos.map(function (r) { return r.name + ' ' + signed(r.contrib, 2) + 'pp'; }).join('、') +
        (neg.length ? '；拉低 ' + neg.map(function (r) { return r.name + ' ' + signed(r.contrib, 2) + 'pp'; }).join('、') : ''));
    }
    if (d.actions && d.actions.length) {
      lines.push('抓手（' + d.actions.length + ' 项）：');
      d.actions.forEach(function (a, i) {
        lines.push((i + 1) + '. ' + a.title + '：' + a.detail + ' → ' + a.suggestion);
      });
    }
    return lines.join('\n');
  }

  function showReport(text, title) {
    $('report-title').textContent = title || '日报文本';
    $('report-text').value = text;
    $('report-status').textContent = '';
    $('report-panel').hidden = false;
    const fallback = function () { $('report-status').textContent = '请点击「复制全文」或手动全选复制'; };
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () {
          $('report-status').textContent = '已复制到剪贴板';
        }, fallback);
      } else fallback();
    } catch (err) { fallback(); }
  }

  function copyReportText() {
    const ta = $('report-text');
    const text = ta.value;
    if (!text) return;
    const done = function () { $('report-status').textContent = '已复制到剪贴板'; };
    const fail = function () {
      try {
        ta.focus(); ta.select();
        if (document.execCommand('copy')) done();
        else $('report-status').textContent = '复制失败，请手动全选复制';
      } catch (e) { $('report-status').textContent = '复制失败，请手动全选复制'; }
    };
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, fail);
      } else fail();
    } catch (e) { fail(); }
  }

  function onCopyDaily() {
    if (S.tab === 'eff') {
      if (!S.effData) { showBanner('接诊效率数据尚未加载完成，稍后再试。', null, null, 'warn'); return; }
      showReport(buildEffReport(), '接诊效率日报');
    } else {
      if (!S.costData) { showBanner('成本率数据尚未加载完成，稍后再试。', null, null, 'warn'); return; }
      showReport(buildCostReport(), '先医后药成本率播报');
    }
  }

  /* ==================== 局域网访问开关（仅 NewMax 窗口内可用） ==================== */
  function webNoticeText() {
    const st = S.webState || {};
    const url = st.lanUrl || st.localUrl || '';
    return [
      '各位，医生运营看板可以直接在浏览器里看了：',
      '地址：' + url + '（需在同一局域网内，电脑或手机浏览器均可）',
      '口令：' + (st.passcode || '（见看板内「局域网访问」面板）'),
      '',
      '输入说明：口令不区分大小写，中间的短横线可以省略；首次进入输入一次，之后 12 小时内免重复输入。',
      '',
      '看板包含：',
      '1）接诊效率：总单量、开方率、下单率、平均问诊时长、超时未接诊，可按日期 / 问诊模式 / 互联网医院 / 渠道筛选；含问诊转化漏斗、医生四象限、医生榜、运营抓手，并可一键复制日报。',
      '2）先医后药成本率：月度与每日成本率、渠道 / 项目 / 医院 / 风险类型贡献度、高成本品规与 >100% 异常品规。',
      '',
      '说明：数据为只读，来自业务库实时聚合；看板服务跑在我这台电脑上，我这边关机或休眠时可能暂时打不开，稍后重试即可。仅限内部使用，请不要把地址和口令转发到外部。有问题随时找我。',
    ].join('\n');
  }

  function copyPlain(text, doneText) {
    function done() {
      S.webMsg = doneText;
      renderWebPanel();
      setTimeout(function () {
        if (S.webMsg === doneText) { S.webMsg = ''; renderWebPanel(); }
      }, 2200);
    }
    function fail() { S.webMsg = '复制失败，请手动选择复制'; renderWebPanel(); }
    function fallback() {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        const yes = document.execCommand('copy');
        document.body.removeChild(ta);
        if (yes) done(); else fail();
      } catch (e) { fail(); }
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, fallback);
      } else fallback();
    } catch (e) { fallback(); }
  }

  function renderWebPanel() {
    if (S.webMode) return;
    const btn = $('btn-web');
    const st = S.webState;
    const running = !!(st && st.running);
    btn.disabled = !!S.webBusy;
    btn.setAttribute('aria-checked', running ? 'true' : 'false');
    btn.setAttribute('aria-label', running ? '局域网访问：已开启' : '局域网访问：已关闭');
    $('btn-web-label').textContent = S.webBusy
      ? (running ? '停止中…' : '启动中…')
      : (running ? '局域网：开' : '局域网：关');
    // 服务运行中且面板收起时，顶栏保留「地址/口令」快捷入口，避免收起后无法再次查看
    $('btn-web-info').hidden = !(running && !S.webPanelOpen);
    const panel = $('web-panel');
    panel.hidden = !S.webPanelOpen;
    if (!S.webPanelOpen) return;
    const stateEl = $('web-state');
    stateEl.textContent = S.webBusy ? (running ? '正在停止…' : '正在启动…') : (running ? '运行中' : '未开启');
    stateEl.className = 'web-state' + (running ? ' on' : '');
    const msg = S.webMsg ? '<span class="web-msg" role="status">' + esc(S.webMsg) + '</span>' : '';
    const err = S.webError ? '<div class="web-error" role="alert">' + esc(S.webError) + '</div>' : '';
    const body = $('web-body');
    if (!running) {
      body.innerHTML = err +
        '<p class="muted web-tip">开启后，同一局域网内的电脑或手机可用浏览器访问本看板（需输入访问口令）。服务运行在这台电脑上，电脑休眠、关机或退出 NewMax 后不可用；仅限可信局域网（HTTP 明文）。</p>' + msg;
      return;
    }
    const pass = st.passcode || '';
    body.innerHTML = err +
      '<dl class="web-facts">' +
        '<div class="web-fact"><dt>局域网地址（发给同事）</dt><dd>' +
          (st.lanUrl
            ? '<code id="web-lan-url">' + esc(st.lanUrl) + '</code> <button type="button" class="btn small" data-web-copy="url">复制地址</button>'
            : '<span class="muted">未检测到局域网 IP，请确认这台电脑已连接局域网</span>') +
        '</dd></div>' +
        '<div class="web-fact"><dt>访问口令</dt><dd><code id="web-passcode">' + esc(pass || '—') + '</code>' +
          (pass ? ' <button type="button" class="btn small" data-web-copy="passcode">复制口令</button>' : '') +
          ' <span class="muted">不区分大小写，横线可省略</span></dd></div>' +
        '<div class="web-fact"><dt>本机访问（这台电脑）</dt><dd><code>' + esc(st.localUrl || '') + '</code> ' +
          '<button type="button" class="btn small" data-web-copy="local">复制本机地址</button></dd></div>' +
      '</dl>' +
      '<div class="web-foot">' +
        '<button type="button" class="btn small primary" data-web-copy="notice">复制群通知话术</button>' +
        '<span class="muted">关闭开关或退出 NewMax 后，同事将无法访问；换 Wi-Fi 或网络后局域网地址可能变化。</span>' + msg +
      '</div>';
  }

  async function refreshWebStatus() {
    if (S.webMode) return;
    try {
      const d = await api('/api/web/status');
      S.webState = d.data || null;
    } catch (err) {
      $('btn-web').hidden = true; // 本地服务不支持开关：保持隐藏
      return;
    }
    renderWebPanel();
  }

  async function toggleWeb() {
    if (S.webBusy || S.webMode) return;
    const wantStart = !(S.webState && S.webState.running);
    S.webBusy = true;
    S.webPanelOpen = true;
    S.webError = '';
    S.webMsg = '';
    renderWebPanel();
    try {
      const d = await api(wantStart ? '/api/web/start' : '/api/web/stop', { method: 'POST', body: {} });
      S.webState = d.data || null;
    } catch (err) {
      S.webError = '操作失败：' + ((err && err.message) ? err.message : String(err));
      try {
        const d2 = await api('/api/web/status');
        S.webState = d2.data || null;
      } catch (e2) { /* 保留原状态 */ }
    } finally {
      S.webBusy = false;
      renderWebPanel();
    }
  }

  /* ==================== 状态同步 ==================== */
  function updateFreshChip() {
    const parts = [];
    if (S.webMode) parts.push('<span class="chip">局域网访问</span>');
    if (S.effData && S.effData.meta) {
      const m = S.effData.meta;
      parts.push('<span class="chip accent" title="最新问诊记录：' + esc(m.dataMaxStart || '') + '；最后更新 ' + esc(m.dataMaxCreated || '') + '">问诊数据更新至 ' +
        esc((m.dataMaxStart || '').slice(5, 16)) + '</span>');
    } else {
      parts.push('<span class="chip">问诊数据：待加载</span>');
    }
    if (S.costData && S.costData.meta) {
      const mt = S.costData.meta;
      parts.push('<span class="chip" title="业务库最新支付订单时间：' + esc(mt.latestMaxTime || '') + '">动销数据更新至 ' +
        esc((mt.latestMaxTime || '').slice(5, 16)) + '</span>');
    } else {
      parts.push('<span class="chip warn">动销数据：待加载</span>');
    }
    const cur = S.tab === 'eff' ? (S.effData && S.effData.meta) : (S.costData && S.costData.meta);
    if (cur && cur.fetchedAt) {
      parts.push('<span class="chip">更新于 ' + esc(fmtTime(cur.fetchedAt)) + '</span>');
    }
    $('data-status').innerHTML = parts.join('');
  }

  function syncLoadingUi() {
    const busy = S.effLoading || S.costLoading;
    const refreshing = S.effRefreshing || S.costRefreshing;
    $('loading-line').classList.toggle('on', busy);
    const btn = $('btn-refresh');
    // 只有「刷新数据」（强制重拉）进行中才禁用并显示「刷新中…」；普通筛选加载不影响按钮
    btn.disabled = refreshing;
    btn.textContent = refreshing ? '刷新中…' : '刷新数据';
    if (S.tab === 'eff' && S.effLoading && !S.effData) {
      $('eff-kpis').innerHTML = '<div class="kpi-empty">正在从业务库拉取问诊聚合数据… 首次约需 30–60 秒，之后命中本地缓存。</div>';
    }
    if (S.tab === 'cost' && S.costLoading && !S.costData) {
      $('cost-kpis').innerHTML = '<div class="kpi-empty">正在从业务库拉取动销聚合数据… 首次约需 60–120 秒，之后命中本地缓存。</div>';
    }
  }

  /* ==================== 页签与筛选 ==================== */
  function switchTab(tab) {
    S.tab = tab;
    [['tab-eff', 'eff'], ['tab-cost', 'cost']].forEach(function (pair) {
      const on = pair[1] === tab;
      const btn = $(pair[0]);
      btn.setAttribute('aria-selected', on ? 'true' : 'false');
      btn.tabIndex = on ? 0 : -1;
    });
    $('page-eff').hidden = tab !== 'eff';
    $('page-cost').hidden = tab !== 'cost';
    hideBanner();
    if (tab === 'cost') {
      if (!S.costData && !S.costLoading) loadCost(false);
    } else if (!S.effData && !S.effLoading) {
      loadEff(false);
    }
    updateFreshChip();
    syncLoadingUi();
  }

  function setPreset(p) {
    S.eff.preset = p;
    document.querySelectorAll('.seg button').forEach(function (b) {
      b.classList.toggle('on', b.getAttribute('data-preset') === p);
    });
    const r = rangeForPreset(p);
    if (!r) return;
    S.eff.from = r.from;
    S.eff.to = r.to;
    syncEffInputs();
    loadEff(false);
  }

  function onCustomDate() {
    const f = $('eff-from').value, t = $('eff-to').value;
    if (!f || !t) return;
    if (f > t) {
      showBanner('开始日期不能晚于结束日期。', null, null, 'warn');
      return;
    }
    if (S.minDay && f < S.minDay) {
      showBanner('问诊缓存最早从 ' + S.minDay + ' 开始，请把开始日期调到该日期之后。', null, null, 'warn');
      return;
    }
    S.eff.preset = 'custom';
    S.eff.from = f;
    S.eff.to = t;
    document.querySelectorAll('.seg button').forEach(function (b) { b.classList.remove('on'); });
    hideBanner();
    loadEff(false);
  }

  async function submitConfig(e) {
    e.preventDefault();
    const host = $('cfg-host').value.trim();
    const port = Number($('cfg-port').value || 3306);
    const user = $('cfg-user').value.trim();
    const password = $('cfg-pass').value;
    const database = $('cfg-db').value.trim() || 'rz_health_inquiry';
    const errEl = $('cfg-error');
    errEl.textContent = '';
    if (!host) { errEl.textContent = '请填写主机地址。'; $('cfg-host').focus(); return; }
    if (!user) { errEl.textContent = '请填写用户名。'; $('cfg-user').focus(); return; }
    if (!password) { errEl.textContent = '请填写密码。'; $('cfg-pass').focus(); return; }
    if (!(port >= 1 && port <= 65535)) { errEl.textContent = '端口应在 1–65535 之间。'; $('cfg-port').focus(); return; }
    const btn = $('cfg-submit');
    btn.disabled = true;
    btn.textContent = '连接中…';
    try {
      const d = await api('/api/config', { method: 'POST', body: { host: host, port: port, user: user, password: password, database: database } });
      if (!d.ok) { errEl.textContent = d.error || '保存失败'; return; }
      S.configured = true;
      S.dbInfo = (d.data && d.data.db) || { host: host, port: port, user: user, database: database };
      S.effData = null;
      S.costData = null;
      S.cost.month = '';
      hideOverlay();
      hideBanner();
      loadEff(false);
      if (S.tab === 'cost') loadCost(false);
    } catch (err) {
      errEl.textContent = (err && err.message) ? err.message : String(err);
    } finally {
      btn.disabled = false;
      btn.textContent = '测试并保存';
    }
  }

  /* ==================== 启动 ==================== */
  async function boot() {
    hideBanner();
    try {
      await discoverService();
    } catch (err) {
      showFatal('无法启动数据看板', (err && err.message) ? err.message : String(err));
      return;
    }
    if (S.webMode) {
      // 局域网 Web 模式：先确认登录会话；数据库连接只能在运行服务的电脑上修改
      $('btn-config').hidden = true;
      $('btn-web').hidden = true;
      $('btn-web-info').hidden = true;
      try {
        const sess = await api('/api/session', { noLogin: true });
        if (!sess || !sess.authenticated) { showLogin(''); return; }
      } catch (err) {
        showFatal('无法连接数据服务', (err && err.message) ? err.message : String(err));
        return;
      }
    } else if (sdk && sdk.app && typeof sdk.app.getBootstrap === 'function') {
      try {
        const bs = await sdk.app.getBootstrap();
        if (bs && bs.name) {
          $('app-name').textContent = bs.name;
          document.title = bs.name;
        }
      } catch (err) { /* 使用默认名称 */ }
    }
    try {
      const h = await api('/health', { retry: false });
      if (!h || !h.ok) throw new Error('本地数据服务健康检查失败');
      const st = await api('/api/state', { retry: false });
      S.dbInfo = st.db || null;
      S.configured = !!st.configured;
      if (!S.configured) {
        if (S.webMode) {
          showFatal('尚未配置数据库连接', '请在运行服务的电脑上配置只读 MySQL 连接（离线部署版运行安装目录里的「配置数据库」脚本，或在 NewMax 应用窗口完成「连接设置」），完成后重启服务并刷新本页。');
        } else {
          showOverlayForm(true);
        }
        return;
      }
      hideOverlay();
      if (!S.webMode) {
        $('btn-web').hidden = false;
        refreshWebStatus();
      }
      if (S.tab === 'cost') loadCost(false); else loadEff(false);
    } catch (err) {
      if (err && err.code === 'unauthorized') return; // 已弹出访问口令框
      const msg = (err && err.message) ? err.message : String(err);
      showFatal('无法启动数据看板', msg + (S.webMode
        ? '。请确认局域网服务正在运行，然后刷新页面重试。'
        : '。请确认已通过 NewMax 打开本应用；若问题持续，请关闭后重新打开应用窗口。'));
    }
  }

  function bindEvents() {
    $('tab-eff').addEventListener('click', function () { switchTab('eff'); });
    $('tab-cost').addEventListener('click', function () { switchTab('cost'); });
    document.querySelector('.tabs').addEventListener('keydown', function (e) {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      e.preventDefault();
      const next = S.tab === 'eff' ? 'cost' : 'eff';
      switchTab(next);
      $(next === 'eff' ? 'tab-eff' : 'tab-cost').focus();
    });

    document.querySelectorAll('.seg button').forEach(function (b) {
      b.addEventListener('click', function () { setPreset(b.getAttribute('data-preset')); });
    });
    $('eff-from').addEventListener('change', onCustomDate);
    $('eff-to').addEventListener('change', onCustomDate);
    $('eff-mode').addEventListener('change', function (e) { S.eff.mode = e.target.value; loadEff(false); });
    $('eff-org').addEventListener('change', function (e) { S.eff.org = e.target.value; loadEff(false); });
    $('eff-ch').addEventListener('change', function (e) { S.eff.channel = e.target.value; loadEff(false); });
    $('doc-search').addEventListener('input', function (e) { S.docQuery = e.target.value; renderDocTable(); });
    $('eff-doc-table').addEventListener('click', onDocSortClick);

    $('cost-month').addEventListener('change', function (e) { S.cost.month = e.target.value; loadCost(false); });
    $('cost-ot').addEventListener('change', function (e) { S.cost.orderType = e.target.value; loadCost(false); });
    $('cost-thr').addEventListener('change', function (e) { S.cost.threshold = e.target.value; loadCost(false); });
    document.querySelector('[aria-label="成本率拆解维度"]').addEventListener('click', function (e) {
      const b = e.target.closest ? e.target.closest('button[data-dim]') : null;
      if (!b) return;
      S.cost.dim = b.getAttribute('data-dim');
      document.querySelectorAll('[aria-label="成本率拆解维度"] button').forEach(function (x) {
        x.setAttribute('aria-pressed', x === b ? 'true' : 'false');
      });
      renderDimTable();
    });
    $('cost-ot-table').addEventListener('click', function (e) {
      const tr = e.target.closest ? e.target.closest('tr[data-ot]') : null;
      if (!tr) return;
      S.cost.orderType = tr.getAttribute('data-ot');
      $('cost-ot').value = S.cost.orderType;
      loadCost(false);
    });

    $('btn-refresh').addEventListener('click', function () {
      if (S.effRefreshing || S.costRefreshing) return; // 已在强制刷新中
      // 普通筛选加载中点击不丢失：loadEff/loadCost 会记为 pendingRefresh，加载完成后自动执行强制刷新
      if (S.tab === 'eff') loadEff(true); else loadCost(true);
    });
    $('doc-views').addEventListener('click', function (e) {
      const b = e.target.closest ? e.target.closest('button[data-view]') : null;
      if (!b) return;
      S.docView = b.getAttribute('data-view');
      document.querySelectorAll('#doc-views button').forEach(function (x) {
        x.setAttribute('aria-pressed', x === b ? 'true' : 'false');
      });
      renderDocTable();
    });
    $('btn-copy').addEventListener('click', onCopyDaily);
    $('report-copy').addEventListener('click', copyReportText);
    $('report-close').addEventListener('click', function () { $('report-panel').hidden = true; });
    $('btn-web').addEventListener('click', toggleWeb);
    $('btn-web-info').addEventListener('click', function () { S.webPanelOpen = true; renderWebPanel(); });
    $('web-close').addEventListener('click', function () { S.webPanelOpen = false; renderWebPanel(); });
    $('web-body').addEventListener('click', function (e) {
      const b = e.target.closest ? e.target.closest('button[data-web-copy]') : null;
      if (!b || !S.webState) return;
      const st = S.webState;
      const kind = b.getAttribute('data-web-copy');
      if (kind === 'url') copyPlain(st.lanUrl || '', '已复制局域网地址');
      else if (kind === 'passcode') copyPlain(st.passcode || '', '已复制访问口令');
      else if (kind === 'local') copyPlain(st.localUrl || '', '已复制本机地址');
      else if (kind === 'notice') copyPlain(webNoticeText(), '已复制群通知话术');
    });
    $('btn-config').addEventListener('click', function () { showOverlayForm(false); });
    $('cfg-cancel').addEventListener('click', hideOverlay);
    $('cfg-form').addEventListener('submit', submitConfig);
    $('login-form').addEventListener('submit', function (e) { e.preventDefault(); submitLogin(); });
    $('fatal-retry').addEventListener('click', function () { hideOverlay(); boot(); });
    $('overlay').addEventListener('click', function (e) {
      if (e.target === $('overlay') && !$('cfg-cancel').hidden) hideOverlay();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !$('overlay').hidden && !$('cfg-cancel').hidden) hideOverlay();
    });
  }

  bindEvents();
  boot();
})();
