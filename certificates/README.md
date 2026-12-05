# certificates/

Gerado automaticamente no primeiro `docker compose up` pelo serviço `certgen` (script
`security/gen_certs.sh`). **Não é versionado** (contém chaves privadas).

| Pasta | Conteúdo | Montado em |
|---|---|---|
| `ca/` | CA raiz de demonstração (`ca.crt`, `ca.key`) | — (só `ca.crt` é copiado para cada pasta) |
| `node1/` | certificado TLS + **chave privada JWT** + chave pública JWT | `node1-central:/certs` |
| `node2/`, `node3/`, `node2b/`, `node3b/` | certificado TLS + chave pública JWT | `node2-europe`, `node3-america` e as réplicas `-b` |
| `node1-db/`, `node2-db/`, `node3-db/`, `node2-db-b/`, `node3-db-b/` | certificado TLS do PostgreSQL | `*-db*:/certs` |
| `legacy/` | certificado, `keystore.p12`, chave pública JWT | `legacy-java:/certs` |

O gerador é **incremental**: só cria o que falta (ex.: certificados das réplicas B numa instalação antiga).
Regenerar tudo: apagar a pasta `certificates/` (excepto este README), `docker compose run --rm certgen`, `docker compose up -d --force-recreate`.
Para o browser confiar no site, importe `ca/ca.crt` como Autoridade de Certificação de Raiz.
