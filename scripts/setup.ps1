# Global-Scale Bank - preparacao do ambiente (Windows / PowerShell 5.1 ou 7)
# Uso: powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
# NOTA: este ficheiro usa apenas caracteres ASCII de proposito. O Windows PowerShell 5.1
# le scripts UTF-8 sem BOM como ANSI, e os acentos partiriam o script.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

Write-Host "== 1. Verificar ferramentas ==" -ForegroundColor Cyan
foreach ($cmd in "docker", "git") {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { throw "$cmd nao esta instalado." }
}
docker --version
docker compose version
docker info --format "Docker Engine {{.ServerVersion}} em {{.OperatingSystem}}" | Out-Host
if ($LASTEXITCODE -ne 0) { throw "O Docker nao esta a correr. Abra o Docker Desktop e tente de novo." }

Write-Host "== 2. Criar .env com segredos aleatorios ==" -ForegroundColor Cyan
function New-Secret { -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 32 | ForEach-Object { [char]$_ }) }
if (Test-Path .env) {
    Write-Host ".env ja existe - mantido."
    # versoes anteriores nao tinham o segredo da rede interbancaria: acrescenta-o se faltar
    if (-not (Select-String -Path .env -Pattern "^INTERBANK_HMAC_SECRET=" -Quiet)) {
        [System.IO.File]::AppendAllText((Join-Path (Get-Location) ".env"), "INTERBANK_HMAC_SECRET=$(New-Secret)`n", (New-Object System.Text.ASCIIEncoding))
        Write-Host "INTERBANK_HMAC_SECRET acrescentado ao .env."
    }
} else {
    $lines = @(
        "CENTRAL_DB_PASSWORD=$(New-Secret)",
        "EUROPE_DB_PASSWORD=$(New-Secret)",
        "AMERICA_DB_PASSWORD=$(New-Secret)",
        "LEGACY_KEYSTORE_PASSWORD=$(New-Secret)",
        "INTERBANK_HMAC_SECRET=$(New-Secret)",
        "JWT_TTL_MINUTES=60"
    )
    # ASCII sem BOM: o docker compose le o .env correctamente
    [System.IO.File]::WriteAllLines((Join-Path (Get-Location) ".env"), $lines, (New-Object System.Text.ASCIIEncoding))
    Write-Host ".env criado."
}

Write-Host "== 3. Construir e arrancar os 3 nos ==" -ForegroundColor Cyan
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose falhou - veja as mensagens acima (docs/FASES.md, erros comuns)." }
Write-Host ""
Write-Host "Aguarde ~90 s e abra https://localhost:8443  (aceite o certificado da CA de demonstracao)" -ForegroundColor Green
Write-Host "Admin:   admin@gsb.local / Admin@2026"
Write-Host "Cliente: ana.silva@gsb.local / Cliente@2026 (Europa)   bruno.costa@gsb.local / Cliente@2026 (America)"
