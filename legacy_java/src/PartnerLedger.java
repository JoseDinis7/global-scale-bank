import java.io.IOException;
import java.math.BigDecimal;
import java.math.RoundingMode;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.text.Normalizer;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Livro-razão do Banco Parceiro com persistência por EVENT SOURCING.
 *
 * Cada alteração de estado é acrescentada a um journal append-only (/data/journal.log), escrito com
 * SYNC (fsync) e encadeado por SHA-256 (cada linha inclui o hash da anterior). No arranque o estado
 * (saldos e transferências) é reconstruído relendo o journal, e a cadeia é verificada: uma linha
 * adulterada é detectada.
 *
 * Transferências GSB -> Parceiro usam o padrão TCC (Try-Confirm-Cancel):
 *   TRY     -> valida (titular, AML, cotação) e RESERVA o crédito por HOLD_TTL segundos (estado HELD)
 *   CONFIRM -> aplica o crédito (CONFIRMED)          CANCEL -> liberta a reserva (CANCELLED)
 *   reserva não confirmada a tempo -> EXPIRED (o GSB terá de estornar o débito)
 *   CANCEL de uma transferência desconhecida grava um "tombstone": um TRY atrasado com o mesmo id é
 *   recusado (protecção contra "suspensão" do TCC).
 *
 * Transferências Parceiro -> GSB: o parceiro debita o seu cliente e coloca a mensagem numa OUTBOX
 * (PENDING_DELIVERY); a entrega ao GSB é repetida até ser aceite (DELIVERED) ou recusada (REFUNDED).
 */
final class PartnerLedger {

    @SuppressWarnings("serial")
    static final class LedgerException extends RuntimeException {
        final int status;
        final Transfer transfer;

        LedgerException(int status, String message, Transfer transfer) {
            super(message);
            this.status = status;
            this.transfer = transfer;
        }
    }

    static final class Account {
        final String number, holder, currency;
        String status;
        BigDecimal balance;

        Account(String number, String holder, String currency, String balance, String status) {
            this.number = number;
            this.holder = holder;
            this.currency = currency;
            this.balance = new BigDecimal(balance).setScale(2, RoundingMode.HALF_EVEN);
            this.status = status;
        }
    }

    /** Uma transferência interbancária, vista do lado do parceiro. */
    static final class Transfer implements Cloneable {
        String id, direction = "", state = "", partnerAccount = "", gsbAccount = "", counterpartyName = "";
        String currency = "", sourceCurrency = "", reference = "", reason = "", gsbReference = "", nameCheck = "";
        String description = "", lastError = "";
        BigDecimal amount = BigDecimal.ZERO, sourceAmount = BigDecimal.ZERO, fee = BigDecimal.ZERO,
                total = BigDecimal.ZERO, rate = BigDecimal.ZERO;
        long createdAt, updatedAt, expiresAt;
        int attempts;

        Map<String, String> toMap() {
            Map<String, String> m = new LinkedHashMap<>();
            m.put("id", id);
            m.put("direction", direction);
            m.put("state", state);
            m.put("partnerAccount", partnerAccount);
            m.put("gsbAccount", gsbAccount);
            m.put("counterpartyName", counterpartyName);
            m.put("amount", amount.toPlainString());
            m.put("currency", currency);
            m.put("sourceAmount", sourceAmount.toPlainString());
            m.put("sourceCurrency", sourceCurrency);
            m.put("fee", fee.toPlainString());
            m.put("total", total.toPlainString());
            m.put("rate", rate.toPlainString());
            m.put("reference", reference);
            m.put("reason", reason);
            m.put("gsbReference", gsbReference);
            m.put("nameCheck", nameCheck);
            m.put("description", description);
            m.put("createdAt", Instant.ofEpochSecond(createdAt).toString());
            m.put("updatedAt", Instant.ofEpochSecond(updatedAt).toString());
            m.put("expiresAt", expiresAt == 0 ? "" : Instant.ofEpochSecond(expiresAt).toString());
            m.put("attempts", String.valueOf(attempts));
            m.put("lastError", lastError);
            return m;
        }

