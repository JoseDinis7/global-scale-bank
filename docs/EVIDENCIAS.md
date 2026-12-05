# Evidências de funcionamento

Todas as evidências abaixo foram produzidas pela execução de `python tests/run_all.py` em 20/11/2026,
sobre bases de dados recriadas do zero (`docker compose down -v` + `up -d`). Os registos completos estão
em [`tests/evidencias/`](../tests/evidencias/): um `.log` por suite, `.json` com os dados devolvidos pelas
APIs e `run_all.txt` com a saída integral. As capturas de ecrã estão em [`docs/imagens/`](imagens/).

## Resumo

| Suite | Resultado |
|---|---|
| 01 — Comunicação entre os três nós | 16/16 |
| 02 — Transferências 2PC e regras bancárias | 29/29 |
| 03 — Segurança (JWT, perfis, SHA-256, TLS) | 32/32 |
| 04 — Concorrência | 9/9 |
| 05 — Tolerância a falhas | 31/31 |
| 06 — NFS e interoperabilidade Python ↔ Java | 18/18 |
| 07 — Administração e registo | 22/22 |
| 08 — Depósitos e levantamentos (numerário, M-Pesa, e-Mola) | 48/48 |
| 09 — Banco parceiro: rede interbancária (TCC, outbox, reconciliação) | 48/48 |
| **Total** | **253/253** |
| Colecção Postman (newman) | 63 pedidos, 65/65 asserções |

## 1. Transferência bem-sucedida entre Europa e América

```
-- Transferência Europa -> América: 100.00 EUR (Ana -> Bruno) --
  HTTP 201 estado=COMMITTED taxa=1.085 convertido=108.50 USD
  [PASSOU] Dois participantes em nós diferentes
  [PASSOU] Ambos os participantes COMMITTED
  [PASSOU] Câmbio registado (original, taxa demo, convertido)
  [PASSOU] Hash SHA-256 registado — 8067838e3ac29b4e60d06a6190c1074637931ced5c3e6e0dcd123c80f35c9b5c
  [PASSOU] Débito na Europa (BD do Nó 2) — 1000.00 -> 900.00 EUR
  [PASSOU] Crédito na América (BD do Nó 3) — 500.00 -> 608.50 USD
  [PASSOU] SHA-256 igual no coordenador e nos 2 participantes
```

Dados completos (antes/transacção/depois): `tests/evidencias/02_transferencia_eu_us.json`.
Também verificado: idempotência (repetição devolve a mesma transacção sem novo débito), transferência
USD → EUR (50.00 USD → 46.08 EUR @ 0.92166), rejeição de montante zero/negativo/3 decimais, saldo
insuficiente, destino inexistente, débito de conta alheia (403) e contas bloqueadas.

## 2. Comunicação entre os três nós

```
  [PASSOU] Nó 1 (central) responde por HTTPS — ip=172.28.0.10 host=node1-central
  [PASSOU] Nó 2 (Europa) responde por HTTPS — ip=172.28.0.20 host=node2-europe
  [PASSOU] Nó 3 (América) responde por HTTPS — ip=172.28.0.30 host=node3-america
  [PASSOU] DNS node2-europe -> 172.28.0.20      (8 nomes resolvidos de dentro do Nó 1)
  [PASSOU] gsb-node2-europe -> node3-america:8443 (TLS verificado pela CA)
  [PASSOU] gsb-node3-america -> node1-central:8443 (TLS verificado pela CA)
  [PASSOU] Monitor vê os nós 2 e 3 UP     (latências medidas: 5–15 ms)
```

## 3. Funcionamento do NFS

