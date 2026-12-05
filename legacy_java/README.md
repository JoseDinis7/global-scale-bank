# legacy_java/ — Banco Parceiro (sistema legado)

Java 21 sem frameworks (`com.sun.net.httpserver`), compilado no `Dockerfile`. Simula **outra instituição
bancária**, com o seu próprio livro, as suas regras e um protocolo XML.

| Classe | Papel |
|---|---|
| `PartnerBankServer` | HTTPS (keystore PKCS#12) na porta 8446, API **XML**; valida os JWT RS256 do Nó 1 com a chave pública e o **perfil** (SERVICE/ADMIN/CLIENT) de cada serviço |
| `PartnerLedger` | livro-razão: contas, cotações, transferências; **TCC** (reserva com prazo, confirmação, cancelamento, *tombstones*), **Confirmation of Payee**, comissão, **AML**; persistência por **event sourcing** num journal encadeado por SHA-256 |
| `GsbConnector` | entrega Parceiro → GSB (JSON) assinada com **HMAC-SHA256**; usada pela **outbox** (reentrega a cada 10 s) |
| `LegacyBankClient` | sentido Java → Python: login e consulta de contas na API JSON do Nó 1 |

Serviços: `/legacy/health`, `/legacy/validate-account`, `/legacy/accounts`, `/legacy/interbank/{quote,try,confirm,cancel,statement,send,return}`,
`/legacy/interbank/transfers/{id}`, `/legacy/admin/{chaos,journal}` — ver [docs/API.md](../docs/API.md#banco-parceiro--java-httpslocalhost8446)
e [docs/ARQUITECTURA.md §2.2](../docs/ARQUITECTURA.md#22-rede-interbancária-com-o-banco-parceiro--tcc-outbox-e-reconciliação).

Configuração (`docker-compose.yml`): `INTERBANK_HMAC_SECRET` (do `.env`), `GSB_URL`, `DATA_DIR=/data`
(volume `legacy-data`), `HOLD_TTL_SECONDS=120`, `QUOTE_TTL_SECONDS=120`, `OUTBOX_RETRY_SECONDS=10`.

```powershell
docker exec gsb-legacy-java java -cp /app/classes LegacyBankClient https://node1-central:8443 ana.silva@gsb.local Cliente@2026
docker exec gsb-legacy-java tail -n 5 /data/journal.log          # eventos do livro do parceiro
docker compose logs -f legacy-java                                 # TRY / CONFIRM / OUTBOX em tempo real
```
