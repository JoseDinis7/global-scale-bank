-- Dados de demonstração — NÓ 3 AMÉRICA (moeda USD, contas GSB-US-2xxxxx)
INSERT INTO users (id, full_name, email, region) VALUES
 ('22222222-2222-2222-2222-000000000001','Bruno Costa','bruno.costa@gsb.local','AMERICA'),
 ('22222222-2222-2222-2222-000000000002','Diana Lopes','diana.lopes@gsb.local','AMERICA');

INSERT INTO accounts (id, account_number, user_id, region, currency, balance) VALUES
 ('bbbbbbbb-0000-0000-0000-000000000001','GSB-US-200001','22222222-2222-2222-2222-000000000001','AMERICA','USD',500.00),
 ('bbbbbbbb-0000-0000-0000-000000000002','GSB-US-200002','22222222-2222-2222-2222-000000000002','AMERICA','USD',1200.00);

INSERT INTO transactions (account_id, type, amount, currency, balance_after, description) VALUES
 ('bbbbbbbb-0000-0000-0000-000000000001','DEPOSIT',500.00,'USD',500.00,'Depósito inicial (abertura de conta)'),
 ('bbbbbbbb-0000-0000-0000-000000000002','DEPOSIT',1200.00,'USD',1200.00,'Depósito inicial (abertura de conta)');

SELECT setval('account_number_seq', 2);