        static Transfer fromJournal(Map<String, String> f, Transfer t) {
            if (t == null) t = new Transfer();
            t.id = f.get("t.id");
            t.direction = f.getOrDefault("t.direction", "");
            t.state = f.getOrDefault("t.state", "");
            t.partnerAccount = f.getOrDefault("t.partnerAccount", "");
            t.gsbAccount = f.getOrDefault("t.gsbAccount", "");
            t.counterpartyName = f.getOrDefault("t.counterpartyName", "");
            t.amount = dec(f.get("t.amount"));
            t.currency = f.getOrDefault("t.currency", "");
            t.sourceAmount = dec(f.get("t.sourceAmount"));
            t.sourceCurrency = f.getOrDefault("t.sourceCurrency", "");
            t.fee = dec(f.get("t.fee"));
            t.total = dec(f.get("t.total"));
            t.rate = dec(f.get("t.rate"));
            t.reference = f.getOrDefault("t.reference", "");
            t.reason = f.getOrDefault("t.reason", "");
            t.gsbReference = f.getOrDefault("t.gsbReference", "");
            t.nameCheck = f.getOrDefault("t.nameCheck", "");
            t.description = f.getOrDefault("t.description", "");
            t.createdAt = Long.parseLong(f.getOrDefault("t.createdAt", "0"));
            t.updatedAt = Long.parseLong(f.getOrDefault("t.updatedAt", "0"));
            t.expiresAt = Long.parseLong(f.getOrDefault("t.expiresAt", "0"));
            return t;
        }

        Map<String, String> toJournal() {
            Map<String, String> m = new LinkedHashMap<>();
            m.put("t.id", id);
            m.put("t.direction", direction);
            m.put("t.state", state);
            m.put("t.partnerAccount", partnerAccount);
            m.put("t.gsbAccount", gsbAccount);
            m.put("t.counterpartyName", counterpartyName);
            m.put("t.amount", amount.toPlainString());
            m.put("t.currency", currency);
            m.put("t.sourceAmount", sourceAmount.toPlainString());
            m.put("t.sourceCurrency", sourceCurrency);
            m.put("t.fee", fee.toPlainString());
            m.put("t.total", total.toPlainString());
            m.put("t.rate", rate.toPlainString());
            m.put("t.reference", reference);
            m.put("t.reason", reason);
            m.put("t.gsbReference", gsbReference);
            m.put("t.nameCheck", nameCheck);
            m.put("t.description", description);
            m.put("t.createdAt", String.valueOf(createdAt));
            m.put("t.updatedAt", String.valueOf(updatedAt));
            m.put("t.expiresAt", String.valueOf(expiresAt));
            return m;
        }

        @Override
        public Transfer clone() {
            try {
                return (Transfer) super.clone();
            } catch (CloneNotSupportedException e) {
                throw new IllegalStateException(e);
            }
        }
    }

    record Quote(String id, String toAccount, String fromAccount, String nameCheck, BigDecimal sourceAmount,
                 String sourceCurrency, BigDecimal rate, BigDecimal creditAmount, String creditCurrency,
                 BigDecimal fee, BigDecimal total, long expiresAt) {}

    // Tabela de câmbio PRÓPRIA do parceiro (diferente da do GSB): quanto vale 1 unidade em MZN
    static final Map<String, BigDecimal> TO_MZN = Map.of(
            "MZN", BigDecimal.ONE, "EUR", new BigDecimal("69.20"), "USD", new BigDecimal("63.75"));
    static final BigDecimal FEE_RATE = new BigDecimal("0.003");       // comissão interbancária 0,3 %
    static final BigDecimal FEE_MIN = new BigDecimal("0.50");
    static final BigDecimal FEE_MAX = new BigDecimal("25.00");
    static final BigDecimal AML_LIMIT_MZN = new BigDecimal("140000");  // acima disto: retido pelo compliance
    static final BigDecimal MAX_SEND = new BigDecimal("1000000");

    private final Map<String, Account> accounts = new LinkedHashMap<>();
    private final Map<String, Transfer> transfers = new LinkedHashMap<>();
    private final Map<String, Quote> quotes = new LinkedHashMap<>();
    private final Path journal;
    private final long holdTtl, quoteTtl;
    private final SecureRandom random = new SecureRandom();
    private String head = "0".repeat(64);
    private long entries;
    private boolean intact = true;
    private String integrityProblem = "";

