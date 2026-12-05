"""Configuração do nó regional (lida de variáveis de ambiente — ver node2_europe/node.env)."""
import os

NODE_NAME = os.environ.get("NODE_NAME", "node2-europe")
REGION = os.environ.get("REGION", "EUROPE")              # EUROPE | AMERICA
CURRENCY = os.environ.get("CURRENCY", "EUR")             # EUR | USD
ACCOUNT_PREFIX = os.environ.get("ACCOUNT_PREFIX", "GSB-EU-")
ACCOUNT_BASE = int(os.environ.get("ACCOUNT_BASE", "100000"))

CERT_DIR = os.environ.get("CERT_DIR", "/certs")
CA_FILE = os.path.join(CERT_DIR, "ca.crt")
JWT_PUBLIC_KEY = os.path.join(CERT_DIR, "jwt_public.pem")   # só a chave PÚBLICA

# Alta disponibilidade: cada região tem duas instâncias PostgreSQL (zona A e zona B). A aplicação lista
# as duas e o libpq escolhe a que aceita escritas (target_session_attrs=read-write) — depois de um
# failover passa automaticamente a usar a nova primária.
DB_HOSTS = [h.strip() for h in os.environ.get("DB_HOSTS", os.environ.get("DB_HOST", "node2-db")).split(",") if h.strip()]
# IPs fixos das instâncias (hostaddr): evita consultas DNS a um contentor parado, que podem demorar
# vários segundos; o certificado continua a ser verificado pelo nome (verify-full).
DB_ADDRS = [a.strip() for a in os.environ.get("DB_ADDRS", "").split(",") if a.strip()]
DB_ADDR = dict(zip(DB_HOSTS, DB_ADDRS))
DB_PORT = os.environ.get("DB_PORT", "5432")
DB_NAME = os.environ.get("DB_NAME", "gsb_europe")
DB_USER = os.environ.get("DB_USER", "gsb")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
_DB_COMMON = (f"dbname={DB_NAME} user={DB_USER} password={DB_PASSWORD} sslmode=verify-full "
              f"sslrootcert={CA_FILE} application_name={NODE_NAME}")
_HOSTADDR = f"hostaddr={','.join(DB_ADDRS)} " if len(DB_ADDRS) == len(DB_HOSTS) else ""
DB_DSN = (f"host={','.join(DB_HOSTS)} {_HOSTADDR}port={','.join([DB_PORT] * len(DB_HOSTS))} {_DB_COMMON} "
          f"connect_timeout=3 target_session_attrs=read-write")


def direct_dsn(host: str) -> str:
    """Ligação a UMA instância concreta (primária ou réplica) — usada pela monitorização HA."""
    addr = f"hostaddr={DB_ADDR[host]} " if host in DB_ADDR else ""
    return f"host={host} {addr}port={DB_PORT} {_DB_COMMON}-ha connect_timeout=2"


HA_SYNC_INTERVAL = float(os.environ.get("HA_SYNC_INTERVAL", "2"))

# Quórum etcd (3 membros): confirma qual instância é a líder (primária) da região
ETCD_ENDPOINTS = [e for e in os.environ.get("ETCD_ENDPOINTS", "").split(",") if e]
