/* Painel do ADMINISTRADOR — todos os dados vêm das APIs dos três nós (via Nó 1). */
const { api, esc, money, date, badge, short, toast } = GSB;
const me = GSB.requireRole("ADMIN");
document.getElementById("u-name").textContent = me.full_name;

let clientsCache = [];
let txFilter = "";

function info(title, html) {
  document.getElementById("info-title").textContent = title;
  document.getElementById("info-body").innerHTML = html;
  bootstrap.Modal.getOrCreateInstance("#infoModal").show();
}
const pre = (obj) => `<pre class="code">${esc(typeof obj === "string" ? obj : JSON.stringify(obj, null, 2))}</pre>`;

function showUnavailable(list) {
  const box = document.getElementById("unavailable");
  if (list && list.length) {
    box.innerHTML = `<i class="bi bi-exclamation-octagon"></i> <b>Dados parciais</b> — nós indisponíveis:<br>${list.map(esc).join("<br>")}`;
    box.classList.remove("d-none");
  } else box.classList.add("d-none");
}

function clusterPills(nodes) {
  document.getElementById("cluster-pills").innerHTML = Object.values(nodes || {}).map(n =>
    `<span class="badge bg-white text-dark border"><span class="dot ${esc(n.status)}"></span> ${esc(n.node)}</span>`).join("");
}

// ------------------------------------------------------------------ dashboard
function stat(label, value, icon, color) {
  return `<div class="col-6 col-xl-3"><div class="card stat h-100"><div class="d-flex justify-content-between">
    <div><div class="label">${label}</div><div class="value">${value}</div></div>
    <div class="icon" style="background:${color}1a;color:${color}"><i class="bi ${icon}"></i></div></div></div></div>`;
}

async function loadDashboard() {
  const d = await api("/api/admin/dashboard");
  showUnavailable(d.unavailable);
  clusterPills(d.nodes);
  const t = d.transactions;
  const vol = d.volume.map(v => money(v.total, v.currency)).join("<br>") || "0,00";
  document.getElementById("dash-stats").innerHTML =
    stat("Clientes", d.clients, "bi-people", "#13315c") +
    stat("Contas bancárias", d.accounts, "bi-wallet2", "#1d7874") +
    stat("Transacções", t.total, "bi-arrow-left-right", "#6f42c1") +
    stat("Volume concluído", `<span style="font-size:1rem">${vol}</span>`, "bi-cash-stack", "#c9a227") +
    stat("Aprovadas", t.committed, "bi-check-circle", "#198754") +
    stat("Pendentes", t.pending, "bi-hourglass-split", "#fd7e14") +
    stat("Rejeitadas", t.aborted, "bi-x-circle", "#dc3545") +
    stat("Entre regiões", t.cross_region, "bi-globe2", "#0dcaf0") +
    (d.operations ? stat("Depósitos", d.operations.deposits, "bi-box-arrow-in-down", "#198754") +
      stat("Levantamentos", d.operations.withdrawals, "bi-box-arrow-up", "#dc3545") +
      stat("Via M-Pesa/e-Mola", d.operations.mobile, "bi-phone", "#6f42c1") +
      stat("Operações revertidas/rejeitadas", d.operations.rejected, "bi-arrow-counterclockwise", "#fd7e14") : "");

  // gráfico 14 dias
  const days = [];
  for (let i = 13; i >= 0; i--) { const dt = new Date(Date.now() - i * 864e5); days.push(dt.toISOString().slice(0, 10)); }
  const by = {};
  d.daily.forEach(r => { by[r.day] = by[r.day] || { ok: 0, ko: 0, pd: 0 };
    by[r.day][r.status === "COMMITTED" ? "ok" : r.status === "ABORTED" ? "ko" : "pd"] += Number(r.n); });
  const max = Math.max(1, ...days.map(x => by[x] ? by[x].ok + by[x].ko + by[x].pd : 0));
  document.getElementById("chart").innerHTML = days.map(x => {
    const v = by[x] || { ok: 0, ko: 0, pd: 0 };
    const seg = (n, c) => n ? `<div class="seg ${c}" style="height:${n / max * 150}px" title="${n}"></div>` : "";
    return `<div class="col-bar" title="${x}: ${v.ok} concluídas, ${v.ko} rejeitadas, ${v.pd} pendentes">${seg(v.ok, "ok")}${seg(v.ko, "ko")}${seg(v.pd, "pd")}</div>`;
  }).join("");
  document.getElementById("chart-labels").innerHTML = days.map(x => `<span>${x.slice(8)}</span>`).join("");

  document.getElementById("dash-regions").innerHTML = Object.entries(d.regions).map(([r, s]) => `
    <div class="mb-3"><div class="d-flex justify-content-between"><b>${esc(GSB.regionLabel(r))}</b><span class="small-muted">${s.accounts} contas · ${s.clients} clientes</span></div>
    <div class="fs-5 fw-bold text-gsb">${money(s.total_balance, s.currency)}</div>
    <div class="small-muted">reservado em 2PC: ${money(s.total_reserved, s.currency)} · ${s.movements} movimentos</div></div>`).join("")
    || `<span class="text-danger">Sem dados regionais</span>`;
  document.getElementById("dash-nodes").innerHTML = Object.values(d.nodes).map(n => `
    <tr><td><span class="dot ${esc(n.status)}"></span> ${esc(n.node)}</td><td>${badge(n.status)}</td>
    <td class="small-muted">${n.latency_ms} ms</td><td class="small-muted">${date(n.last_check)}</td></tr>`).join("");
  document.getElementById("dash-alerts").innerHTML = d.recent_alerts.map(a => `
    <tr><td class="small">${date(a.ts)}</td><td>${badge(a.severity)}</td><td class="small">${esc(a.message)}</td></tr>`).join("")
    || `<tr><td class="text-muted text-center py-3">Sem alertas</td></tr>`;
}

// ------------------------------------------------------------------ clientes
async function loadClients() {
  const d = await api("/api/admin/clients");
  showUnavailable(d.unavailable);
  clientsCache = d.clients;
  renderClients();
}
function renderClients() {
  const q = document.getElementById("c-filter").value.toLowerCase();
  document.getElementById("c-body").innerHTML = clientsCache
    .filter(c => !q || [c.full_name, c.email, c.account_number].join(" ").toLowerCase().includes(q))
    .map(c => `<tr><td>${esc(c.full_name)}</td><td class="small">${esc(c.email)}</td><td>${esc(GSB.regionLabel(c.region))}</td>
      <td class="mono">${esc(c.account_number || (c.regional_available ? "—" : "nó indisponível"))}</td>
      <td class="text-end">${money(c.balance, c.currency)}</td><td>${badge(c.status)}</td><td class="small">${date(c.last_login_at)}</td>
      <td class="text-nowrap"><button class="btn btn-sm btn-outline-secondary" onclick="editClient('${esc(c.id)}')"><i class="bi bi-pencil"></i></button>
      ${c.account_number ? `<button class="btn btn-sm btn-outline-secondary" onclick="showMovements('${esc(c.account_number)}')"><i class="bi bi-list-ul"></i></button>` : ""}</td></tr>`).join("");
}
document.getElementById("c-filter").addEventListener("input", renderClients);

