# Guia de implementação por fases

Este guia acompanha a construção do Global-Scale Bank num computador pessoal, fase a fase. Cada fase
indica o objectivo, as ferramentas, os comandos exactos, os ficheiros envolvidos (o código completo está
no repositório, no caminho indicado), o resultado esperado, como validar e os erros mais comuns.
**Não avance para a fase seguinte sem a validação da anterior passar.**

Convenções: os comandos são para **PowerShell** no Windows; em Linux/macOS/Git Bash são iguais excepto
quando indicado. Todos os comandos executam-se na pasta raiz do projecto.

---

## FASE 1 — Preparação do ambiente

**Objectivo:** instalar e verificar as ferramentas.

| Ferramenta | Versão usada | Para quê |
|---|---|---|
| Docker Desktop (Windows/macOS) ou Docker Engine (Linux) | Engine 29, Compose v2 | executar os 3 nós, BD, NFS e Java |
| WSL 2 (só Windows) | — | motor Linux do Docker Desktop |
| Git | 2.x | controlo de versões |
| Python | 3.10+ (testado com 3.13) | executar os testes automáticos (sem bibliotecas extra) |
| Postman (opcional) | 10+ | testes manuais da API |
| VS Code (opcional) | — | editor |

Java **não** precisa de estar instalado no PC: o módulo Java é compilado dentro de um contentor
(`eclipse-temurin:21-jdk`). Do mesmo modo, as bibliotecas Python dos serviços são instaladas nas imagens.

**Comandos:**

```powershell
wsl --install                      # só Windows, se o WSL ainda não existir (reiniciar o PC)
winget install Docker.DockerDesktop
winget install Git.Git
winget install Python.Python.3.12
# Linux (Ubuntu):  curl -fsSL https://get.docker.com | sh ; sudo usermod -aG docker $USER
```

**Resultado esperado / validação:**

```powershell
docker --version            # Docker version 2x.x
docker compose version      # Docker Compose version v2.x
docker run --rm hello-world # "Hello from Docker!"
python --version
git --version
```

**Erros comuns**

| Erro | Solução |
|---|---|
| `docker: error during connect ... dockerDesktopLinuxEngine` | o Docker Desktop não está aberto; inicie-o e espere pelo ícone verde |
| `WSL 2 installation is incomplete` | `wsl --update` e reiniciar |
| Disco cheio durante o build | as imagens ocupam ~3 GB; liberte espaço ou `docker builder prune` |
| Virtualização desactivada | activar VT-x/AMD-V na BIOS |

---

## FASE 2 — Criação dos três nós e configuração da rede

**Objectivo:** definir os contentores dos três nós numa rede privada com IPs e DNS fixos.

**Ficheiros:** [`docker-compose.yml`](../docker-compose.yml), [`node2_europe/node.env`](../node2_europe/node.env),
[`node3_america/node.env`](../node3_america/node.env), [`.env.example`](../.env.example).

Rede definida no compose:

```yaml
networks:
  gsb-net:
    name: gsb-net
    driver: bridge
    ipam:
      config:
        - subnet: 172.28.0.0/24
          gateway: 172.28.0.1
```

| Serviço | IP | Alias DNS | Porta host |
|---|---|---|---|
| node1-central | 172.28.0.10 | node1.gsb.local | 8443 |
| node1-db | 172.28.0.11 | db.node1.gsb.local | — |
| nfs-server | 172.28.0.12 | nfs.gsb.local | — |
| node2-europe | 172.28.0.20 | node2.gsb.local | 8444 |
| node2-db | 172.28.0.21 | db.node2.gsb.local | — |
| node3-america | 172.28.0.30 | node3.gsb.local | 8445 |
| node3-db | 172.28.0.31 | db.node3.gsb.local | — |
| node2-europe-b / node2-db-b | 172.28.0.22 / .23 | node2b.gsb.local | 8447 / — |
| node3-america-b / node3-db-b | 172.28.0.32 / .33 | node3b.gsb.local | 8448 / — |
| legacy-java | 172.28.0.40 | legacy.gsb.local | 8446 |

