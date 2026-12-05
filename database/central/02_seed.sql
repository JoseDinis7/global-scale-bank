-- Dados de demonstração do Nó 1. Palavras-passe (apenas para o laboratório):
--   admin@gsb.local         -> Admin@2026
--   *@gsb.local (clientes)  -> Cliente@2026
INSERT INTO users (id, full_name, email, password_hash, role, region) VALUES
 ('00000000-0000-0000-0000-000000000001','Administrador Central','admin@gsb.local',
  'pbkdf2_sha256$260000$raxN7qkp-pYlV2Zz-nFRBg$1r8WE6sQt051mbtC19L-adWO4T7wfM3jw9RcJwo4S18','ADMIN',NULL),
 ('11111111-1111-1111-1111-000000000001','Ana Silva','ana.silva@gsb.local',
  'pbkdf2_sha256$260000$wlccIp-WbqWTHv3ME_vS7A$LV8GgSevlom19e3oSDfHM4F-3Kqm8xjGbWMKC8Lq-tU','CLIENT','EUROPE'),
 ('11111111-1111-1111-1111-000000000002','Carlos Mendes','carlos.mendes@gsb.local',
  'pbkdf2_sha256$260000$sjSnq08DLUVSKQPwkF85qA$dSiC-WxY24rYlEYRGiiSIi2b8pnrhXY7C6JRXy4oqj0','CLIENT','EUROPE'),
 ('22222222-2222-2222-2222-000000000001','Bruno Costa','bruno.costa@gsb.local',
  'pbkdf2_sha256$260000$pCmIt3TcH02V8jROgXeC8w$eW3sQ_D35mPrKRkJoEru730FWHyWF90619tO__cdUu8','CLIENT','AMERICA'),
 ('22222222-2222-2222-2222-000000000002','Diana Lopes','diana.lopes@gsb.local',
  'pbkdf2_sha256$260000$63z4WBIAyuOM7o_Bua13rA$Ls-C_I4kixwbj1Ei0tP1aZGZLFeL7UbT7ndDTey-4c8','CLIENT','AMERICA'),
 ('33333333-3333-3333-3333-000000000001','Amélia Cossa','amelia.cossa@gsb.local',
  'pbkdf2_sha256$260000$Sbpb_5_K21x-cc8CPDur_w$TCMpGTaQluPj0bDyrxBg4ynTqWr2QcEP1r4DrIA46Ck','CLIENT','AFRICA'),
 ('33333333-3333-3333-3333-000000000002','Tomás Mabunda','tomas.mabunda@gsb.local',
  'pbkdf2_sha256$260000$9BuYjsCsINcuFPTeNRDZhA$eml0N2infSPfZr1tg5X0_uimN8o4UfLw0-NIm1JV3E8','CLIENT','AFRICA');

INSERT INTO exchange_rates (base_currency, quote_currency, rate) VALUES
 ('EUR','USD',1.08500000), ('USD','EUR',0.92166000),
 ('EUR','MZN',69.50000000), ('USD','MZN',63.90000000),
 ('MZN','EUR',0.01438849), ('MZN','USD',0.01564945);
