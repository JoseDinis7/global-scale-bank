/* Painel do CLIENTE — todos os dados vêm da API (Nó 1 -> nó regional do cliente). */
const { api, esc, money, date, badge, short, toast } = GSB;
const me = GSB.requireRole("CLIENT");
let accounts = [];
let rates = [];
let idemKey = GSB.uuid();
let pending = null;

document.getElementById("u-name").textContent = me.full_name;
document.getElementById("u-region").textContent = GSB.regionLabel(me.region);

async function loadAccounts() {
  accounts = await api("/api/client/accounts");
  return accounts;
}

// ------------------------------------------------------------------ dashboard
async function loadDashboard() {
  const d = await api("/api/client/dashboard");
  accounts = d.accounts;
  const a = accounts[0];
  document.getElementById("home-node").textContent = `Servido por: ${d.home_node}`;
  if (a) {
    document.getElementById("d-balance").textContent = money(a.available, a.currency);
    document.getElementById("d-number").textContent = `Conta ${a.account_number}`;
    document.getElementById("d-status").innerHTML = GSB.STATUS_PT[a.status];
    document.getElementById("d-extra").textContent =
      `Saldo contabilístico ${money(a.balance, a.currency)}` + (Number(a.reserved) > 0 ? ` · reservado ${money(a.reserved, a.currency)}` : "");
  }
  const s = d.transfer_stats;
  document.getElementById("s-total").textContent = s.total;
  document.getElementById("s-ok").textContent = s.committed;
  document.getElementById("s-pend").textContent = s.pending;
  document.getElementById("s-ko").textContent = s.aborted;
  document.getElementById("d-moves").innerHTML = d.recent_movements.map(m => `
    <tr><td class="small">${date(m.created_at)}</td><td>${esc(m.description || m.type)}</td>
    <td class="text-end ${GSB.isOutflow(m.type) ? "amount-neg" : "amount-pos"}">${GSB.isOutflow(m.type) ? "−" : "+"}${money(m.amount, m.currency)}</td>
    <td class="text-end small">${money(m.balance_after, m.currency)}</td></tr>`).join("")
    || `<tr><td colspan="4" class="text-center text-muted py-4">Sem movimentos.</td></tr>`;
}

// ------------------------------------------------------------------ transferir
async function loadTransfer() {
  if (!accounts.length) await loadAccounts();
  if (!rates.length) rates = await api("/api/exchange-rates");
  const sel = document.getElementById("tf-source");
  sel.innerHTML = accounts.map(a => `<option value="${esc(a.account_number)}" data-cur="${esc(a.currency)}">
    ${esc(a.account_number)} — ${money(a.available, a.currency)} disponível</option>`).join("");
  document.getElementById("tf-cur").textContent = accounts[0]?.currency || "";
  document.getElementById("tf-key").textContent = idemKey;
}

let destInfo = null;
async function checkDestination() {
  const info = document.getElementById("tf-dest-info");
  const n = document.getElementById("tf-dest").value.trim().toUpperCase();
  destInfo = null;
  if (!n) return null;
  try {
    destInfo = await api(`/api/accounts/lookup/${encodeURIComponent(n)}`);
    info.innerHTML = `<i class="bi bi-check-circle text-success"></i> ${esc(destInfo.holder)} · ${esc(destInfo.node)} · ${esc(destInfo.currency)} ${destInfo.status !== "ACTIVE" ? badge(destInfo.status) : ""}`;
  } catch (e) {
    info.innerHTML = `<i class="bi bi-x-circle text-danger"></i> ${esc(e.message)}`;
  }
  updateFx();
  return destInfo;
}

function updateFx() {
  const fx = document.getElementById("tf-fx");
  const src = accounts.find(a => a.account_number === document.getElementById("tf-source").value);
  const amount = Number(document.getElementById("tf-amount").value);
  if (!src || !destInfo || destInfo.currency === src.currency || !amount) { fx.classList.add("d-none"); return; }
  const r = rates.find(x => x.base_currency === src.currency && x.quote_currency === destInfo.currency);
  if (!r) return;
  fx.classList.remove("d-none");
  fx.innerHTML = `<i class="bi bi-currency-exchange"></i> Taxa <b>${esc(r.rate)}</b> ${esc(src.currency)}→${esc(destInfo.currency)}
    <span class="badge text-bg-warning">valor de demonstração</span><br>
    O destinatário recebe ≈ <b>${money(amount * Number(r.rate), destInfo.currency)}</b> (valor final calculado pelo coordenador).`;
}

document.getElementById("tf-check").addEventListener("click", checkDestination);
document.getElementById("tf-dest").addEventListener("change", checkDestination);
document.getElementById("tf-amount").addEventListener("input", updateFx);
document.getElementById("tf-source").addEventListener("change", e => {
  document.getElementById("tf-cur").textContent = e.target.selectedOptions[0].dataset.cur; updateFx();
});

