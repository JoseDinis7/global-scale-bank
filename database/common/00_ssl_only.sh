#!/bin/sh
# Executado uma única vez na inicialização da base de dados.
# Obriga TODAS as ligações TCP a usar TLS (hostssl) com autenticação SCRAM-SHA-256.
# Ligações TCP sem TLS são explicitamente rejeitadas (hostnossl ... reject).
set -e
cat > "$PGDATA/pg_hba.conf" <<'EOF'
# TYPE     DATABASE  USER  ADDRESS       METHOD
local      all       all                 trust
hostnossl  all       all   0.0.0.0/0     reject
hostnossl  all       all   ::/0          reject
hostssl    all       all   0.0.0.0/0     scram-sha-256
hostssl    all       all   ::/0          scram-sha-256
# replicação em streaming entre a primária e a réplica da região (também só por TLS)
hostssl    replication all  172.28.0.0/24  scram-sha-256
EOF
echo "[gsb] pg_hba.conf: apenas ligações TLS (hostssl) permitidas"
