# Nó 4 — Servidor Regional ÁFRICA

* Serviço: `node4-africa` (172.28.0.50, porta host 8449) — mesmo código/imagem dos Nós 2 e 3, configurado por `node.env`.
* Base de dados: `node4-db` (172.28.0.51), base `gsb_africa`, dados `database/africa/` — moeda **MZN**, contas `GSB-AF-3xxxxx`.
* Réplica síncrona da BD de África: `node4-db-b` + aplicação `node4-africa-b`, alojadas no **Nó América**.
* Este nó aloja a réplica da **Europa** (`node2-db-b`, `node2-europe-b`) e o membro `etcd-africa` do quórum.