document.getElementById("tf-form").addEventListener("submit", async ev => {
  ev.preventDefault();
  const amount = document.getElementById("tf-amount").value;
  if (!(Number(amount) > 0)) return toast("Indique um montante superior a zero", "warning");
  if (!destInfo) await checkDestination();
  if (!destInfo) return toast("Conta de destino inválida", "danger");
  const src = document.getElementById("tf-source").value;
  pending = { source_account: src, destination_account: destInfo.account_number, amount: Number(amount).toFixed(2),
    description: document.getElementById("tf-desc").value || null, idempotency_key: idemKey };
  const cur = document.getElementById("tf-cur").textContent;
  document.getElementById("confirm-body").innerHTML = `
    <dl class="row mb-0">
      <dt class="col-5">De</dt><dd class="col-7 mono">${esc(src)}</dd>
      <dt class="col-5">Para</dt><dd class="col-7"><span class="mono">${esc(destInfo.account_number)}</span><br><span class="small-muted">${esc(destInfo.holder)} · ${esc(destInfo.node)}</span></dd>
      <dt class="col-5">Montante</dt><dd class="col-7 fw-bold">${money(pending.amount, cur)}</dd>
      <dt class="col-5">Descrição</dt><dd class="col-7">${esc(pending.description || "—")}</dd>
    </dl>`;
  bootstrap.Modal.getOrCreateInstance("#confirmModal").show();
});

/** Fecha uma janela modal e espera que a animação termine. */
function closeModal(selector) {
  const el = document.querySelector(selector);
  return new Promise(resolve => {
    if (!el.classList.contains("show")) return resolve();
    el.addEventListener("hidden.bs.modal", () => resolve(), { once: true });
    bootstrap.Modal.getOrCreateInstance(el).hide();
    setTimeout(resolve, 600);   // salvaguarda
  });
}

document.getElementById("confirm-btn").addEventListener("click", async () => {
  // fecha a janela já (evita a corrida "hide durante a animação de abertura" do Bootstrap)
  await closeModal("#confirmModal");
  const btnSubmit = document.getElementById("tf-submit");
  btnSubmit.disabled = true;
  document.getElementById("tf-result").innerHTML = `<div class="text-center py-3"><span class="spinner-border spinner-border-sm"></span> A executar Two-Phase Commit…</div>`;
  let tx;
  try {
    tx = await api("/api/transfers", { method: "POST", body: pending });
  } catch (e) {
    tx = e.body && e.body.status ? e.body : null;   // 409 = transacção registada mas rejeitada (ABORTED)
    if (!tx) { toast(e.message, "danger"); document.getElementById("tf-result").innerHTML = ""; }
  } finally {
    btnSubmit.disabled = false;
  }
  if (!tx) return;   // erro de validação: a mesma chave pode ser reutilizada numa nova tentativa
  renderResult(tx);
  if (tx.status === "COMMITTED") toast("Transferência concluída com sucesso");
  else if (tx.status === "ABORTED") toast(`Transferência rejeitada: ${tx.failure_reason}`, "danger");
  else toast("Transferência aprovada; confirmação final em curso", "warning");
  idemKey = GSB.uuid();       // novo pedido => nova chave
  document.getElementById("tf-key").textContent = idemKey;
  document.getElementById("tf-form").reset();
  document.getElementById("tf-dest-info").textContent = "Contas GSB-EU-… (Europa) ou GSB-US-… (América).";
  destInfo = null;
  document.getElementById("tf-fx").classList.add("d-none");
  await loadAccounts();
  loadTransfer();
});

function participantsTable(tx) {
  return `<table class="table table-sm mb-0"><thead><tr><th>Papel</th><th>Nó</th><th>Conta</th><th class="text-end">Valor</th><th>Estado</th></tr></thead><tbody>
    ${(tx.participants || []).map(p => `<tr><td>${p.role === "DEBIT" ? "Débito" : "Crédito"}</td><td>${esc(p.node)}</td>
      <td class="mono">${esc(p.account_number)}</td><td class="text-end">${money(p.amount, p.currency)}</td>
      <td>${badge(p.state)}${p.last_error ? `<div class="small-muted">${esc(p.last_error)}</div>` : ""}</td></tr>`).join("")}
    </tbody></table>`;
}