    PartnerLedger(Path journal, long holdTtlSeconds, long quoteTtlSeconds) throws IOException {
        this.journal = journal;
        this.holdTtl = holdTtlSeconds;
        this.quoteTtl = quoteTtlSeconds;
        add("PRT-MZ-500001", "Eduardo Nhaca", "MZN", "150000.00", "ACTIVE");
        add("PRT-MZ-500002", "Fatima Mussa", "MZN", "82000.50", "ACTIVE");
        add("PRT-PT-600001", "Gustavo Ferreira", "EUR", "4300.00", "ACTIVE");
        add("PRT-US-700001", "Helen Carter", "USD", "980.00", "BLOCKED");
        Files.createDirectories(journal.getParent());
        replay();
    }

    private void add(String n, String h, String c, String b, String s) {
        accounts.put(n, new Account(n, h, c, b, s));
    }

    // ------------------------------------------------------------------ event sourcing
    private void replay() throws IOException {
        if (!Files.exists(journal)) return;
        for (String line : Files.readAllLines(journal, StandardCharsets.UTF_8)) {
            if (line.isBlank()) continue;
            int cut = line.lastIndexOf("&prev=");
            Map<String, String> f = decode(line);
            String content = cut < 0 ? line : line.substring(0, cut);
            String expected = sha256(f.getOrDefault("prev", "") + "|" + content);
            if (!f.getOrDefault("prev", "").equals(head) || !expected.equals(f.get("hash"))) {
                if (intact) integrityProblem = "linha " + (entries + 1) + " (seq=" + f.get("seq") + ") não confere com a cadeia SHA-256";
                intact = false;
            }
            head = f.getOrDefault("hash", head);
            entries++;
            if (f.containsKey("t.id")) {
                transfers.put(f.get("t.id"), Transfer.fromJournal(f, transfers.get(f.get("t.id"))));
            }
            if (f.containsKey("a.number") && accounts.containsKey(f.get("a.number"))) {
                Account a = accounts.get(f.get("a.number"));
                a.balance = dec(f.get("a.balance"));
            }
        }
    }

    private void persist(String event, Transfer t, Account a) {
        Map<String, String> f = new LinkedHashMap<>();
        f.put("seq", String.valueOf(entries + 1));
        f.put("ts", Instant.now().toString());
        f.put("event", event);
        if (t != null) f.putAll(t.toJournal());
        if (a != null) {
            f.put("a.number", a.number);
            f.put("a.balance", a.balance.toPlainString());
        }
        String content = encode(f);
        String hash = sha256(head + "|" + content);
        String line = content + "&prev=" + head + "&hash=" + hash + "\n";
        try {
            Files.writeString(journal, line, StandardCharsets.UTF_8, StandardOpenOption.CREATE,
                    StandardOpenOption.APPEND, StandardOpenOption.SYNC);
        } catch (IOException e) {
            throw new LedgerException(503, "Journal indisponível: " + e.getMessage(), t);
        }
        head = hash;
        entries++;
    }

    synchronized Map<String, String> journalInfo() {
        Map<String, String> m = new LinkedHashMap<>();
        m.put("file", journal.toString());
        m.put("entries", String.valueOf(entries));
        m.put("head", head);
        m.put("intact", String.valueOf(intact));
        m.put("problem", integrityProblem);
        return m;
    }

    synchronized List<String> journalTail(int n) throws IOException {
        if (!Files.exists(journal)) return List.of();
        List<String> all = Files.readAllLines(journal, StandardCharsets.UTF_8);
        return all.subList(Math.max(0, all.size() - n), all.size());
    }

    // ------------------------------------------------------------------ consultas
    synchronized List<Map<String, String>> accounts() {
        List<Map<String, String>> out = new ArrayList<>();
        for (Account a : accounts.values()) {
            Map<String, String> m = new LinkedHashMap<>();
            m.put("accountNumber", a.number);
            m.put("holderName", a.holder);
            m.put("currency", a.currency);
            m.put("status", a.status);
            m.put("balance", a.balance.toPlainString());
            m.put("pendingCredit", pendingCredit(a.number).toPlainString());
            out.add(m);
        }
        return out;
    }