**Comandos:**

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1   # cria .env e arranca tudo
# alternativa manual:
Copy-Item .env.example .env       # e editar as palavras-passe
docker compose up -d --build
docker compose ps
docker network inspect gsb-net --format "{{range .Containers}}{{.Name}} {{.IPv4Address}}{{println}}{{end}}"
```

**Resultado esperado:** todos os serviços `Up (healthy)` (o `certgen` termina com `Exited (0)`):

```
gsb-legacy-java     Up (healthy)
gsb-nfs-kmod        Up
gsb-nfs-server      Up
gsb-node1-central   Up (healthy)
gsb-node1-db        Up (healthy)
gsb-node2-db        Up (healthy)
gsb-node2-europe    Up (healthy)
gsb-node3-america   Up (healthy)
gsb-node3-db        Up (healthy)
```

**Validação:**

```powershell
docker exec gsb-node1-central getent hosts node2-europe node3-america nfs.gsb.local
docker exec gsb-node2-europe curl -s --cacert /certs/ca.crt https://node3-america:8443/health
python tests/test_01_comunicacao.py          # 16/16 verificações
```

**Erros comuns**

| Erro | Solução |
|---|---|
| `Pool overlaps with other one on this address space` | outra rede Docker usa 172.28.0.0/24: `docker network ls` e remova-a, ou mude a sub-rede (e os IPs) no compose e no `gen_certs.sh` |
| `port is already allocated` (8443…8446) | outro programa usa a porta: altere o lado esquerdo de `ports:` (ex. `"9443:8443"`) |
| `required variable ... is missing a value` | falta o `.env` — corra o `setup.ps1` ou copie o `.env.example` |
| `setup.ps1`: `Unexpected token` / letras estranhas (`Ã©`) | o script foi guardado com acentos em UTF-8 sem BOM; o PowerShell 5.1 lê-o mal. Use o `setup.ps1` original (só ASCII) ou guarde-o como "UTF-8 com BOM" |
| Contentores Python reiniciam em ciclo | ver `docker compose logs node1-central`; normalmente a BD ainda não estava pronta ou o `.env` mudou depois de criar a BD (ver Fase 3) |

---

## FASE 3 — Bases de dados regionais

**Objectivo:** três PostgreSQL independentes com esquema, restrições, índices e dados de demonstração.

**Ficheiros:**
* [`database/central/01_schema.sql`](../database/central/01_schema.sql) e `02_seed.sql` — Nó 1
* [`database/regional/01_schema.sql`](../database/regional/01_schema.sql) — esquema dos Nós 2 e 3
* [`database/europe/02_seed.sql`](../database/europe/02_seed.sql), [`database/america/02_seed.sql`](../database/america/02_seed.sql)
* [`database/common/00_ssl_only.sh`](../database/common/00_ssl_only.sh) — só aceita ligações TLS

Os scripts são montados em `/docker-entrypoint-initdb.d/` e executados **apenas na primeira criação** do
volume. Detalhes do modelo em [BASE_DE_DADOS.md](BASE_DE_DADOS.md).

**Validação:**

```powershell
docker exec gsb-node2-db psql -U gsb_europe  -d gsb_europe  -c "\dt"
docker exec gsb-node2-db psql -U gsb_europe  -d gsb_europe  -c "select account_number, balance, currency from accounts"
docker exec gsb-node3-db psql -U gsb_america -d gsb_america -c "select account_number, balance, currency from accounts"
docker exec gsb-node1-db psql -U gsb_central -d gsb_central -c "select email, role, region from users"
```

Resultado: a Europa só tem contas `GSB-EU-…` em EUR, a América só `GSB-US-…` em USD, o Nó 1 não tem
tabela `accounts`.

**Erros comuns**

| Erro | Solução |
|---|---|
| Alterou um `.sql` e nada mudou | os scripts só correm com volume vazio: `docker compose down -v` e `up -d` (apaga os dados) |
| `password authentication failed` após mudar o `.env` | a palavra-passe ficou gravada no volume — `docker compose down -v` |
| `could not load server certificate file` | certificados em falta: confirmar `certificates/node2-db/server.crt`; ver Fase 9 |
| Script `.sh` com `\r` (CRLF) | o `.gitattributes` força LF; se editou no Windows, guarde com fim de linha LF |

---

## FASE 4 — Backend e APIs

**Objectivo:** serviços FastAPI do Nó 1 e dos nós regionais.

**Ficheiros (Nó 1 — `node1/app/`):** `main.py` (aplicação, middleware, frontend), `config.py`, `db.py`
(pool PostgreSQL), `regional.py` (cliente HTTPS para os Nós 2/3), `routes_auth.py`, `routes_client.py`,
`routes_admin.py`, `coordinator.py`, `monitor.py`, `audit.py`, `receipts.py`, `legacy.py`;
[`node1/Dockerfile`](../node1/Dockerfile), [`node1/requirements.txt`](../node1/requirements.txt).

**Ficheiros (Nós 2/3 — `regional_service/app/`):** `main.py`, `config.py`, `db.py`, `auth.py`,
`audit.py`, `participant.py`; [`regional_service/Dockerfile`](../regional_service/Dockerfile).

Dependências Python (instaladas na imagem): `fastapi`, `uvicorn[standard]`, `psycopg[binary]`,
`psycopg-pool`, `PyJWT[crypto]`, `httpx`, `reportlab`.

**Comandos:**

```powershell
docker compose build node1-central node2-europe node3-america
docker compose up -d
docker compose logs -f node1-central      # Ctrl+C para sair
```

**Resultado esperado:** `Uvicorn running on https://0.0.0.0:8443`; documentação em
https://localhost:8443/api/docs, https://localhost:8444/docs e https://localhost:8445/docs.