function renderResult(tx) {
  document.getElementById("tf-result").innerHTML = `
    <div class="border rounded p-3">
      <div class="d-flex justify-content-between mb-2"><b>Resultado</b>${badge(tx.status)}</div>
      ${tx.failure_reason ? `<div class="alert alert-${tx.status === "ABORTED" ? "danger" : "warning"} py-2 small">${esc(tx.failure_reason)}</div>` : ""}
      ${participantsTable(tx)}
      <div class="mt-2 small-muted">SHA-256: <span class="mono">${esc(tx.integrity_hash || "—")}</span></div>
      ${tx.status === "COMMITTED" ? `<button class="btn btn-sm btn-outline-primary mt-2" onclick="GSB.downloadReceipt('${esc(tx.id)}')"><i class="bi bi-file-earmark-pdf"></i> Comprovativo</button>` : ""}
    </div>`;
}

// ------------------------------------------------------------------ movimentos
async function loadMovements() {
  if (!accounts.length) await loadAccounts();
  const a = accounts[0];
  const d = await api(`/api/client/accounts/${encodeURIComponent(a.account_number)}/movements`);
  document.getElementById("m-title").textContent = `Movimentos da conta ${a.account_number} (${a.currency})`;
  const TYPES = GSB.MOVEMENT_PT;
  document.getElementById("m-body").innerHTML = d.movements.map(m => `
    <tr><td class="small">${date(m.created_at)}</td><td>${esc(GSB.movementLabel(m) || TYPES[m.type])}</td><td>${esc(m.description || "")}</td>
    <td class="mono">${esc(m.counterparty_account || "—")}</td>
    <td class="text-end ${GSB.isOutflow(m.type) ? "amount-neg" : "amount-pos"}">${GSB.isOutflow(m.type) ? "−" : "+"}${money(m.amount, m.currency)}</td>
    <td class="text-end">${money(m.balance_after, m.currency)}</td>
    <td>${m.global_tx_id ? `<button class="btn btn-sm btn-link" onclick="showTx('${esc(m.global_tx_id)}')">detalhes</button>` : ""}</td></tr>`).join("")
    || `<tr><td colspan="7" class="text-center text-muted py-4">Sem movimentos.</td></tr>`;
}
document.getElementById("m-refresh").addEventListener("click", loadMovements);

// ------------------------------------------------------------------ transferências
async function loadTransfers() {
  const rows = await api("/api/transfers");
  document.getElementById("t-body").innerHTML = rows.map(t => `
    <tr><td class="small">${date(t.created_at)}</td><td>${short(t.id)}</td><td class="mono">${esc(t.destination_account)}</td>
    <td class="text-end">${money(t.amount, t.source_currency)}</td>
    <td class="text-end">${t.converted_amount ? money(t.converted_amount, t.destination_currency) : "—"}</td>
    <td>${badge(t.status)}</td>
    <td class="text-nowrap"><button class="btn btn-sm btn-outline-secondary" onclick="showTx('${esc(t.id)}')"><i class="bi bi-eye"></i></button>
    ${t.status === "COMMITTED" ? `<button class="btn btn-sm btn-outline-primary" onclick="GSB.downloadReceipt('${esc(t.id)}')"><i class="bi bi-file-earmark-pdf"></i></button>` : ""}</td></tr>`).join("")
    || `<tr><td colspan="7" class="text-center text-muted py-4">Ainda não efectuou transferências.</td></tr>`;
}

async function showTx(id) {
  try {
    const t = await api(`/api/transfers/${id}`);
    document.getElementById("tx-body").innerHTML = `
      <div class="d-flex justify-content-between mb-3"><span class="mono">${esc(t.id)}</span>${badge(t.status)}</div>
      ${t.failure_reason ? `<div class="alert alert-warning py-2">${esc(t.failure_reason)}</div>` : ""}
      <dl class="row">
        <dt class="col-sm-4">Ordenante</dt><dd class="col-sm-8">${esc(t.initiated_by_name)}</dd>
        <dt class="col-sm-4">Origem</dt><dd class="col-sm-8 mono">${esc(t.source_account)} (${esc(GSB.regionLabel(t.source_region))})</dd>
        <dt class="col-sm-4">Destino</dt><dd class="col-sm-8 mono">${esc(t.destination_account)} (${esc(GSB.regionLabel(t.destination_region))})</dd>
        <dt class="col-sm-4">Montante enviado</dt><dd class="col-sm-8">${money(t.amount, t.source_currency)}</dd>
        <dt class="col-sm-4">Taxa de câmbio</dt><dd class="col-sm-8">${esc(t.exchange_rate || "—")} ${t.rate_is_demo ? '<span class="badge text-bg-warning">demonstração</span>' : ""}</dd>
        <dt class="col-sm-4">Montante recebido</dt><dd class="col-sm-8">${money(t.converted_amount, t.destination_currency)}</dd>
        <dt class="col-sm-4">Descrição</dt><dd class="col-sm-8">${esc(t.description || "—")}</dd>
        <dt class="col-sm-4">Pedido</dt><dd class="col-sm-8">${date(t.created_at)}</dd>
        <dt class="col-sm-4">Decisão 2PC</dt><dd class="col-sm-8">${date(t.decided_at)}</dd>
        <dt class="col-sm-4">Concluída</dt><dd class="col-sm-8">${date(t.completed_at)}</dd>
        <dt class="col-sm-4">Idempotência</dt><dd class="col-sm-8 mono">${esc(t.idempotency_key)}</dd>
        <dt class="col-sm-4">SHA-256</dt><dd class="col-sm-8 mono text-break">${esc(t.integrity_hash || "—")}</dd>
      </dl>
      <h6>Participantes do Two-Phase Commit</h6>${participantsTable(t)}
      ${t.status === "COMMITTED" ? `<button class="btn btn-gsb mt-3" onclick="GSB.downloadReceipt('${esc(t.id)}')"><i class="bi bi-file-earmark-pdf"></i> Descarregar comprovativo</button>` : ""}`;
    bootstrap.Modal.getOrCreateInstance("#txModal").show();
  } catch (e) { toast(e.message, "danger"); }
}
window.showTx = showTx;