window.editClient = (id) => {
  const c = clientsCache.find(x => x.id === id);
  const f = document.getElementById("edit-form");
  f.id.value = c.id; f.full_name.value = c.full_name; f.email.value = c.email;
  bootstrap.Modal.getOrCreateInstance("#editModal").show();
};
document.getElementById("edit-form").addEventListener("submit", async ev => {
  ev.preventDefault();
  const f = ev.target;
  try {
    await api(`/api/admin/clients/${f.id.value}`, { method: "PATCH", body: { full_name: f.full_name.value, email: f.email.value } });
    bootstrap.Modal.getOrCreateInstance("#editModal").hide();
    toast("Cliente actualizado nos dois nós"); loadClients();
  } catch (e) { toast(e.message, "danger"); }
});
document.getElementById("client-form").addEventListener("submit", async ev => {
  ev.preventDefault();
  const f = ev.target;
  try {
    const r = await api("/api/admin/clients", { method: "POST", body: { full_name: f.full_name.value, email: f.email.value,
      password: f.password.value, region: f.region.value, initial_deposit: Number(f.initial_deposit.value || 0).toFixed(2) } });
    bootstrap.Modal.getOrCreateInstance("#clientModal").hide();
    f.reset();
    toast(`Cliente criado — conta ${r.account.account_number}`); loadClients();
  } catch (e) { toast(e.message, "danger"); }
});

window.showMovements = async (number) => {
  try {
    const d = await api(`/api/admin/accounts/${encodeURIComponent(number)}/movements`);
    info(`Movimentos ${number} — ${d.account.holder_name}`, `<table class="table table-sm"><thead><tr><th>Data</th><th>Tipo</th><th>Descrição</th><th class="text-end">Montante</th><th class="text-end">Saldo</th></tr></thead><tbody>
      ${d.movements.map(m => `<tr><td class="small">${date(m.created_at)}</td><td>${m.type}</td><td class="small">${esc(m.description || "")}</td>
      <td class="text-end ${GSB.isOutflow(m.type) ? "amount-neg" : "amount-pos"}">${GSB.isOutflow(m.type) ? "−" : "+"}${money(m.amount, m.currency)}</td><td class="text-end">${money(m.balance_after, m.currency)}</td></tr>`).join("")}</tbody></table>`);
  } catch (e) { toast(e.message, "danger"); }
};

// ------------------------------------------------------------------ contas
async function loadAccounts() {
  const d = await api("/api/admin/accounts");
  showUnavailable(d.unavailable);
  document.getElementById("a-body").innerHTML = d.accounts.map(a => `
    <tr><td class="mono">${esc(a.account_number)}</td><td>${esc(a.holder_name)}<div class="small-muted">${esc(a.holder_email)}</div></td>
    <td>${esc(GSB.regionLabel(a.region))}</td><td class="text-end fw-semibold">${money(a.balance, a.currency)}</td>
    <td class="text-end">${money(a.reserved, a.currency)}</td><td>${badge(a.status)}</td><td class="small">${date(a.created_at)}</td>
    <td class="text-nowrap">${a.status === "ACTIVE"
      ? `<button class="btn btn-sm btn-outline-danger" onclick="setAccount('${esc(a.account_number)}','BLOCKED')"><i class="bi bi-lock"></i> Bloquear</button>`
      : `<button class="btn btn-sm btn-outline-success" onclick="setAccount('${esc(a.account_number)}','ACTIVE')"><i class="bi bi-unlock"></i> Activar</button>`}
      <button class="btn btn-sm btn-outline-secondary" onclick="showMovements('${esc(a.account_number)}')"><i class="bi bi-list-ul"></i></button></td></tr>`).join("");
}
window.setAccount = async (n, status) => {
  try { await api(`/api/admin/accounts/${n}`, { method: "PATCH", body: { status } }); toast(`Conta ${n}: ${GSB.STATUS_PT[status]}`); loadAccounts(); }
  catch (e) { toast(e.message, "danger"); }
};

// ------------------------------------------------------------------ transacções
async function loadTransactions() {
  const rows = await api(`/api/admin/transactions${txFilter ? `?status=${txFilter}` : ""}`);
  document.querySelectorAll("#t-filters [data-filter]").forEach(b => {
    const on = b.dataset.filter === txFilter;
    b.className = `btn btn-sm ${on ? "btn-gsb" : "btn-outline-secondary"}`;
  });
  document.getElementById("t-body").innerHTML = rows.map(t => `
    <tr><td class="small">${date(t.created_at)}</td><td>${short(t.id)}</td><td class="small">${esc(t.initiated_by_name)}</td>
    <td class="mono small">${esc(t.source_account)} → ${esc(t.destination_account)}</td>
    <td class="text-end">${money(t.amount, t.source_currency)}</td>
    <td class="text-end">${t.converted_amount ? money(t.converted_amount, t.destination_currency) : "—"}</td>
    <td>${badge(t.status)}${t.failure_reason ? `<div class="small-muted text-truncate" style="max-width:220px" title="${esc(t.failure_reason)}">${esc(t.failure_reason)}</div>` : ""}</td>
    <td class="text-nowrap"><button class="btn btn-sm btn-outline-secondary" onclick="showTx('${esc(t.id)}')"><i class="bi bi-eye"></i></button>
    ${t.integrity_hash ? `<button class="btn btn-sm btn-outline-success" title="Verificar SHA-256" onclick="verifyTx('${esc(t.id)}')"><i class="bi bi-shield-check"></i></button>` : ""}
    ${t.status === "COMMITTED" ? `<button class="btn btn-sm btn-outline-primary" onclick="GSB.downloadReceipt('${esc(t.id)}')"><i class="bi bi-file-earmark-pdf"></i></button>` : ""}</td></tr>`).join("")
    || `<tr><td colspan="8" class="text-center text-muted py-4">Sem transacções.</td></tr>`;
}
document.querySelectorAll("#t-filters [data-filter]").forEach(b => b.addEventListener("click", () => { txFilter = b.dataset.filter; loadTransactions(); }));
document.getElementById("t-recover").addEventListener("click", async () => {
  const s = await api("/api/admin/recovery/run", { method: "POST" });
  toast(`Recuperação: ${s.commit_retried} commits e ${s.abort_retried} aborts retomados, ${s.completed} concluídos`, "info");
  loadTransactions();
});
window.showTx = async (id) => {
  const t = await api(`/api/transfers/${id}`);
  info(`Transacção ${id.slice(0, 8)}…`, `
    <div class="mb-2">${badge(t.status)} ${t.failure_reason ? `<span class="small text-danger">${esc(t.failure_reason)}</span>` : ""}</div>
    <table class="table table-sm"><thead><tr><th>Papel</th><th>Nó</th><th>Conta</th><th class="text-end">Valor</th><th>Estado</th><th>Erro</th></tr></thead><tbody>
    ${t.participants.map(p => `<tr><td>${p.role}</td><td>${esc(p.node)}</td><td class="mono">${esc(p.account_number)}</td><td class="text-end">${money(p.amount, p.currency)}</td><td>${badge(p.state)}</td><td class="small">${esc(p.last_error || "")}</td></tr>`).join("")}
    </tbody></table>${pre(t)}`);
};
window.verifyTx = async (id) => {
  const r = await api(`/api/admin/transactions/${id}/verify`);
  info("Verificação de integridade SHA-256", `<div class="alert alert-${r.valid ? "success" : "danger"}">${r.valid
    ? "Íntegra: o hash do coordenador coincide com o hash guardado e recalculado em cada participante."
    : "Discrepância ou participante indisponível."}</div>${pre(r)}`);
};