    private BigDecimal pendingCredit(String number) {
        BigDecimal sum = BigDecimal.ZERO.setScale(2);
        for (Transfer t : transfers.values()) {
            if ("HELD".equals(t.state) && number.equals(t.partnerAccount)) sum = sum.add(t.amount);
        }
        return sum;
    }

    synchronized Account account(String number) {
        return accounts.get(number);
    }

    synchronized Transfer get(String id) {
        Transfer t = transfers.get(id);
        return t == null ? null : t.clone();
    }

    synchronized List<Transfer> transfers() {
        List<Transfer> out = new ArrayList<>();
        for (Transfer t : transfers.values()) out.add(t.clone());
        return out;
    }

    synchronized List<String> pendingDeliveries() {
        List<String> ids = new ArrayList<>();
        for (Transfer t : transfers.values()) if ("PENDING_DELIVERY".equals(t.state)) ids.add(t.id);
        return ids;
    }

    synchronized int held() {
        int n = 0;
        for (Transfer t : transfers.values()) if ("HELD".equals(t.state)) n++;
        return n;
    }

    // ------------------------------------------------------------------ GSB -> Parceiro (TCC)
    /** Cotação: Confirmation of Payee + câmbio do parceiro + comissão + controlo AML. */
    synchronized Map<String, String> quote(String toAccount, String beneficiary, String fromAccount,
                                           BigDecimal sourceAmount, String sourceCurrency) {
        Map<String, String> r = new LinkedHashMap<>();
        r.put("toAccount", toAccount);
        Account acc = accounts.get(toAccount);
        String reason = null;
        if (acc == null) reason = "Conta desconhecida no banco parceiro";
        else if (!"ACTIVE".equals(acc.status)) reason = "Conta bloqueada no banco parceiro";
        else if (!TO_MZN.containsKey(sourceCurrency)) reason = "Moeda de origem não suportada: " + sourceCurrency;
        else if (sourceAmount.signum() <= 0) reason = "Montante inválido";
        String check = acc == null ? "NO_MATCH" : nameCheck(beneficiary, acc.holder);
        r.put("nameCheck", check);
        r.put("holderHint", "CLOSE_MATCH".equals(check) ? hint(acc.holder) : "");
        if (reason == null && "NO_MATCH".equals(check)) {
            reason = "O nome indicado não corresponde ao titular da conta (Confirmation of Payee)";
        }
        if (reason == null) {
            BigDecimal inMzn = sourceAmount.multiply(TO_MZN.get(sourceCurrency)).setScale(2, RoundingMode.HALF_EVEN);
            if (inMzn.compareTo(AML_LIMIT_MZN) > 0) {
                reason = "Retida pelo controlo de compliance (AML): equivale a " + inMzn.toPlainString()
                        + " MZN, acima do limite automático de " + AML_LIMIT_MZN.toPlainString() + " MZN";
            }
        }
        if (reason != null) {
            r.put("valid", "false");
            r.put("reason", reason);
            return r;
        }
        BigDecimal rate = TO_MZN.get(sourceCurrency).divide(TO_MZN.get(acc.currency), 6, RoundingMode.HALF_EVEN);
        BigDecimal credit = sourceAmount.multiply(rate).setScale(2, RoundingMode.HALF_EVEN);
        BigDecimal fee = sourceAmount.multiply(FEE_RATE).setScale(2, RoundingMode.HALF_EVEN).max(FEE_MIN).min(FEE_MAX);
        long now = Instant.now().getEpochSecond();
        purgeQuotes(now);
        String id = "Q-" + hex(4);
        quotes.put(id, new Quote(id, toAccount, fromAccount, check, sourceAmount, sourceCurrency, rate, credit,
                acc.currency, fee, sourceAmount.add(fee), now + quoteTtl));
        r.put("valid", "true");
        r.put("reason", "CLOSE_MATCH".equals(check)
                ? "Nome semelhante ao do titular (" + hint(acc.holder) + ") — confirme antes de enviar"
                : "Conta válida, titular confirmado");
        r.put("quoteId", id);
        r.put("partnerCurrency", acc.currency);
        r.put("rate", rate.toPlainString());
        r.put("sourceAmount", sourceAmount.toPlainString());
        r.put("sourceCurrency", sourceCurrency);
        r.put("creditAmount", credit.toPlainString());
        r.put("fee", fee.toPlainString());
        r.put("feePolicy", "0,3 % (mín. 0,50 · máx. 25,00) na moeda de origem");
        r.put("totalDebit", sourceAmount.add(fee).toPlainString());
        r.put("expiresAt", Instant.ofEpochSecond(now + quoteTtl).toString());
        r.put("expiresInSeconds", String.valueOf(quoteTtl));
        return r;
    }

