# Roteiro da demonstração laboratorial (≈ 20 minutos)

## Preparação (antes de entrar na sala)

```powershell
docker compose down -v ; docker compose up -d     # dados de demonstração limpos
# esperar ~90 s (arranque + grace period do NFS)
docker compose ps                                  # tudo Up (healthy)
python tests/test_01_comunicacao.py                # 16/16
```

Abrir: um terminal PowerShell, o browser em https://localhost:8443 (janela normal = admin, janela
privada = cliente), e este roteiro. Credenciais: `admin@gsb.local / Admin@2026`,
`ana.silva@gsb.local / Cliente@2026`, `bruno.costa@gsb.local / Cliente@2026`.

---

## 1. Arquitectura e os três nós (3 min)

1. Mostrar o diagrama em `docs/ARQUITECTURA.md`.
2. Terminal:
   ```powershell
   docker compose ps
   docker network inspect gsb-net --format "{{range .Containers}}{{.Name}} {{.IPv4Address}}{{println}}{{end}}"
   docker exec gsb-node1-central getent hosts node2-europe node3-america
   docker exec gsb-node2-europe curl -s --cacert /certs/ca.crt https://node3-america:8443/health
   ```
3. Admin → **Nós & BD**: os três nós Online, IPs, latência, três PostgreSQL com **TLSv1.3**.
4. Provar que os dados estão separados:
   ```powershell
   docker exec gsb-node2-db psql -U gsb_europe  -d gsb_europe  -c "select account_number, balance, currency from accounts"
   docker exec gsb-node3-db psql -U gsb_america -d gsb_america -c "select account_number, balance, currency from accounts"
   ```

## 2. Perspectiva do cliente e transferência 2PC (4 min)

1. Janela privada → login Ana → **Dashboard**: 1 000,00 EUR, conta GSB-EU-100001, servida pelo Nó 2.
2. **Transferir** → destino `GSB-US-200001` → *Verificar* (titular mascarado, Nó 3, USD) → 100 EUR →
   pré-visualização do câmbio (taxa **de demonstração** 1.085) → Confirmar.
3. Resultado: participantes DEBIT (node2-europe) e CREDIT (node3-america) **Concluída**, hash SHA-256.
4. Explicar as fases PREPARE/COMMIT com o diagrama de sequência; crédito confirmado antes do débito.
5. **Comprovativos** → descarregar PDF. **Movimentos** → débito com saldo após.
6. Login Bruno (outra janela privada) → saldo 608,50 USD, movimento "recebida de GSB-EU-100001 (100.00 EUR @ 1.085)".
7. Terminal — estado gravado nas duas BD:
   ```powershell
   docker exec gsb-node2-db psql -U gsb_europe -d gsb_europe -c "select global_tx_id, role, amount, state from transaction_participants"
   ```

## 2b. Depósitos e levantamentos (3 min)

1. Ana → **Depositar / Levantar** → *Depositar* → **M-Pesa** → número `841234567` → 50 EUR.
   A pré-visualização mostra ≈ 3 475 MZN (taxa de demonstração). Confirmar → **Concluída**, referência `MPC…`.
   Botão da carteira → saldo simulado desceu de 50 000 para 46 525 MZN.
2. *Levantar* → **Numerário** → 20 EUR → código `LEV-xxxxxxxx` para o balcão/ATM.
3. *Levantar* → **e-Mola** → `861234567` → 10 EUR → a carteira e-Mola recebe 695 MZN.
4. Compensação (Saga): *Levantar* → **M-Pesa** → número `841234000` (o simulador trata-o como não
   registado) → estado **Revertida**, e em **Movimentos** aparecem o levantamento e o **estorno**.
5. Explicar porque é Saga e não 2PC: o operador móvel é externo e não tem fase PREPARE.
6. (Opcional) Admin → Nós & BD → Nó 2 "Indisponível p/ depósitos/levant." → depósito M-Pesa → **Crédito
   pendente** (carteira já debitada); desligar o interruptor → em ≤ 10 s fica **Concluída**.
