"""Acesso ao sistema de ficheiros distribuído (NFSv4) partilhado pelos três nós.

Todos os nós montam o mesmo export NFS em /mnt/gsb-shared. A aplicação usa
caminhos locais normais (transparência de localização): não sabe em que
máquina o ficheiro está fisicamente guardado.

Organização:
  audit/AAAA/MM/DD/<no>-<categoria>.log   (JSON Lines, append-only)
  reports/AAAA/MM/DD/<relatorio>.json
  receipts/AAAA/MM/DD/<transaccao>.pdf

Acesso concorrente:
  * logs: cada escrita usa O_APPEND + flock exclusivo (o NFSv4 integra o protocolo
    de locking), por isso vários processos/nós podem escrever no mesmo ficheiro
    sem intercalar linhas. As escritas são feitas por uma thread dedicada (fila),
    para que uma lentidão do NFS (ex.: "grace period" de 90 s após o servidor NFS
    reiniciar, durante o qual os locks são recusados) nunca bloqueie a API.
  * relatórios/comprovativos: escrita num ficheiro temporário + rename atómico,
    os leitores nos outros nós nunca vêem um ficheiro parcial.
"""
from __future__ import annotations

import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
import queue
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout

ROOT = os.environ.get("NFS_MOUNT", "/mnt/gsb-shared")
NODE = os.environ.get("NODE_NAME", socket.gethostname())
TIMEOUT = float(os.environ.get("NFS_TIMEOUT", "8"))
_ops = ThreadPoolExecutor(max_workers=4, thread_name_prefix="nfs-op")


def _bounded(fn, *args):
    """Executa uma operação NFS síncrona com tempo limite: nunca bloqueia a API indefinidamente
    (ex.: durante o grace period do NFSv4, as aberturas de ficheiros ficam em espera ~90 s)."""
    future = _ops.submit(fn, *args)
    try:
        return future.result(timeout=TIMEOUT)
    except FuturesTimeout:
        raise OSError(errno.ETIMEDOUT, "NFS sem resposta (possível grace period após reinício do servidor NFS)")


def mount_info() -> dict:
    """Indica se ROOT é realmente um ponto de montagem NFS."""
    try:
        with open("/proc/mounts") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3 and parts[1] == ROOT:
                    return {"mounted": parts[2].startswith("nfs"), "fs_type": parts[2],
                            "source": parts[0], "mount_point": ROOT}
    except OSError:
        pass
    return {"mounted": False, "fs_type": "local", "source": None, "mount_point": ROOT}


_queue: "queue.Queue[tuple[str, str, bytes]]" = queue.Queue(maxsize=10000)


def _append(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, data)
        os.fsync(fd)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _atomic_write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + f".{NODE}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)  # rename atómico: os leitores nunca vêem um ficheiro parcial


def _writer() -> None:
    while True:
        item = _queue.get()
        try:
            mode, path, data = item
            (_append if mode == "append" else _atomic_write)(path, data)
        except Exception as exc:  # noqa: BLE001 — a thread de escrita nunca pode morrer
            print(f"[nfs] falha a escrever {item[1] if len(item) > 1 else item}: {exc}")


threading.Thread(target=_writer, daemon=True, name="nfs-writer").start()


def append_event(category: str, record: dict) -> str | None:
    """Acrescenta (de forma assíncrona) um evento JSON ao log partilhado. Nunca lança excepção."""
    now = dt.datetime.now(dt.timezone.utc)
    record = {"ts": now.isoformat(), "node": NODE, **record}
    path = os.path.join(ROOT, "audit", now.strftime("%Y"), now.strftime("%m"), now.strftime("%d"),
                        f"{NODE}-{category}.log")
    try:
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        _queue.put_nowait(("append", path, line.encode()))
    except queue.Full:
        return None
    return path


def pending_writes() -> int:
    return _queue.qsize()


def _dated_path(kind: str, filename: str) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    return os.path.join(ROOT, kind, now.strftime("%Y"), now.strftime("%m"), now.strftime("%d"),
                        os.path.basename(filename))


def write_file(kind: str, filename: str, content: bytes) -> str:
    """Escrita síncrona (com tempo limite) — usada quando outro nó vai ler o ficheiro logo a seguir."""
    path = _dated_path(kind, filename)
    _bounded(_atomic_write, path, content)
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def write_file_async(kind: str, filename: str, content: bytes) -> str | None:
    """Arquiva o ficheiro em segundo plano (ex.: comprovativos) e devolve o caminho relativo."""
    path = _dated_path(kind, filename)
    try:
        _queue.put_nowait(("file", path, content))
    except queue.Full:
        return None
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def safe_path(rel: str) -> str:
    full = os.path.realpath(os.path.join(ROOT, rel.lstrip("/")))
    if not full.startswith(os.path.realpath(ROOT) + os.sep):
        raise ValueError("caminho fora do NFS")
    return full


def _read(full: str) -> bytes:
    with open(full, "rb") as fh:
        return fh.read()


def read_file(rel: str) -> bytes:
    return _bounded(_read, safe_path(rel))


def describe_file(rel: str) -> dict:
    """Usado para provar que um ficheiro criado noutro nó é legível aqui."""
    try:
        data = read_file(rel)
    except (OSError, ValueError) as exc:
        return {"node": NODE, "path": rel, "exists": False, "error": str(exc)}
    preview = data[:400].decode("utf-8", errors="replace") if not rel.endswith(".pdf") else "<PDF>"
    return {"node": NODE, "path": rel, "exists": True, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "preview": preview,
            "mount": mount_info()}


def list_files(sub: str = "", limit: int = 300) -> list[dict]:
    return _bounded(_list_files, safe_path(sub) if sub else ROOT, limit)


def _list_files(base: str, limit: int) -> list[dict]:
    out: list[dict] = []
    for dirpath, _dirs, files in os.walk(base):
        for name in files:
            if name.endswith(".tmp"):
                continue
            full = os.path.join(dirpath, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            out.append({"path": os.path.relpath(full, ROOT).replace(os.sep, "/"),
                        "size": st.st_size,
                        "modified": dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).isoformat()})
    out.sort(key=lambda f: f["modified"], reverse=True)
    return out[:limit]
