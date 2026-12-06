/* 奶酪成熟窖 · 压榨成型（含水目标引用只读就绪度面；无假绿写口） */
(function () {
  const api = "/api/presses";
  const title = "压榨成型";
  const C = window.CC_WATER_CODES;
  const $ = (id) => document.getElementById(id);

  async function refreshGeneric() {
    const rows = await CC.get(api);
    CC.renderTable($("data-table"), rows.items || [], ["id", "press_no", "curd_no", "status", "target_water_pct", "target_sync_code", "note"]);
    const sum = await CC.get(api + "/summary");
    $("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  async function refreshReadiness() {
    const [rd, gate] = await Promise.all([
      CC.get(api + "/target-readiness"),
      CC.get("/api/gate/water-sync")
    ]);
    const items = rd.items || [];
    // 进度条取 presses_svc 面自己的汇总码（三面独立判定，不借用 curds 面绿色）
    const ps = (gate.surfaces && gate.surfaces.presses_svc) || { green: gate.green, code: gate.code };
    CC.renderWaterProgress($("press-water-progress"), {
      code: ps.code || gate.code,
      green: ps.green,
      text: ps.green
        ? `压榨面 ${items.length} 条目标引用全部与凝乳含水同值同版本`
        : `压榨面仍有 ${ps.red || items.filter((i) => !i.green).length} 条目标引用未联引一致（${ps.code || gate.code}）；状态流转不能刷绿`
    });

    if (!items.length) {
      $("press-readiness").innerHTML = '<p class="muted">暂无压榨记录</p>';
      return;
    }
    const trs = items.map((it) => `<tr>
      <td>${it.press_id}</td>
      <td><b>${CC.esc(it.press_no || "")}</b></td>
      <td>${CC.esc(it.curd_no || "")}</td>
      <td><span class="chip">${CC.esc(it.press_status || "")}</span></td>
      <td>${it.curd_water_pct == null ? '<span class="muted">凝乳未登记</span>' : CC.esc(it.curd_water_pct) + "%<br/><span class='muted'>rev " + (it.curd_water_rev || 0) + "</span>"}</td>
      <td>${it.target_water_pct == null ? '<span class="chip code-err">目标空·未刷</span>' : CC.esc(it.target_water_pct) + "%<br/><span class='muted'>rev " + (it.target_sync_rev || 0) + "</span>"}</td>
      <td>${CC.codeChip(it.code)}</td>
      <td class="muted" style="max-width:340px">${CC.esc(it.reason || "")}</td>
    </tr>`).join("");
    $("press-readiness").innerHTML = `<table>
      <thead><tr><th>ID</th><th>压榨单</th><th>凝乳批号</th><th>压榨状态</th><th>凝乳含水（新）</th><th>目标引用（旧）</th><th>就绪码</th><th>对账说明</th></tr></thead>
      <tbody>${trs}</tbody></table>`;
  }

  async function refreshAll() {
    await Promise.all([refreshGeneric(), refreshReadiness()]);
  }

  function bind() {
    CC.wireChrome();
    $("btn-refresh").onclick = () => refreshAll().catch((e) => CC.flash(e, true));
    $("btn-readiness-refresh").onclick = () => refreshReadiness().catch((e) => CC.flash(e, true));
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
      try { await CC.boot(title); await refreshAll(); }
      catch (e) { CC.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
