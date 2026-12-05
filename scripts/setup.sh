#!/bin/sh
# Global-Scale Bank — preparação do ambiente (Linux / macOS / Git Bash)
set -eu
cd "$(dirname "$0")/.."

echo "== 1. Verificar ferramentas =="
command -v docker >/dev/null || { echo "Docker não instalado"; exit 1; }
docker --version
docker compose version

echo "== 2. Criar .env com segredos aleatórios =="
secret() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32; }
if [ -f .env ]; then
  echo ".env já existe — mantido."
  # versões anteriores não tinham o segredo da rede interbancária: acrescenta-o se faltar
  if ! grep -q '^INTERBANK_HMAC_SECRET=' .env; then
    echo "INTERBANK_HMAC_SECRET=$(secret)" >> .env
    echo "INTERBANK_HMAC_SECRET acrescentado ao .env."
  fi
else
  cat > .env <<EOF
CENTRAL_DB_PASSWORD=$(secret)
EUROPE_DB_PASSWORD=$(secret)
AMERICA_DB_PASSWORD=$(secret)
LEGACY_KEYSTORE_PASSWORD=$(secret)
INTERBANK_HMAC_SECRET=$(secret)
JWT_TTL_MINUTES=60
EOF
  echo ".env criado."
fi

echo "== 3. Construir e arrancar os 3 nós =="
docker compose up -d --build
echo
echo "Aguarde ~30 s e abra https://localhost:8443"
echo "Admin:   admin@gsb.local / Admin@2026"
echo "Cliente: ana.silva@gsb.local / Cliente@2026 (Europa)  bruno.costa@gsb.local / Cliente@2026 (América)"