// ------------------------------------------------------------------ depósitos e levantamentos
async function loadOperations() {
  const q = new URLSearchParams();
  for (const [k, id] of [["type", "ops-type"], ["channel", "ops-channel"], ["status", "ops-status"]]) {
    const v = document.getElementById(id).value;
    if (v) q.set(k, v);
  }
  const rows = await api(`/api/admin/operations?${q}`);
  document.getElementById("ops-body").innerHTML = rows.map(o => `<tr>
    <td class="small">${date(o.created_at)}</td><td class="small">${esc(o.client_name)}</td><td class="mono small">${esc(o.account_number)}</td>
    <td>${o.type === "DEPOSIT" ? '<span class="text-success">Depósito</span>' : '<span class="text-danger">Levantamento</span>'}</td>
    <td>${esc(GSB.CHANNEL_PT[o.channel])} <span class="small-muted">${esc(o.phone_masked || "")}</span></td>
    <td class="text-end">${money(o.amount, o.currency)}</td>
    <td class="text-end small">${o.external_amount ? money(o.external_amount, "MZN") : "—"}</td>
    <td>${badge(o.status)}${o.failure_reason ? `<div class="small-muted text-truncate" style="max-width:240px" title="${esc(o.failure_reason)}">${esc(o.failure_reason)}</div>` : ""}</td>
    <td class="mono small">${esc(o.provider_reference || (o.withdrawal_code ? "LEV-********" : "—"))}${o.compensation_reference ? `<div class="small-muted">reemb.: ${esc(o.compensation_reference)}</div>` : ""}</td></tr>`).join("")
    || `<tr><td colspan="9" class="text-center text-muted py-4">Sem operações.</td></tr>`;
}
["ops-type", "ops-channel", "ops-status"].forEach(id => document.getElementById(id).addEventListener("change", loadOperations));

// ------------------------------------------------------------------ nós e BD
const HA_ROLE = { PRIMARY: ["UP", "Primária (escrita)"], STANDBY: ["INFO", "Réplica síncrona"], FENCED: ["WARNING", "Isolada"],
  DOWN: ["DOWN", "Em baixo"] };
const HA_EVENT = { FAILOVER: "Failover", PRIMARY_LOST: "Primária perdida", REPLICA_SYNCED: "Redundância reposta",
  REDUNDANCY_LOST: "Redundância perdida", SPLIT_BRAIN_FENCED: "Split-brain isolado", PRIMARY_CHANGED: "Primária mudou" };

function renderHa(h) {
  const s = h.settings;
  document.getElementById("ha-settings").textContent =
    `verificação a cada ${s.check_interval_s}s · failover após ${s.failover_after_s}s sem primária · pedidos esperam até ${s.request_wait_s}s`;
  document.getElementById("ha-cards").innerHTML = Object.values(h.regions).map(r => {
    const status = r.failover_pending ? ["WARNING", "Failover em curso"] : !r.primary ? ["DOWN", "Sem primária"]
      : r.redundant ? ["UP", "Redundante"] : ["WARNING", "Sem redundância"];
    const lf = r.last_failover;
    return `<div class="col-lg-6"><div class="border rounded p-3 h-100">
      <div class="d-flex justify-content-between align-items-center mb-2"><b>${esc(r.label)}</b>${badge(status[0], status[1])}</div>
      <table class="table table-sm small mb-2"><thead><tr><th>Zona</th><th>Aplicação</th><th>Base de dados</th><th>Papel da BD</th></tr></thead><tbody>
      ${r.replicas.map((rep, i) => {
        const dbHost = Object.keys(r.dbs)[i], db = r.dbs[dbHost] || {};
        const role = HA_ROLE[db.role] || ["DOWN", db.role];
        const app = (r.apps[rep.node] || "").startsWith("UP");
        const lag = db.role === "STANDBY" && db.receiver ? ` · ${esc(db.receiver.status || "")}` : "";
        const sync = db.role === "PRIMARY" ? ` · ${esc(db.sync_mode === "SYNC" ? "commit síncrono" : "assíncrono")}` : "";
        return `<tr><td>${rep.zone}</td><td class="mono">${esc(rep.node)} ${badge(app ? "UP" : "DOWN", app ? "Online" : "Offline")}</td>
          <td class="mono">${esc(dbHost)}</td><td>${badge(role[0], role[1])}<span class="small-muted">${sync}${lag}</span></td></tr>`;
      }).join("")}</tbody></table>
      ${lf ? `<div class="small"><i class="bi bi-arrow-repeat"></i> Último failover: ${date(lf.at)} — <b>${esc(lf.to)}</b> promovida
        (${esc(lf.downtime_s)} s sem primária; promoção em ${esc(lf.promote_ms)} ms)</div>` : `<div class="small-muted">Sem failovers.</div>`}
      ${r.split_brain ? `<div class="small text-danger">Duas primárias detectadas: a mais antiga foi isolada.</div>` : ""}
    </div></div>`;
  }).join("");
  document.getElementById("ha-events").innerHTML = h.events.map(e => `<tr><td class="text-nowrap">${date(e.ts)}</td><td>${esc(e.region)}</td>
    <td>${badge(e.severity, HA_EVENT[e.event] || e.event)}</td><td>${esc(e.message)}</td></tr>`).join("")
    || `<tr><td colspan="4" class="text-muted">Sem eventos.</td></tr>`;
}