```
  [PASSOU] gsb-node1-central / gsb-node2-europe / gsb-node3-america montam nfs.gsb.local:/ (NFSv4)
  relatório: reports/2026/11/19/relatorio-213001.json  sha256=fd7c70087e23bade…
  [PASSOU] node1-central lê o relatório (mesmo SHA-256)
  [PASSOU] node2-europe lê o relatório (mesmo SHA-256)
  [PASSOU] node3-america lê o relatório (mesmo SHA-256)
  [PASSOU] gsb-node1-central lê ficheiro escrito pelo Nó 3
  [PASSOU] 600 linhas escritas por 3 nós em simultâneo, nenhuma corrompida
  [PASSOU] Existem ficheiros em audit/AAAA/MM/DD, reports/AAAA/MM/DD, receipts/AAAA/MM/DD
```

## 4. Segurança

```
  [PASSOU] Nó 2 / Nó 3 validam sozinhos o JWT emitido pelo Nó 1
  [PASSOU] Nó 2 rejeita token adulterado (role=ADMIN) -> 401 — Signature verification failed
  [PASSOU] Ataque de confusão de algoritmo (HS256) rejeitado
  [PASSOU] Token expirado rejeitado — Signature has expired
  [PASSOU] Ana não lê a conta do Bruno directamente no Nó 3 (403)
  [PASSOU] Mensagem adulterada rejeitada pelo participante (422) — o hash SHA-256 não corresponde à mensagem
  [PASSOU] API do Nó 1 negociou TLS moderno — TLSv1.3 TLS_AES_256_GCM_SHA384
  [PASSOU] Ligação da aplicação à BD central/europe/america usa TLS — TLSv1.3
  [PASSOU] BD rejeita ligações TCP sem TLS — FATAL: pg_hba.conf rejects connection ... no encryption
  [PASSOU] Palavras-passe guardadas como hash PBKDF2-SHA256 + sal
  [PASSOU] Cadeia SHA-256 dos registos de auditoria íntegra
  [PASSOU] Java rejeita JWT adulterado (401) e aceita JWT válido do Nó 1 (200)
```

## 5. Falha e recuperação de um nó

```
-- A3. Desligar o Nó 3 (docker compose stop node3-america) --
  [PASSOU] Coordenador detecta o Nó 3 como DOWN
-- A4. Nova transferência para conta no Nó 3 --
  HTTP 409 estado=ABORTED em 3790 ms — Nó 3 — América indisponível: ConnectError — destino inacessível,
  nenhum valor foi debitado
  [PASSOU] NÃO houve débito sem crédito (saldo da origem inalterado)
  [PASSOU] Nenhum valor ficou reservado na origem
  [PASSOU] Transferências dentro da Europa continuam a ser processadas
  [PASSOU] Alerta CRITICAL na tabela node_alerts / NODE_DOWN na auditoria / NODE_DOWN visível no NFS
-- A7. Reiniciar o Nó 3 --
  [PASSOU] Nó 3 volta a UP; saldo consistente; nova transferência confirmada; alerta de recuperação registado
-- B. Falha do Nó 3 durante a FASE 2 (COMMIT) --
  HTTP 202 estado=COMMITTING
  [PASSOU] Origem NÃO debitada enquanto o crédito não for confirmado
  [PASSOU] Montante fica apenas RESERVADO na origem — 40.00
  [PASSOU] Recuperação automática concluiu o COMMIT; débito e crédito aplicados exactamente uma vez
-- C. Nó 3 vota NÃO no PREPARE -> ROLLBACK --
  [PASSOU] Participante DEBIT (Europa) também foi abortado; reserva libertada, saldo intacto
-- D. Queda do COORDENADOR com transacção por concluir --
  [PASSOU] Coordenador reiniciado concluiu a transacção a partir do log durável
  [PASSOU] Nenhuma transacção pendente no fim
```

## 6. Concorrência

```
-- 30 transferências simultâneas (saldo só chega para ~15) --
  confirmadas=14 rejeitadas=16
  [PASSOU] Saldo final nunca negativo
  [PASSOU] Débito total = soma das transferências confirmadas
  [PASSOU] Crédito total = soma dos valores convertidos confirmados
-- 10 pedidos IGUAIS (mesma idempotency_key) em paralelo --
  [PASSOU] Uma única transacção criada; débito aplicado uma só vez
```

