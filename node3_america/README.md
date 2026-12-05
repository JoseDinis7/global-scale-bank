# Nó 3 — Servidor Regional AMÉRICA

* Serviço: `node3-america` (172.28.0.30, porta host 8445) — mesmo código/imagem do Nó 2 (`regional_service/`), configurado por `node.env`.
* Base de dados: `node3-db` (172.28.0.31), base `gsb_america`, esquema `database/regional/`, dados `database/america/`.
* Moeda USD, contas `GSB-US-2xxxxx`.

## Alta disponibilidade

* Réplica B da aplicação: `node3-america-b` (172.28.0.32, porta host 8448), mesma imagem e `node.env`.
* BD: `node3-db` e `node3-db-b` (172.28.0.31 / .33) — primária + réplica síncrona; os papéis trocam-se num failover.
* Falha de uma zona: `docker compose stop node3-america node3-db` (a zona B assume); região inteira: `docker compose stop node3-america node3-america-b`.
