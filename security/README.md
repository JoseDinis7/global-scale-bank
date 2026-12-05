# security/

* `gsb_security.py` — biblioteca partilhada pelos três nós: PBKDF2-SHA256 (palavras-passe), `JWTIssuer`
  (só Nó 1, RS256), `JWTValidator` (todos os nós), mensagem canónica + SHA-256 das transacções, hash encadeado da auditoria.
* `gen_certs.sh` — gera a CA, os certificados TLS (com SAN de nomes DNS e IPs) e o par de chaves JWT.