**Validação:**

```powershell
curl.exe --ssl-no-revoke --cacert certificates\ca\ca.crt https://localhost:8443/api/health
curl.exe --ssl-no-revoke --cacert certificates\ca\ca.crt https://localhost:8444/health
```

**Erros comuns**

| Erro | Solução |
|---|---|
| `curl: (60) ... revocation` no Windows | o curl do Windows (Schannel) tenta verificar revogação: usar `--ssl-no-revoke` |
| Alterações no código não aparecem | o código Python está **dentro** da imagem: `docker compose up -d --build`. O frontend é montado em directo (basta recarregar a página) |
| `ModuleNotFoundError: gsb_security` | correr com a imagem (o `PYTHONPATH=/srv/common` está no Dockerfile) |

---

## FASE 5 — Autenticação e perfis de acesso

**Objectivo:** login com JWT emitido pelo Nó 1, perfis ADMIN/CLIENT/SERVICE, protecção dos endpoints.

**Ficheiros:** [`security/gsb_security.py`](../security/gsb_security.py) (PBKDF2, `JWTIssuer`,
`JWTValidator`), [`node1/app/auth.py`](../node1/app/auth.py), [`node1/app/routes_auth.py`](../node1/app/routes_auth.py),
[`regional_service/app/auth.py`](../regional_service/app/auth.py).

**Comandos (PowerShell):**

```powershell
$login = Invoke-RestMethod -Method Post -Uri https://localhost:8443/api/auth/login `
  -ContentType "application/json" -Body '{"email":"ana.silva@gsb.local","password":"Cliente@2026"}' `
  -SkipCertificateCheck          # PowerShell 7; no 5.1 importe primeiro a CA (ver Fase 9)
$h = @{ Authorization = "Bearer $($login.access_token)" }
Invoke-RestMethod -Uri https://localhost:8443/api/client/accounts -Headers $h -SkipCertificateCheck
Invoke-RestMethod -Uri https://localhost:8444/internal/whoami     -Headers $h -SkipCertificateCheck  # validado pelo Nó 2
Invoke-RestMethod -Uri https://localhost:8443/api/admin/dashboard -Headers $h -SkipCertificateCheck  # 403
```