## 7. Interoperabilidade Python ↔ Java

```
Python -> Java (XML):
  [PASSOU] PRT-MZ-500001: valid=true — Conta válida e activa
  [PASSOU] PRT-US-700001: valid=false — Conta bloqueada no banco parceiro
Java -> Python (JSON):
  [Java -> Python] POST /api/auth/login -> HTTP 200
  [Java -> Python] GET /api/client/accounts -> HTTP 200
```

## 8. Depósitos e levantamentos (Saga)

M-Pesa e e-Mola são **simulados** (ver ARQUITECTURA.md §2.1).

```
-- Depósito a partir do M-Pesa (simulado) --
  HTTP 201 COMPLETED — 100.00 EUR = 6950.00 MZN @ 69.5 ref=MPC2E34939C7C
  [PASSOU] Carteira M-Pesa debitada em MZN / Conta creditada em EUR
-- Levantamento para o e-Mola (simulado) --
  [PASSOU] Carteira e-Mola creditada (30 EUR = 2085 MZN) / Conta debitada
-- Numerário --
  [PASSOU] Levantamento em numerário gera código para o balcão/ATM (LEV-xxxxxxxx)
-- Validações --
  [PASSOU] Número e-Mola rejeitado no canal M-Pesa (422)
  [PASSOU] Acima do limite por operação da carteira (152 900 MZN > 150 000) rejeitado
  [PASSOU] Saldo insuficiente na carteira -> rejeitado sem alterar a conta
  [PASSOU] Cliente não opera na conta de outro cliente (403)
  [PASSOU] Repetição (mesma idempotency_key) devolve a mesma operação; aplicada uma só vez
-- Saga: operador não regista o número no levantamento -> estorno --
  [PASSOU] Levantamento revertido (COMPENSATED); valor devolvido à conta; extracto mostra REVERSAL
-- Saga: banco recusa depois de a carteira pagar -> reembolso --
  [PASSOU] Depósito COMPENSATED; carteira reembolsada; conta inalterada
-- Saga: nó regional cai depois de a carteira pagar -> recuperação para a frente --
  HTTP 202 PROVIDER_CONFIRMED — Crédito pendente ... Será aplicado automaticamente quando o nó voltar.
  [PASSOU] Recuperação automática creditou a conta; carteira debitada uma única vez
-- Saga: resultado incerto num levantamento --
  [PASSOU] Levantamento incerto resolvido sem débito
-- 15 levantamentos em paralelo --
  [PASSOU] Só os que cabem no saldo são aceites (6 de 15); saldo nunca negativo
-- Integridade --
  [PASSOU] Mensagem adulterada rejeitada pelo nó regional (422)
  [PASSOU] Número de telemóvel completo nunca é exposto pela API
```

## 9. Banco parceiro — rede interbancária (TCC, outbox, reconciliação)

O banco parceiro é **simulado** (sistema legado Java deste protótipo); ver ARQUITECTURA.md §2.2.