7. Admin → **Depósitos / Levant.** → todas as operações com canal, MZN e referências.

> Dizer explicitamente: M-Pesa e e-Mola são **simulados** (não há ligação aos operadores reais).

## 2c. Banco parceiro — rede interbancária (3 min)

1. Ana → **Outros bancos** → `PRT-MZ-500001`, nome `Eduardo` → 100 EUR → *Pedir cotação*: o parceiro
   responde **Nome semelhante (Eduardo N.)**. Corrigir para `Eduardo Nhaca` → **Titular confirmado**, taxa
   do parceiro 69.20, comissão 0,50, total 100,50 EUR, contagem decrescente de 120 s. Abrir "Mensagens XML".
2. *Confirmar e enviar* → passos TRY ✓ → débito ✓ → CONFIRM ✓ → **Concluída**. Movimentos: "Interbancária enviada".
3. Admin → **Banco parceiro**: saldo do Eduardo subiu 6 920 MZN; journal com `TRY_CREDIT_RESERVED` e `CONFIRM_CREDITED`.
4. TCC com falha: ligar **Falhar no CONFIRM** → Ana envia 10 EUR → **Envio pendente**; no admin aparece
   "Crédito reservado (TCC) 692 MZN". Desligar → em ≤ 10 s fica **Concluída**.
5. Parceiro → GSB: *Simular transferência recebida* `PRT-MZ-500001 → GSB-EU-100001`, 5 000 MZN → **Entregue**;
   a Ana recebe 71,94 EUR. Repetir com `docker compose stop node2-europe` → fica **Na outbox**; `start` → entregue sozinha.
6. *Reconciliar e liquidar* → "Livros consistentes" + posição líquida por moeda + relatório no NFS.
7. (Opcional) Carlos tenta enviar 2 100 EUR → **retida pelo controlo AML** do parceiro.

> O banco parceiro é **simulado** (sistema legado Java deste protótipo).

## 3. Regras e idempotência (2 min)

* Tentar transferir `0`, `-5`, `99999` → mensagens de erro, saldo inalterado.
* Admin → Contas → **Bloquear** GSB-EU-100002 → Ana tenta transferir para ela → **Rejeitada**. Activar de novo.
* Idempotência (Postman, pasta 4: "Repetir o mesmo pedido") → mesma transacção, sem novo débito.

## 4. Segurança (3 min)

```powershell
python tests/test_03_seguranca.py
```
Destacar: Nós 2 e 3 validam o JWT **sozinhos** (só têm a chave pública); token adulterado → 401;
Ana não lê a conta do Bruno → 403; mensagem 2PC adulterada → 422; BD recusa ligações sem TLS.
Admin → **Auditoria** → *Verificar cadeia SHA-256*; filtro SECURITY mostra as tentativas.
Admin → **Transacções** → ícone de escudo → hash igual no coordenador e nos dois participantes.

## 5. Tolerância a falhas e redundância (6 min)

**5A. Redundância — o Nó 3 cai e as transferências continuam:**

| Passo | Acção | O que mostrar |
|---|---|---|
| 1 | Admin → **Nós & BD** → cartão *Alta disponibilidade* | América: `node3-db` **Primária**, `node3-db-b` **Réplica síncrona**, duas aplicações Online, "Redundante" |
| 2 | Ana transfere 20 EUR para GSB-US-200001 | Concluída |
| 3 | `docker compose stop node3-america node3-db` (zona A inteira: aplicação + BD) | — |
| 4 | **Logo a seguir**, Ana transfere 30 EUR para GSB-US-200001 | demora ~10–20 s e fica **Concluída** |
| 5 | Admin → Nós & BD (actualizar) | `node3-db-b` passou a **Primária**; "Último failover: … promovida"; histórico com *Primária perdida* → *Failover* |
| 6 | Login Bruno | recebeu as duas transferências: nenhum dado perdido |
| 7 | `docker compose start node3-db node3-america` | em ~20 s `node3-db` volta como **Réplica síncrona** → "Redundância reposta" |

