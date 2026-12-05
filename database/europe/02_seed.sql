-- Dados de demonstração — NÓ 2 EUROPA (moeda EUR, contas GSB-EU-1xxxxx)
INSERT INTO users (id, full_name, email, region) VALUES
 ('11111111-1111-1111-1111-000000000001','Ana Silva','ana.silva@gsb.local','EUROPE'),
 ('11111111-1111-1111-1111-000000000002','Carlos Mendes','carlos.mendes@gsb.local','EUROPE');

INSERT INTO accounts (id, account_number, user_id, region, currency, balance) VALUES
 ('aaaaaaaa-0000-0000-0000-000000000001','GSB-EU-100001','11111111-1111-1111-1111-000000000001','EUROPE','EUR',1000.00),
 ('aaaaaaaa-0000-0000-0000-000000000002','GSB-EU-100002','11111111-1111-1111-1111-000000000002','EUROPE','EUR',2500.00);

INSERT INTO transactions (account_id, type, amount, currency, balance_after, description) VALUES
 ('aaaaaaaa-0000-0000-0000-000000000001','DEPOSIT',1000.00,'EUR',1000.00,'Depósito inicial (abertura de conta)'),
 ('aaaaaaaa-0000-0000-0000-000000000002','DEPOSIT',2500.00,'EUR',2500.00,'Depósito inicial (abertura de conta)');

SELECT setval('account_number_seq', 2);
