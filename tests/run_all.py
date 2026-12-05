"""Executa todos os testes de integração em sequência e mostra um resumo.

Uso (com os contentores a correr):   python tests/run_all.py
Os registos e as evidências JSON ficam em tests/evidencias/.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SUITES = ["test_01_comunicacao.py", "test_02_transferencias.py", "test_03_seguranca.py",
          "test_04_concorrencia.py", "test_05_tolerancia_falhas.py", "test_06_nfs_interop.py",
          "test_07_administracao.py", "test_08_depositos_levantamentos.py", "test_09_banco_parceiro.py",
          "test_10_alta_disponibilidade.py",
          "test_11_tres_nos.py"]

# O servidor NFSv4 recusa aberturas/locks durante ~90 s após arrancar (grace period).
print("A confirmar que os nós e o NFS estão prontos...", flush=True)
for _ in range(60):
    probe = subprocess.run(["docker", "exec", "gsb-node1-central", "sh", "-c",
                            "timeout 3 sh -c 'echo ok > /mnt/gsb-shared/.probe && cat /mnt/gsb-shared/.probe'"],
                           capture_output=True, text=True)
    if probe.stdout.strip() == "ok":
        print("NFS pronto.")
        break
    time.sleep(3)
else:
    print("AVISO: NFS não respondeu em 3 min; os testes de NFS podem falhar.")

results = []
for suite in SUITES:
    print(f"\n{'=' * 70}\n>> {suite}\n{'=' * 70}", flush=True)
    code = subprocess.call([sys.executable, os.path.join(HERE, suite)], cwd=HERE)
    results.append((suite, code == 0))

print(f"\n{'=' * 70}\nRESUMO")
for suite, ok in results:
    print(f"  {'OK   ' if ok else 'FALHA'}  {suite}")
sys.exit(0 if all(ok for _, ok in results) else 1)