Frase: *"Cada região tem duas réplicas com replicação síncrona: cada commit fica gravado nas duas BD. Quando
a primária cai, o Nó 1 promove a réplica e reenvia os pedidos; a zona que volta é clonada como réplica, por
isso nunca há duas primárias."*

**5B. Cenário do enunciado — a região inteira em baixo:**

| Passo | Acção | O que mostrar |
|---|---|---|
| 1–2 | Admin → Nós & BD | nós Online |
| 3–4 | Ana transfere 20 EUR para GSB-US-200001 | Concluída; saldos actualizados |
| 5 | `docker compose stop node3-america node3-america-b` (as duas réplicas) | — |
| 7 | Admin → Dashboard / Alertas (≤ 10 s) | node3-america e node3-america-b **Offline**, alerta **Crítico** |
| 6 | Ana transfere 30 EUR para GSB-US-200001 | **Rejeitada**: "Nó 3 — América indisponível … nenhum valor foi debitado" |
| 8 | Dashboard da Ana | saldo **igual**, nada reservado — não houve débito sem crédito |
| — | Ana transfere 1 EUR para GSB-EU-100002 | a Europa continua a funcionar |
| 9 | Admin → Auditoria (SYSTEM) e NFS (`audit/.../node1-central-system.log`) | NODE_DOWN registado nos dois |
| 10 | `docker compose start node3-america node3-america-b` | alerta Info "recuperou", nós Online |
| 11 | Login Bruno: saldo preservado; nova transferência Ana → Bruno concluída | consistência |

**Falha a meio do 2PC (opcional, 2 min):** Admin → Nós & BD → Nó 3 "Falhar no COMMIT" → Ana transfere
40 EUR → estado **A confirmar** (202), saldo da Ana **não** desce, aparece "reservado 40,00" → desligar o
interruptor → em ≤ 10 s a transacção passa a **Concluída** (recuperação automática).

**Limitações a explicar:** coordenador único (bloqueio do 2PC se o Nó 1 cair depois dos votos; o Nó 1
é também o árbitro do failover); as duas zonas de cada região estão na mesma máquina; com a região
inteira em baixo, consistência em vez de disponibilidade (CAP).

## 6. NFS e interoperabilidade (2 min)

* Admin → **NFS** → *Gerar relatório e verificar* → criado pelo Nó 1, lido pelos Nós 2 e 3 com o mesmo SHA-256.
  ```powershell
  docker exec gsb-node3-america sh -c "grep gsb-shared /proc/mounts; ls -R /mnt/gsb-shared | head -30"
  ```
* Admin → **Banco parceiro** → validar `PRT-MZ-500001` / `Eduardo Nhaca` → XML enviado e recebido.
  ```powershell
  docker exec gsb-legacy-java java -cp /app/classes LegacyBankClient   # Java -> Python (JSON)
  ```

## 7. Fecho (1 min)

```powershell
python tests/run_all.py     # se houver tempo: 9 suites OK (~15 min)
```
Resumir: 3 nós independentes, 3 BD PostgreSQL com TLS, 2PC com recuperação, JWT RS256 validado em cada
nó, SHA-256, NFSv4 real, Python↔Java com rede interbancária (TCC, outbox, reconciliação), painéis com dados reais.

## Plano B

| Problema | Acção rápida |
|---|---|
| Um contentor não arranca | `docker compose logs <serviço>`; `docker compose up -d <serviço>` |
| Uma BD fica "Isolada" | reinicia-se sozinha em ~15 s e volta como réplica; ou `docker compose restart node3-db` |
| `nfs-server` em ciclo de reinício | `docker compose up -d nfs-kmod nfs-server` e reiniciar os nós |
| Browser recusa o certificado | "Avançadas → Continuar" ou importar `certificates/ca/ca.crt` |
| Dados confusos após ensaios | `docker compose down -v ; docker compose up -d` (90 s) |
| Sem Internet (CDN do Bootstrap) | usar Postman / testes automáticos para a demonstração |
