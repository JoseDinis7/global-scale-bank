# nfs/

* `mount_nfs.sh` — entrypoint dos três nós: monta `nfs.gsb.local:/` em `/mnt/gsb-shared` (NFSv4.2) e desmonta ao parar.
* `gsb_nfs.py` — escrita de logs (append + flock, assíncrona), relatórios (rename atómico) e leitura com tempo limite.
* O servidor é o contentor `nfs-server` (Nó 1). No Docker Desktop o módulo `nfsd` é carregado pelo serviço `nfs-kmod`.

Estrutura: `audit/AAAA/MM/DD/<nó>-<categoria>.log`, `reports/AAAA/MM/DD/`, `receipts/AAAA/MM/DD/`.