// ------------------------------------------------------------------ perfil
async function loadProfile() {
  const p = await api("/api/client/profile");
  const id = p.identity;
  document.getElementById("p-data").innerHTML = `
    <dl class="row mb-0">
      <dt class="col-5">Nome</dt><dd class="col-7">${esc(id.full_name)}</dd>
      <dt class="col-5">Email</dt><dd class="col-7">${esc(id.email)}</dd>
      <dt class="col-5">ID de cliente</dt><dd class="col-7 mono">${esc(id.id)}</dd>
      <dt class="col-5">Região</dt><dd class="col-7">${esc(GSB.regionLabel(id.region))}</dd>
      <dt class="col-5">Estado</dt><dd class="col-7">${badge(id.status)}</dd>
      <dt class="col-5">Cliente desde</dt><dd class="col-7">${date(id.created_at)}</dd>
      <dt class="col-5">Último acesso</dt><dd class="col-7">${date(id.last_login_at)}</dd>
      <dt class="col-5">Conta</dt><dd class="col-7 mono">${esc(accounts[0]?.account_number || "")}</dd>
    </dl>`;
  document.getElementById("p-nodes").innerHTML = `
    <p><i class="bi bi-shield-lock"></i> <b>Credenciais</b> (hash PBKDF2-SHA256) e emissão do JWT: <b>Nó 1 — Central</b>.</p>
    <p><i class="bi bi-database"></i> <b>Perfil, conta, saldo e movimentos</b>: base de dados PostgreSQL do <b>${esc(p.home_node.label)}</b>
      (${esc(p.home_node.node)}), moeda ${esc(p.home_node.currency)}.</p>
    <p class="mb-0"><i class="bi bi-key"></i> O seu token é validado de forma independente pelo nó regional
      (perfil regional criado em ${date(p.regional_profile.created_at)}).</p>`;
}

document.querySelectorAll("[data-goto]").forEach(el => el.addEventListener("click", ev => {
  ev.preventDefault(); document.querySelector(`[data-section="${el.dataset.goto}"]`).click();
}));

// ------------------------------------------------------------------ depositar / levantar
let opKey = GSB.uuid();
let opPending = null;
const PHONE_HINT = { MPESA: "Número M-Pesa (começa por 84 ou 85).", EMOLA: "Número e-Mola (começa por 86 ou 87)." };
const opType = () => document.querySelector("input[name=op-type]:checked").value;
const opChannel = () => document.querySelector("input[name=op-channel]:checked").value;

function updateOpForm() {
  const dep = opType() === "DEPOSIT";
  const ch = opChannel();
  document.getElementById("op-channel-label").textContent = dep ? "De onde quer depositar?" : "Para onde quer levantar?";
  document.getElementById("op-phone-box").classList.toggle("d-none", ch === "CASH");
  document.getElementById("op-phone-hint").textContent = PHONE_HINT[ch] || "";
  document.getElementById("op-submit").className = `btn ${dep ? "btn-success" : "btn-danger"}`;
  document.getElementById("op-submit").innerHTML = dep ? '<i class="bi bi-box-arrow-in-down"></i> Depositar'
    : '<i class="bi bi-box-arrow-up"></i> Levantar';
  updateOpFx();
}

