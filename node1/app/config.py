"""Configuração do Nó 1 — Servidor Central / Coordenador."""
import os

NODE_NAME = os.environ.get("NODE_NAME", "node1-central")
CERT_DIR = os.environ.get("CERT_DIR", "/certs")
CA_FILE = os.path.join(CERT_DIR, "ca.crt")
JWT_PRIVATE_KEY = os.path.join(CERT_DIR, "jwt_private.pem")   # só existe no Nó 1
JWT_PUBLIC_KEY = os.path.join(CERT_DIR, "jwt_public.pem")
JWT_TTL_MINUTES = int(os.environ.get("JWT_TTL_MINUTES", "60"))

DB_DSN = (
    f"host={os.environ.get('DB_HOST', 'node1-db')} port=5432 dbname={os.environ.get('DB_NAME', 'gsb_central')} "
    f"user={os.environ.get('DB_USER', 'gsb_central')} password={os.environ.get('DB_PASSWORD', '')} "
    f"sslmode=verify-full sslrootcert={CA_FILE} connect_timeout=5 application_name={NODE_NAME}"
)

# Cada região tem DUAS réplicas (zona A e zona B), cada uma com a sua aplicação e a sua instância
# PostgreSQL (primária + réplica síncrona). "node"/"url" referem a réplica A (nome lógico do nó).
# As réplicas são contactadas pelo IP fixo (o certificado TLS inclui o IP): consultar o DNS por um
# contentor parado pode bloquear vários segundos e atrasaria a detecção da falha.
REGIONS = {
    "EUROPE": {"node": "node2-europe", "url": os.environ.get("NODE2_URL", "https://node2-europe:8443"),
               "prefix": "GSB-EU-", "currency": "EUR", "label": "Nó 2 — Europa",
               "replicas": [{"node": "node2-europe", "zone": "A", "url": os.environ.get("NODE2_URL", "https://172.28.0.20:8443")},
                            {"node": "node2-europe-b", "zone": "B", "url": os.environ.get("NODE2B_URL", "https://172.28.0.22:8443")}],
               "dbs": ["node2-db", "node2-db-b"]},
    "AMERICA": {"node": "node3-america", "url": os.environ.get("NODE3_URL", "https://node3-america:8443"),
                "prefix": "GSB-US-", "currency": "USD", "label": "Nó 3 — América",
                "replicas": [{"node": "node3-america", "zone": "A", "url": os.environ.get("NODE3_URL", "https://172.28.0.30:8443")},
                             {"node": "node3-america-b", "zone": "B", "url": os.environ.get("NODE3B_URL", "https://172.28.0.32:8443")}],
                "dbs": ["node3-db", "node3-db-b"]},
    "AFRICA": {"node": "node4-africa", "url": os.environ.get("NODE4_URL", "https://172.28.0.50:8443"),
               "prefix": "GSB-AF-", "currency": "MZN", "label": "Nó 4 — África",
               "replicas": [{"node": "node4-africa", "zone": "A", "url": os.environ.get("NODE4_URL", "https://172.28.0.50:8443")},
                            {"node": "node4-africa-b", "zone": "B", "url": os.environ.get("NODE4B_URL", "https://172.28.0.52:8443")}],
                "dbs": ["node4-db", "node4-db-b"]},
}

# Nós FÍSICOS (servidores). Cada um aloja a primária da sua região e a RÉPLICA de outra região
# (anel: América -> Europa -> África -> América). Desligar um nó = desligar todos os seus contentores.
NODES = {
    "europa": {"label": "Nó Europa", "home": "EUROPE", "hosts_replica_of": "AMERICA", "etcd": "etcd-europe",
               "containers": ["node2-europe", "node2-db", "etcd-europe", "node3-america-b", "node3-db-b"]},
    "africa": {"label": "Nó África", "home": "AFRICA", "hosts_replica_of": "EUROPE", "etcd": "etcd-africa",
               "containers": ["node4-africa", "node4-db", "etcd-africa", "node2-europe-b", "node2-db-b"]},
    "america": {"label": "Nó América", "home": "AMERICA", "hosts_replica_of": "AFRICA", "etcd": "etcd-america",
                "containers": ["node3-america", "node3-db", "etcd-america", "node4-africa-b", "node4-db-b"]},
}
ETCD_ENDPOINTS = os.environ.get("ETCD_ENDPOINTS",
                                "https://172.28.0.24:2379,https://172.28.0.54:2379,https://172.28.0.34:2379").split(",")
ETCD_MEMBERS = {"etcd-europe": "https://172.28.0.24:2379", "etcd-africa": "https://172.28.0.54:2379",
                "etcd-america": "https://172.28.0.34:2379"}
LABCTL_URL = os.environ.get("LABCTL_URL", "https://172.28.0.13:8443")
FAILBACK_AFTER = float(os.environ.get("FAILBACK_AFTER", "20"))   # nó de origem sincronizado há N s -> volta a ser primário
HA_INTERVAL = float(os.environ.get("HA_INTERVAL", "2"))          # verificação das primárias/réplicas
FAILOVER_AFTER = float(os.environ.get("FAILOVER_AFTER", "4"))    # primária ausente há N s -> promover a réplica
FAILOVER_WAIT = float(os.environ.get("FAILOVER_WAIT", "30"))     # pedidos esperam até N s por um failover em curso
LEGACY_URL = os.environ.get("LEGACY_URL", "https://legacy-java:8446")
INTERBANK_HMAC_SECRET = os.environ.get("INTERBANK_HMAC_SECRET", "")
INTERBANK_MAX_SKEW = int(os.environ.get("INTERBANK_MAX_SKEW", "300"))   # anti-replay (segundos)

HTTP_TIMEOUT = float(os.environ.get("HTTP_TIMEOUT", "8"))   # > espera do pool nos nós regionais (4 s)
RECOVERY_INTERVAL = int(os.environ.get("RECOVERY_INTERVAL", "10"))
PRESUMED_ABORT_AFTER = int(os.environ.get("PRESUMED_ABORT_AFTER", "60"))
MONITOR_INTERVAL = int(os.environ.get("MONITOR_INTERVAL", "10"))
FRONTEND_DIR = os.environ.get("FRONTEND_DIR", "/srv/frontend")
