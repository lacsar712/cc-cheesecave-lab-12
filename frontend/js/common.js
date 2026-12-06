/* 奶酪成熟窖 · 全站共用脚本（cheesecave-12 含水联引同码契约） */
window.CC_WATER_CODES = {
  OK: "CC-WATER-SYNC-OK",                 // 凝乳含水与压榨目标引用同值同版本
  UNSET: "CC-WATER-UNSET",                // 凝乳尚未登记含水（中性）
  MISSING: "CC-WATER-REFRESH-MISSING",    // 缺刷：未刷新到在役压榨目标（甲案拒写码）
  STALE: "CC-WATER-TARGET-STALE",         // 目标旧：值不一致/版本落后（假绿现场）
  CONFLICT: "CC-WATER-REV-CONFLICT",      // 两席抢改水版本冲突
  VOUCHER_PENDING: "CC-WATER-VOUCHER-PENDING",   // 乙案凭证待升正
  VOUCHER_CLOSED: "CC-WATER-VOUCHER-CLOSED"      // 凭证已升正/不可重复操作
};

window.CC = {
  tokenKey: "cheesecave_token",
  WATER_CODES: window.CC_WATER_CODES,
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (_) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (_) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Cheesecave-Token"] = token;
    return h;
  },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (_) {}
        this.setToken("");
        location.href = "/login";
      };
    }
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (_) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return null; }
    window.CC_ME = me.user;
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "dispatcher") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = .5;
        el.querySelectorAll("input,button,select").forEach(i => i.disabled = true);
      });
    }
    this.renderChainHint();
    return me.user;
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = '<span class="chip ok">当前无阻断提示</span>';
        return;
      }
      box.innerHTML = `<p class="muted">共 ${data.count} 条</p><ul>` +
        data.items.slice(0, 12).map(i => `<li><span class="chip warn">${this.esc(i.kind)}</span> ${this.esc(i.ref)} · ${this.esc(i.text)}</li>`).join("") +
        "</ul>";
    }).catch((e) => { box.textContent = e.message || String(e); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    el.innerHTML = `<p>${this.esc(readiness.summary_zh || "")}</p>` + (readiness.checks || []).map(c =>
      `<div class="chip ${c.ok ? "ok" : "warn"}">${this.esc(c.title)}: ${c.ok ? "可继续" : "阻断"}</div> <span class="muted">${this.esc(c.detail)}</span><br/>`
    ).join("");
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const err = new Error(data.error || ("HTTP " + r.status));
      err.status = r.status;
      err.code = data.code || data.reject_code || "";
      err.payload = data;
      throw err;
    }
    return data;
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      // 稳定拒写码透传给调用方：列表 / 详情 / 进度条共用同一 code
      const err = new Error(data.error || ("HTTP " + r.status));
      err.status = r.status;
      err.code = data.code || data.reject_code || "";
      err.rejectCode = data.reject_code || data.code || "";
      err.payload = data;
      throw err;
    }
    return data;
  },
  async api(method, url, body) {
    if (method === "GET") return this.get(url);
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  },
  codeTone(code) {
    const C = this.WATER_CODES;
    if (code === C.OK || code === C.UNSET) return "ok";
    if (code === C.VOUCHER_PENDING) return "warn";
    if (code === C.MISSING || code === C.STALE || code === C.CONFLICT || code === C.VOUCHER_CLOSED) return "err";
    return "muted";
  },
  codeLabel(code) {
    const map = {
      [this.WATER_CODES.OK]: "联引一致",
      [this.WATER_CODES.UNSET]: "未登记含水",
      [this.WATER_CODES.MISSING]: "缺刷拒写",
      [this.WATER_CODES.STALE]: "目标旧·假绿",
      [this.WATER_CODES.CONFLICT]: "版本冲突",
      [this.WATER_CODES.VOUCHER_PENDING]: "凭证待升正",
      [this.WATER_CODES.VOUCHER_CLOSED]: "凭证已关闭"
    };
    return map[code] || (code ? code : "无码");
  },
  codeChip(code, extraClass) {
    if (!code) return '<span class="code-chip code-muted">无码</span>';
    return `<span class="code-chip code-${this.codeTone(code)} ${extraClass || ""}" title="${this.esc(code)}">` +
      `<b>${this.esc(this.codeLabel(code))}</b><code>${this.esc(code)}</code></span>`;
  },
  /** 进度条：同一 code 驱动条色 / 文案 / 码片，列表、详情、进度条同码拒写。 */
  renderWaterProgress(el, opts) {
    if (!el) return;
    opts = opts || {};
    const code = opts.code || "";
    const tone = code ? this.codeTone(code) : (opts.green === true ? "ok" : opts.green === false ? "err" : "idle");
    const pct = opts.progressPct != null ? Number(opts.progressPct)
      : (tone === "ok" ? 100 : tone === "warn" ? 55 : tone === "err" ? 18 : 0);
    const text = opts.text || this.codeLabel(code);
    el.className = "water-progress wp-" + tone + (opts.cls ? " " + opts.cls : "");
    el.innerHTML =
      '<div class="wp-track"><div class="wp-fill" style="width:' + Math.max(0, Math.min(100, pct)) + '%"></div></div>' +
      '<div class="wp-meta">' +
        (code ? this.codeChip(code) : '<span class="code-chip code-muted">未判定</span>') +
        '<span class="wp-text">' + this.esc(text) + "</span>" +
      "</div>";
  },
  renderTable(el, rows, prefer) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class=\"muted\">暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? [...new Set([...prefer, ...Object.keys(rows[0])])] : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map(k => `<th>${this.esc(k)}</th>`).join("") + "</tr></thead><tbody>" +
      rows.map(r => "<tr>" + keys.map(k => `<td>${r[k] ?? ""}</td>`).join("") + "</tr>").join("") + "</tbody></table>";
  },
  flash(msg, err) {
    const bar = document.getElementById("flash-bar");
    if (!bar) { alert(msg && msg.message ? msg.message : msg); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!err);
    bar.textContent = String(msg && msg.message ? msg.message : msg);
  }
};
CC.wireChrome();
