# Imagem do serviço bancário regional (usada pelo Nó 2 Europa e pelo Nó 3 América).
# Contexto de build = raiz do projecto (para incluir security/ e nfs/).
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends nfs-common curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY regional_service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY security/gsb_security.py nfs/gsb_nfs.py /srv/common/
COPY nfs/mount_nfs.sh /usr/local/bin/mount_nfs.sh
RUN sed -i 's/\r$//' /usr/local/bin/mount_nfs.sh && chmod +x /usr/local/bin/mount_nfs.sh
COPY regional_service/app /srv/app
ENV PYTHONPATH=/srv/common PYTHONUNBUFFERED=1
EXPOSE 8443
ENTRYPOINT ["/usr/local/bin/mount_nfs.sh"]
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port 8443 --ssl-keyfile /certs/server.key --ssl-certfile /certs/server.crt --proxy-headers"]
HEALTHCHECK --interval=10s --timeout=5s --retries=5 CMD curl -fsk https://localhost:8443/health || exit 1
