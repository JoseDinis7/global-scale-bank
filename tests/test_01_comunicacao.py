"""FASE 2/12 — Comunicação entre os três nós (rede Docker privada, DNS interno, HTTPS)."""
import json

from gsb_test_lib import (LEGACY, NODE1, NODE2, NODE3, check, docker, finish, http, log, login, ADMIN,
                          save_evidence)

log("== Teste 1: comunicação entre os nós ==")
evidence = {}

for name, url in (("Nó 1 (central)", f"{NODE1}/api/health"), ("Nó 2 (Europa)", f"{NODE2}/health"),
                  ("Nó 3 (América)", f"{NODE3}/health")):
    status, body = http("GET", url)
    evidence[name] = body
    check(f"{name} responde por HTTPS", status == 200 and body.get("status") == "UP",
          f"ip={body.get('ip')} host={body.get('hostname')}")

status, xml = http("GET", f"{LEGACY}/legacy/health")
check("Módulo legado Java responde (XML)", status == 200 and "<status>UP</status>" in xml)

log("\n-- Resolução DNS interna e IPs fixos (vistos de dentro do Nó 1) --")
expected = {"node1-central": "172.28.0.10", "node1-db": "172.28.0.11", "nfs.gsb.local": "172.28.0.12",
            "node2-europe": "172.28.0.20", "node2-db": "172.28.0.21", "node3-america": "172.28.0.30",
            "node3-db": "172.28.0.31", "legacy-java": "172.28.0.40"}
out = docker("exec", "gsb-node1-central", "python", "-c",
             "import socket,json;print(json.dumps({h: socket.gethostbyname(h) for h in %r}))" % list(expected))
resolved = json.loads(out.splitlines()[-1])
evidence["dns"] = resolved
for host, ip in expected.items():
    check(f"DNS {host} -> {ip}", resolved.get(host) == ip, resolved.get(host, ""))

log("\n-- Chamadas HTTPS directas entre contentores --")
for src, dst in (("gsb-node2-europe", "https://node3-america:8443/health"),
                 ("gsb-node3-america", "https://node1-central:8443/api/health"),
                 ("gsb-node1-central", "https://node2-europe:8443/health")):
    res = docker("exec", src, "curl", "-s", "--cacert", "/certs/ca.crt", dst, check=False)
    ok = '"status":"UP"' in res
    check(f"{src} -> {dst.split('/')[2]} (TLS verificado pela CA)", ok)

log("\n-- Estado dos nós visto pelo coordenador (monitorização) --")
token = login(ADMIN)
status, nodes = http("GET", f"{NODE1}/api/admin/nodes", token=token)
evidence["monitor"] = nodes
for n, info in nodes["nodes"].items():
    log(f"    {n:<15} {info['status']:<8} {info['latency_ms']} ms")
check("Monitor vê os nós 2 e 3 UP", nodes["nodes"]["node2-europe"]["status"] == "UP"
      and nodes["nodes"]["node3-america"]["status"] == "UP")

save_evidence("01_comunicacao", evidence)
raise SystemExit(finish("01_comunicacao"))