function updateOpFx() {
  const fx = document.getElementById("op-fx");
  const a = accounts[0];
  const amount = Number(document.getElementById("op-amount").value);
  const r = rates.find(x => a && x.base_currency === a.currency && x.quote_currency === "MZN");
  if (opChannel() === "CASH" || !amount || !r) { fx.classList.add("d-none"); return; }
  const mzn = amount * Number(r.rate);
  const dep = opType() === "DEPOSIT";
  fx.classList.remove("d-none");
  fx.innerHTML = `<i class="bi bi-currency-exchange"></i> A carteira ${GSB.CHANNEL_PT[opChannel()]} opera em meticais:
    ${dep ? "serão debitados" : "serão creditados"} ≈ <b>${money(mzn, "MZN")}</b> na carteira
    (taxa ${esc(r.rate)} ${esc(a.currency)}→MZN <span class="badge text-bg-warning">demonstração</span>).`;
}

async function loadCash() {
  if (!accounts.length) await loadAccounts();
  if (!rates.length) rates = await api("/api/exchange-rates");
  const a = accounts[0];
  document.getElementById("op-account").value = `${a.account_number} — disponível ${money(a.available, a.currency)}`;
  document.getElementById("op-cur").textContent = a.currency;
  document.getElementById("op-key").textContent = opKey;
  updateOpForm();
  await loadOperations();
}

async function loadOperations() {
  const rows = await api("/api/client/operations");
  document.getElementById("op-body").innerHTML = rows.map(o => `
    <tr><td class="small">${date(o.created_at)}</td>
    <td>${o.type === "DEPOSIT" ? '<span class="text-success"><i class="bi bi-box-arrow-in-down"></i> Depósito</span>'
      : '<span class="text-danger"><i class="bi bi-box-arrow-up"></i> Levantamento</span>'}</td>
    <td>${esc(GSB.CHANNEL_PT[o.channel])} ${o.phone_masked ? `<span class="small-muted">${esc(o.phone_masked)}</span>` : ""}</td>
    <td class="text-end">${money(o.amount, o.currency)}</td>
    <td class="text-end small">${o.external_amount ? money(o.external_amount, "MZN") : "—"}</td>
    <td>${badge(o.status)}${o.failure_reason ? `<div class="small-muted text-truncate" style="max-width:220px" title="${esc(o.failure_reason)}">${esc(o.failure_reason)}</div>` : ""}</td>
    <td class="mono small">${esc(o.withdrawal_code || o.provider_reference || "—")}</td>
    <td>${o.status === "COMPLETED" ? `<button class="btn btn-sm btn-outline-primary" title="Comprovativo"
      onclick="GSB.downloadFile('/api/client/operations/${esc(o.id)}/receipt','comprovativo-operacao-${esc(o.id)}.pdf')"><i class="bi bi-file-earmark-pdf"></i></button>` : ""}</td></tr>`).join("")
    || `<tr><td colspan="8" class="text-center text-muted py-4">Ainda não fez depósitos nem levantamentos.</td></tr>`;
}

document.querySelectorAll("input[name=op-type], input[name=op-channel]").forEach(el => el.addEventListener("change", updateOpForm));
document.getElementById("op-amount").addEventListener("input", updateOpFx);
document.getElementById("op-wallet-btn").addEventListener("click", async () => {
  try {
    const w = await api(`/api/client/wallet?channel=${opChannel()}&phone=${encodeURIComponent(document.getElementById("op-phone").value)}`);
    toast(`Carteira ${GSB.CHANNEL_PT[w.channel]} ${w.phone}: ${money(w.balance, "MZN")} (simulado)`, "info");
  } catch (e) { toast(e.message, "danger"); }
});

document.getElementById("op-form").addEventListener("submit", ev => {
  ev.preventDefault();
  const amount = Number(document.getElementById("op-amount").value);
  if (!(amount > 0)) return toast("Indique um montante superior a zero", "warning");
  const a = accounts[0];
  const ch = opChannel();
  const phone = document.getElementById("op-phone").value.trim();
  if (ch !== "CASH" && !phone) return toast("Indique o número de telemóvel", "warning");
  opPending = { account_number: a.account_number, type: opType(), channel: ch, amount: amount.toFixed(2),
    phone: ch === "CASH" ? null : phone, idempotency_key: opKey };
  const dep = opPending.type === "DEPOSIT";
  document.getElementById("op-modal-title").textContent = dep ? "Confirmar depósito" : "Confirmar levantamento";
  document.getElementById("op-modal-body").innerHTML = `
    <dl class="row mb-0">
      <dt class="col-5">Operação</dt><dd class="col-7">${dep ? "Depósito" : "Levantamento"}</dd>
      <dt class="col-5">${dep ? "Origem" : "Destino"}</dt><dd class="col-7">${esc(GSB.CHANNEL_PT[ch])} ${ch !== "CASH" ? `<span class="mono">${esc(phone)}</span>` : "(balcão/ATM)"}</dd>
      <dt class="col-5">Conta</dt><dd class="col-7 mono">${esc(a.account_number)}</dd>
      <dt class="col-5">Montante</dt><dd class="col-7 fw-bold">${money(opPending.amount, a.currency)}</dd>
    </dl>
    ${ch !== "CASH" ? `<div class="alert alert-secondary small mt-3 mb-0"><i class="bi bi-phone"></i> Num serviço real, receberia no telemóvel um pedido de confirmação com o PIN da carteira.
      Neste protótipo a confirmação do operador é <b>simulada</b>. O Global-Scale Bank nunca pede o PIN da sua carteira.</div>` : ""}`;
  bootstrap.Modal.getOrCreateInstance("#opModal").show();
});