    private void purgeQuotes(long now) {
        quotes.values().removeIf(q -> q.expiresAt() < now);
    }

    /** TRY: reserva o crédito. Idempotente por transferId; um id já cancelado é recusado (anti-suspensão). */
    synchronized Transfer tryCredit(String id, String quoteId, String toAccount, BigDecimal amount, String currency,
                                    String fromAccount, String orderingName) {
        Transfer existing = transfers.get(id);
        if (existing != null) return existing.clone();
        long now = Instant.now().getEpochSecond();
        Transfer t = new Transfer();
        t.id = id;
        t.direction = "GSB_TO_PARTNER";
        t.partnerAccount = toAccount;
        t.gsbAccount = fromAccount;
        t.counterpartyName = orderingName;
        t.sourceAmount = amount;
        t.sourceCurrency = currency;
        t.createdAt = t.updatedAt = now;
        Quote q = quotes.get(quoteId);
        Account acc = accounts.get(toAccount);
        String reason = null;
        if (q == null || q.expiresAt() < now) reason = "Cotação inexistente ou expirada — peça nova cotação";
        else if (!q.toAccount().equals(toAccount) || q.sourceAmount().compareTo(amount) != 0
                || !q.sourceCurrency().equals(currency)) reason = "O pedido não corresponde à cotação";
        else if (acc == null || !"ACTIVE".equals(acc.status)) reason = "Conta de destino indisponível";
        if (reason != null) {
            t.state = "REJECTED";
            t.reason = reason;
            transfers.put(id, t);
            persist("TRY_REJECTED", t, null);
            return t.clone();
        }
        quotes.remove(quoteId);   // cada cotação só pode ser usada uma vez
        t.amount = q.creditAmount();
        t.currency = q.creditCurrency();
        t.rate = q.rate();
        t.fee = q.fee();
        t.total = q.total();
        t.nameCheck = q.nameCheck();
        t.reference = "PRT-REF-" + hex(4).toUpperCase(Locale.ROOT);
        t.state = "HELD";
        t.expiresAt = now + holdTtl;
        t.reason = "Crédito reservado até " + Instant.ofEpochSecond(t.expiresAt);
        transfers.put(id, t);
        persist("TRY_CREDIT_RESERVED", t, null);
        return t.clone();
    }

    synchronized Transfer confirm(String id, boolean simulateFailure) {
        Transfer t = transfers.get(id);
        if (t == null) throw new LedgerException(404, "Transferência desconhecida no banco parceiro", null);
        if ("CONFIRMED".equals(t.state)) return t.clone();
        if (simulateFailure) throw new LedgerException(503, "Banco parceiro indisponível para confirmações (falha simulada)", t.clone());
        long now = Instant.now().getEpochSecond();
        if ("HELD".equals(t.state) && now > t.expiresAt) expire(t, now);
        if (!"HELD".equals(t.state)) {
            throw new LedgerException(409, "Não é possível confirmar: transferência " + t.state, t.clone());
        }
        Account acc = accounts.get(t.partnerAccount);
        acc.balance = acc.balance.add(t.amount);
        t.state = "CONFIRMED";
        t.reason = "Crédito aplicado na conta " + acc.number;
        t.updatedAt = now;
        persist("CONFIRM_CREDITED", t, acc);
        return t.clone();
    }

