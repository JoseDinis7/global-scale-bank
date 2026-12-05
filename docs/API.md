# Referência da API REST

Todas as APIs usam **JSON sobre HTTPS** (excepto o módulo Java, que usa XML). Montantes são *strings*
decimais com 2 casas (`"100.00"`), nunca `float`. Autenticação: cabeçalho `Authorization: Bearer <JWT>`.

Documentação interactiva (OpenAPI/Swagger) gerada pelo FastAPI:
Nó 1 https://localhost:8443/api/docs · Nó 2 https://localhost:8444/docs · Nó 3 https://localhost:8445/docs

## Nó 1 — Central (`https://localhost:8443`)

### Autenticação

| Método | Endpoint | Perfil | Descrição |
|---|---|---|---|
| POST | `/api/auth/login` | público | `{email, password}` → `{access_token, token_type, expires_in, user}` |
| POST | `/api/auth/register` | público | `{full_name, email, password, region}` → cria identidade (Nó 1) + perfil e conta (nó regional) |
| GET | `/api/auth/me` | autenticado | claims do token |
| GET | `/api/health` | público | estado do Nó 1, BD, NFS e dos restantes nós |

### Cliente

| Método | Endpoint | Descrição |
|---|---|---|
| GET | `/api/client/dashboard` | contas, últimos movimentos, estatísticas de transferências |
| GET | `/api/client/profile` | identidade (Nó 1) + perfil regional (validado pelo nó regional com o JWT do cliente) |
| GET | `/api/client/accounts` | contas do cliente: `balance`, `reserved`, `available`, `status`, `currency` |
| GET | `/api/client/accounts/{n}/movements` | extracto (403 se a conta não for do cliente) |
| GET | `/api/accounts/lookup/{n}` | valida conta de destino; devolve titular mascarado, região, moeda |
| GET | `/api/exchange-rates` | taxas de câmbio de demonstração |
| POST | `/api/transfers` | inicia transferência 2PC (ver abaixo) |
| GET | `/api/transfers` | transferências iniciadas pelo cliente |
| GET | `/api/transfers/{id}` | detalhe com participantes 2PC (ordenante, beneficiário ou admin) |
| GET | `/api/transfers/{id}/receipt` | comprovativo PDF (só `COMMITTED`); cabeçalho `X-GSB-NFS-Path` |
| POST | `/api/partner/validate` | `{account_number, holder_name}` → validação no banco parceiro Java (XML) |

#### `POST /api/transfers`

```json
{
  "source_account": "GSB-EU-100001",
  "destination_account": "GSB-US-200001",
  "amount": "100.00",
  "idempotency_key": "8b0b0a5e-3c1f-4bd2-9a59-6a2b6f0f3a10",
  "description": "Pagamento"
}
```

| HTTP | Significado |
|---|---|
| 201 | `COMMITTED` — débito e crédito confirmados |
| 202 | `COMMITTING` — decisão COMMIT tomada, confirmação de um participante pendente (concluída automaticamente) |
| 200 | repetição idempotente (`idempotent_replay: true`) |
| 409 | `ABORTED` — corpo contém a transacção e `failure_reason`; ou chave de idempotência reutilizada com dados diferentes |
| 403 | conta de origem não pertence ao cliente |
| 404 | conta de origem/destino inexistente (prefixo desconhecido) |
| 422 | montante ≤ 0, mais de 2 casas decimais, saldo insuficiente, conta bloqueada |
| 503 | nó de origem indisponível |

Resposta (resumo):

```json
{
  "id": "e2b10cbd-1026-476c-ac46-30ea465ab373",
  "status": "COMMITTED",
  "amount": "100.00", "source_currency": "EUR",
  "exchange_rate": "1.085", "rate_is_demo": true,
  "converted_amount": "108.50", "destination_currency": "USD",
  "integrity_hash": "9064f73e2349c981…",
  "participants": [
    {"role": "DEBIT",  "node": "node2-europe",  "state": "COMMITTED", "amount": "100.00", "currency": "EUR"},
    {"role": "CREDIT", "node": "node3-america", "state": "COMMITTED", "amount": "108.50", "currency": "USD"}
  ],
  "idempotent_replay": false
}
```

### Depósitos e levantamentos (perfil CLIENT)