**Resultado esperado:** token de ~750 caracteres; o Nó 2 responde `"validated_by": "node2-europe"`;
o cliente recebe 403 no painel de administração.

**Validação:** `python tests/test_03_seguranca.py` (32/32) e `python tests/test_07_administracao.py`.

**Erros comuns**

| Erro | Solução |
|---|---|
| 401 `Signature verification failed` nos Nós 2/3 | as chaves JWT foram regeneradas e algum contentor tem a antiga: `docker compose up -d --force-recreate node1-central node2-europe node3-america` |
| 401 `Signature has expired` | o token dura 60 min (`JWT_TTL_MINUTES`); fazer login de novo |
| 401 após bloquear o utilizador | comportamento esperado: o Nó 1 verifica o estado do utilizador a cada pedido |

---

## FASE 6 — Funcionalidades bancárias

**Objectivo:** contas, saldos, movimentos, regras de negócio e precisão decimal.

**Ficheiros:** `regional_service/app/main.py` (contas, extracto, criação de cliente/conta),
`node1/app/routes_client.py`, `node1/app/coordinator.py` (`parse_amount` e validações).

Regras implementadas e onde são garantidas:

| Regra | Aplicação | Base de dados |
|---|---|---|
| Sem saldos negativos | PREPARE verifica `balance - reserved >= amount` | `CHECK (balance >= 0)`, `CHECK (reserved <= balance)` |
| Montante > 0 e 2 casas decimais | `parse_amount` (422) | `CHECK (amount > 0)` |
| Conta bloqueada não transfere/recebe | validação no Nó 1 + voto NÃO no participante | domínio `status` |
| Saldo insuficiente | 422 no Nó 1 + voto NÃO no PREPARE | — |
| Conta de destino existe | consulta ao nó de destino; ABORTED se não existir | `account_number UNIQUE` |
| Duplicados | `idempotency_key` | `UNIQUE` |
| Tudo registado | auditoria (BD + NFS) e movimentos | `audit_logs`, `transactions` |
| Precisão | `Decimal`, montantes em *string* no JSON | `NUMERIC(18,2)` |

