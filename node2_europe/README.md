# Nó 2 — Servidor Regional EUROPA

* Serviço: `node2-europe` (172.28.0.20, porta host 8444) — código em `regional_service/` configurado por `node.env`.
* Base de dados: `node2-db` (172.28.0.21), base `gsb_europe`, esquema `database/regional/`, dados `database/europe/`.
* Moeda EUR, contas `GSB-EU-1xxxxx`.
* Valida os JWT do Nó 1 apenas com a chave pública (`certificates/node2/jwt_public.pem`).
* Participa nas transferências 2PC (`/internal/2pc/*`) e regista operações em `audit_logs` e no NFS.

## Alta disponibilidade

* Réplica B da aplicação: `node2-europe-b` (172.28.0.22, porta host 8447), mesma imagem e `node.env`.
* BD: `node2-db` e `node2-db-b` (172.28.0.21 / .23) — primária + réplica síncrona; os papéis trocam-se num failover.
* Falha de uma zona: `docker compose stop node2-europe node2-db` (a zona B assume); região inteira: `docker compose stop node2-europe node2-europe-b`.
