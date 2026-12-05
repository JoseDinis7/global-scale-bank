#!/bin/sh
# Gera a PKI de demonstração do Global-Scale Bank:
#  - CA raiz própria (GSB Root CA)
#  - certificados TLS de servidor para cada nó, cada base de dados e o módulo Java
#  - keystore PKCS#12 para o servidor Java
#  - par de chaves RSA para assinatura JWT (privada só no Nó 1)
# Executado automaticamente pelo serviço "certgen" do docker-compose.
set -eu
OUT="${CERT_DIR:-/certs}"
DAYS=825
KS_PASS="${LEGACY_KEYSTORE_PASSWORD:-changeit}"

command -v openssl >/dev/null 2>&1 || apk add --no-cache openssl >/dev/null

# Incremental: o que já existe é mantido (CA, certificados, chaves JWT). Só se geram os ficheiros em
# falta — por exemplo os das réplicas de alta disponibilidade acrescentadas numa versão posterior.
mkdir -p "$OUT/ca"
if [ ! -f "$OUT/ca/ca.crt" ]; then
  echo "[certgen] A criar CA raiz..."
  openssl req -x509 -newkey rsa:4096 -sha256 -days 3650 -nodes \
    -keyout "$OUT/ca/ca.key" -out "$OUT/ca/ca.crt" \
    -subj "/C=MZ/O=Global-Scale Bank/OU=ISUTC SDP/CN=GSB Root CA (demo)" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" 2>/dev/null
else
  echo "[certgen] CA existente mantida."
fi

gen() {
  name="$1"; sans="$2"; dir="$OUT/$name"
  if [ -f "$dir/server.crt" ]; then return 0; fi
  mkdir -p "$dir"
  openssl req -newkey rsa:2048 -nodes -keyout "$dir/server.key" -out "$dir/server.csr" \
    -subj "/C=MZ/O=Global-Scale Bank/CN=$name" 2>/dev/null
  printf "subjectAltName=%s\nextendedKeyUsage=serverAuth,clientAuth\nkeyUsage=critical,digitalSignature,keyEncipherment\nbasicConstraints=critical,CA:FALSE\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n" "$sans" > "$dir/ext.cnf"
  openssl x509 -req -in "$dir/server.csr" -CA "$OUT/ca/ca.crt" -CAkey "$OUT/ca/ca.key" \
    -CAcreateserial -out "$dir/server.crt" -days $DAYS -sha256 -extfile "$dir/ext.cnf" 2>/dev/null
  cp "$OUT/ca/ca.crt" "$dir/ca.crt"
  rm -f "$dir/server.csr" "$dir/ext.cnf"
  echo "[certgen] $name -> $sans"
}

gen node1    "DNS:node1-central,DNS:node1.gsb.local,DNS:localhost,IP:127.0.0.1,IP:172.28.0.10"
gen node1-db "DNS:node1-db,DNS:db.node1.gsb.local,IP:172.28.0.11"
gen node2    "DNS:node2-europe,DNS:node2.gsb.local,DNS:localhost,IP:127.0.0.1,IP:172.28.0.20"
gen node2-db "DNS:node2-db,DNS:db.node2.gsb.local,IP:172.28.0.21"
gen node3    "DNS:node3-america,DNS:node3.gsb.local,DNS:localhost,IP:127.0.0.1,IP:172.28.0.30"
gen node3-db "DNS:node3-db,DNS:db.node3.gsb.local,IP:172.28.0.31"
# Réplicas B (alta disponibilidade): segunda instância da aplicação e da BD de cada região
gen node2b      "DNS:node2-europe-b,DNS:node2b.gsb.local,DNS:localhost,IP:127.0.0.1,IP:172.28.0.22"
gen node2-db-b  "DNS:node2-db-b,DNS:db-b.node2.gsb.local,IP:172.28.0.23"
gen node3b      "DNS:node3-america-b,DNS:node3b.gsb.local,DNS:localhost,IP:127.0.0.1,IP:172.28.0.32"
gen node3-db-b  "DNS:node3-db-b,DNS:db-b.node3.gsb.local,IP:172.28.0.33"
# Região ÁFRICA (Nó 4) e a sua réplica
gen node4       "DNS:node4-africa,DNS:node4.gsb.local,DNS:localhost,IP:127.0.0.1,IP:172.28.0.50"
gen node4-db    "DNS:node4-db,DNS:db.node4.gsb.local,IP:172.28.0.51"
gen node4b      "DNS:node4-africa-b,DNS:node4b.gsb.local,DNS:localhost,IP:127.0.0.1,IP:172.28.0.52"
gen node4-db-b  "DNS:node4-db-b,DNS:db-b.node4.gsb.local,IP:172.28.0.53"
# Quórum etcd (um membro por nó regional) e controlador de laboratório
gen etcd-europe  "DNS:etcd-europe,DNS:localhost,IP:127.0.0.1,IP:172.28.0.24"
gen etcd-america "DNS:etcd-america,DNS:localhost,IP:127.0.0.1,IP:172.28.0.34"
gen etcd-africa  "DNS:etcd-africa,DNS:localhost,IP:127.0.0.1,IP:172.28.0.54"
gen labctl       "DNS:lab-controller,IP:172.28.0.13"
gen legacy   "DNS:legacy-java,DNS:legacy.gsb.local,DNS:localhost,IP:127.0.0.1,IP:172.28.0.40"

if [ ! -f "$OUT/legacy/keystore.p12" ]; then
  openssl pkcs12 -export -in "$OUT/legacy/server.crt" -inkey "$OUT/legacy/server.key" \
    -certfile "$OUT/ca/ca.crt" -name legacy -out "$OUT/legacy/keystore.p12" -passout "pass:$KS_PASS"
fi

if [ ! -f "$OUT/node1/jwt_private.pem" ]; then
  echo "[certgen] A criar par de chaves JWT (RS256)..."
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$OUT/node1/jwt_private.pem" 2>/dev/null
  openssl rsa -in "$OUT/node1/jwt_private.pem" -pubout -out "$OUT/node1/jwt_public.pem" 2>/dev/null
fi
for d in node2 node2b node3 node3b node4 node4b labctl legacy; do cp "$OUT/node1/jwt_public.pem" "$OUT/$d/jwt_public.pem"; done

chmod -R a+rX "$OUT"
date -u > "$OUT/.generated"
echo "[certgen] Concluído."
