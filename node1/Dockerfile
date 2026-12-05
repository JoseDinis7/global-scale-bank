# NÓ 1 — Servidor Central / Coordenador (API Gateway + Auth + 2PC + Frontend)
# Contexto de build = raiz do projecto.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends nfs-common curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY node1/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY security/gsb_security.py nfs/gsb_nfs.py /srv/common/
COPY nfs/mount_nfs.sh /usr/local/bin/mount_nfs.sh
RUN sed -i 's/\r$//' /usr/local/bin/mount_nfs.sh && chmod +x /usr/local/bin/mount_nfs.sh
COPY node1/app /srv/app
COPY frontend /srv/frontend
ENV PYTHONPATH=/srv/common PYTHONUNBUFFERED=1 FRONTEND_DIR=/srv/frontend
EXPOSE 8443
ENTRYPOINT ["/usr/local/bin/mount_nfs.sh"]
# Um único worker: o coordenador 2PC mantém o registo de transacções em curso em memória
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port 8443 --workers 1 --ssl-keyfile /certs/server.key --ssl-certfile /certs/server.crt --proxy-headers"]
HEALTHCHECK --interval=10s --timeout=5s --retries=6 CMD curl -fsk https://localhost:8443/api/health || exit 1