```
-- Cotação: Confirmation of Payee, câmbio do parceiro, comissão, AML --
  HTTP 200 valid=True MATCH 100.00 EUR -> 6920.00 MZN @ 69.200000 comissão=0.50 total=100.50
  [PASSOU] Só o primeiro nome -> CLOSE_MATCH com sugestão mascarada (Eduardo N.)
  [PASSOU] Nome errado -> NO_MATCH, transferência não permitida
  [PASSOU] Controlo AML do parceiro: 2100 EUR (> 140 000 MZN) retido
-- Envio GSB -> Parceiro (TCC: TRY -> débito -> CONFIRM) --
  HTTP 201 COMPLETED ref=PRT-REF-… debitado=100.50 EUR creditado=6920.00 MZN
  [PASSOU] Repetição (mesma idempotency_key) sem novo débito; cotação só pode ser usada uma vez
-- Saldo insuficiente: o débito falha e a reserva no parceiro é CANCELADA --
-- Parceiro falha no CONFIRM depois do débito -> recuperação automática --
  HTTP 202 BANK_DEBITED — Confirmação pendente no banco parceiro …
  [PASSOU] Crédito RESERVADO no parceiro mas ainda não aplicado
  [PASSOU] Recuperação concluiu o CONFIRM; crédito aplicado exactamente uma vez
-- Parceiro desligado no TRY; journal (event sourcing) sobrevive ao reinício --
  [PASSOU] Parceiro indisponível no TRY -> FAILED, nada debitado
  [PASSOU] Saldos do parceiro reconstruídos a partir do journal após reinício
  [PASSOU] Journal íntegro (cadeia SHA-256)
-- Parceiro -> GSB: outbox + mensagem assinada (HMAC-SHA256) --
  PRT-TX-…: parceiro DELIVERED · GSB COMPLETED 71.94 EUR @ 0.01438849
  [PASSOU] Conta GSB inexistente -> recusada pelo GSB e reembolsada pelo parceiro
-- Store-and-forward: nó de destino em baixo --
  [PASSOU] Nó 2 em baixo -> mensagem fica na OUTBOX do parceiro
  [PASSOU] Outbox reentregou quando o Nó 2 voltou; Carlos creditado (1000 MZN = 14.39 EUR)
-- Segurança do canal interbancário --
  [PASSOU] Assinatura HMAC inválida -> 401 · mensagem com 1 h -> 401 (anti-replay)
  [PASSOU] Reenvio de uma transferência já entregue é idempotente
  [PASSOU] Java recusa TRY com JWT de CLIENTE (403) e pedidos sem JWT (401)
-- Parceiro indisponível > 2 min: a reserva TCC expira -> estorno no GSB --
  compensada em ~130 s — Banco parceiro não confirmou (EXPIRED …). Valor (incl. comissão) devolvido à conta.
-- Reconciliação e liquidação --
  [PASSOU] Livros do GSB e do parceiro consistentes (0 divergências)
  [PASSOU] Posição líquida calculada por moeda; relatório no NFS legível pelos 3 nós
```

## 10. Interface

| Captura | Conteúdo |
|---|---|
| [00_login.png](imagens/00_login.png) | autenticação e registo, estado público dos nós |
| [cliente_dashboard.png](imagens/cliente_dashboard.png) | saldo, conta, estatísticas e movimentos (dados do Nó 2) |
| [cliente_transferencia_resultado.png](imagens/cliente_transferencia_resultado.png) | transferência feita pela interface: 25,50 EUR → 27,67 USD, 2PC concluído |
| [cliente_depositar_levantar.png](imagens/cliente_depositar_levantar.png) · [cliente_deposito_confirmar.png](imagens/cliente_deposito_confirmar.png) | depósitos/levantamentos por numerário, M-Pesa e e-Mola |
| [admin_dashboard.png](imagens/admin_dashboard.png) | indicadores (incl. depósitos/levantamentos), gráfico, saldos por região, nós e alertas |
| [admin_operations.png](imagens/admin_operations.png) | todas as operações, com referências, estornos e reembolsos |
| [admin_nodes.png](imagens/admin_nodes.png) | nós, latência, três PostgreSQL em TLS 1.3, injecção de falhas |
| [cliente_ib_nome_semelhante.png](imagens/cliente_ib_nome_semelhante.png) · [cliente_ib_cotacao.png](imagens/cliente_ib_cotacao.png) · [cliente_outros_bancos.png](imagens/cliente_outros_bancos.png) | transferência para o banco parceiro: verificação do titular, cotação, resultado TCC |
| [admin_partner.png](imagens/admin_partner.png) | rede interbancária: contas do parceiro, transferência recebida (outbox), reconciliação e liquidação, journal |
| [admin_audit.png](imagens/admin_audit.png) · [admin_nfs.png](imagens/admin_nfs.png) | auditoria e NFS |