async function loadNodes() {
  const [n, dbs, h] = await Promise.all([api("/api/admin/nodes"), api("/api/admin/databases"), api("/api/admin/ha")]);
  renderHa(h);
  clusterPills(n.nodes);
  showUnavailable(dbs.unavailable);
  const LABEL = { "node2-europe": "Nó 2 — Europa (réplica A)", "node2-europe-b": "Nó 2 — Europa (réplica B)",
    "node4-africa": "Nó 4 — África (réplica A)", "node4-africa-b": "Nó 4 — África (réplica B)",
    "node3-america": "Nó 3 — América (réplica A)", "node3-america-b": "Nó 3 — América (réplica B)",
    "legacy-java": "Banco parceiro (Java)", "node1-db": "BD central (Nó 1)", "nfs-server": "Servidor NFS (Nó 1)" };
  document.getElementById("n-cards").innerHTML = Object.values(n.nodes).map(x => {
    const d = typeof x.detail === "object" && x.detail ? x.detail : {};
    return `<div class="col-md-6 col-xl-4"><div class="card node-card ${esc(x.status)} h-100"><div class="card-body">
      <div class="d-flex justify-content-between"><b>${esc(LABEL[x.node] || x.node)}</b>${badge(x.status)}</div>
      <div class="small-muted mono">${esc(x.node)}${d.ip ? ` · ${esc(d.ip)}` : ""}</div>
      <div class="small mt-2">Latência: <b>${x.latency_ms} ms</b> · verificado ${date(x.last_check)}</div>
      ${d.uptime_seconds !== undefined ? `<div class="small">Uptime ${Math.round(d.uptime_seconds / 60)} min · ${d.requests} pedidos · NFS ${d.nfs?.mounted ? "montado" : "não montado"}</div>` : ""}
      ${d.chaos && Object.values(d.chaos).some(Boolean) ? `<div class="small text-danger">Modo de falha activo: ${esc(JSON.stringify(d.chaos))}</div>` : ""}
      ${x.error ? `<div class="small text-danger">${esc(x.error)}</div>` : ""}
      <div class="small-muted">Último estado alterado: ${date(x.last_change)}</div></div></div></div>`;
  }).join("");
  const dbCard = (key, title) => {
    const d = dbs[key];
    if (!d) return `<div class="col-md-4"><div class="card node-card DOWN h-100"><div class="card-body"><b>${title}</b><div class="text-danger small">Indisponível</div></div></div></div>`;
    return `<div class="col-md-4"><div class="card node-card UP h-100"><div class="card-body small">
      <div class="d-flex justify-content-between"><b>${title}</b><span class="badge text-bg-success"><i class="bi bi-lock"></i> ${esc(d.tls?.tls_version || "")}</span></div>
      <div class="mono small-muted">${esc(d.database)} @ ${esc(d.server_ip)}</div>
      <div>${esc((d.version || "").split(" on ")[0])} · ${esc(d.size)} · ${d.connections} ligações</div>
      ${d.participants_in_doubt !== undefined ? `<div>Participantes 2PC em dúvida (PREPARED): <b>${d.participants_in_doubt}</b></div>` : ""}
      <div class="mt-1">${(d.tables || []).map(t => `<span class="badge bg-light text-dark border me-1">${esc(t.table)}: ${t.rows}</span>`).join("")}</div>
    </div></div></div>`;
  };
  document.getElementById("db-cards").innerHTML = dbCard("central", "PostgreSQL Central — Nó 1") +
    dbCard("europe", `PostgreSQL Europa — primária ${h.regions.EUROPE.primary || "?"}`) +
    dbCard("america", `PostgreSQL América — primária ${h.regions.AMERICA.primary || "?"}`) +
    dbCard("africa", `PostgreSQL África — primária ${h.regions.AFRICA.primary || "?"}`);
  const c = n.coordinator;
  document.getElementById("n-coord").innerHTML = `
    <div>Transacções em execução: <b>${c.inflight_transactions}</b></div>
    <div>Recuperação automática a cada <b>${c.recovery_interval_s}s</b>; presumed abort após <b>${c.presumed_abort_after_s}s</b> sem decisão.</div>
    <div class="mt-2">Actividade (eventos de auditoria na última hora): ${n.activity_last_hour.map(a => `<span class="badge bg-light text-dark border">${esc(a.node)}: ${a.events}</span>`).join(" ")}</div>
    <div class="mt-2">Rede <code>${esc(n.network.subnet)}</code>:</div>
    <table class="table table-sm mb-0 mt-1">${Object.entries(n.network.dns).map(([h, ip]) => `<tr><td class="mono">${esc(h)}</td><td class="mono">${esc(ip)}</td></tr>`).join("")}</table>`;
  const chaosFor = (region, label, node) => {
    const ch = (n.nodes[node]?.detail || n.nodes[`${node}-b`]?.detail || {}).chaos || {};
    return `<div class="col-md-6"><div class="border rounded p-2"><b>${label}</b>
      <div class="form-check form-switch"><input class="form-check-input" type="checkbox" ${ch.refuse_prepare ? "checked" : ""} onchange="setChaos('${region}', this, 'refuse_prepare')"><label class="form-check-label">Votar NÃO no PREPARE</label></div>
      <div class="form-check form-switch"><input class="form-check-input" type="checkbox" ${ch.fail_commit ? "checked" : ""} onchange="setChaos('${region}', this, 'fail_commit')"><label class="form-check-label">Falhar no COMMIT</label></div>
      <div class="form-check form-switch"><input class="form-check-input" type="checkbox" ${ch.fail_operations ? "checked" : ""} onchange="setChaos('${region}', this, 'fail_operations')"><label class="form-check-label">Indisponível p/ depósitos/levant.</label></div>
      <div class="form-check form-switch"><input class="form-check-input" type="checkbox" ${ch.refuse_operations ? "checked" : ""} onchange="setChaos('${region}', this, 'refuse_operations')"><label class="form-check-label">Recusar depósitos/levant.</label></div></div></div>`;
  };
  document.getElementById("chaos").innerHTML = chaosFor("EUROPE", "Nó 2 — Europa", "node2-europe") + chaosFor("AMERICA", "Nó 3 — América", "node3-america") +
    chaosFor("AFRICA", "Nó 4 — África", "node4-africa");
}
window.setChaos = async (region, el, flag) => {
  const box = el.closest(".border");
  const inputs = box.querySelectorAll("input");
  const body = { region, refuse_prepare: inputs[0].checked, fail_commit: inputs[1].checked,
    fail_operations: inputs[2].checked, refuse_operations: inputs[3].checked };
  try { await api("/api/admin/chaos", { method: "POST", body }); toast(`Modo de falha ${region}: ${JSON.stringify(body)}`, "warning"); }
  catch (e) { toast(e.message, "danger"); el.checked = !el.checked; }
};

