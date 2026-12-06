/* 奶酪成熟窖 · 凝乳切割（cheesecave-12 含水联引唯一正式写口页） */
(function () {
  const api = "/api/curds";
  const title = "凝乳切割";
  const C = window.CC_WATER_CODES;

  const state = {
    role: null,
    rows: [],          // GET /api/curds 原始行（含持久化 water_sync_code/detail）
    rep: null,         // GET /api/curds/water-reconcile 跨表对账
    vouchers: [],
    archive: [],
    selectedId: null,
    filter: "all"
  };

  const $ = (id) => document.getElementById(id);
  const bar = () => $("water-progress");

  // ---------------- 数据加载 ----------------
  async function loadGeneric() {
    const rows = await CC.get(api);
    state.rows = rows.items || [];
    CC.renderTable($("data-table"), state.rows, ["id", "curd_no", "status", "water_pct", "water_rev", "water_sync_code"]);
    const sum = await CC.get(api + "/summary");
    $("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  async function loadWater({ keepBar = false } = {}) {
    const [rep, rowsResp] = await Promise.all([
      CC.get(api + "/water-reconcile"),
      CC.get(api)
    ]);
    state.rep = rep;
    state.rows = rowsResp.items || [];
    renderCurdSelect();
    renderWaterTable();
    renderReconcile();
    if (state.selectedId == null && state.rows.length) state.selectedId = state.rows[0].id;
    renderDetail();
    syncBaseRev();
    if (!keepBar) renderGateBar(rep);
    $("water-summary").textContent =
      `对账生成于 ${rep.generated_at} · 凝乳 ${rep.counts.curds} 条 / 压榨目标 ${rep.counts.presses} 条 · ` +
      `红项 ${rep.counts.red}（缺刷 ${rep.counts.missing_refresh} / 目标旧 ${rep.counts.target_stale}）· 待升正凭证 ${rep.counts.vouchers_pending} 张`;
  }

  async function loadVouchers() {
    const data = await CC.get(api + "/water-vouchers");
    state.vouchers = data.items || [];
    renderVouchers();
    renderWaterTable(); // 凭证筛选/码态联动
  }

  async function loadArchive() {
    const data = await CC.get(api + "/target-archive");
    state.archive = data.items || [];
    renderArchive();
  }

  async function refreshAll() {
    await Promise.all([loadGeneric(), loadWater(), loadVouchers(), loadArchive()]);
  }

  async function reloadAfterActionError() {
    // 拒写已由后端独立短事务落码：刷新列表/详情/对账，但保留进度条上的本次同码
    const [rep, rowsResp] = await Promise.all([CC.get(api + "/water-reconcile"), CC.get(api)]);
    state.rep = rep;
    state.rows = rowsResp.items || [];
    renderCurdSelect();
    renderWaterTable();
    renderReconcile();
    renderDetail();
    loadVouchers().catch(() => {});
  }

  // ---------------- 渲染：进度条（同码） ----------------
  function renderGateBar(rep) {
    CC.renderWaterProgress(bar(), {
      code: rep.code,
      green: rep.green,
      text: rep.green
        ? "全部凝乳含水与压榨目标引用同值同版本，联引一致"
        : `对账红项 ${rep.counts.red}：列表、详情、进度条同码拒写，禁止含水新、目标旧`
    });
  }

  function renderActionBar(code, text) {
    CC.renderWaterProgress(bar(), { code, text });
  }

  // ---------------- 渲染：凝乳台账列表 ----------------
  function verdictByCurdId(id) {
    return (state.rep && state.rep.curds || []).find((v) => v.curd_id === id) || null;
  }

  function pendingCurdIds() {
    return new Set(state.vouchers.filter((v) => v.status === "待升正").map((v) => v.curd_id));
  }

  function renderCurdSelect() {
    const sel = $("water-curd-select");
    if (!sel) return;
    const cur = state.selectedId;
    sel.innerHTML = state.rows.map((r) =>
      `<option value="${r.id}">${CC.esc(r.id)} · ${CC.esc(r.curd_no)} · 含水 ${r.water_pct == null ? "未登记" : r.water_pct + "%"} · rev ${r.water_rev || 0}</option>`
    ).join("");
    if (cur != null) sel.value = String(cur);
  }

  function syncBaseRev() {
    const r = state.rows.find((x) => x.id === Number($("water-curd-select").value));
    const input = $("water-base-rev");
    if (r && document.activeElement !== input) input.value = r.water_rev || 0;
  }

  function renderWaterTable() {
    const box = $("water-table");
    if (!box) return;
    const pending = pendingCurdIds();
    let rows = state.rows.slice().sort((a, b) => b.id - a.id);
    if (state.filter === "red") {
      rows = rows.filter((r) => {
        const v = verdictByCurdId(r.id);
        return r.water_pct != null && v && !v.green;
      });
    } else if (state.filter === "pending") {
      rows = rows.filter((r) => pending.has(r.id));
    }
    if (!rows.length) {
      box.innerHTML = '<p class="muted">当前筛选下暂无凝乳记录</p>';
      return;
    }
    const trs = rows.map((r) => {
      const v = verdictByCurdId(r.id);
      const liveCode = v ? v.code : "";
      const liveReason = v ? v.reason : "";
      const isSel = r.id === state.selectedId;
      return `<tr class="clickable-row ${isSel ? "row-selected" : ""}" data-curd-id="${r.id}">
        <td>${r.id}</td>
        <td><b>${CC.esc(r.curd_no)}</b></td>
        <td>${r.water_pct == null ? '<span class="muted">未登记</span>' : CC.esc(r.water_pct) + "%"}</td>
        <td>${r.water_rev || 0}</td>
        <td>${CC.codeChip(liveCode)}</td>
        <td>${CC.codeChip(r.water_sync_code)}</td>
        <td class="muted" style="max-width:320px">${CC.esc(liveReason || r.water_sync_detail || "")}</td>
        <td><button type="button" class="btn-mini btn-secondary" data-detail="${r.id}">详情/拒因</button></td>
      </tr>`;
    }).join("");
    box.innerHTML = `<table>
      <thead><tr><th>ID</th><th>凝乳批号</th><th>正式含水</th><th>rev</th><th>实时对账码（三面同判）</th><th>落库拒写码（详情留码）</th><th>判定 / 拒因</th><th>操作</th></tr></thead>
      <tbody>${trs}</tbody></table>`;
  }

  // ---------------- 渲染：凝乳详情 ----------------
  function renderDetail() {
    const box = $("curd-detail");
    const r = state.rows.find((x) => x.id === state.selectedId);
    if (!r) {
      box.innerHTML = '<div class="detail-item" style="grid-column:1/-1"><span class="v muted">选择上方台账中的凝乳批查看详情。</span></div>';
      return;
    }
    const v = verdictByCurdId(r.id);
    const okCode = C.OK;
    const reasonCls = r.water_sync_code === okCode || !r.water_sync_code ? "ok" : "";
    const targets = (v && v.targets) || [];
    const targetRows = targets.length ? `<table><thead><tr><th>压榨目标</th><th>目标含水</th><th>同步 rev</th><th>判定码</th><th>说明</th></tr></thead><tbody>` +
      targets.map((t) => `<tr>
        <td>${CC.esc(t.press_no || t.press_id)}</td>
        <td>${t.target_water_pct == null ? "空（未刷）" : CC.esc(t.target_water_pct) + "%"}</td>
        <td>${t.target_sync_rev || 0}</td>
        <td>${CC.codeChip(t.code)}</td>
        <td class="muted">${CC.esc(t.reason)}</td>
      </tr>`).join("") + `</tbody></table>` : '<p class="muted">该凝乳批号下没有在役压榨目标引用（缺刷）。</p>';

    box.innerHTML = `
      <div class="detail-item"><span class="k">凝乳记录</span><span class="v">#${r.id} · ${CC.esc(r.curd_no)}</span></div>
      <div class="detail-item"><span class="k">正式含水（curd_cut.water_pct）</span><span class="v">${r.water_pct == null ? "未登记" : CC.esc(r.water_pct) + " %"}</span></div>
      <div class="detail-item"><span class="k">乐观版本 water_rev</span><span class="v">${r.water_rev || 0}</span></div>
      <div class="detail-item"><span class="k">最近改水 actor / 时间</span><span class="v">${CC.esc(r.water_actor || "—")} · ${CC.esc(r.water_updated_at || "—")}</span></div>
      <div class="detail-item"><span class="k">实时联引判定码</span><span class="v">${CC.codeChip(v ? v.code : "")}</span></div>
      <div class="detail-item"><span class="k">详情持久拒写码</span><span class="v">${CC.codeChip(r.water_sync_code)}</span></div>
      <div class="reject-reason ${reasonCls}">
        <b>缺刷/联引拒因（独立短事务落库，业务事务已回滚）</b><br/>
        ${CC.esc(r.water_sync_detail || "暂无落库拒因（本次尚未发生拒写）。")}
        ${r.water_sync_at ? "<br/><span class='muted'>落码时间：" + CC.esc(r.water_sync_at) + "</span>" : ""}
      </div>
      <div class="detail-item" style="grid-column:1/-1"><span class="k">联引压榨目标（实时跨表核对）</span>${targetRows}</div>`;
  }

  function selectCurd(id) {
    state.selectedId = Number(id);
    const sel = $("water-curd-select");
    if (sel) sel.value = String(state.selectedId);
    syncBaseRev();
    renderWaterTable();
    renderDetail();
  }

  // ---------------- 渲染：页内对账 ----------------
  function renderReconcile() {
    const box = $("reconcile-box");
    const rep = state.rep;
    if (!rep) { box.innerHTML = '<p class="muted">暂无对账数据</p>'; return; }
    const tiles = `
      <div class="count-tiles">
        <div class="tile ${rep.counts.red ? "t-red" : "t-ok"}"><span class="n">${rep.counts.red}</span><span class="l">红项总数</span></div>
        <div class="tile t-red"><span class="n">${rep.counts.missing_refresh}</span><span class="l">缺刷 MISSING</span></div>
        <div class="tile t-warn"><span class="n">${rep.counts.target_stale}</span><span class="l">目标旧 STALE</span></div>
        <div class="tile t-warn"><span class="n">${rep.counts.vouchers_pending}</span><span class="l">待升正凭证</span></div>
        <div class="tile"><span class="n">${rep.counts.curds}</span><span class="l">凝乳批</span></div>
        <div class="tile"><span class="n">${rep.counts.presses}</span><span class="l">压榨目标</span></div>
      </div>`;
    const surf = rep.surfaces || {};
    const surfaceCards = `<div class="surface-grid">` + ["curds_svc", "presses_svc", "cave_gate"].map((name) => {
      const s = surf[name] || { green: false, code: "", red: 0 };
      return `<div class="surface-card">
        <h3>${name} ${CC.codeChip(s.code || (s.green ? C.OK : ""))}</h3>
        <div>${s.green ? '<span class="chip ok">绿 · 独立对账一致</span>' : `<span class="chip warn">红 · ${s.red} 项</span>`}</div>
        <p class="section-sub" style="margin-bottom:0">${name === "curds_svc" ? "凝乳服务面：只信 curd_cut↔press_form 实时数据" : name === "presses_svc" ? "压榨服务面：状态流转不能刷绿未刷目标" : "门闩总闸：汇总两面与凭证队列"}</p>
      </div>`;
    }).join("") + `</div>`;
    const findings = (rep.findings || []).slice(0, 10);
    const findingHtml = findings.length ? `<ul class="findings-list">` + findings.map((f) =>
      `<li>${CC.codeChip(f.code)} <span class="chip warn">${CC.esc(f.surface)}</span> <b>${CC.esc(f.ref || "")}</b> — ${CC.esc(f.detail)}</li>`
    ).join("") + `</ul>` : '<p class="chip ok">无联引 findings</p>';
    box.innerHTML = tiles + surfaceCards + `<h3 style="margin:12px 0 6px">对账 findings（前 10 条）</h3>` + findingHtml;
  }

  // ---------------- 渲染：凭证 / 归档 ----------------
  function renderVouchers() {
    const box = $("voucher-box");
    if (!box) return;
    if (!state.vouchers.length) { box.innerHTML = '<p class="muted">暂无改水凭证</p>'; return; }
    const canWrite = state.role === "dispatcher";
    const trs = state.vouchers.map((v) => {
      const pending = v.status === "待升正";
      const statusChip = pending ? '<span class="chip warn">待升正</span>'
        : v.status === "已升正" ? '<span class="chip ok">已升正</span>'
        : `<span class="chip">${CC.esc(v.status)}</span>`;
      const action = pending
        ? (canWrite
            ? `<button type="button" class="btn-mini" data-promote="${v.id}">升正（双写新目标）</button>`
            : '<span class="muted">只读席不可升正</span>')
        : '<span class="muted">—</span>';
      return `<tr>
        <td><code>${CC.esc(v.voucher_no)}</code></td>
        <td>#${v.curd_id} · ${CC.esc(v.curd_no)}</td>
        <td>${CC.esc(v.old_water_pct)} → <b>${CC.esc(v.new_water_pct)}</b> %</td>
        <td>${statusChip} ${CC.codeChip(v.reject_code)}</td>
        <td class="muted" style="max-width:260px">${CC.esc(v.reason || "")}</td>
        <td>${CC.esc(v.actor || "")}<br/><span class="muted">${CC.esc(v.created_at || "")}${v.promoted_at ? " → " + CC.esc(v.promoted_at) : ""}</span></td>
        <td>${action}</td>
      </tr>`;
    }).join("");
    box.innerHTML = `<table><thead><tr><th>凭证号</th><th>凝乳</th><th>含水意图</th><th>状态/码</th><th>事由</th><th>操作人/时间</th><th>升正</th></tr></thead><tbody>${trs}</tbody></table>`;
  }

  function renderArchive() {
    const box = $("archive-box");
    if (!box) return;
    if (!state.archive.length) { box.innerHTML = '<p class="muted">暂无只读归档的旧目标（甲案替换/乙案升正时自动留档）</p>'; return; }
    const trs = state.archive.map((a) => `<tr>
      <td>#${a.press_id} · ${CC.esc(a.press_no || "")}</td>
      <td>${CC.esc(a.curd_no || "")}</td>
      <td><b>${CC.esc(a.archived_target_water_pct)}</b> %</td>
      <td>rev ${a.source_sync_rev || 0}</td>
      <td><span class="chip">只读 read_only=${a.read_only}</span><br/><span class="muted">${CC.esc(a.reason || "")}</span></td>
      <td>${CC.esc(a.actor || "")}<br/><span class="muted">${CC.esc(a.created_at || "")}</span></td>
    </tr>`).join("");
    box.innerHTML = `<table><thead><tr><th>压榨记录</th><th>凝乳批号</th><th>归档旧目标含水</th><th>来源版本</th><th>归档属性</th><th>操作人/时间</th></tr></thead><tbody>${trs}</tbody></table>`;
  }

  // ---------------- 写操作 ----------------
  function readWaterForm() {
    const curdId = Number($("water-curd-select").value);
    const waterPct = $("water-pct").value;
    const baseRevRaw = $("water-base-rev").value;
    const baseRev = baseRevRaw === "" ? null : Number(baseRevRaw);
    const reason = $("water-reason").value.trim();
    if (!curdId) throw new Error("请选择凝乳记录");
    if (waterPct === "") throw new Error("请填写新含水百分比");
    return { curdId, waterPct, baseRev, reason };
  }

  async function submitAtomic(e) {
    e.preventDefault();
    let f;
    try { f = readWaterForm(); } catch (ex) { CC.flash(ex, true); return; }
    const btn = $("btn-water-atomic");
    btn.disabled = true;
    try {
      const out = await CC.post(`${api}/${f.curdId}/water`, {
        water_pct: f.waterPct, base_rev: f.baseRev
      });
      renderActionBar(out.code || C.OK,
        `甲案成功：凝乳含水→${out.curd && out.curd.water_pct}% rev=${out.curd && out.curd.water_rev}，同事务刷新压榨目标 ${out.refreshed_count} 条`);
      CC.flash(`甲案双写成功：${out.refreshed_count} 条压榨目标已同事务刷新（${out.code}）`, false);
      $("water-pct").value = "";
      await refreshAll();
      selectCurd(f.curdId);
    } catch (ex) {
      // 列表/详情/进度条同码：ex.code 即后端稳定拒写码
      renderActionBar(ex.code || C.MISSING, ex.message);
      CC.flash(ex, true);
      await reloadAfterActionError();
      if (f.curdId) selectCurd(f.curdId);
    } finally {
      btn.disabled = false;
    }
  }

  async function submitVoucher() {
    let f;
    try { f = readWaterForm(); } catch (ex) { CC.flash(ex, true); return; }
    const btn = $("btn-water-voucher");
    btn.disabled = true;
    try {
      const out = await CC.post(`${api}/${f.curdId}/water-voucher`, {
        water_pct: f.waterPct, reason: f.reason || "凝乳页乙案：改水意图物化旁路凭证，正式零改"
      });
      renderActionBar(out.code || C.VOUCHER_PENDING,
        `乙案凭证 ${out.voucher && out.voucher.voucher_no} 已物化：正式含水/目标零改，待升正后双写新目标集合`);
      CC.flash(`凭证已创建（${out.code}）：${out.voucher && out.voucher.voucher_no}`, false);
      $("water-pct").value = "";
      $("water-reason").value = "";
      await refreshAll();
      selectCurd(f.curdId);
    } catch (ex) {
      renderActionBar(ex.code || C.MISSING, ex.message);
      CC.flash(ex, true);
      await reloadAfterActionError();
    } finally {
      btn.disabled = false;
    }
  }

  async function promoteVoucher(vid, btn) {
    btn.disabled = true;
    try {
      const out = await CC.post(`${api}/vouchers/${vid}/promote`, {});
      renderActionBar(out.code || C.OK,
        `凭证 ${out.voucher && out.voucher.voucher_no} 已升正：双写 ${out.refreshed_count} 条新目标，旧目标进只读归档`);
      CC.flash(`升正成功（${out.code}）：凝乳与压榨目标已一致`, false);
      await refreshAll();
      if (out.curd) selectCurd(out.curd.id);
    } catch (ex) {
      renderActionBar(ex.code || C.MISSING, ex.message);
      CC.flash(ex, true);
      await loadVouchers().catch(() => {});
      await loadWater({ keepBar: true }).catch(() => {});
    } finally {
      btn.disabled = false;
    }
  }

  // ---------------- 绑定 / 启动 ----------------
  function bind() {
    CC.wireChrome();
    $("btn-refresh").onclick = () => refreshAll().catch((e) => CC.flash(e, true));
    $("btn-water-refresh").onclick = () => refreshAll().catch((e) => CC.flash(e, true));
    $("btn-voucher-refresh").onclick = () => loadVouchers().catch((e) => CC.flash(e, true));
    $("water-filter").onchange = (e) => { state.filter = e.target.value; renderWaterTable(); };
    $("water-curd-select").onchange = () => syncBaseRev();
    $("water-form").onsubmit = submitAtomic;
    $("btn-water-voucher").onclick = submitVoucher;

    // 台账行 / 详情按钮事件委托
    $("water-table").addEventListener("click", (e) => {
      const detailBtn = e.target.closest("[data-detail]");
      if (detailBtn) { selectCurd(detailBtn.getAttribute("data-detail")); return; }
      const row = e.target.closest("tr[data-curd-id]");
      if (row) selectCurd(row.getAttribute("data-curd-id"));
    });
    // 凭证升正事件委托
    $("voucher-box").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-promote]");
      if (btn) promoteVoucher(Number(btn.getAttribute("data-promote")), btn);
    });

    // 原有：本工序直接写入 curd_cut（不含含水字段）
    $("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await CC.post(api, body);
        CC.flash(title + "已写入", false);
        e.target.reset();
        await refreshAll();
      } catch (ex) { CC.flash(ex, true); }
    };
    $("btn-cross").onclick = async () => {
      try {
        const ref = $("cross-ref").value.trim();
        const out = await CC.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        $("cross-out").textContent = JSON.stringify(out, null, 2);
        CC.renderReadiness($("readiness-box"), out.readiness);
      } catch (ex) { CC.flash(ex, true); }
    };
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        const me = await CC.boot(title);
        state.role = me ? me.role : null;
        renderVouchers();
        await refreshAll();
      } catch (e) { CC.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