document.getElementById("op-confirm").addEventListener("click", async () => {
  await closeModal("#opModal");
  const btnSubmit = document.getElementById("op-submit");
  btnSubmit.disabled = true;
  document.getElementById("op-result").innerHTML = `<div class="text-center py-3"><span class="spinner-border spinner-border-sm"></span> A processar…</div>`;
  let op;
  try {
    op = await api("/api/client/operations", { method: "POST", body: opPending });
  } catch (e) {
    op = e.body && e.body.status ? e.body : null;   // 409 = operação registada mas rejeitada/revertida
    if (!op) { toast(e.message, "danger"); document.getElementById("op-result").innerHTML = ""; }
  } finally {
    btnSubmit.disabled = false;
  }
  if (!op) return;
  renderOpResult(op);
  const dep = op.type === "DEPOSIT";
  if (op.status === "COMPLETED") toast(dep ? "Depósito concluído" : "Levantamento concluído");
  else if (op.status === "FAILED") toast(`Operação rejeitada: ${op.failure_reason}`, "danger");
  else if (op.status === "COMPENSATED") toast(`Operação revertida: ${op.failure_reason}`, "warning");
  else toast("Operação em processamento; será concluída automaticamente", "warning");
  opKey = GSB.uuid();
  document.getElementById("op-amount").value = "";
  await loadAccounts();
  loadCash();
});

function renderOpResult(o) {
  document.getElementById("op-result").innerHTML = `
    <div class="border rounded p-3">
      <div class="d-flex justify-content-between mb-2"><b>${o.type === "DEPOSIT" ? "Depósito" : "Levantamento"} — ${esc(GSB.CHANNEL_PT[o.channel])}</b>${badge(o.status)}</div>
      ${o.failure_reason ? `<div class="alert alert-${o.status === "FAILED" ? "danger" : "warning"} py-2 small">${esc(o.failure_reason)}</div>` : ""}
      <div>Montante: <b>${money(o.amount, o.currency)}</b>${o.external_amount ? ` · carteira: ${money(o.external_amount, "MZN")}` : ""}</div>
      ${o.provider_reference ? `<div>Referência do operador: <span class="mono">${esc(o.provider_reference)}</span> <span class="small-muted">(simulada)</span></div>` : ""}
      ${o.withdrawal_code ? `<div class="mt-2 p-2 bg-light border rounded text-center">Código de levantamento<br><span class="fs-4 mono fw-bold">${esc(o.withdrawal_code)}</span><div class="small-muted">apresente-o no balcão ou ATM</div></div>` : ""}
      ${o.balance_after ? `<div>Saldo após: <b>${money(o.balance_after, o.currency)}</b></div>` : ""}
      <div class="mt-2 small-muted">SHA-256: <span class="mono">${esc(o.integrity_hash)}</span></div>
      ${o.status === "COMPLETED" ? `<button class="btn btn-sm btn-outline-primary mt-2" onclick="GSB.downloadFile('/api/client/operations/${esc(o.id)}/receipt','comprovativo-operacao-${esc(o.id)}.pdf')"><i class="bi bi-file-earmark-pdf"></i> Comprovativo</button>` : ""}
    </div>`;
}

// ------------------------------------------------------------------ outros bancos (TCC com o banco parceiro)
let ibKey = GSB.uuid();
let ibQuote = null;
let ibTimer = null;

async function loadInterbank() {
  if (!accounts.length) await loadAccounts();
  const a = accounts[0];
  document.getElementById("ib-account").textContent = `${a.account_number} (disponível ${money(a.available, a.currency)})`;
  document.getElementById("ib-cur").textContent = a.currency;
  document.getElementById("ib-key").textContent = ibKey;
  await loadInterbankList();
}