// ------------------------------------------------------------------ alertas
async function loadAlerts() {
  const rows = await api("/api/admin/alerts");
  document.getElementById("al-body").innerHTML = rows.map(a => `<tr><td class="small">${date(a.ts)}</td><td>${esc(a.node)}</td>
    <td>${badge(a.severity)}</td><td>${badge(a.status)}</td><td>${esc(a.message)}</td></tr>`).join("")
    || `<tr><td colspan="5" class="text-center text-muted py-4">Sem alertas registados.</td></tr>`;
}
async function refreshAlertCount() {
  try {
    const rows = await api("/api/admin/alerts?limit=50");
    const crit = rows.filter(a => a.severity === "CRITICAL" && Date.now() - new Date(a.ts) < 864e5).length;
    const el = document.getElementById("alert-count");
    el.textContent = crit; el.classList.toggle("d-none", !crit);
  } catch (_) { /* ignorar */ }
}

// ------------------------------------------------------------------ auditoria
async function loadAudit() {
  const src = document.getElementById("au-source").value;
  const cat = document.getElementById("au-cat").value;
  let rows = src === "central"
    ? await api(`/api/admin/audit${cat ? `?category=${cat}` : ""}`)
    : await api(`/api/admin/audit/regional/${src}`);
  if (src !== "central" && cat) rows = rows.filter(r => r.category === cat);
  document.getElementById("au-body").innerHTML = rows.map(r => `<tr>
    <td class="small">${r.id}</td><td class="small text-nowrap">${date(r.ts)}</td><td class="small">${esc(r.node)}</td>
    <td><span class="badge bg-light text-dark border">${esc(r.category)}</span></td><td class="small fw-semibold">${esc(r.action)}</td>
    <td class="small">${esc(r.actor_role || "")} ${r.actor_id ? short(r.actor_id) : ""}</td>
    <td class="small">${esc(r.entity || "")} ${r.entity_id ? `<span class="mono">${esc(String(r.entity_id).slice(0, 14))}</span>` : ""}</td>
    <td class="small"><span class="d-inline-block text-truncate mono" style="max-width:260px" title="${esc(JSON.stringify(r.details))}">${esc(JSON.stringify(r.details))}</span></td>
    <td><span class="mono small-muted" title="${esc(r.record_hash)}">${esc(String(r.record_hash).slice(0, 10))}…</span></td></tr>`).join("");
}
document.getElementById("au-source").addEventListener("change", loadAudit);
document.getElementById("au-cat").addEventListener("change", loadAudit);
document.getElementById("au-verify").addEventListener("click", async () => {
  const r = await api("/api/admin/audit/verify");
  document.getElementById("au-chain").innerHTML = `<div class="alert alert-${r.valid ? "success" : "danger"} py-2">
    ${r.valid ? `<i class="bi bi-shield-check"></i> Cadeia íntegra — ${r.checked} registos verificados. Último hash: <span class="mono">${esc(r.last_hash || "")}</span>`
      : `<i class="bi bi-shield-x"></i> Cadeia ADULTERADA a partir do registo #${r.first_invalid_id}`}</div>`;
});

// ------------------------------------------------------------------ NFS
async function loadNfs() {
  const prefix = document.getElementById("nfs-prefix").value;
  const d = await api(`/api/admin/nfs/files${prefix ? `?prefix=${prefix}` : ""}`);
  const m = d.mount;
  document.getElementById("nfs-mount").innerHTML = `
    <div>Estado: ${m.mounted ? '<span class="badge badge-UP">montado</span>' : '<span class="badge badge-DOWN">não montado</span>'}</div>
    <div>Origem: <span class="mono">${esc(m.source || "—")}</span></div>
    <div>Ponto de montagem: <span class="mono">${esc(m.mount_point)}</span> (tipo ${esc(m.fs_type)})</div>
    <p class="mt-2 mb-0 small-muted">O mesmo export é montado nos Nós 1, 2 e 3 no mesmo caminho: a aplicação acede aos ficheiros
    como locais (transparência de localização).</p>`;
  document.getElementById("nfs-body").innerHTML = d.files.map(f => `<tr><td class="mono small">${esc(f.path)}</td>
    <td class="text-end small">${f.size} B</td><td class="small">${date(f.modified)}</td>
    <td><button class="btn btn-sm btn-link" onclick="viewNfs('${esc(f.path)}')">abrir</button></td></tr>`).join("");
}
document.getElementById("nfs-prefix").addEventListener("change", loadNfs);
window.viewNfs = async (path) => {
  const f = await api(`/api/admin/nfs/file?path=${encodeURIComponent(path)}`);
  const cross = await api(`/api/admin/nfs/cross-check?path=${encodeURIComponent(path)}`, { method: "POST" });
  info(path, `<div class="small mb-2">SHA-256 (lido pelo Nó 1): <span class="mono">${esc(f.sha256)}</span></div>
    ${crossTable(cross)}${pre(f.content)}`);
};
function crossTable(cross) {
  return `<table class="table table-sm"><thead><tr><th>Nó leitor</th><th>Existe</th><th>Tamanho</th><th>SHA-256</th></tr></thead><tbody>
    ${Object.entries(cross).map(([n, c]) => `<tr><td>${esc(n)}</td><td>${c.exists ? '<i class="bi bi-check-circle text-success"></i>' : '<i class="bi bi-x-circle text-danger"></i>'}</td>
    <td>${c.size ?? "—"}</td><td class="mono small">${esc((c.sha256 || c.error || "").slice(0, 32))}</td></tr>`).join("")}</tbody></table>`;
}
document.getElementById("nfs-report").addEventListener("click", async () => {
  const r = await api("/api/admin/reports/generate", { method: "POST" });
  document.getElementById("nfs-cross").innerHTML = `<div class="alert alert-${r.consistent_across_nodes ? "success" : "warning"} py-2">
    Ficheiro <span class="mono">${esc(r.path)}</span> criado pelo Nó 1 ${r.consistent_across_nodes ? "e lido com o mesmo SHA-256 pelos três nós." : "— nem todos os nós o conseguiram ler."}</div>${crossTable(r.read_from_nodes)}`;
  loadNfs();
});