    synchronized Transfer cancel(String id, String reason) {
        long now = Instant.now().getEpochSecond();
        Transfer t = transfers.get(id);
        if (t == null) {   // cancelamento "vazio": grava tombstone para recusar um TRY que chegue atrasado
            t = new Transfer();
            t.id = id;
            t.direction = "GSB_TO_PARTNER";
            t.state = "CANCELLED";
            t.reason = "Cancelada antes de qualquer reserva (tombstone anti-suspensão): " + reason;
            t.createdAt = t.updatedAt = now;
            transfers.put(id, t);
            persist("CANCEL_TOMBSTONE", t, null);
            return t.clone();
        }
        if ("CONFIRMED".equals(t.state)) {
            throw new LedgerException(409, "Já confirmada: não pode ser cancelada", t.clone());
        }
        if ("HELD".equals(t.state)) {
            t.state = "CANCELLED";
            t.reason = "Reserva cancelada pelo GSB: " + reason;
            t.updatedAt = now;
            persist("CANCEL_RELEASED", t, null);
        }
        return t.clone();
    }

    synchronized int expireHolds() {
        long now = Instant.now().getEpochSecond();
        int n = 0;
        for (Transfer t : transfers.values()) {
            if ("HELD".equals(t.state) && now > t.expiresAt) {
                expire(t, now);
                n++;
            }
        }
        return n;
    }

    private void expire(Transfer t, long now) {
        t.state = "EXPIRED";
        t.reason = "Reserva expirou sem confirmação do GSB (TCC timeout)";
        t.updatedAt = now;
        persist("HOLD_EXPIRED", t, null);
    }

    // ------------------------------------------------------------------ Parceiro -> GSB (outbox)
    synchronized Transfer send(String from, String to, BigDecimal amount, String description) {
        Account acc = accounts.get(from);
        if (acc == null) throw new LedgerException(404, "Conta de origem desconhecida no banco parceiro", null);
        if (!"ACTIVE".equals(acc.status)) throw new LedgerException(422, "Conta de origem bloqueada", null);
        if (!to.matches("^GSB-(EU|US|AF)-\\d{6}$")) throw new LedgerException(422, "Conta de destino GSB inválida (GSB-EU-…, GSB-US-… ou GSB-AF-…)", null);
        if (amount.signum() <= 0 || amount.scale() > 2 || amount.compareTo(MAX_SEND) > 0) {
            throw new LedgerException(422, "Montante inválido", null);
        }
        if (acc.balance.compareTo(amount) < 0) throw new LedgerException(422, "Saldo insuficiente na conta do parceiro", null);
        long now = Instant.now().getEpochSecond();
        acc.balance = acc.balance.subtract(amount);
        Transfer t = new Transfer();
        t.id = "PRT-TX-" + hex(5).toUpperCase(Locale.ROOT);
        t.direction = "PARTNER_TO_GSB";
        t.state = "PENDING_DELIVERY";
        t.partnerAccount = from;
        t.counterpartyName = acc.holder;
        t.gsbAccount = to;
        t.amount = amount.setScale(2, RoundingMode.HALF_EVEN);
        t.currency = acc.currency;
        t.description = description == null ? "" : description;
        t.reference = t.id;
        t.reason = "Na outbox: a aguardar entrega ao Global-Scale Bank";
        t.createdAt = t.updatedAt = now;
        transfers.put(t.id, t);
        persist("SEND_DEBITED_OUTBOX", t, acc);
        return t.clone();
    }

    synchronized void markAttempt(String id, String error) {
        Transfer t = transfers.get(id);
        if (t == null) return;
        t.attempts++;
        t.lastError = error;
    }

    synchronized void markDelivered(String id, String gsbReference, String gsbStatus) {
        Transfer t = transfers.get(id);
        if (t == null || !"PENDING_DELIVERY".equals(t.state)) return;
        t.attempts++;
        t.state = "DELIVERED";
        t.gsbReference = gsbReference;
        t.reason = "Aceite pelo Global-Scale Bank (" + gsbStatus + ")";
        t.lastError = "";
        t.updatedAt = Instant.now().getEpochSecond();
        persist("DELIVERED", t, null);
    }

