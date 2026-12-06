/* 奶酪成熟窖 · 复核附页（review）：独立核联引，消费 gate 水联引对账 + 凭证 + 归档 */
(function () {
  const C = window.CC_WATER_CODES;
  const $ = (id) => document.getElementById(id);
  const state = { role: null, gate: null, vouchers: [], archive: [] };

  async function loadAll() {
    const [gate, vResp, aResp] = await Promise.all([
      CC.get("/api/gate/water-sync"),
      CC.get("/api/curds/water-vouchers"),
      CC.get("/api/curds/target-archive")
    ]);
    state.gate = gate;
    state.vouchers = vResp.items || [];
    state.archive = aResp.items || [];
    renderProgress(gate);
    renderCounts(gate);
    renderSurfaces(gate);
    renderFindings(gate);
    renderCurds(gate);
    renderPresses(gate);
    renderVouchers();
    renderArchive();
  }

  function renderProgress(g) {
    CC.renderWaterProgress($("review-progress"), {
      code: g.code,
      green: g.green,
      text: g.summary_zh || (g.green ? "含水联引全部一致" : "存在含水联引红项")
    });
    $("review-summary").textContent = `对账生成时间 ${g.generated_at} · 稳定总码 ${g.code}`;
  }

  function renderCounts(g) {
    const c = g.counts || {};
    $("review-counts").innerHTML = `<div class="count-tiles">
      <div class="tile ${c.red ? "t-red" : "t-ok"}"><span class="n">${c.red || 0}</span><span class="l">红项</span></div>
      <div class="tile t-red"><span class="n">${c.missing_refresh || 0}</span><span class="l">缺刷</span></div>
      <div class="tile t-warn"><span class="n">${c.target_stale || 0}</span><span class="l">目标旧</span></div>
      <div class="tile t-warn"><span class="n">${c.vouchers_pending || 0}</span><span class="l">凭证待升正</span></div>
      <div class="tile"><span class="n">${c.vouchers_total || 0}</span><span class="l">凭证总数</span></div>
    </div>`;
  }

  function renderSurfaces(g) {
    const s = g.surfaces || {};
    $("review-surfaces").innerHTML = `<div class="surface-grid">` +
      ["curds_svc", "presses_svc", "cave_gate"].map((name) => {
        const x = s[name] || {};
        return `<div class="surface-card">
          <h3>${CC.esc(name)}</h3>
          <p>${CC.codeChip(x.code || (x.green ? C.OK : g.code))}</p>
          <p style="margin:6px 0 0">${x.green ? '<span class="chip ok">绿</span>' : `<span class="chip warn">红 ${x.red || 0} 项</span>`}</p>
        </div>`;
      }).join("") + `</div>`;
  }

  function renderFindings(g) {
    const items = g.findings || [];
    if (!items.length) { $("review-findings").innerHTML = '<p class="chip ok">无 findings：联引完整</p>'; return; }
    $("review-findings").innerHTML = `<table><thead><tr><th>代码</th><th>判定面</th><th>引用</th><th>说明</th></tr></thead><tbody>` +
      items.map((f) => `<tr>
        <td>${CC.codeChip(f.code)}</td>
        <td><span class="chip warn">${CC.esc(f.surface || "")}</span></td>
        <td>${CC.esc(f.ref || f.curd_no || "")}</td>
        <td class="muted">${CC.esc(f.detail || "")}</td>
      </tr>`).join("") + `</tbody></table>`;
  }

  function renderCurds(g) {
    const items = g.curds || [];
    if (!items.length) { $("review-curds").innerHTML = '<p class="muted">暂无凝乳记录</p>'; return; }
    $("review-curds").innerHTML = `<table><thead><tr><th>ID</th><th>凝乳批号</th><th>正式含水</th><th>rev</th><th>对账码</th><th>状态</th><th>判定理由</th></tr></thead><tbody>` +
      items.map((v) => `<tr>
        <td>${v.curd_id}</td><td><b>${CC.esc(v.curd_no || "")}</b></td>
        <td>${v.curd_water_pct == null ? "未登记" : CC.esc(v.curd_water_pct) + "%"}</td>
        <td>${v.water_rev || 0}</td>
        <td>${CC.codeChip(v.code)}</td>
        <td>${CC.esc(v.state || "")}</td>
        <td class="muted">${CC.esc(v.reason || "")}</td>
      </tr>`).join("") + `</tbody></table>`;
  }

  function renderPresses(g) {
    const items = g.presses || [];
    if (!items.length) { $("review-presses").innerHTML = '<p class="muted">暂无压榨目标</p>'; return; }
    $("review-presses").innerHTML = `<table><thead><tr><th>压榨ID</th><th>压榨单</th><th>凝乳批号</th><th>目标含水</th><th>目标rev</th><th>归档</th><th>对账码</th><th>说明</th></tr></thead><tbody>` +
      items.map((t) => `<tr>
        <td>${t.press_id}</td><td>${CC.esc(t.press_no || "")}</td><td>${CC.esc(t.curd_no || "")}</td>
        <td>${t.target_water_pct == null ? "空" : CC.esc(t.target_water_pct) + "%"}</td>
        <td>${t.target_sync_rev || 0}</td>
        <td>${t.archived ? '<span class="chip">已归档</span>' : "在役"}</td>
        <td>${CC.codeChip(t.code)}</td>
        <td class="muted">${CC.esc(t.reason || "")}</td>
      </tr>`).join("") + `</tbody></table>`;
  }

  function renderVouchers() {
    const box = $("review-vouchers");
    if (!state.vouchers.length) { box.innerHTML = '<p class="muted">暂无凭证（乙案改水意图会物化到 water_change_voucher）</p>'; return; }
    const canWrite = state.role === "dispatcher";
    box.innerHTML = `<table><thead><tr><th>凭证号</th><th>凝乳</th><th>旧→新含水</th><th>状态</th><th>事由</th><th>时间</th><th>升正</th></tr></thead><tbody>` +
      state.vouchers.map((v) => {
        const pending = v.status === "待升正";
        const action = pending
          ? (canWrite ? `<button type="button" class="btn-mini" data-review-promote="${v.id}">升正</button>` : '<span class="muted">只读</span>')
          : '<span class="muted">已闭环</span>';
        return `<tr>
          <td><code>${CC.esc(v.voucher_no)}</code></td>
          <td>#${v.curd_id} ${CC.esc(v.curd_no || "")}</td>
          <td>${CC.esc(v.old_water_pct)}→<b>${CC.esc(v.new_water_pct)}</b>%</td>
          <td>${pending ? '<span class="chip warn">凭证待升正</span>' : `<span class="chip ok">${CC.esc(v.status)}</span>`}</td>
          <td class="muted" style="max-width:240px">${CC.esc(v.reason || "")}</td>
          <td class="muted">${CC.esc(v.created_at || "")}</td>
          <td>${action}</td>
        </tr>`;
      }).join("") + `</tbody></table>`;
  }

  function renderArchive() {
    const box = $("review-archive");
    if (!state.archive.length) { box.innerHTML = '<p class="muted">暂无只读归档的旧目标</p>'; return; }
    box.innerHTML = `<table><thead><tr><th>压榨ID</th><th>压榨单</th><th>凝乳批号</th><th>归档目标含水</th><th>来源rev</th><th>原因</th><th>read_only</th><th>时间</th></tr></thead><tbody>` +
      state.archive.map((a) => `<tr>
        <td>${a.press_id}</td><td>${CC.esc(a.press_no || "")}</td><td>${CC.esc(a.curd_no || "")}</td>
        <td><b>${CC.esc(a.archived_target_water_pct)}%</b></td><td>${a.source_sync_rev || 0}</td>
        <td>${CC.esc(a.reason || "")}</td><td>${a.read_only === 1 || a.read_only === true ? "1（只读）" : CC.esc(String(a.read_only))}</td>
        <td class="muted">${CC.esc(a.created_at || "")}</td>
      </tr>`).join("") + `</tbody></table>`;
  }

  async function promote(vid, btn) {
    btn.disabled = true;
    try {
      const out = await CC.post(`/api/curds/vouchers/${vid}/promote`, {});
      CC.flash(`凭证升正成功（${out.code}）：双写 ${out.refreshed_count} 条目标，旧目标归档`, false);
      await loadAll();
    } catch (ex) {
      CC.flash(ex, true);
      await loadAll().catch(() => {});
    } finally {
      btn.disabled = false;
    }
  }

  function bind() {
    CC.wireChrome();
    $("btn-review-refresh").onclick = () => loadAll().catch((e) => CC.flash(e, true));
    $("review-vouchers").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-review-promote]");
      if (btn) promote(Number(btn.getAttribute("data-review-promote")), btn);
    });
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        const me = await CC.boot("复核附页");
        state.role = me ? me.role : null;
        renderVouchers();
        await loadAll();
      } catch (e) { CC.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