// ------------------------------------------------------------------ banco parceiro (rede interbancária)
async function loadPartner() {
  try {
    const d = await api("/api/admin/interbank/partner");
    const h = d.health, j = d.journal;
    document.getElementById("pt-health").innerHTML = `
      <div class="mb-2">${badge(h.up ? "UP" : "DOWN")} <b>${esc(h.system || "PartnerBank-Legacy")}</b> · ${esc(h.language || "")}</div>
      <dl class="row mb-0">
        <dt class="col-7">Reservas TCC activas</dt><dd class="col-5">${esc(h.heldTransfers ?? "—")}</dd>
        <dt class="col-7">Mensagens na outbox</dt><dd class="col-5">${esc(h.outbox ?? "—")}</dd>
        <dt class="col-7">Eventos no journal</dt><dd class="col-5">${esc(j.entries)}</dd>
        <dt class="col-7">Cadeia SHA-256</dt><dd class="col-5">${j.intact === "true" ? badge("ACTIVE", "Íntegra") : badge("BLOCKED", "Adulterada")}</dd>
        <dt class="col-7">Pedidos atendidos</dt><dd class="col-5">${esc(h.requests ?? "—")}</dd>
      </dl>
      <div class="small-muted mt-2 text-break">Cabeça da cadeia: <span class="mono">${esc((j.head || "").slice(0, 32))}…</span></div>
      ${j.problem ? `<div class="text-danger small">${esc(j.problem)}</div>` : ""}`;
    document.getElementById("p-accounts").innerHTML = d.accounts.map(a => `<tr><td class="mono">${esc(a.accountNumber)}</td>
      <td>${esc(a.holderName)}</td><td>${badge(a.status)}</td><td class="text-end">${money(a.balance, a.currency)}</td>
      <td class="text-end">${Number(a.pendingCredit) > 0 ? `<span class="text-warning fw-semibold">${money(a.pendingCredit, a.currency)}</span>` : "—"}</td></tr>`).join("");
    const sel = document.getElementById("pt-from");
    const keep = sel.value;
    sel.innerHTML = d.accounts.map(a => `<option value="${esc(a.accountNumber)}">${esc(a.accountNumber)} · ${esc(a.holderName)} (${esc(a.currency)})</option>`).join("");
    if (keep) sel.value = keep;
    document.getElementById("pt-chaos-confirm").checked = d.chaos.fail_confirm;
    document.getElementById("pt-journal").innerHTML = j.tail.slice().reverse().map(l => {
      const ev = (l.match(/event=([A-Z_]+)/) || [])[1] || "";
      const seq = (l.match(/^seq=(\d+)/) || [])[1] || "";
      return `<div class="journal-line"><b>#${esc(seq)} ${esc(ev)}</b> ${esc(decodeURIComponent(l.replace(/\+/g, " ")).slice(0, 260))}</div>`;
    }).join("") || `<span class="small-muted">Journal vazio.</span>`;
  } catch (e) {
    document.getElementById("pt-health").innerHTML = `<div class="text-danger">${esc(e.message)}</div>`;
    document.getElementById("p-accounts").innerHTML = "";
  }
  await loadInterbankAll();
}

async function loadInterbankAll() {
  const d = await api("/api/admin/interbank/transfers");
  const s = d.stats;
  document.getElementById("ib-stats").textContent =
    `${s.sent} enviadas · ${s.received} recebidas · ${s.completed} concluídas · ${s.pending} em curso · ${s.compensated} compensadas`;
  document.getElementById("ib-all").innerHTML = d.transfers.map(t => {
    const outb = t.direction === "OUT";
    return `<tr><td class="small">${date(t.created_at)}</td>
      <td class="${outb ? "direction-out" : "direction-in"}">${outb ? "GSB → Parceiro" : "Parceiro → GSB"}</td>
      <td class="mono small">${esc(t.account_number)}<div class="small-muted">${esc(t.holder_name || "")}</div></td>
      <td class="mono small">${esc(t.partner_account)}<div class="small-muted">${esc(t.partner_holder || "")}</div></td>
      <td class="text-end small">${money(t.total, t.currency)}${Number(t.fee) > 0 ? `<div class="small-muted">comissão ${money(t.fee, t.currency)}</div>` : ""}</td>
      <td class="text-end small">${t.partner_amount ? money(t.partner_amount, t.partner_currency) : "—"}</td>
      <td>${badge(t.status)}${t.failure_reason ? `<div class="small-muted text-truncate" style="max-width:260px" title="${esc(t.failure_reason)}">${esc(t.failure_reason)}</div>` : ""}</td>
      <td class="mono small">${esc(t.partner_reference || "—")}</td></tr>`;
  }).join("") || `<tr><td colspan="8" class="text-center text-muted py-4">Sem transferências interbancárias.</td></tr>`;
}

document.getElementById("pt-refresh").addEventListener("click", loadPartner);

document.getElementById("pt-sim-form").addEventListener("submit", async ev => {
  ev.preventDefault();
  const btn = ev.submitter; if (btn) btn.disabled = true;
  try {
    const r = await api("/api/admin/interbank/simulate-inbound", { method: "POST", body: {
      from_account: document.getElementById("pt-from").value, to_account: document.getElementById("pt-to").value,
      amount: Number(document.getElementById("pt-amount").value).toFixed(2), description: document.getElementById("pt-desc").value || null } });
    const p = r.partner_transfer, g = r.gsb_transfer;
    document.getElementById("p-result").innerHTML = `
      <div class="alert alert-${p.state === "DELIVERED" ? "success" : p.state === "PENDING_DELIVERY" ? "warning" : "danger"} py-2">
        <b>${esc(p.id)}</b> no parceiro: ${badge(p.state)} — ${esc(p.reason)}${p.lastError ? `<div class="small">Última tentativa: ${esc(p.lastError)}</div>` : ""}</div>
      ${g ? `<div class="mb-2">No GSB: ${badge(g.status)} <span class="mono small">${esc(g.id)}</span> — creditado <b>${money(g.total, g.currency)}</b>
        (${money(g.partner_amount, g.partner_currency)} @ ${esc(g.exchange_rate)})${g.failure_reason ? `<div class="small text-danger">${esc(g.failure_reason)}</div>` : ""}</div>`
        : `<div class="mb-2 small-muted">Ainda não registada no GSB (fica na outbox do parceiro até ser entregue).</div>`}
      <h6 class="small">Pedido XML (Nó 1 → Java)</h6>${pre(r.request_xml)}
      <h6 class="small">Resposta XML (Java → Nó 1)</h6>${pre(r.response_xml)}`;
    toast(p.state === "DELIVERED" ? "Transferência do parceiro entregue ao GSB" : `Parceiro: ${GSB.STATUS_PT[p.state] || p.state}`,
      p.state === "DELIVERED" ? "success" : "warning");
    loadPartner();
  } catch (e) { toast(e.message, "danger"); }
  finally { if (btn) btn.disabled = false; }
});

document.getElementById("pt-chaos-confirm").addEventListener("change", async ev => {
  try {
    const r = await api("/api/admin/interbank/chaos", { method: "POST", body: { fail_confirm: ev.target.checked } });
    toast(`Falha no CONFIRM do parceiro: ${r.fail_confirm ? "activa" : "desligada"}`, r.fail_confirm ? "warning" : "success");
  } catch (e) { toast(e.message, "danger"); ev.target.checked = !ev.target.checked; }
});