async function loadInterbankList() {
  const rows = await api("/api/client/interbank/transfers");
  document.getElementById("ib-body").innerHTML = rows.map(t => {
    const outb = t.direction === "OUT";
    return `<tr><td class="small">${date(t.created_at)}</td>
      <td class="${outb ? "direction-out" : "direction-in"}"><i class="bi ${outb ? "bi-arrow-up-right" : "bi-arrow-down-left"}"></i> ${outb ? "Enviada" : "Recebida"}</td>
      <td><span class="mono">${esc(t.partner_account)}</span><div class="small-muted">${esc(t.partner_holder || "")}</div></td>
      <td class="text-end ${outb ? "amount-neg" : "amount-pos"}">${outb ? "−" : "+"}${money(t.total, t.currency)}${Number(t.fee) > 0 ? `<div class="small-muted">comissão ${money(t.fee, t.currency)}</div>` : ""}</td>
      <td class="text-end small">${t.partner_amount ? money(t.partner_amount, t.partner_currency) : "—"}</td>
      <td>${badge(t.status)}${t.failure_reason ? `<div class="small-muted text-truncate" style="max-width:240px" title="${esc(t.failure_reason)}">${esc(t.failure_reason)}</div>` : ""}</td>
      <td class="mono small">${esc(t.partner_reference || "—")}</td></tr>`;
  }).join("") || `<tr><td colspan="7" class="text-center text-muted py-4">Ainda não tem transferências com outros bancos.</td></tr>`;
}

function ibInputs() {
  return { account_number: accounts[0].account_number,
    partner_account: document.getElementById("ib-partner").value.trim().toUpperCase(),
    beneficiary_name: document.getElementById("ib-name").value.trim(),
    amount: Number(document.getElementById("ib-amount").value).toFixed(2) };
}

function clearQuote() {
  ibQuote = null;
  clearInterval(ibTimer);
  document.getElementById("ib-quote").innerHTML = "";
}
["ib-partner", "ib-name", "ib-amount"].forEach(id => document.getElementById(id).addEventListener("input", clearQuote));
document.getElementById("ib-refresh").addEventListener("click", loadInterbankList);

document.getElementById("ib-form").addEventListener("submit", async ev => {
  ev.preventDefault();
  const body = ibInputs();
  if (!(Number(body.amount) > 0)) return toast("Indique um montante superior a zero", "warning");
  const btn = document.getElementById("ib-quote-btn");
  btn.disabled = true;
  clearQuote();
  try {
    const q = await api("/api/client/interbank/quote", { method: "POST", body });
    renderQuote(q);
  } catch (e) { toast(e.message, "danger"); }
  finally { btn.disabled = false; }
});

function renderQuote(q) {
  const box = document.getElementById("ib-quote");
  const xml = `<details class="mt-2 small"><summary>Mensagens XML trocadas com o banco parceiro (${q.latency_ms} ms)</summary>
    <pre class="small bg-light p-2 mt-1 mb-1">${esc(q.request_xml)}</pre><pre class="small bg-light p-2 mb-0">${esc(q.response_xml)}</pre></details>`;
  if (!q.valid) {
    box.innerHTML = `<div class="alert alert-danger mb-0"><div class="d-flex justify-content-between"><b>Transferência não permitida</b>${q.name_check ? badge(q.name_check) : ""}</div>
      ${esc(q.reason)}${xml}</div>`;
    return;
  }
  ibQuote = q;
  const close = q.name_check === "CLOSE_MATCH";
  box.innerHTML = `<div class="quote-box p-3">
    <div class="d-flex justify-content-between align-items-center mb-2"><b>Cotação ${esc(q.quote_id)}</b>${badge(q.name_check)}</div>
    ${close ? `<div class="alert alert-warning py-2 small mb-2"><i class="bi bi-exclamation-triangle"></i> ${esc(q.reason)}</div>` : ""}
    <dl class="row mb-1 small">
      <dt class="col-6">Montante enviado</dt><dd class="col-6 text-end">${money(q.amount, q.currency)}</dd>
      <dt class="col-6">Comissão do parceiro</dt><dd class="col-6 text-end">${money(q.fee, q.currency)}</dd>
      <dt class="col-6">Total a debitar</dt><dd class="col-6 text-end fw-bold">${money(q.total_debit, q.currency)}</dd>
      <dt class="col-6">Taxa do parceiro</dt><dd class="col-6 text-end">${esc(q.rate)} ${esc(q.currency)}→${esc(q.partner_currency)} <span class="badge text-bg-warning">demo</span></dd>
      <dt class="col-6">${esc(q.beneficiary_name)} recebe</dt><dd class="col-6 text-end fw-bold text-success">${money(q.credit_amount, q.partner_currency)}</dd>
    </dl>
    <div class="small-muted mb-1">Válida por <span id="ib-left">${q.expires_in_seconds}</span> s · ${esc(q.fee_policy || "")}</div>
    <div class="progress quote-timer mb-2"><div class="progress-bar" id="ib-bar" style="width:100%"></div></div>
    ${q.sufficient_funds ? "" : `<div class="alert alert-danger py-2 small mb-2">Saldo disponível insuficiente (${money(q.available, q.currency)}).</div>`}
    <button class="btn btn-gsb w-100" type="button" id="ib-send" ${q.sufficient_funds ? "" : "disabled"}><i class="bi bi-send-check"></i> Confirmar e enviar ${money(q.total_debit, q.currency)}</button>
    ${xml}</div>`;
  const total = q.expires_in_seconds, t0 = Date.now();
  ibTimer = setInterval(() => {
    const left = Math.max(0, total - Math.round((Date.now() - t0) / 1000));
    const el = document.getElementById("ib-left");
    if (!el) return clearInterval(ibTimer);
    el.textContent = left;
    document.getElementById("ib-bar").style.width = `${(left / total) * 100}%`;
    if (left === 0) {
      clearInterval(ibTimer);
      const b = document.getElementById("ib-send");
      b.disabled = true; b.textContent = "Cotação expirada — peça uma nova";
      ibQuote = null;
    }
  }, 1000);
  document.getElementById("ib-send").addEventListener("click", sendInterbank);
}