**Depósitos e levantamentos (v1.1):** o cliente deposita ou levanta por **numerário** (balcão/ATM),
**M-Pesa** (84/85) ou **e-Mola** (86/87) — painel do cliente → *Depositar / Levantar*. Ficheiros:
`node1/app/operations.py` (orquestração Saga), `node1/app/mobile_money.py` (**simulador** dos operadores),
`regional_service/app/operations.py` (aplicação na conta), `node1/app/migrations.py` e
`regional_service/app/migrations.py` (actualizam BD existentes no arranque). Números de teste do simulador:
terminados em `000` = não registado, `999` = operador indisponível. Explicação em
[ARQUITECTURA.md §2.1](ARQUITECTURA.md#21-depósitos-e-levantamentos-numerário-m-pesa-e-mola--padrão-saga).

**Validação:** `python tests/test_02_transferencias.py` (29/29) e
`python tests/test_08_depositos_levantamentos.py` (48/48).

**Erros comuns:** montantes enviados como número JSON (`100.5`) são aceites, mas para evitar
arredondamentos do cliente envie *strings* (`"100.50"`).

---

## FASE 7 — Transferências distribuídas com 2PC

**Objectivo:** transferência atómica entre duas bases de dados em nós diferentes.

**Ficheiros:** [`node1/app/coordinator.py`](../node1/app/coordinator.py) (coordenador, fase 2,
recuperação), [`regional_service/app/participant.py`](../regional_service/app/participant.py)
(PREPARE/COMMIT/ABORT). Explicação completa e diagrama de sequência em
[ARQUITECTURA.md §2](ARQUITECTURA.md#2-fluxo-de-uma-transferência-distribuída-2pc).

**Comandos:** no painel do cliente (Ana) → *Transferir* → destino `GSB-US-200001`, 100 EUR. Ou:

```powershell
$body = @{ source_account="GSB-EU-100001"; destination_account="GSB-US-200001"; amount="100.00";
           idempotency_key=[guid]::NewGuid().ToString(); description="Demo" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri https://localhost:8443/api/transfers -Headers $h `
  -ContentType "application/json" -Body $body -SkipCertificateCheck
```

**Resultado esperado:** `status: COMMITTED`, `exchange_rate: 1.085`, `converted_amount: 108.50`, dois
participantes `COMMITTED` (`node2-europe` DEBIT, `node3-america` CREDIT). Saldos: Ana 900.00 EUR,
Bruno 608.50 USD — verificar directamente nas duas BD:

```powershell
docker exec gsb-node2-db psql -U gsb_europe  -d gsb_europe  -c "select * from transaction_participants order by prepared_at desc limit 2"
docker exec gsb-node3-db psql -U gsb_america -d gsb_america -c "select type, amount, balance_after, description from transactions order by id desc limit 2"
```

**Validação:** `python tests/test_02_transferencias.py` e `python tests/test_04_concorrencia.py` (9/9).

**Erros comuns**

| Situação | Explicação |
|---|---|
| Transferência fica `COMMITTING` (HTTP 202) | um participante não confirmou a fase 2; o recovery tenta a cada 10 s. Ver *Nós & BD* → modo de falha activo? |
| `ABORTED` com "Nó 3 — América indisponível" | o Nó 3 está parado (`docker compose start node3-america`) |
| Valores `reserved` > 0 que não desaparecem | há transacções pendentes: *Transacções → Pendentes* → *Executar recuperação 2PC* |

---

## FASE 8 — Interoperabilidade com Java

**Objectivo:** sistema legado em Java que comunica com o Python por API (XML e JSON).

**Ficheiros:** [`legacy_java/src/PartnerBankServer.java`](../legacy_java/src/PartnerBankServer.java)
(servidor HTTPS/XML, valida JWT), [`legacy_java/src/LegacyBankClient.java`](../legacy_java/src/LegacyBankClient.java)
(cliente Java → API Python), [`legacy_java/Dockerfile`](../legacy_java/Dockerfile) (compila com `javac`
no contentor), [`node1/app/legacy.py`](../node1/app/legacy.py) (adaptador JSON ↔ XML). Rede interbancária:
[`PartnerLedger.java`](../legacy_java/src/PartnerLedger.java) (livro, TCC, event sourcing),
[`GsbConnector.java`](../legacy_java/src/GsbConnector.java) (outbox, HMAC) e
[`node1/app/interbank.py`](../node1/app/interbank.py) (orquestração TCC, recepção, reconciliação).

**Comandos:**

```powershell
docker compose logs legacy-java                               # "Banco Parceiro ... a escutar em https://0.0.0.0:8446"
# Python -> Java: painel admin > Banco parceiro > validar PRT-MZ-500001
# Java -> Python:
docker exec gsb-legacy-java java -cp /app/classes LegacyBankClient https://node1-central:8443 ana.silva@gsb.local Cliente@2026
# Compilar localmente (opcional, requer JDK 21):
javac -d legacy_java/out legacy_java/src/*.java
```

**Resultado esperado:** `valid=true` para `PRT-MZ-500001`; o cliente Java imprime
`POST /api/auth/login -> HTTP 200` e o JSON das contas.

**Validação:** `python tests/test_06_nfs_interop.py` e `python tests/test_09_banco_parceiro.py` (48 verificações, ~4 min).

**Erros comuns**

| Erro | Solução |
|---|---|
| `defina INTERBANK_HMAC_SECRET no .env` ao arrancar | `.env` criado por uma versão anterior: correr de novo `scripts\setup.ps1` (acrescenta o segredo) |
| Transferências do parceiro ficam "Na outbox" com `HTTP 401` | o segredo do Nó 1 e do Java diferem: `docker compose up -d node1-central legacy-java` após corrigir o `.env` |
| `keystore password was incorrect` | o `.env` mudou depois de gerar o `keystore.p12`; regenerar certificados (Fase 9) |
| 401 `JWT inválido` no Java | o contentor tem uma chave pública antiga: `docker compose restart legacy-java` |

---

## FASE 9 — TLS, JWT e SHA-256

**Objectivo:** PKI própria, HTTPS em todos os serviços, TLS nas BD, assinaturas JWT e integridade SHA-256.

**Ficheiros:** [`security/gen_certs.sh`](../security/gen_certs.sh) (executado pelo serviço `certgen`),
`security/gsb_security.py`, `database/common/00_ssl_only.sh`, comando dos serviços `*-db` no compose.

O `certgen` cria em `certificates/`:

```
ca/ca.crt, ca/ca.key           CA raiz (a chave nunca é montada nos serviços)
node1/ server.crt server.key ca.crt jwt_private.pem jwt_public.pem
node2/ node3/ server.* ca.crt jwt_public.pem         (sem chave privada JWT)
node1-db/ node2-db/ node3-db/  server.* ca.crt
legacy/ server.* keystore.p12 ca.crt jwt_public.pem
```

**Comandos:**

```powershell
openssl x509 -in certificates/node1/server.crt -noout -subject -issuer -ext subjectAltName
docker exec gsb-node2-europe python -c "from app.db import fetch_one; print(fetch_one('select ssl, version, cipher from pg_stat_ssl where pid=pg_backend_pid()'))"
docker exec gsb-node2-db psql "host=node2-db sslmode=disable user=gsb_europe dbname=gsb_europe" -c "select 1"   # deve ser REJEITADO
# Regenerar toda a PKI:
Remove-Item certificates\.generated ; docker compose run --rm certgen ; docker compose up -d --force-recreate
```

**Confiar na CA (para o browser não avisar):** Windows → `certmgr.msc` → *Autoridades de Certificação
de Raiz Fidedignas* → *Importar* → `certificates\ca\ca.crt`. (Remova-a no fim do exame.)

**Resultado esperado:** `{'ssl': True, 'version': 'TLSv1.3', 'cipher': 'TLS_AES_256_GCM_SHA384'}`;
ligação sem TLS rejeitada com `pg_hba.conf rejects connection ... no encryption`.

**Validação:** `python tests/test_03_seguranca.py` — inclui token adulterado, *alg confusion*, token
expirado, mensagem 2PC adulterada (422), TLS da API e das BD, hashes das palavras-passe, cadeia de auditoria.

**Erros comuns**

| Erro | Solução |
|---|---|
| `CA cert does not include key usage extension` (Python 3.13) | CA antiga: regenerar (o script actual já inclui `keyUsage`) |
| Browser: `NET::ERR_CERT_AUTHORITY_INVALID` | normal com CA própria: importar a CA ou "Avançadas → Continuar" |
| Certificados regenerados mas serviços falham | recriar os contentores para relerem os ficheiros (`--force-recreate`) |

---

## FASE 10 — NFS

**Objectivo:** sistema de ficheiros partilhado pelos três nós.

**Ficheiros:** serviços `nfs-kmod` e `nfs-server` no compose, [`nfs/mount_nfs.sh`](../nfs/mount_nfs.sh)
(montagem em cada nó), [`nfs/gsb_nfs.py`](../nfs/gsb_nfs.py) (escrita/leitura organizada por data e tipo).

**Comandos:**

```powershell
docker logs gsb-nfs-kmod                                   # "nfsd disponível"
docker exec gsb-node2-europe sh -c "grep gsb-shared /proc/mounts"
docker exec gsb-node1-central sh -c "echo 'criado no Nó 1' > /mnt/gsb-shared/reports/teste.txt"
docker exec gsb-node3-america cat /mnt/gsb-shared/reports/teste.txt
docker exec gsb-node2-europe sh -c "find /mnt/gsb-shared -type f | head -20"
```

**Resultado esperado:** `nfs.gsb.local:/ /mnt/gsb-shared nfs4 rw,...,vers=4.2,...`; o Nó 3 lê o ficheiro
criado pelo Nó 1. No painel do administrador → *NFS* → *Gerar relatório e verificar*: os três nós lêem o
mesmo ficheiro com o mesmo SHA-256.

**Validação:** `python tests/test_06_nfs_interop.py` (18/18).

**Erros comuns**

| Erro | Solução |
|---|---|
| `nfs-server` em `Restarting` com "nfsd module is not loaded" | `docker compose up -d nfs-kmod` (carrega o módulo); em Linux nativo: `sudo modprobe nfsd` |
| Funcionalidades NFS lentas/indisponíveis nos primeiros ~90 s | *grace period* do NFSv4 após o servidor arrancar; a API não bloqueia (escritas assíncronas, tempo limite de 8 s) — aguarde |
| `[nfs] AVISO: não foi possível montar` | o nó arrancou sem NFS (usa pasta local): `docker compose restart node2-europe` depois do `nfs-server` estar activo |
| Contentor demora a parar | evite `--force-recreate` em todos os serviços ao mesmo tempo (o servidor NFS pára antes dos clientes); use `docker compose down` e depois `up -d` |

---

## FASE 11 — Painéis do Administrador e do Cliente

**Objectivo:** interface web que consome as APIs reais.

**Ficheiros:** [`frontend/index.html`](../frontend/index.html) (login/registo),
[`frontend/client.html`](../frontend/client.html) + [`js/client.js`](../frontend/js/client.js),
[`frontend/admin.html`](../frontend/admin.html) + [`js/admin.js`](../frontend/js/admin.js),
[`js/api.js`](../frontend/js/api.js) (cliente da API, sessão, formatação), [`css/style.css`](../frontend/css/style.css).
Bootstrap 5.3 e Bootstrap Icons são carregados de `cdn.jsdelivr.net` (requer Internet no browser).

| Painel do cliente | Painel do administrador |
|---|---|
| Dashboard (saldo disponível/contabilístico, n.º conta, estatísticas, últimos movimentos) | Dashboard (clientes, contas, volume, aprovadas/pendentes/rejeitadas, gráfico 14 dias, saldos por região, nós, alertas) |
| Transferir (verificação do destino, pré-visualização de câmbio, confirmação, resultado 2PC) | Clientes (pesquisa, criar com depósito inicial, editar, extracto) |
| Movimentos (extracto + detalhe de cada transacção) | Contas (bloquear/activar), Transacções (filtros, detalhe, verificação SHA-256, recuperação) |
| Comprovativos (lista, detalhe, PDF) | Nós & BD (estado, latência, TLS, tabelas, injecção de falhas), Alertas, Auditoria (central e regional, verificação da cadeia) |
| Perfil (dados pessoais e localização dos dados) | NFS (ficheiros, prova de partilha), Banco parceiro (XML), Utilizadores |

**Comandos:** abrir https://localhost:8443 e iniciar sessão (credenciais no README).

**Validação:** capturas em [`docs/imagens/`](imagens/). Nenhum valor é calculado no browser: os saldos
mudam só depois da resposta da API.

**Erros comuns:** página sem estilos → sem Internet para o CDN; "Sessão expirada" → token de 60 min
expirou; dados parciais (faixa vermelha) → um nó regional está em baixo (comportamento esperado).

---

## FASE 12 — Testes de integração, concorrência e tolerância a falhas

**Objectivo:** provar automaticamente todos os requisitos.

**Ficheiros:** [`tests/`](../tests/) — `test_01_comunicacao.py` … `test_07_administracao.py`,
`run_all.py`, `gsb_test_lib.py`; colecção Postman em `tests/postman/`.

**Comandos:**

```powershell
python tests/run_all.py                             # tudo (~3 min; inclui parar/arrancar o Nó 3 e reiniciar o Nó 1)
python tests/test_05_tolerancia_falhas.py           # só o cenário de falhas
npx newman run tests/postman/GlobalScaleBank.postman_collection.json --ssl-extra-ca-certs certificates/ca/ca.crt
```

**Resultado esperado:** `RESUMO` com as 8 suites `OK` (205 verificações). Registos e JSON em
`tests/evidencias/`.

| Suite | Verificações | O que prova |
|---|---|---|
| 01 comunicação | 16 | HTTPS nos 3 nós, DNS/IPs, chamadas entre contentores, monitor |
| 02 transferências | 29 | 2PC EU↔US, câmbio, idempotência, regras, conta bloqueada, comprovativo, SHA-256 |
| 03 segurança | 32 | JWT independente, adulteração, *alg confusion*, expiração, RBAC, SHA-256, TLS API/BD, PBKDF2, auditoria |
| 04 concorrência | 9 | 30 transferências paralelas, sem negativos, conservação, idempotência paralela |
| 05 tolerância a falhas | 31 | cenário de 11 passos + falha no COMMIT + voto NÃO + queda do coordenador |
| 06 NFS e interop. | 18 | montagem, leitura cruzada, escrita concorrente, Python↔Java |
| 07 administração | 22 | registo, criação/edição de clientes, bloqueio, endpoints de admin |
| 08 depósitos e levantamentos | 48 | numerário, M-Pesa e e-Mola (simulados), conversão MZN, validações, idempotência, compensações da Saga, recuperação, concorrência, SHA-256 |

**Erros comuns:** executar os testes nos primeiros 60–90 s após `docker compose up` pode dar *timeouts*
nas operações NFS (grace period) — aguarde; `docker` tem de estar no PATH (os testes usam o CLI).

---

## FASE 13 — Documentação e preparação da demonstração

**Objectivo:** entregáveis finais.

| Entregável | Local |
|---|---|
| Código-fonte e repositório | raiz do projecto (Git) |
| docker-compose.yml | [`docker-compose.yml`](../docker-compose.yml) |
| README | [`README.md`](../README.md) |
| Diagrama da arquitectura | [ARQUITECTURA.md](ARQUITECTURA.md) (Mermaid; o GitHub desenha-o) |
| Esquema das BD | [BASE_DE_DADOS.md](BASE_DE_DADOS.md) |
| Documentação das APIs | [API.md](API.md) + `/api/docs` (Swagger) |
| Relatório técnico PDF | [RELATORIO_TECNICO.pdf](RELATORIO_TECNICO.pdf) — `python scripts/gerar_relatorio.py` (requer `pip install reportlab`) |
| Evidências (transferências, comunicação, NFS, segurança, falhas) | [EVIDENCIAS.md](EVIDENCIAS.md), `tests/evidencias/`, `docs/imagens/` |
| Roteiro da demonstração | [ROTEIRO_DEMONSTRACAO.md](ROTEIRO_DEMONSTRACAO.md) |

**Comandos Git:**

```powershell
git add .
git commit -m "Global-Scale Bank: 3 nós, 2PC, JWT/TLS/SHA-256, NFS, Java, painéis"
git remote add origin https://github.com/<utilizador>/global-scale-bank.git
git push -u origin main
```

O `.gitignore` exclui `.env` e `certificates/` (segredos e chaves privadas nunca vão para o GitHub).

**Antes da defesa:** `docker compose down -v` + `docker compose up -d` para repor os dados de
demonstração, esperar 90 s, correr `python tests/test_01_comunicacao.py` e seguir o
[roteiro](ROTEIRO_DEMONSTRACAO.md).