document.getElementById("pt-reconcile").addEventListener("click", async () => {
  try {
    const r = await api("/api/admin/interbank/reconcile", { method: "POST" });
    const s = r.summary;
    const problems = r.items.filter(i => i.result !== "MATCHED");
    document.getElementById("pt-recon").innerHTML = `<div class="p-3 border-bottom">
      <div class="alert alert-${r.consistent ? "success" : "danger"} py-2 mb-2">
        <b>${r.consistent ? "Livros consistentes" : "Divergências encontradas"}</b> — ${s.MATCHED} conferem · ${s.MISMATCH} divergências ·
        ${s.IN_FLIGHT} em curso · ${s.PARTNER_ONLY} só no parceiro (sem movimento de dinheiro).
        ${r.nfs_path ? `<div class="small">Relatório no NFS: <span class="mono">${esc(r.nfs_path)}</span> · SHA-256 ${esc(r.sha256.slice(0, 16))}…</div>` : ""}</div>
      <h6 class="small">Posição líquida de liquidação (net settlement)</h6>
      <table class="table table-sm w-auto"><thead><tr><th>Moeda</th><th class="text-end">GSB deve ao parceiro</th><th class="text-end">Parceiro deve ao GSB</th><th class="text-end">Saldo líquido</th></tr></thead><tbody>
      ${r.settlement.map(x => `<tr><td>${esc(x.currency)}</td><td class="text-end">${money(x.gsb_owes_partner)}</td><td class="text-end">${money(x.partner_owes_gsb)}</td>
        <td class="text-end fw-bold ${Number(x.net) < 0 ? "amount-neg" : "amount-pos"}">${money(x.net)} ${Number(x.net) < 0 ? "(GSB paga)" : Number(x.net) > 0 ? "(GSB recebe)" : ""}</td></tr>`).join("")
        || `<tr><td colspan="4" class="text-muted">Sem movimentos liquidáveis.</td></tr>`}</tbody></table>
      ${problems.length ? `<details><summary class="small">Itens não conferidos (${problems.length})</summary><table class="table table-sm small mt-2"><tbody>
        ${problems.map(i => `<tr><td class="mono">${esc((i.partner_id || "").slice(0, 18))}</td><td>${esc(i.direction)}</td><td>${i.gsb_status ? badge(i.gsb_status) : "—"}</td>
        <td>${i.partner_state ? badge(i.partner_state) : "—"}</td><td>${badge(i.result)}</td><td>${esc(i.note)}</td></tr>`).join("")}</tbody></table></details>` : ""}
    </div>`;
    toast(r.consistent ? "Reconciliação concluída: livros consistentes" : "Reconciliação: há divergências", r.consistent ? "success" : "danger");
  } catch (e) { toast(e.message, "danger"); }
});

document.getElementById("p-form").addEventListener("submit", async ev => {
  ev.preventDefault();
  try {
    const r = await api("/api/partner/validate", { method: "POST", body: {
      account_number: document.getElementById("p-acc").value, holder_name: document.getElementById("p-holder").value } });
    const v = r.response;
    document.getElementById("p-result").innerHTML = `
      <div class="alert alert-${v.valid === "true" ? "success" : "warning"} py-2"><b>${v.valid === "true" ? "Conta válida" : "Conta inválida"}</b> — ${esc(v.reason)}
      ${v.nameCheck ? ` · ${badge(v.nameCheck)}` : ""} <span class="small-muted">(${r.latency_ms} ms)</span></div>
      <h6 class="small">Pedido XML (Python → Java)</h6>${pre(r.request_xml)}
      <h6 class="small">Resposta XML (Java → Python)</h6>${pre(r.response_xml)}
      <h6 class="small">Convertido para JSON</h6>${pre(v)}`;
  } catch (e) { toast(e.message, "danger"); }
});

// ------------------------------------------------------------------ utilizadores
async function loadUsers() {
  const rows = await api("/api/admin/users");
  document.getElementById("us-body").innerHTML = rows.map(u => `<tr><td>${esc(u.full_name)}</td><td class="small">${esc(u.email)}</td>
    <td><span class="badge ${u.role === "ADMIN" ? "bg-dark" : "bg-secondary"}">${u.role}</span></td><td>${esc(GSB.regionLabel(u.region))}</td>
    <td>${badge(u.status)}</td><td class="small">${date(u.created_at)}</td><td class="small">${date(u.last_login_at)}</td>
    <td>${u.id === me.id ? "" : u.status === "ACTIVE"
      ? `<button class="btn btn-sm btn-outline-danger" onclick="setUser('${esc(u.id)}','BLOCKED')">Bloquear</button>`
      : `<button class="btn btn-sm btn-outline-success" onclick="setUser('${esc(u.id)}','ACTIVE')">Activar</button>`}</td></tr>`).join("");
}
window.setUser = async (id, status) => {
  try { await api(`/api/admin/users/${id}`, { method: "PATCH", body: { status } }); toast(`Utilizador ${GSB.STATUS_PT[status].toLowerCase()}`); loadUsers(); }
  catch (e) { toast(e.message, "danger"); }
};
document.getElementById("admin-form").addEventListener("submit", async ev => {
  ev.preventDefault();
  const f = ev.target;
  try {
    await api("/api/admin/users", { method: "POST", body: { full_name: f.full_name.value, email: f.email.value, password: f.password.value } });
    bootstrap.Modal.getOrCreateInstance("#adminModal").hide(); f.reset(); toast("Administrador criado"); loadUsers();
  } catch (e) { toast(e.message, "danger"); }
});


// ------------------------------------------------------------------ NÓS (Europa, África, América)
const NODE_THEME = { europa: { icon: "bi-globe-europe-africa", cls: "node-eu", flag: "EUR" },
  africa: { icon: "bi-globe-europe-africa", cls: "node-af", flag: "MZN" }, america: { icon: "bi-globe-americas", cls: "node-am", flag: "USD" } };
const REGION_PT = { EUROPE: "Europa", AFRICA: "África", AMERICA: "América" };
const NODE_OF_REGION = { EUROPE: "europa", AFRICA: "africa", AMERICA: "america" };
let clusterTimer = null;
const pending = {};

async function loadCluster() {
  clearInterval(clusterTimer);
  await renderCluster();
  clusterTimer = setInterval(() => {
    if (document.getElementById("sec-cluster").classList.contains("active")) renderCluster().catch(() => {});
    else clearInterval(clusterTimer);
  }, 2500);
}

function nodeState(n) {
  if (pending[n.key] && pending[n.key] !== n.power) return ["busy", pending[n.key] === "ON" ? "A ligar…" : "A desligar…"];
  if (n.busy) return ["busy", n.busy === "ligar" ? "A ligar…" : "A desligar…"];
  return n.power === "ON" ? ["on", "Activo"] : n.power === "OFF" ? ["off", "Desligado"] : ["partial", "Parcial"];
}

