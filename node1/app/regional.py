"""Cliente HTTPS do Nó 1 para os nós regionais (REST + JSON sobre TLS verificado pela CA)."""
import httpx

from . import config
from .auth import issuer


class NodeUnavailable(Exception):
    """O nó não respondeu (desligado, rede, timeout)."""

    def __init__(self, region: str, detail: str, app_alive: bool = False):
        self.region, self.detail, self.app_alive = region, detail, app_alive
        super().__init__(f"{config.REGIONS[region]['label']} indisponível: {detail}")


class RegionalError(Exception):
    """O nó respondeu com erro HTTP (4xx/5xx)."""

    def __init__(self, region: str, status: int, detail):
        self.region, self.status, self.detail = region, status, detail
        super().__init__(f"{region}: HTTP {status} {detail}")


_client = httpx.Client(verify=config.CA_FILE, timeout=httpx.Timeout(config.HTTP_TIMEOUT, connect=2.0))


def region_of_account(number: str) -> str | None:
    number = (number or "").upper()
    for region, info in config.REGIONS.items():
        if number.startswith(info["prefix"]):
            return region
    return None


_preferred: dict[str, int] = {}     # réplica que respondeu por último, por região
SERVED_BY: dict[str, str] = {}      # região -> réplica que serviu o último pedido (para o painel)


def _send(region: str, method: str, path: str, headers: dict, json, params):
    """Tenta as réplicas da região, começando pela última que respondeu.

    Só passa à réplica seguinte quando há a CERTEZA de que o pedido não foi processado (ligação
    recusada / nome não resolvido, ou 503). Um timeout de leitura é um resultado INCERTO: não se repete
    noutra réplica (o 2PC e a Saga tratam-no com a sua própria recuperação).
    """
    replicas = config.REGIONS[region]["replicas"]
    start = _preferred.get(region, 0)
    last: NodeUnavailable | None = None
    alive = False
    for i in range(len(replicas)):
        idx = (start + i) % len(replicas)
        try:
            r = _client.request(method, replicas[idx]["url"] + path, headers=headers, json=json, params=params)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            last = NodeUnavailable(region, exc.__class__.__name__)
            continue
        except httpx.HTTPError as exc:
            raise NodeUnavailable(region, exc.__class__.__name__) from exc
        if r.status_code == 503:
            alive = True     # a aplicação respondeu: o problema é a BD (ex.: primária a falhar)
            last = NodeUnavailable(region, r.json().get("detail", "503") if r.content else "503", app_alive=True)
            continue
        _preferred[region] = idx
        SERVED_BY[region] = replicas[idx]["node"]
        return r
    last.app_alive = alive
    raise last


def call(region: str, method: str, path: str, *, token: str | None = None, json=None, params=None):
    """token=None => usa o token de serviço (perfil SERVICE) emitido pelo Nó 1.

    Alta disponibilidade: se nenhuma réplica responder mas houver um failover em curso nesta região
    (a primária caiu e a réplica síncrona vai ser promovida), o pedido espera pela nova primária
    (até FAILOVER_WAIT s) e é repetido — o cliente vê apenas uma resposta mais lenta.
    """
    headers = {"Authorization": f"Bearer {token or issuer.service_token()}",
               "X-GSB-Caller": config.NODE_NAME}
    try:
        r = _send(region, method, path, headers, json, params)
    except NodeUnavailable as exc:
        from . import ha
        import time as _t
        if not exc.app_alive and not ha.failover_pending(region):
            raise                                   # região inteira inacessível: falhar já
        # a aplicação respondeu 503 (pedido NÃO processado): failover/failback em curso ou liderança a ser
        # confirmada no quórum — esperar e repetir (seguro: um 503 garante que nada foi feito)
        deadline = _t.time() + config.FAILOVER_WAIT
        while True:
            if ha.failover_pending(region):
                ha.wait_for_primary(region, max(0.5, deadline - _t.time()))
            else:
                _t.sleep(1)
            try:
                r = _send(region, method, path, headers, json, params)
                break
            except NodeUnavailable as again:
                if _t.time() >= deadline or (not again.app_alive and not ha.failover_pending(region)):
                    raise
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text
        raise RegionalError(region, r.status_code, detail)
    return r.json()


def call_all(region: str, method: str, path: str, *, token: str | None = None, json=None) -> dict:
    """Envia o mesmo pedido a TODAS as réplicas da região (ex.: modo de falha simulada)."""
    headers = {"Authorization": f"Bearer {token or issuer.service_token()}", "X-GSB-Caller": config.NODE_NAME}
    results = {}
    for rep in config.REGIONS[region]["replicas"]:
        try:
            r = _client.request(method, rep["url"] + path, headers=headers, json=json)
            results[rep["node"]] = r.json() if r.status_code < 400 else {"error": f"HTTP {r.status_code}"}
        except httpx.HTTPError as exc:
            results[rep["node"]] = {"error": exc.__class__.__name__}
    if all("error" in v for v in results.values()):
        raise NodeUnavailable(region, "nenhuma réplica respondeu")
    return results


def health(url: str) -> tuple[bool, dict | str, float]:
    import time
    t0 = time.perf_counter()
    try:
        r = _client.get(url, timeout=3)
        body = r.json() if "json" in r.headers.get("content-type", "") else r.text
        return r.status_code == 200, body, (time.perf_counter() - t0) * 1000
    except Exception as exc:  # noqa: BLE001
        return False, exc.__class__.__name__, (time.perf_counter() - t0) * 1000
