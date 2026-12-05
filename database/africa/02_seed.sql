-- Dados de demonstração — NÓ 4 ÁFRICA (moeda MZN, contas GSB-AF-3xxxxx)
INSERT INTO users (id, full_name, email, region) VALUES
 ('33333333-3333-3333-3333-000000000001','Amélia Cossa','amelia.cossa@gsb.local','AFRICA'),
 ('33333333-3333-3333-3333-000000000002','Tomás Mabunda','tomas.mabunda@gsb.local','AFRICA');

INSERT INTO accounts (id, account_number, user_id, region, currency, balance) VALUES
 ('cccccccc-0000-0000-0000-000000000001','GSB-AF-300001','33333333-3333-3333-3333-000000000001','AFRICA','MZN',75000.00),
 ('cccccccc-0000-0000-0000-000000000002','GSB-AF-300002','33333333-3333-3333-3333-000000000002','AFRICA','MZN',120000.00);

INSERT INTO transactions (account_id, type, amount, currency, balance_after, description) VALUES
 ('cccccccc-0000-0000-0000-000000000001','DEPOSIT',75000.00,'MZN',75000.00,'Depósito inicial (abertura de conta)'),
 ('cccccccc-0000-0000-0000-000000000002','DEPOSIT',120000.00,'MZN',120000.00,'Depósito inicial (abertura de conta)');

SELECT setval('account_number_seq', 2);