async function sendInterbank() {
  if (!ibQuote) return;
  const q = ibQuote;
  const btn = document.getElementById("ib-send");
  btn.disabled = true;
  clearInterval(ibTimer);
  document.getElementById("ib-result").innerHTML = `<div class="text-center py-3"><span class="spinner-border spinner-border-sm"></span> TRY → débito → CONFIRM…</div>`;
  let t;
  try {
    t = await api("/api/client/interbank/transfers", { method: "POST", body: {
      account_number: q.account_number, partner_account: q.partner_account, beneficiary_name: q.beneficiary_name,
      amount: q.amount, quote_id: q.quote_id, idempotency_key: ibKey,
      description: document.getElementById("ib-desc").value || null } });
  } catch (e) {
    t = e.body && e.body.status ? e.body : null;
    if (!t) { toast(e.message, "danger"); document.getElementById("ib-result").innerHTML = ""; btn.disabled = false; return; }
  }
  renderIbResult(t);
  if (t.status === "COMPLETED") toast("Transferência para o banco parceiro concluída");
  else if (t.status === "FAILED") toast(`Rejeitada: ${t.failure_reason}`, "danger");
  else if (t.status === "COMPENSATED") toast(`Revertida: ${t.failure_reason}`, "warning");
  else toast("Débito feito; a confirmação no parceiro será concluída automaticamente", "warning");
  ibKey = GSB.uuid();
  clearQuote();
  document.getElementById("ib-amount").value = "";
  await loadAccounts();
  loadInterbank();
}

function renderIbResult(t) {
  const steps = [
    ["TRY (reserva no parceiro)", t.partner_reference ? "ok" : (t.status === "FAILED" ? "ko" : "wait")],
    ["Débito no nó regional", ["BANK_DEBITED", "COMPLETED", "COMPENSATED", "COMPENSATION_PENDING"].includes(t.status) ? "ok" : t.status === "FAILED" ? "skip" : "wait"],
    ["CONFIRM no parceiro", t.status === "COMPLETED" ? "ok" : ["COMPENSATED", "COMPENSATION_PENDING"].includes(t.status) ? "ko" : t.status === "FAILED" ? "skip" : "wait"],
  ];
  const icon = { ok: '<i class="bi bi-check-circle-fill text-success"></i>', ko: '<i class="bi bi-x-circle-fill text-danger"></i>',
    wait: '<i class="bi bi-hourglass-split text-warning"></i>', skip: '<i class="bi bi-dash-circle text-muted"></i>' };
  document.getElementById("ib-result").innerHTML = `<div class="border rounded p-3">
    <div class="d-flex justify-content-between mb-2"><b>Para ${esc(t.partner_account)}</b>${badge(t.status)}</div>
    ${t.failure_reason ? `<div class="alert alert-${t.status === "FAILED" ? "danger" : "warning"} py-2 small">${esc(t.failure_reason)}</div>` : ""}
    <ul class="list-unstyled mb-2">${steps.map(([l, s]) => `<li>${icon[s]} ${l}</li>`).join("")}</ul>
    <div>Debitado: <b>${money(t.total, t.currency)}</b>${t.partner_amount ? ` · ${esc(t.partner_holder || "")} recebe <b>${money(t.partner_amount, t.partner_currency)}</b>` : ""}</div>
    ${t.partner_reference ? `<div>Referência do parceiro: <span class="mono">${esc(t.partner_reference)}</span></div>` : ""}
    ${t.integrity_hash ? `<div class="mt-2 small-muted">SHA-256: <span class="mono">${esc(t.integrity_hash)}</span></div>` : ""}
  </div>`;
}

GSB.setupSections({ dashboard: loadDashboard, transfer: loadTransfer, cash: loadCash, interbank: loadInterbank,
  movements: loadMovements, transfers: loadTransfers, profile: loadProfile });