    synchronized void markRejected(String id, String reason) {
        Transfer t = transfers.get(id);
        if (t == null || !"PENDING_DELIVERY".equals(t.state)) return;
        Account acc = accounts.get(t.partnerAccount);
        acc.balance = acc.balance.add(t.amount);
        t.attempts++;
        t.state = "REFUNDED";
        t.reason = "Recusada pelo GSB (" + reason + "); valor devolvido ao ordenante";
        t.updatedAt = Instant.now().getEpochSecond();
        persist("REJECTED_REFUNDED", t, acc);
    }

    /** O GSB aceitou mas não conseguiu creditar (ex.: conta bloqueada entretanto): devolve ao ordenante. */
    synchronized Transfer returnTransfer(String id, String reason) {
        Transfer t = transfers.get(id);
        if (t == null) throw new LedgerException(404, "Transferência desconhecida", null);
        if ("RETURNED".equals(t.state) || "REFUNDED".equals(t.state)) return t.clone();
        if (!"DELIVERED".equals(t.state) && !"PENDING_DELIVERY".equals(t.state)) {
            throw new LedgerException(409, "Estado " + t.state + " não permite devolução", t.clone());
        }
        Account acc = accounts.get(t.partnerAccount);
        acc.balance = acc.balance.add(t.amount);
        t.state = "RETURNED";
        t.reason = "Devolvida pelo GSB: " + reason;
        t.updatedAt = Instant.now().getEpochSecond();
        persist("RETURNED_BY_GSB", t, acc);
        return t.clone();
    }

    // ------------------------------------------------------------------ util
    static String nameCheck(String given, String actual) {
        String g = norm(given), a = norm(actual);
        if (g.isEmpty()) return "NO_MATCH";
        if (g.equals(a)) return "MATCH";
        if (levenshtein(g, a) <= 2) return "CLOSE_MATCH";
        String[] gt = g.split(" "), at = a.split(" ");
        if (gt[0].equals(at[0]) && (gt.length == 1 || gt[gt.length - 1].charAt(0) == at[at.length - 1].charAt(0))) {
            return "CLOSE_MATCH";
        }
        return "NO_MATCH";
    }

    static String hint(String holder) {
        String[] p = holder.split(" ");
        return p[0] + (p.length > 1 ? " " + p[p.length - 1].charAt(0) + "." : "");
    }

    private static String norm(String s) {
        String n = Normalizer.normalize(s == null ? "" : s, Normalizer.Form.NFD).replaceAll("\\p{M}", "");
        return n.toLowerCase(Locale.ROOT).replaceAll("[^a-z ]", " ").trim().replaceAll("\\s+", " ");
    }

    private static int levenshtein(String a, String b) {
        int[] prev = new int[b.length() + 1], cur = new int[b.length() + 1];
        for (int j = 0; j <= b.length(); j++) prev[j] = j;
        for (int i = 1; i <= a.length(); i++) {
            cur[0] = i;
            for (int j = 1; j <= b.length(); j++) {
                int cost = a.charAt(i - 1) == b.charAt(j - 1) ? 0 : 1;
                cur[j] = Math.min(Math.min(cur[j - 1] + 1, prev[j] + 1), prev[j - 1] + cost);
            }
            int[] tmp = prev;
            prev = cur;
            cur = tmp;
        }
        return prev[b.length()];
    }

    private String hex(int bytes) {
        byte[] b = new byte[bytes];
        random.nextBytes(b);
        return HexFormat.of().formatHex(b);
    }

    static BigDecimal dec(String s) {
        return s == null || s.isBlank() ? BigDecimal.ZERO : new BigDecimal(s);
    }

    static String sha256(String s) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8)));
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private static String encode(Map<String, String> f) {
        StringBuilder sb = new StringBuilder();
        for (var e : f.entrySet()) {
            if (sb.length() > 0) sb.append('&');
            sb.append(e.getKey()).append('=').append(URLEncoder.encode(e.getValue() == null ? "" : e.getValue(), StandardCharsets.UTF_8));
        }
        return sb.toString();
    }

    private static Map<String, String> decode(String line) {
        Map<String, String> f = new LinkedHashMap<>();
        for (String pair : line.split("&")) {
            int i = pair.indexOf('=');
            if (i > 0) f.put(pair.substring(0, i), URLDecoder.decode(pair.substring(i + 1), StandardCharsets.UTF_8));
        }
        return f;
    }
}