| Método | Endpoint | Descrição |
|---|---|---|
| GET | `/api/client/channels` | canais disponíveis (CASH, MPESA, EMOLA), limites e aviso de simulação |
| GET | `/api/client/wallet?channel=MPESA&phone=84…` | saldo da carteira **simulada** (MZN) |
| POST | `/api/client/operations` | depósito ou levantamento (ver abaixo) |
| GET | `/api/client/operations` | operações do cliente |
| GET | `/api/client/operations/{id}` | detalhe (dono ou admin) |
| GET | `/api/client/operations/{id}/receipt` | comprovativo PDF (só `COMPLETED`) |

```json
{
  "account_number": "GSB-EU-100001",
  "type": "DEPOSIT",              // ou "WITHDRAWAL"
  "channel": "MPESA",             // "CASH", "MPESA" ou "EMOLA"
  "amount": "100.00",             // na moeda da conta
  "phone": "841234567",           // obrigatório para MPESA (84/85) e EMOLA (86/87); +258 opcional
  "idempotency_key": "4c1f…"
}
```

Resposta: `status` (`COMPLETED`, `FAILED`, `COMPENSATED`, ou pendentes `PROVIDER_CONFIRMED`,
`BANK_DEBITED`, `COMPENSATION_PENDING`, `PENDING`), `external_amount` em MZN, `exchange_rate`,
`provider_reference` (simulada), `compensation_reference`, `withdrawal_code` (numerário),
`balance_after`, `integrity_hash`, `failure_reason`. O número de telemóvel só é devolvido mascarado
(`84*****67`).

| HTTP | Significado |
|---|---|
| 201 | concluída |
| 202 | em processamento (ex.: carteira já debitada, crédito pendente — concluída automaticamente) |
| 200 | repetição idempotente |
| 409 | registada mas `FAILED` ou `COMPENSATED` (o corpo traz o motivo); ou chave reutilizada |
| 403 | conta de outro cliente |
| 422 | montante inválido/acima do limite, saldo insuficiente, número inválido ou de outro operador, conta bloqueada |

### Rede interbancária — Banco Parceiro (perfil CLIENT)

| Método | Endpoint | Descrição |
|---|---|---|
| GET | `/api/client/interbank/partner` | informação do parceiro: formato das contas, comissão, limite AML, protocolo |
| POST | `/api/client/interbank/quote` | cotação do parceiro (Confirmation of Payee, câmbio, comissão, AML) |
| POST | `/api/client/interbank/transfers` | envio GSB → Parceiro (TCC) |
| GET | `/api/client/interbank/transfers` | transferências enviadas e recebidas pelo cliente |
| GET | `/api/client/interbank/transfers/{id}` | detalhe (dono ou admin) |

```json
// POST /api/client/interbank/quote
{"account_number": "GSB-EU-100001", "partner_account": "PRT-MZ-500001",
 "beneficiary_name": "Eduardo Nhaca", "amount": "100.00"}
// resposta (resumo)
{"valid": true, "name_check": "MATCH", "quote_id": "Q-1a2b3c4d", "rate": "69.200000",
 "credit_amount": "6920.00", "partner_currency": "MZN", "fee": "0.50", "total_debit": "100.50",
 "expires_in_seconds": 120, "sufficient_funds": true, "request_xml": "…", "response_xml": "…"}

// POST /api/client/interbank/transfers  (mesmos campos + quote_id, idempotency_key, description)
```

Estados: `COMPLETED` (201), `FAILED` / `COMPENSATED` (409, com `failure_reason`), pendentes `PENDING`,
`PARTNER_RESERVED`, `BANK_DEBITED`, `COMPENSATION_PENDING` (202 — concluídos pelo recovery), repetição
idempotente (200). Uma cotação só pode ser usada uma vez e expira em 120 s.

### Rede interbancária — entrada do parceiro (sem JWT, assinatura HMAC)

`POST /api/interbank/inbound` — cabeçalhos `X-Partner-Id: PRT`, `X-Partner-Timestamp: <epoch>`,
`X-Partner-Signature: sha256=HMAC_SHA256(INTERBANK_HMAC_SECRET, "<timestamp>\n<corpo>")`.

```json
{"partner_transfer_id": "PRT-TX-1A8B2ABFB1", "from_account": "PRT-MZ-500001", "from_holder": "Eduardo Nhaca",
 "to_account": "GSB-EU-100001", "amount": "5000.00", "currency": "MZN", "description": ""}
```

| HTTP | Significado para o parceiro |
|---|---|
| 200 `COMPLETED` / 202 `CREDIT_PENDING` | aceite (entregue) |
| 422 `REJECTED` | recusada: reembolsar o ordenante |
| 409 | ainda em processamento: tentar de novo |
| 503 | nó de destino indisponível: manter na outbox |
| 401 | assinatura inválida ou mensagem fora da janela de 5 min |

