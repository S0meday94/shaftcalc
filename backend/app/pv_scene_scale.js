// 页内「变形放大倍数」切换：不改服务端，直接把内嵌 vtksz 的顶点按 disp 重新合成后重载场景。
// 由 pv_scene_export.inject_def_scale() 注入；占位符（S0 / SELS / TITLE_FMT / STATS_FMT / DISP）
// 在导出时替换 —— 注释里不要写占位符本身，否则 base64 会被塞进注释、体积翻倍。
(function () {
  var B64 = null;
  var S0 = __S0__;
  var SELS = __SELS__;
  var TITLE_FMT = __TITLE_FMT__;
  var STATS_FMT = __STATS_FMT__;
  var DISP_B64 = "__DISP__";
  var ST = { cur: S0, idx: null, ptsRef: null, ptsKey: null, warped: null, disp: null, n: 0, busy: false };
  var hint = null;

  var CRC_T = (function () {
    var t = new Uint32Array(256);
    for (var n = 0; n < 256; n++) {
      var c = n;
      for (var k = 0; k < 8; k++) { c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1); }
      t[n] = c >>> 0;
    }
    return t;
  })();
  function crc32(u8) {
    var c = 0xFFFFFFFF;
    for (var i = 0; i < u8.length; i++) { c = CRC_T[(c ^ u8[i]) & 0xFF] ^ (c >>> 8); }
    return (c ^ 0xFFFFFFFF) >>> 0;
  }
  function b64u8(b) {
    var bin = atob(b), u = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) { u[i] = bin.charCodeAt(i); }
    return u;
  }
  function u8b64(u) {
    var s = '', CH = 0x8000;
    for (var i = 0; i < u.length; i += CH) { s += String.fromCharCode.apply(null, u.subarray(i, i + CH)); }
    return btoa(s);
  }
  function inflateRaw(u8) {
    var st = new Blob([u8]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
    return new Response(st).arrayBuffer().then(function (ab) { return new Uint8Array(ab); });
  }
  function deflateRaw(u8) {
    if (typeof CompressionStream === 'undefined') { return Promise.resolve(null); }
    var st = new Blob([u8]).stream().pipeThrough(new CompressionStream('deflate-raw'));
    return new Response(st).arrayBuffer().then(function (ab) { return new Uint8Array(ab); },
      function () { return null; });
  }
  function zipParse(z) {                       // 单条目 zip（trame 导出的 vtksz）
    var dv = new DataView(z.buffer, z.byteOffset, z.byteLength);
    if (dv.getUint32(0, true) !== 0x04034b50) { throw new Error('not a zip'); }
    var method = dv.getUint16(8, true);
    var comp = dv.getUint32(18, true);
    var nlen = dv.getUint16(26, true), elen = dv.getUint16(28, true);
    var name = new TextDecoder().decode(z.subarray(30, 30 + nlen));
    var start = 30 + nlen + elen;
    return { name: name, method: method, raw: z.subarray(start, start + comp) };
  }
  function zipBuild(name, payload, comp) {
    var nameU8 = new TextEncoder().encode(name);
    var data = comp || payload;
    var method = comp ? 8 : 0;
    var crc = crc32(payload);
    var out = new Uint8Array(30 + nameU8.length + data.length + 46 + nameU8.length + 22);
    var dv = new DataView(out.buffer), p = 0;
    dv.setUint32(p, 0x04034b50, true); p += 4;
    dv.setUint16(p, 20, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, method, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint32(p, crc, true); p += 4;
    dv.setUint32(p, data.length, true); p += 4;
    dv.setUint32(p, payload.length, true); p += 4;
    dv.setUint16(p, nameU8.length, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    out.set(nameU8, p); p += nameU8.length;
    out.set(data, p); p += data.length;
    var cdOff = p;
    dv.setUint32(p, 0x02014b50, true); p += 4;
    dv.setUint16(p, 20, true); p += 2;
    dv.setUint16(p, 20, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, method, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint32(p, crc, true); p += 4;
    dv.setUint32(p, data.length, true); p += 4;
    dv.setUint32(p, payload.length, true); p += 4;
    dv.setUint16(p, nameU8.length, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint32(p, 0, true); p += 4;
    dv.setUint32(p, 0, true); p += 4;
    out.set(nameU8, p); p += nameU8.length;
    dv.setUint32(p, 0x06054b50, true); p += 4;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, 0, true); p += 2;
    dv.setUint16(p, 1, true); p += 2;
    dv.setUint16(p, 1, true); p += 2;
    dv.setUint32(p, p - cdOff, true); p += 4;
    dv.setUint32(p, cdOff, true); p += 4;
    dv.setUint16(p, 0, true); p += 2;
    return out.subarray(0, p);
  }

  function setTexts(s) {
    var t = document.getElementById('pvCapTitle');
    var d = document.getElementById('pvCapStat');
    if (t && TITLE_FMT) { t.textContent = TITLE_FMT.replace('{S}', s); }
    if (d && STATS_FMT) { d.textContent = STATS_FMT.replace('{S}', s); }
  }

  function findPtsRef(scene) {                  // 找带色标那个 actor（scalarVisibility=1）的 vtkPolyData.points
    var res = null;
    (function walk(o) {
      if (res || !o || typeof o !== 'object') { return; }
      if (Array.isArray(o)) { o.forEach(walk); return; }
      if (o.type === 'vtkMapper' && String((o.properties || {}).scalarVisibility) === '1') {
        (function findPd(x) {
          if (res || !x || typeof x !== 'object') { return; }
          if (Array.isArray(x)) { x.forEach(findPd); return; }
          if (x.type === 'vtkPolyData' && x.properties && x.properties.points) {
            res = x.properties.points; return;
          }
          if (x.dependencies) { x.dependencies.forEach(findPd); }
        })(o);
      }
      if (o.dependencies) { o.dependencies.forEach(walk); }
    })(scene);
    return res;
  }

  function prepare() {
    var z = b64u8(B64);
    var ent = zipParse(z);
    var p = ent.method === 8 ? inflateRaw(ent.raw) : Promise.resolve(ent.raw);
    return p.then(function (raw) {
      var idx = JSON.parse(new TextDecoder().decode(raw));
      var ref = findPtsRef(idx.scene);
      if (!ref) { throw new Error('points hash not found'); }
      var key = ref.hash;
      var pb = b64u8(idx.hashes[key].content);
      var warped = new Float64Array(pb.buffer, pb.byteOffset, pb.byteLength / 8);
      var db = b64u8(DISP_B64);
      var disp = new Float32Array(db.buffer, db.byteOffset, db.byteLength / 4);
      if (disp.length !== warped.length) { throw new Error('disp 尺寸不符 ' + disp.length + '≠' + warped.length); }
      ST.idx = idx; ST.ptsRef = ref; ST.ptsKey = key;
      ST.warped = Float64Array.from(warped); ST.disp = disp; ST.n = warped.length;
    });
  }

  function apply(s) {
    if (ST.busy || s === ST.cur) { return; }
    ST.busy = true;
    if (hint) { hint.textContent = '重新渲染中…'; }
    var ready = ST.idx ? Promise.resolve() : prepare();
    ready.then(function () {
      var out = new Float64Array(ST.n), k = (s - S0);
      for (var i = 0; i < ST.n; i++) { out[i] = ST.warped[i] + k * ST.disp[i]; }
      var newKey = ST.ptsKey.slice(0, 31) + 'x' + (Math.abs(Math.round(s)) % 100000).toString(16);
      if (newKey === ST.ptsKey) { newKey = newKey + 'y'; }
      // trame 的离线 loader 按 hash 键缓存解码后的数组 —— 换内容必须换键，否则几何不变
      ST.idx.hashes[newKey] = { hash: newKey, type: 'Float64Array', vtk: 'vtkPoints',
                                content: u8b64(new Uint8Array(out.buffer)) };
      ST.ptsRef.hash = newKey;
      delete ST.idx.hashes[ST.ptsKey];
      ST.ptsKey = newKey;
      var json = new TextEncoder().encode(JSON.stringify(ST.idx));
      return deflateRaw(json).then(function (def) {
        var nb = u8b64(zipBuild('index.json', json, def));
        // load(body) 会清空 body → 先把覆盖层挪到 <html> 根下（position:fixed 照样定位），不受影响
        var ov = document.getElementById('pvOverlay');
        if (ov) { document.documentElement.appendChild(ov); }
        Array.prototype.forEach.call(document.body.children, function (c) { c.remove(); });
        window.OfflineLocalView.load(document.body, { base64Str: nb });
        var fix = function () {
          if (ov && !ov.isConnected) { document.documentElement.appendChild(ov); }
          setTexts(s);
        };
        [0, 60, 250, 600, 1200].forEach(function (ms) { setTimeout(fix, ms); });
        ST.cur = s;
        ST.busy = false;
        if (hint) { hint.textContent = ''; }
      });
    }).catch(function (e) {
      ST.busy = false;
      if (hint) { hint.textContent = '切换失败：' + e.message; }
      if (window.console) { console.error('def-scale fail', e); }
    });
  }

  function boot() {
    // loadDataSet() 由 trame 的 bundle 用 setTimeout(100ms) 才调 → __SCENE_B64 稍后才出现；
    // 覆盖层又是 window load + 350ms 才挂 → 两者都要等。
    if (!B64) { B64 = window.__SCENE_B64; }
    if (!B64 || !window.OfflineLocalView) { return false; }
    var capCtl = document.getElementById('pvCapCtl');
    if (!capCtl) { return false; }
    initCtl(capCtl);
    return true;
  }

  function initCtl(capCtl) {
    if (typeof DecompressionStream === 'undefined') {
      capCtl.textContent = '（浏览器不支持页内放大切换）';
      return;
    }
    var sel = document.createElement('select');
    sel.title = '变形显示放大倍数（仅改显示，不影响计算值）';
    sel.style.cssText = 'font:12px/1.4 system-ui,sans-serif;padding:2px 6px;border:1px solid #cbd5e1;' +
      'border-radius:5px;background:#fff;color:#111';
    SELS.forEach(function (o) {
      var op = document.createElement('option');
      op.value = o.v; op.textContent = o.label;
      if (o.v === S0) { op.selected = true; }
      sel.appendChild(op);
    });
    hint = document.createElement('span');
    hint.style.cssText = 'font:12px/1.4 system-ui,sans-serif;color:#2563eb';
    capCtl.appendChild(sel);
    capCtl.appendChild(hint);
    sel.onchange = function () { apply(parseFloat(sel.value)); };
  }

  var bootTries = 0;
  if (!boot()) {
    var bt = setInterval(function () {
      if (boot() || ++bootTries > 120) { clearInterval(bt); }
    }, 100);
  }
})();
