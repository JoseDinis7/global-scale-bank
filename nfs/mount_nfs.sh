#!/bin/sh
# Monta o export NFSv4 do Nó 1 neste nó (equivalente a uma linha em /etc/fstab
# num servidor Linux), executa o serviço e, ao parar, desmonta o NFS.
MOUNT="${NFS_MOUNT:-/mnt/gsb-shared}"
mkdir -p "$MOUNT"
if [ -n "${NFS_SERVER:-}" ]; then
  i=0
  while [ $i -lt 90 ]; do   # até ~3 min à espera do servidor NFS
    # soft + timeouts curtos: se o servidor NFS cair, as operações devolvem erro
    # em vez de bloquear o processo indefinidamente.
    if mount -t nfs4 -o nfsvers=4.2,soft,timeo=20,retrans=1,actimeo=1 "${NFS_SERVER}:/" "$MOUNT" 2>/tmp/nfs-mount.err; then
      echo "[nfs] ${NFS_SERVER}:/ montado em $MOUNT"
      break
    fi
    i=$((i+1)); sleep 2
  done
  if ! grep -q " $MOUNT nfs" /proc/mounts; then
    echo "[nfs] AVISO: não foi possível montar o NFS ($(cat /tmp/nfs-mount.err 2>/dev/null)). A usar directório local."
  fi
fi

"$@" &
CHILD=$!
shutdown() {
  echo "[nfs] a terminar serviço e a desmontar $MOUNT"
  kill -TERM "$CHILD" 2>/dev/null
  wait "$CHILD" 2>/dev/null
  umount -f -l "$MOUNT" 2>/dev/null
  exit 0
}
trap shutdown TERM INT
wait "$CHILD"
STATUS=$?
umount -l "$MOUNT" 2>/dev/null
exit $STATUS