### Administração (perfil ADMIN)

| Método | Endpoint | Descrição |
|---|---|---|
| GET | `/api/admin/dashboard` | n.º clientes/contas, volume, aprovadas/pendentes/rejeitadas, saldos por região, nós, alertas |
| GET/POST | `/api/admin/clients` | listar (Nó 1 + regiões) / criar cliente com depósito inicial |
| PATCH | `/api/admin/clients/{id}` | editar nome/email (propaga ao nó regional) |
| GET | `/api/admin/accounts` | todas as contas (união dos fragmentos; `unavailable` lista nós em baixo) |
| PATCH | `/api/admin/accounts/{n}` | `{status: ACTIVE|BLOCKED}` |
| GET | `/api/admin/accounts/{n}/movements` | extracto de qualquer conta |
| GET | `/api/admin/transactions?status=` | `COMMITTED`, `ABORTED`, `PENDING_ALL`, … |
| GET | `/api/admin/transactions/{id}/verify` | compara o SHA-256 do coordenador com o de cada participante |
| POST | `/api/admin/recovery/run` | executa já a recuperação (2PC, Saga e rede interbancária) |
| GET | `/api/admin/operations?type=&channel=&status=` | depósitos e levantamentos de todos os clientes (`status=PENDING_ALL` para pendentes) |
| GET | `/api/admin/nodes` | estado/latência dos nós (incluindo as réplicas B), actividade, rede e DNS |
| GET | `/api/admin/ha` | alta disponibilidade: por região, aplicações, primária/réplica, sincronia, último failover; eventos `ha_events`; réplica que serviu o último pedido |
| GET | `/api/admin/databases` | versão, tamanho, ligações, TLS e tabelas das 3 BD |
| GET | `/api/admin/alerts` | alertas de falha/recuperação |
| POST | `/api/admin/chaos` | `{region, refuse_prepare, fail_commit, fail_operations, refuse_operations}` — injecção de falhas, aplicada às duas réplicas da região |
| GET | `/api/admin/audit?category=` | auditoria central |
| GET | `/api/admin/audit/verify` | verifica a cadeia SHA-256 da auditoria |
| GET | `/api/admin/audit/regional/{EUROPE|AMERICA}` | auditoria do nó regional |
| GET | `/api/admin/nfs/files?prefix=` · `/api/admin/nfs/file?path=` | listar/ler ficheiros do NFS |
| POST | `/api/admin/reports/generate` | cria relatório no NFS e pede aos Nós 2/3 que o leiam (SHA-256) |
| POST | `/api/admin/nfs/cross-check?path=` | lê um ficheiro a partir dos 3 nós |
| GET/POST | `/api/admin/users` | listar utilizadores / criar administrador |
| PATCH | `/api/admin/users/{id}` | bloquear/activar (o token emitido deixa de ser aceite) |
| GET | `/api/admin/partner/accounts` | contas do banco parceiro (Java, XML) |
| GET | `/api/admin/interbank/partner` | estado do parceiro: contas, saldos, créditos reservados, journal, falhas simuladas |
| GET | `/api/admin/interbank/transfers` | todas as transferências interbancárias + estatísticas |
| POST | `/api/admin/interbank/simulate-inbound` | `{from_account, to_account, amount}` — um cliente do parceiro envia dinheiro (o Java inicia) |
| POST | `/api/admin/interbank/reconcile` | reconciliação dos dois livros + liquidação líquida por moeda (relatório no NFS) |
| POST | `/api/admin/interbank/chaos` | `{fail_confirm}` — o parceiro falha no CONFIRM (demonstração do TCC) |

## Nós 2 e 3 — Regionais (`https://localhost:8444`, `https://localhost:8445`; réplicas B em `8447`, `8448`)

