#!/bin/sh
# Arranque de uma instância PostgreSQL REGIONAL com alta disponibilidade (primária + réplica).
#
# Cada região tem duas instâncias (zona A e zona B) ligadas por replicação em streaming
# SÍNCRONA sobre TLS. Este script corre antes do PostgreSQL e decide o papel da instância:
#
#   * a outra instância (HA_PEER) é PRIMÁRIA  -> esta instância é (re)clonada a partir dela com
#     pg_basebackup e arranca como RÉPLICA (standby). Cobre: primeiro arranque da réplica, réplica
#     que esteve em baixo, e a antiga primária que volta depois de um failover (evita split-brain:
#     a primária "velha" nunca volta a aceitar escritas);
#   * a outra instância não é primária (réplica, em baixo ou inexistente) -> arranca com os dados
#     que tem (primária ou réplica). Volume vazio + HA_INITIAL_ROLE=primary -> initdb normal.
#
# Variáveis: HA_PEER (host da outra instância), HA_NAME (nome desta instância),
#            HA_INITIAL_ROLE (primary|standby, só para o primeiro arranque), POSTGRES_* da imagem.
set -eu
PGDATA="${PGDATA:-/var/lib/postgresql/data}"
CERTS=/var/lib/postgresql
log() { echo "[ha:${HA_NAME}] $*"; }

cp /certs/server.crt /certs/server.key /certs/ca.crt "$CERTS/"
chown postgres:postgres "$CERTS"/server.* "$CERTS/ca.crt"
chmod 600 "$CERTS/server.key"

export PGPASSWORD="$POSTGRES_PASSWORD"
PEER_CONN="host=${HA_PEER} ${HA_PEER_ADDR:+hostaddr=${HA_PEER_ADDR}} port=5432 user=${POSTGRES_USER} dbname=${POSTGRES_DB} sslmode=verify-full sslrootcert=${CERTS}/ca.crt connect_timeout=3"

peer_role() {
  psql "$PEER_CONN" -tAc "SELECT CASE WHEN pg_is_in_recovery() THEN 'standby'
                                     WHEN current_setting('default_transaction_read_only') = 'on' THEN 'fenced'
                                     ELSE 'primary' END" 2>/dev/null || echo down
}

clone_from_peer() {
  log "a clonar a primária ${HA_PEER} (pg_basebackup por TLS)..."
  mkdir -p "$PGDATA"
  find "$PGDATA" -mindepth 1 -delete
  chown postgres:postgres "$PGDATA"; chmod 700 "$PGDATA"
  su-exec postgres pg_basebackup -d "${PEER_CONN} application_name=${HA_NAME}" -D "$PGDATA" -X stream -c fast
  touch "$PGDATA/standby.signal"
  {
    echo "primary_conninfo = 'host=${HA_PEER} ${HA_PEER_ADDR:+hostaddr=${HA_PEER_ADDR}} port=5432 user=${POSTGRES_USER} password=${POSTGRES_PASSWORD} sslmode=verify-full sslrootcert=${CERTS}/ca.crt application_name=${HA_NAME}'"
    echo "recovery_target_timeline = 'latest'"
    echo "default_transaction_read_only = 'off'"
  } >> "$PGDATA/postgresql.auto.conf"
  chown -R postgres:postgres "$PGDATA"
  log "clone concluído: arranca como RÉPLICA (standby) de ${HA_PEER}"
}

role="$(peer_role)"
log "papel da outra instância (${HA_PEER}): ${role}"
if [ -s "$PGDATA/PG_VERSION" ]; then
  if [ "$role" = "primary" ]; then
    clone_from_peer
  else
    log "arranca com os dados existentes ($( [ -f "$PGDATA/standby.signal" ] && echo réplica || echo primária ))"
  fi
else
  if [ "$role" = "primary" ]; then
    clone_from_peer
  elif [ "${HA_INITIAL_ROLE:-primary}" = "standby" ]; then
    log "primeiro arranque como réplica: à espera que ${HA_PEER} fique disponível..."
    i=0
    until [ "$(peer_role)" = "primary" ]; do
      i=$((i + 1)); [ "$i" -gt 200 ] && { log "primária indisponível — a desistir"; exit 1; }
      sleep 3
    done
    clone_from_peer
  else
    log "primeiro arranque como PRIMÁRIA (initdb + esquema + dados de demonstração)"
  fi
fi

# Bases criadas por versões anteriores: garantir a regra de replicação (só TLS) no pg_hba.conf
if [ -f "$PGDATA/pg_hba.conf" ] && ! grep -q "replication" "$PGDATA/pg_hba.conf"; then
  echo "hostssl    replication all  172.28.0.0/24  scram-sha-256" >> "$PGDATA/pg_hba.conf"
  log "regra de replicação acrescentada ao pg_hba.conf"
fi

# Vigia de auto-reparação: se esta instância for ISOLADA pelo Nó 1 (split-brain) e a outra for a
# primária, pára o PostgreSQL; o Docker reinicia o contentor (restart: unless-stopped) e este script
# volta a cloná-la como réplica — a redundância é reposta sem intervenção manual.
(
  sleep 10
  while sleep 5; do
    me="$(psql -h /var/run/postgresql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc \
          "SELECT CASE WHEN pg_is_in_recovery() THEN 'standby'
                       WHEN current_setting('default_transaction_read_only') = 'on' THEN 'fenced'
                       ELSE 'primary' END" 2>/dev/null || true)"
    if [ "$me" = "fenced" ] && [ "$(peer_role)" = "primary" ]; then
      log "instância isolada e ${HA_PEER} é a primária: reinício para ressincronizar como réplica"
      su-exec postgres pg_ctl -D "$PGDATA" stop -m fast >/dev/null 2>&1 || true
      exit 0
    fi
  done
) &

exec docker-entrypoint.sh postgres \
  -c ssl=on -c ssl_cert_file="$CERTS/server.crt" -c ssl_key_file="$CERTS/server.key" \
  -c ssl_ca_file="$CERTS/ca.crt" -c ssl_min_protocol_version=TLSv1.2 -c log_connections=on \
  -c wal_level=replica -c max_wal_senders=10 -c max_replication_slots=10 -c hot_standby=on \
  -c wal_keep_size=256MB -c wal_sender_timeout=10s -c wal_receiver_timeout=10s \
  -c synchronous_commit=on -c cluster_name="${HA_NAME}"
