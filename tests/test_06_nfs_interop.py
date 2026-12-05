"""FASES 8/10 — Sistema de ficheiros distribuído (NFS) e interoperabilidade Python <-> Java."""
import uuid

from gsb_test_lib import ADMIN, ANA, NODE1, check, docker, finish, http, log, login, save_evidence

log("== Teste 6: NFS e interoperabilidade ==")
admin, ana = login(ADMIN), login(ANA)
evidence = {}

log("\n-- NFS: montagem nos três nós --")
for c in ("gsb-node1-central", "gsb-node2-europe", "gsb-node3-america"):
    line = docker("exec", c, "sh", "-c", "grep ' /mnt/gsb-shared ' /proc/mounts", check=False)
    check(f"{c} monta nfs.gsb.local:/ (NFSv4)", " nfs4 " in line, line.split(" ")[0] + " " + line.split(" ")[2]
          if line else "não montado")
    evidence[c] = line

log("\n-- NFS: ficheiro criado no Nó 1 é lido pelos Nós 2 e 3 --")
status, rep = http("POST", f"{NODE1}/api/admin/reports/generate", token=admin)
log(f"  relatório: {rep['path']}  sha256={rep['sha256'][:16]}…")
for node, info in rep["read_from_nodes"].items():
    check(f"{node} lê o relatório (mesmo SHA-256)", info.get("exists") and info.get("sha256") == rep["sha256"])
check("Conteúdo idêntico em todos os nós", rep["consistent_across_nodes"])
evidence["report_cross_read"] = rep

log("\n-- NFS: ficheiro criado no Nó 3 é visto pelo Nó 1 e pelo Nó 2 --")
name = f"reports/teste-{uuid.uuid4().hex[:8]}.txt"
docker("exec", "gsb-node3-america", "sh", "-c", f"echo 'escrito pelo node3-america' > /mnt/gsb-shared/{name}")
for c in ("gsb-node1-central", "gsb-node2-europe"):
    out = docker("exec", c, "cat", f"/mnt/gsb-shared/{name}", check=False)
    check(f"{c} lê ficheiro escrito pelo Nó 3", "escrito pelo node3-america" in out)

log("\n-- NFS: escrita concorrente de 3 nós no mesmo ficheiro (flock) --")
shared = f"reports/concorrencia-{uuid.uuid4().hex[:8]}.log"
script = ("import fcntl,os,socket\n"
          "for i in range(200):\n"
          f"    fd=os.open('/mnt/gsb-shared/{shared}',os.O_WRONLY|os.O_APPEND|os.O_CREAT,0o644)\n"
          "    fcntl.flock(fd,fcntl.LOCK_EX); os.write(fd,(socket.gethostname()+' linha %03d\\n'%i).encode())\n"
          "    fcntl.flock(fd,fcntl.LOCK_UN); os.close(fd)\n")
import subprocess
procs = [subprocess.Popen(["docker", "exec", c, "python", "-c", script])
         for c in ("gsb-node1-central", "gsb-node2-europe", "gsb-node3-america")]
for p in procs:
    p.wait()
content = docker("exec", "gsb-node1-central", "cat", f"/mnt/gsb-shared/{shared}")
lines = content.splitlines()
valid = [l for l in lines if l.split(" ")[0] in ("node1-central", "node2-europe", "node3-america")
         and l.split(" ")[1] == "linha"]
check("600 linhas escritas por 3 nós em simultâneo, nenhuma corrompida", len(lines) == 600 and len(valid) == 600,
      f"{len(lines)} linhas")

log("\n-- NFS: organização por data e tipo --")
status, files = http("GET", f"{NODE1}/api/admin/nfs/files", token=admin)
paths = [f["path"] for f in files["files"]]
for kind in ("audit/", "reports/", "receipts/"):
    check(f"Existem ficheiros em {kind}AAAA/MM/DD", any(p.startswith(kind) and p.count("/") >= 4 for p in paths))
evidence["nfs_tree_sample"] = paths[:25]

log("\n-- Interoperabilidade Python -> Java (XML) --")
cases = [("PRT-MZ-500001", "Eduardo Nhaca", "true"), ("PRT-US-700001", "Helen Carter", "false"),
         ("PRT-MZ-999999", "", "false"), ("GSB-EU-100001", "Ana Silva", "false")]
for acc, holder, expected in cases:
    status, res = http("POST", f"{NODE1}/api/partner/validate", {"account_number": acc, "holder_name": holder},
                       token=ana)
    r = res["response"]
    check(f"{acc}: valid={r['valid']}", status == 200 and r["valid"] == expected, r["reason"])
evidence["python_to_java"] = res
log("  Pedido XML enviado:  " + res["request_xml"])
log("  Resposta XML Java:   " + res["response_xml"][:180] + "…")

log("\n-- Interoperabilidade Java -> Python (JSON) --")
out = docker("exec", "gsb-legacy-java", "java", "-cp", "/app/classes", "LegacyBankClient",
             "https://node1-central:8443", "ana.silva@gsb.local", "Cliente@2026", check=False)
log("  " + out.replace("\n", "\n  "))
check("Cliente Java autentica-se na API Python e lê contas em JSON", "HTTP 200" in out and "GSB-EU-100001" in out)
evidence["java_to_python"] = out

save_evidence("06_nfs_interop", evidence)
raise SystemExit(finish("06_nfs_interop"))