| Método | Endpoint | Perfil | Descrição |
|---|---|---|---|
| GET | `/health` | público | região, IP, uptime, pedidos, TLS da BD, NFS |
| GET | `/internal/whoami` | qualquer JWT válido | mostra que o nó validou o JWT sozinho |
| GET | `/api/accounts/mine`, `/api/clients/me` | CLIENT | dados do próprio cliente |
| GET | `/api/accounts/{n}`, `/api/accounts/{n}/movements` | dono, ADMIN, SERVICE | conta e extracto |
| GET | `/api/admin/accounts`, `/clients`, `/stats`, `/db-status`, `/audit`, `/participants` | ADMIN/SERVICE | administração regional |
| POST | `/internal/clients` · PATCH `/internal/clients/{id}` · PATCH `/internal/accounts/{n}` | SERVICE | gestão chamada pelo Nó 1 |
| GET | `/internal/accounts/{n}` | SERVICE | consulta para o coordenador |
| GET | `/internal/exchange-rates/{base}/{quote}` | SERVICE | taxa (demo) |
| POST | `/internal/2pc/prepare` | SERVICE | `{transaction_id, role, message, integrity_hash}` → `{vote: YES|NO, reason}` |
| POST | `/internal/2pc/commit` · `/internal/2pc/abort` | SERVICE | `{transaction_id, role}` — idempotentes |
| GET | `/internal/2pc/{tx_id}` | ADMIN/SERVICE | estado local do participante |
| POST | `/internal/nfs/read` | ADMIN/SERVICE | lê ficheiro do NFS a partir deste nó |
| POST | `/internal/operations/apply` | SERVICE | aplica depósito/levantamento (verifica SHA-256; idempotente por `operation_id`) |
| POST | `/internal/operations/{id}/reverse` | SERVICE | estorno de um levantamento (compensação da Saga) |
| GET | `/internal/operations/{id}` | ADMIN/SERVICE | estado local da operação |
| POST | `/internal/chaos` | ADMIN/SERVICE | injecção de falhas: `refuse_prepare`, `fail_commit`, `fail_operations`, `refuse_operations` |
| GET | `/internal/ha/status` | ADMIN/SERVICE | papel das duas instâncias PostgreSQL da região (PRIMARY/STANDBY/FENCED/DOWN), atraso, modo síncrono |
| POST | `/internal/ha/promote` | SERVICE | `{host}` — promove a réplica a primária (usado pelo gestor de failover do Nó 1) |
| POST | `/internal/ha/fence` | SERVICE | `{host}` — isola uma primária a mais (só leitura) |

## Banco parceiro — Java (`https://localhost:8446`)

| Método | Endpoint | Auth | Formato |
|---|---|---|---|
| GET | `/legacy/health` | — | XML |
| POST | `/legacy/validate-account` | JWT RS256 | XML → XML |
| GET | `/legacy/accounts` | JWT RS256 | XML (saldo e crédito reservado incluídos) |
| POST | `/legacy/interbank/quote` | JWT SERVICE/ADMIN | `<quoteRequest>` → `<quote>` |
| POST | `/legacy/interbank/try` | JWT SERVICE/ADMIN | `<creditTry>` → `<tryResponse><vote>READY|REJECTED</vote><transfer>…` |
| POST | `/legacy/interbank/confirm` | JWT SERVICE/ADMIN | `<creditConfirm>` → 200 `CONFIRMED` · 409 `EXPIRED`/`CANCELLED` · 503 (falha simulada) |
| POST | `/legacy/interbank/cancel` | JWT SERVICE/ADMIN | `<creditCancel>` → `CANCELLED` (ou *tombstone* se desconhecida) · 409 se já confirmada |
| GET | `/legacy/interbank/transfers/{id}` | JWT SERVICE/ADMIN | estado de uma transferência |
| GET | `/legacy/interbank/statement` | JWT SERVICE/ADMIN | extracto interbancário + cabeça do journal |
| POST | `/legacy/interbank/send` | JWT ADMIN | `<sendRequest>` — débito do cliente do parceiro + outbox |
| POST | `/legacy/interbank/return` | JWT SERVICE/ADMIN | o GSB devolve uma transferência recebida (`RETURNED`) |
| GET/POST | `/legacy/admin/chaos` | JWT ADMIN | `<chaos><failConfirm>true</failConfirm></chaos>` |
| GET | `/legacy/admin/journal` | JWT ADMIN | últimas 30 linhas do journal e verificação da cadeia |

```xml
<!-- pedido -->
<validationRequest>
  <accountNumber>PRT-MZ-500001</accountNumber>
  <holderName>Eduardo Nhaca</holderName>
  <requestedBy>node1-central</requestedBy>
</validationRequest>
<!-- resposta -->
<validationResponse>
  <accountNumber>PRT-MZ-500001</accountNumber><valid>true</valid><holderNameMatch>true</holderNameMatch>
  <bank>Banco Parceiro</bank><currency>MZN</currency><status>ACTIVE</status>
  <reason>Conta válida e activa</reason><validatedBy>legacy-java</validatedBy>
  <timestamp>2026-11-19T21:04:37Z</timestamp>
</validationResponse>
```