async function renderCluster() {
  const d = await api("/api/admin/cluster");
  const q = d.quorum;
  document.getElementById("cl-quorum").innerHTML = `
    <div class="small text-uppercase opacity-75">Quórum etcd</div>
    <div class="quorum-dots">${Object.entries(q.members).map(([m, s]) =>
      `<span class="qdot ${s === "UP" ? "up" : "down"}" title="${esc(m)}: ${esc(s)}"></span>`).join("")}</div>
    <div class="fw-semibold">${q.healthy}/3 membros · ${q.quorum ? '<span class="text-success-emphasis">maioria OK</span>' : '<span class="text-danger">SEM QUÓRUM</span>'}</div>`;
  document.getElementById("cl-nodes").innerHTML = ["europa", "africa", "america"].map(k => {
    const n = d.nodes[k], t = NODE_THEME[k], [st, stLabel] = nodeState(n);
    const on = n.power === "ON";
    const serving = n.serving.map(r => `<span class="rchip ${r === n.home ? "home" : "guest"}">${REGION_PT[r]}${r === n.home ? "" : " · temporário"}</span>`).join("")
      || `<span class="small-muted">nenhuma</span>`;
    const replica = n.replica_of.map(r => `<span class="rchip replica">${REGION_PT[r]}</span>`).join("") || `<span class="small-muted">nenhuma</span>`;
    const takeover = n.serving.filter(r => r !== n.home);
    return `<div class="col-lg-4"><div class="node-card2 ${t.cls} ${st}">
      <div class="nc-head">
        <div class="d-flex align-items-center gap-2"><i class="bi ${t.icon} nc-icon"></i>
          <div><div class="nc-title">${esc(n.label)}</div><div class="nc-sub">${esc(n.home_label)} · ${t.flag}</div></div></div>
        <span class="nc-status ${st}"><span class="pulse"></span>${stLabel}</span>
      </div>
      <div class="nc-body">
        ${takeover.length ? `<div class="takeover"><i class="bi bi-lightning-charge-fill"></i> A assumir as contas de <b>${takeover.map(r => REGION_PT[r]).join(", ")}</b></div>` : ""}
        <div class="nc-row"><span>Primária de</span><div>${serving}</div></div>
        <div class="nc-row"><span>Réplica síncrona de</span><div>${replica}</div></div>
        <div class="nc-row"><span>Voto no quórum</span><div>${badge(n.etcd === "UP" ? "UP" : "DOWN", n.etcd === "UP" ? "etcd activo" : "etcd em baixo")}</div></div>
        <div class="nc-containers">${n.containers.map(c => `<span class="cdot ${c.state === "running" ? "up" : "down"}" title="${esc(c.status)}"></span><span class="mono">${esc(c.name.replace("gsb-", ""))}</span>`).join("")}</div>
      </div>
      <div class="nc-foot">
        <button class="btn btn-power ${on ? "btn-off" : "btn-on"}" ${st === "busy" ? "disabled" : ""} onclick="powerNode('${k}', ${!on})">
          ${st === "busy" ? '<span class="spinner-border spinner-border-sm"></span>' : `<i class="bi bi-power"></i>`} ${on ? "Desligar nó" : "Ligar nó"}</button>
        <span class="small-muted">${n.running ?? "?"}/${n.total ?? "?"} contentores</span>
      </div></div></div>`;
  }).join("");
  document.getElementById("cl-regions").innerHTML = ["EUROPE", "AFRICA", "AMERICA"].map(r => {
    const x = d.regions[r];
    const state = !x.available ? (x.failover_pending ? ["WARNING", "Failover em curso"] : ["DOWN", "Indisponível"])
      : x.temporary ? ["WARNING", "Servida temporariamente"] : x.in_sync.length ? ["UP", "Normal · redundante"] : ["WARNING", "Sem redundância"];
    return `<tr><td><b>${REGION_PT[r]}</b> <span class="small-muted">${esc(x.currency)}</span></td>
      <td>${x.primary_node ? `<b>${esc(x.primary_node)}</b>${x.temporary ? ` <span class="small-muted">(origem: ${esc(x.home_node)})</span>` : ""}<div class="small-muted mono">${esc(x.primary)}</div>` : "—"}</td>
      <td class="small">${x.in_sync.map(h => `<span class="mono">${esc(h)}</span>`).join(", ") || '<span class="text-warning">nenhuma</span>'}</td>
      <td>${x.epoch ?? "—"}</td><td>${badge(state[0], state[1])}</td></tr>`;
  }).join("");
  const EV = { FAILOVER: ["bi-arrow-left-right", "warn"], FAILBACK: ["bi-arrow-counterclockwise", "ok"], PRIMARY_LOST: ["bi-x-octagon", "bad"],
    REPLICA_SYNCED: ["bi-check2-circle", "ok"], REDUNDANCY_LOST: ["bi-exclamation-triangle", "warn"], NO_QUORUM: ["bi-slash-circle", "bad"],
    QUORUM_OK: ["bi-people", "ok"], SPLIT_BRAIN_FENCED: ["bi-shield-lock", "bad"], PRIMARY_CHANGED: ["bi-arrow-repeat", "warn"] };
  document.getElementById("cl-events").innerHTML = d.events.map(e => {
    const [ic, cls] = EV[e.event] || ["bi-info-circle", "ok"];
    return `<div class="tl-item ${cls}"><i class="bi ${ic}"></i><div><div class="small-muted">${date(e.ts)} · ${REGION_PT[e.region] || e.region}</div>${esc(e.message)}</div></div>`;
  }).join("") || `<div class="small-muted">Sem ocorrências. Desligue um nó para ver o failover.</div>`;
}

window.powerNode = async (key, on) => {
  pending[key] = on ? "ON" : "OFF";
  try {
    await api(`/api/admin/cluster/${key}/power`, { method: "POST", body: { on } });
    toast(on ? `A ligar o nó… a réplica volta a sincronizar e a distribuição normal é reposta automaticamente.`
             : `A desligar o nó… o failover acontece em ~10 s e outro nó assume as suas contas.`, on ? "success" : "warning");
  } catch (e) { delete pending[key]; toast(e.message, "danger"); }
  setTimeout(() => delete pending[key], 15000);
  renderCluster().catch(() => {});
};

const show = GSB.setupSections({ dashboard: loadDashboard, cluster: loadCluster, clients: loadClients, accounts: loadAccounts,
  transactions: loadTransactions, operations: loadOperations, nodes: loadNodes, alerts: loadAlerts, audit: loadAudit, nfs: loadNfs,
  partner: loadPartner, users: loadUsers });
refreshAlertCount();
setInterval(refreshAlertCount, 15000);
setInterval(() => { if (document.getElementById("sec-dashboard").classList.contains("active")) loadDashboard().catch(() => {}); }, 15000);
