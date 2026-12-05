/* Cliente da API do Nó 1 + utilitários partilhados pelos painéis.
 * O JWT é guardado em sessionStorage (apaga-se ao fechar o separador). */
const GSB = (() => {
  const TOKEN_KEY = "gsb_token";
  const USER_KEY = "gsb_user";

  const session = {
    save(data) {
      sessionStorage.setItem(TOKEN_KEY, data.access_token);
      sessionStorage.setItem(USER_KEY, JSON.stringify(data.user));
    },
    token: () => sessionStorage.getItem(TOKEN_KEY),
    user: () => JSON.parse(sessionStorage.getItem(USER_KEY) || "null"),
    clear() { sessionStorage.removeItem(TOKEN_KEY); sessionStorage.removeItem(USER_KEY); },
  };

  class ApiError extends Error {
    constructor(status, body) {
      super((body && (body.detail || body.failure_reason)) ? formatDetail(body.detail || body.failure_reason) : `HTTP ${status}`);
      this.status = status; this.body = body;
    }
  }

  function formatDetail(d) {
    if (Array.isArray(d)) return d.map(e => `${(e.loc || []).slice(-1)[0]}: ${e.msg}`).join("; ");
    return String(d);
  }

  /** Chamada à API. Lança ApiError para respostas >= 400 (o corpo fica em err.body). */
  async function api(path, { method = "GET", body, raw = false } = {}) {
    const headers = { Accept: "application/json" };
    const token = session.token();
    if (token) headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const res = await fetch(path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
    if (res.status === 401 && token) {
      session.clear();
      location.href = "/index.html?expired=1";
      throw new ApiError(401, { detail: "Sessão expirada" });
    }
    if (raw) {
      if (!res.ok) throw new ApiError(res.status, await res.json().catch(() => null));
      return res;
    }
    const data = await res.json().catch(() => null);
    if (!res.ok) throw new ApiError(res.status, data);
    return data;
  }

  function requireRole(role) {
    const u = session.user();
    if (!session.token() || !u || u.role !== role) {
      location.href = "/index.html";
      throw new Error("sem sessão");
    }
    return u;
  }

  function logout() { session.clear(); location.href = "/index.html"; }

  // ---------- formatação ----------
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v, cur = "") => {
    if (v === null || v === undefined || v === "") return "—";
    const n = Number(v);
    return n.toLocaleString("pt-PT", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + (cur ? ` ${cur}` : "");
  };
  const date = (v) => v ? new Date(v).toLocaleString("pt-PT", { dateStyle: "short", timeStyle: "medium" }) : "—";
  const STATUS_PT = {
    COMMITTED: "Concluída", ABORTED: "Rejeitada", PENDING: "Pendente", PREPARING: "Em preparação",
    COMMITTING: "A confirmar", ABORTING: "A anular", ACTIVE: "Activa", BLOCKED: "Bloqueada", UP: "Online",
    DOWN: "Offline", DEGRADED: "Degradado", PREPARED: "Preparado", REFUSED: "Recusou", UNREACHABLE: "Inacessível",
    CRITICAL: "Crítico", WARNING: "Aviso", INFO: "Info", FAILED: "Rejeitada", COMPENSATED: "Revertida", COMPLETED: "Concluída",
    PROVIDER_CONFIRMED: "Crédito pendente", BANK_DEBITED: "Envio pendente", COMPENSATION_PENDING: "Compensação pendente",
    // rede interbancária (GSB e banco parceiro)
    PARTNER_RESERVED: "Reservada no parceiro", RECEIVED: "Recebida", CREDIT_PENDING: "Crédito pendente",
    REJECTED: "Rejeitada", RETURNED: "Devolvida", HELD: "Reservada (TCC)", CONFIRMED: "Confirmada",
    CANCELLED: "Cancelada", EXPIRED: "Expirada", PENDING_DELIVERY: "Na outbox", DELIVERED: "Entregue",
    REFUNDED: "Reembolsada", MATCHED: "Confere", MISMATCH: "Divergência", IN_FLIGHT: "Em curso",
    PARTNER_ONLY: "Só no parceiro", MATCH: "Titular confirmado", CLOSE_MATCH: "Nome semelhante", NO_MATCH: "Nome não confere",
  };
  const MOVEMENT_PT = { DEBIT: "Transferência enviada", CREDIT: "Transferência recebida", DEPOSIT: "Depósito",
    WITHDRAWAL: "Levantamento", REVERSAL: "Estorno" };
  const CHANNEL_PT = { CASH: "Numerário", MPESA: "M-Pesa", EMOLA: "e-Mola", PARTNER: "Banco Parceiro" };
  /** Rótulo de um movimento do extracto (as transferências interbancárias usam DEPOSIT/WITHDRAWAL no nó regional). */
  const movementLabel = (m) => String(m.counterparty_account || "").startsWith("PRT-")
    ? (m.type === "DEPOSIT" ? "Interbancária recebida" : m.type === "WITHDRAWAL" ? "Interbancária enviada" : MOVEMENT_PT[m.type])
    : MOVEMENT_PT[m.type];
  const isOutflow = (type) => type === "DEBIT" || type === "WITHDRAWAL";
  const badge = (s, label) => `<span class="badge badge-${esc(s)}">${esc(label || STATUS_PT[s] || s)}</span>`;
  const short = (id) => id ? `<span class="mono" title="${esc(id)}">${esc(String(id).slice(0, 8))}…</span>` : "—";
  const regionLabel = (r) => ({ EUROPE: "Europa (Nó 2)", AMERICA: "América (Nó 3)", AFRICA: "África (Nó 4)" }[r] || r || "—");

  function toast(message, type = "success") {
    let box = document.getElementById("toasts");
    if (!box) {
      box = document.createElement("div");
      box.id = "toasts";
      box.className = "toast-container position-fixed top-0 end-0 p-3";
      document.body.appendChild(box);
    }
    const el = document.createElement("div");
    el.className = `toast align-items-center text-bg-${type} border-0`;
    el.innerHTML = `<div class="d-flex"><div class="toast-body">${esc(message)}</div>
      <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button></div>`;
    box.appendChild(el);
    new bootstrap.Toast(el, { delay: 5000 }).show();
    el.addEventListener("hidden.bs.toast", () => el.remove());
  }

  function uuid() {
    return crypto.randomUUID ? crypto.randomUUID()
      : "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, c => {
        const r = Math.random() * 16 | 0; return (c === "x" ? r : (r & 0x3 | 0x8)).toString(16);
      });
  }

  /** Navegação entre secções do painel (menu lateral). */
  function setupSections(loaders) {
    const links = document.querySelectorAll("[data-section]");
    async function show(name) {
      document.querySelectorAll(".section").forEach(s => s.classList.toggle("active", s.id === `sec-${name}`));
      links.forEach(l => l.classList.toggle("active", l.dataset.section === name));
      document.getElementById("page-title").textContent =
        document.querySelector(`[data-section="${name}"]`)?.dataset.title || "";
      document.querySelector(".sidebar")?.classList.remove("open");
      if (location.hash !== `#${name}`) history.pushState(null, "", `#${name}`);
      try { await loaders[name]?.(); } catch (e) { toast(e.message, "danger"); }
    }
    links.forEach(l => l.addEventListener("click", (ev) => { ev.preventDefault(); show(l.dataset.section); }));
    document.querySelector(".menu-toggle")?.addEventListener("click", () =>
      document.querySelector(".sidebar").classList.toggle("open"));
    window.addEventListener("hashchange", () => {
      const name = location.hash.slice(1);
      if (loaders[name] && !document.getElementById(`sec-${name}`).classList.contains("active")) show(name);
    });
    const initial = location.hash.slice(1);
    show(loaders[initial] ? initial : Object.keys(loaders)[0]);
    return show;
  }

  async function downloadFile(path, filename) {
    try {
      const res = await api(path, { raw: true });
      const blob = await res.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = filename;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
      toast("Comprovativo descarregado (cópia arquivada no NFS)");
    } catch (e) { toast(e.message, "danger"); }
  }

  async function downloadReceipt(txId) {
    try {
      const res = await api(`/api/transfers/${txId}/receipt`, { raw: true });
      const blob = await res.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `comprovativo-${txId}.pdf`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
      toast("Comprovativo descarregado (cópia arquivada no NFS)");
    } catch (e) { toast(e.message, "danger"); }
  }

  return { api, session, requireRole, logout, esc, money, date, badge, short, regionLabel, toast, uuid,
    setupSections, downloadReceipt, downloadFile, STATUS_PT, MOVEMENT_PT, CHANNEL_PT, movementLabel, isOutflow, ApiError };
})();
