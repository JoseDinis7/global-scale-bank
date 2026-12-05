# Módulo legado Java — Banco Parceiro (HTTPS + XML)
FROM eclipse-temurin:21-jdk AS build
WORKDIR /build
COPY legacy_java/src ./src
RUN mkdir classes && javac -encoding UTF-8 -Xlint:all -d classes src/*.java

FROM eclipse-temurin:21-jre
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /build/classes ./classes
# /data: journal append-only do livro-razão (event sourcing), num volume Docker persistente
RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8446
CMD ["java", "-cp", "/app/classes", "PartnerBankServer"]
HEALTHCHECK --interval=10s --timeout=5s --retries=5 CMD curl -fsk https://localhost:8446/legacy/health || exit 1
