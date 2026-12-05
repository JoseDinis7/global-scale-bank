import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpsConfigurator;
import com.sun.net.httpserver.HttpsServer;

import javax.net.ssl.KeyManagerFactory;
import javax.net.ssl.SSLContext;
import javax.xml.XMLConstants;
import javax.xml.parsers.DocumentBuilderFactory;
import java.io.ByteArrayInputStream;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.math.BigDecimal;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyFactory;
import java.security.KeyStore;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.time.Instant;
import java.util.Base64;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Sistema LEGADO do "Banco Parceiro" (simulado) — Global-Scale Bank.
 *
 * Aplicação Java independente (sem frameworks) que comunica com a plataforma Python por HTTPS + XML.
 *
 * Consulta / validação (v1):
 *   GET  /legacy/health                    estado (público)
 *   POST /legacy/validate-account          valida conta e titular
 *   GET  /legacy/accounts                  contas, saldos e créditos reservados
 *
 * Rede interbancária (v2):
 *   POST /legacy/interbank/quote           cotação: Confirmation of Payee + câmbio do parceiro + comissão + AML
 *   POST /legacy/interbank/try             TCC — reserva o crédito (HELD)
 *   POST /legacy/interbank/confirm         TCC — aplica o crédito (CONFIRMED)
 *   POST /legacy/interbank/cancel          TCC — liberta a reserva (CANCELLED) / tombstone
 *   GET  /legacy/interbank/transfers/{id}  estado de uma transferência
 *   GET  /legacy/interbank/statement       extracto interbancário (reconciliação)
 *   POST /legacy/interbank/send            [ADMIN] um cliente do parceiro envia dinheiro para o GSB (outbox)
 *   POST /legacy/interbank/return          o GSB devolve uma transferência que não conseguiu creditar
 *   GET|POST /legacy/admin/chaos           [ADMIN] falhas simuladas
 *   GET  /legacy/admin/journal             [ADMIN] últimas linhas do journal (event sourcing)
 *
 * Os JWT (RS256) emitidos pelo Nó 1 são validados aqui com a chave pública.
 */
public class PartnerBankServer {

    interface Handler {
        void handle(HttpExchange ex) throws Exception;
    }

    private static final AtomicLong REQUESTS = new AtomicLong();
    private static final Instant STARTED = Instant.now();
    private static final Pattern ACCOUNT_FORMAT = Pattern.compile("^[A-Z]{3}-[A-Z]{2}-\\d{6}$");
    private static final Pattern TRANSFER_ID = Pattern.compile("^[A-Za-z0-9-]{8,64}$");
    private static final Set<String> SERVICE = Set.of("SERVICE", "ADMIN");
    private static final Set<String> ADMIN = Set.of("ADMIN");
    private static final Set<String> ANY = Set.of("SERVICE", "ADMIN", "CLIENT");
    private static final Map<String, Boolean> CHAOS = new ConcurrentHashMap<>(Map.of("failConfirm", false));
    private static final Set<String> DELIVERING = ConcurrentHashMap.newKeySet();
    private static PublicKey jwtKey;
    private static PartnerLedger ledger;
    private static GsbConnector gsb;

    public static void main(String[] args) throws Exception {
        int port = Integer.parseInt(env("PORT", "8446"));
        String certDir = env("CERT_DIR", "/certs");
        char[] pass = env("LEGACY_KEYSTORE_PASSWORD", "changeit").toCharArray();
        jwtKey = loadPublicKey(Path.of(certDir, "jwt_public.pem"));
        ledger = new PartnerLedger(Path.of(env("DATA_DIR", "/data"), "journal.log"),
                Long.parseLong(env("HOLD_TTL_SECONDS", "120")), Long.parseLong(env("QUOTE_TTL_SECONDS", "120")));
        gsb = new GsbConnector(env("GSB_URL", "https://node1-central:8443"), certDir + "/ca.crt",
                env("INTERBANK_HMAC_SECRET", ""));
        var j = ledger.journalInfo();
        log("Journal reconstruído: " + j.get("entries") + " eventos, cadeia SHA-256 "
                + ("true".equals(j.get("intact")) ? "íntegra" : "ADULTERADA — " + j.get("problem")));
        if (!gsb.configured()) log("AVISO: INTERBANK_HMAC_SECRET não definido — envios para o GSB serão recusados");

        KeyStore ks = KeyStore.getInstance("PKCS12");
        try (InputStream in = new FileInputStream(certDir + "/keystore.p12")) {
            ks.load(in, pass);
        }
        KeyManagerFactory kmf = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm());
        kmf.init(ks, pass);
        SSLContext ssl = SSLContext.getInstance("TLS");
        ssl.init(kmf.getKeyManagers(), null, null);

        HttpsServer server = HttpsServer.create(new InetSocketAddress(port), 0);
        server.setHttpsConfigurator(new HttpsConfigurator(ssl));
        route(server, "/legacy/health", PartnerBankServer::health);
        route(server, "/legacy/validate-account", PartnerBankServer::validate);
        route(server, "/legacy/accounts", PartnerBankServer::accounts);
        route(server, "/legacy/interbank/quote", PartnerBankServer::quote);
        route(server, "/legacy/interbank/try", PartnerBankServer::tryCredit);
        route(server, "/legacy/interbank/confirm", PartnerBankServer::confirm);
        route(server, "/legacy/interbank/cancel", PartnerBankServer::cancel);
        route(server, "/legacy/interbank/transfers/", PartnerBankServer::transferStatus);
        route(server, "/legacy/interbank/statement", PartnerBankServer::statement);
        route(server, "/legacy/interbank/send", PartnerBankServer::sendToGsb);
        route(server, "/legacy/interbank/return", PartnerBankServer::returnTransfer);
        route(server, "/legacy/admin/chaos", PartnerBankServer::chaos);
        route(server, "/legacy/admin/journal", PartnerBankServer::journal);
        server.setExecutor(Executors.newFixedThreadPool(16));
        server.start();

        // Tarefas de fundo: expiração das reservas TCC e reentrega da outbox
        ScheduledExecutorService bg = Executors.newScheduledThreadPool(2);
        bg.scheduleWithFixedDelay(() -> {
            try {
                int n = ledger.expireHolds();
                if (n > 0) log("TCC: " + n + " reserva(s) expirada(s) sem confirmação");
            } catch (Exception e) {
                log("expireHolds: " + e);
            }
        }, 5, 5, TimeUnit.SECONDS);
        bg.scheduleWithFixedDelay(() -> {
            for (String id : ledger.pendingDeliveries()) deliver(id);
        }, 10, Long.parseLong(env("OUTBOX_RETRY_SECONDS", "10")), TimeUnit.SECONDS);
        log("Banco Parceiro (legado Java " + Runtime.version() + ") a escutar em https://0.0.0.0:" + port);
    }

    private static void route(HttpsServer server, String path, Handler h) {
        server.createContext(path, ex -> {
            REQUESTS.incrementAndGet();
            try {
                h.handle(ex);
            } catch (PartnerLedger.LedgerException e) {
                send(ex, e.status, "<error><message>" + esc(e.getMessage()) + "</message>"
                        + (e.transfer != null ? transferXml(e.transfer) : "") + "</error>");
            } catch (Exception e) {
                log("Erro em " + path + ": " + e);
                send(ex, 500, error("Erro interno no sistema legado: " + e.getClass().getSimpleName()));
            } finally {
                ex.close();
            }
        });
    }

    // ------------------------------------------------------------------ consulta (v1)
    private static void health(HttpExchange ex) throws IOException {
        var j = ledger.journalInfo();
        String xml = "<health><system>PartnerBank-Legacy</system><status>UP</status>"
                + "<language>Java " + Runtime.version().feature() + "</language>"
                + "<uptimeSeconds>" + (Instant.now().getEpochSecond() - STARTED.getEpochSecond()) + "</uptimeSeconds>"
                + "<requests>" + REQUESTS.get() + "</requests>"
                + "<heldTransfers>" + ledger.held() + "</heldTransfers>"
                + "<outbox>" + ledger.pendingDeliveries().size() + "</outbox>"
                + "<journal><entries>" + j.get("entries") + "</entries><intact>" + j.get("intact") + "</intact>"
                + "<head>" + j.get("head") + "</head></journal>"
                + "<chaos><failConfirm>" + CHAOS.get("failConfirm") + "</failConfirm></chaos></health>";
        send(ex, 200, xml);
    }

    private static void accounts(HttpExchange ex) throws IOException {
        String caller = authenticate(ex, ANY);
        if (caller == null) return;
        StringBuilder sb = new StringBuilder("<accounts bank=\"Banco Parceiro (sistema legado)\">");
        for (Map<String, String> a : ledger.accounts()) sb.append(element("account", a));
        send(ex, 200, sb.append("</accounts>").toString());
        log("GET /legacy/accounts por " + caller);
    }

    private static void validate(HttpExchange ex) throws Exception {
        if (!requirePost(ex)) return;
        String caller = authenticate(ex, ANY);
        if (caller == null) return;
        Map<String, String> in = parse(ex);
        String number = in.getOrDefault("accountNumber", "").trim().toUpperCase();
        String holder = in.getOrDefault("holderName", "").trim();

        String valid, reason, bankName = "Banco Parceiro", currency = "", status = "", nameMatch = "false", check = "";
        if (!ACCOUNT_FORMAT.matcher(number).matches()) {
            valid = "false";
            reason = "Formato inválido (esperado AAA-PP-999999)";
        } else if (number.startsWith("GSB-")) {
            valid = "false";
            bankName = "Global-Scale Bank";
            reason = "Conta pertence ao Global-Scale Bank, não ao banco parceiro";
        } else {
            PartnerLedger.Account acc = ledger.account(number);
            if (acc == null) {
                valid = "false";
                reason = "Conta desconhecida no banco parceiro";
            } else {
                currency = acc.currency;
                status = acc.status;
                check = holder.isEmpty() ? "" : PartnerLedger.nameCheck(holder, acc.holder);
                nameMatch = String.valueOf("MATCH".equals(check));
                valid = String.valueOf("ACTIVE".equals(acc.status));
                reason = "ACTIVE".equals(acc.status) ? "Conta válida e activa" : "Conta bloqueada no banco parceiro";
            }
        }
        String xml = "<validationResponse>"
                + "<accountNumber>" + esc(number) + "</accountNumber>"
                + "<valid>" + valid + "</valid>"
                + "<holderNameMatch>" + nameMatch + "</holderNameMatch>"
                + "<nameCheck>" + check + "</nameCheck>"
                + "<bank>" + esc(bankName) + "</bank>"
                + "<currency>" + currency + "</currency>"
                + "<status>" + status + "</status>"
                + "<reason>" + esc(reason) + "</reason>"
                + "<validatedBy>legacy-java</validatedBy>"
                + "<timestamp>" + Instant.now() + "</timestamp>"
                + "</validationResponse>";
        send(ex, 200, xml);
        log("POST /legacy/validate-account " + number + " -> valid=" + valid + " (pedido de " + caller + ")");
    }

    // ------------------------------------------------------------------ interbancário: GSB -> Parceiro (TCC)
    private static void quote(HttpExchange ex) throws Exception {
        if (!requirePost(ex)) return;
        String caller = authenticate(ex, SERVICE);
        if (caller == null) return;
        Map<String, String> in = parse(ex);
        BigDecimal amount = amount(in.get("amount"));
        Map<String, String> q = ledger.quote(in.getOrDefault("toAccount", "").trim().toUpperCase(),
                in.getOrDefault("beneficiaryName", ""), in.getOrDefault("fromAccount", ""), amount,
                in.getOrDefault("currency", "").trim().toUpperCase());
        send(ex, 200, element("quote", q));
        log("QUOTE " + q.get("toAccount") + " " + amount + " " + in.get("currency") + " -> valid=" + q.get("valid")
                + " nameCheck=" + q.get("nameCheck"));
    }

    private static void tryCredit(HttpExchange ex) throws Exception {
        if (!requirePost(ex)) return;
        if (authenticate(ex, SERVICE) == null) return;
        Map<String, String> in = parse(ex);
        String id = transferId(in.get("transferId"));
        PartnerLedger.Transfer t = ledger.tryCredit(id, in.getOrDefault("quoteId", ""),
                in.getOrDefault("toAccount", "").trim().toUpperCase(), amount(in.get("amount")),
                in.getOrDefault("currency", "").trim().toUpperCase(), in.getOrDefault("fromAccount", ""),
                in.getOrDefault("orderingName", ""));
        String vote = "HELD".equals(t.state) || "CONFIRMED".equals(t.state) ? "READY" : "REJECTED";
        send(ex, 200, "<tryResponse><vote>" + vote + "</vote>" + transferXml(t) + "</tryResponse>");
        log("TCC TRY " + id + " -> " + vote + " (" + t.state + ")");
    }

    private static void confirm(HttpExchange ex) throws Exception {
        if (!requirePost(ex)) return;
        if (authenticate(ex, SERVICE) == null) return;
        String id = transferId(parse(ex).get("transferId"));
        PartnerLedger.Transfer t = ledger.confirm(id, CHAOS.get("failConfirm"));
        send(ex, 200, "<confirmResponse>" + transferXml(t) + "</confirmResponse>");
        log("TCC CONFIRM " + id + " -> " + t.state);
    }

    private static void cancel(HttpExchange ex) throws Exception {
        if (!requirePost(ex)) return;
        if (authenticate(ex, SERVICE) == null) return;
        Map<String, String> in = parse(ex);
        String id = transferId(in.get("transferId"));
        PartnerLedger.Transfer t = ledger.cancel(id, in.getOrDefault("reason", "sem motivo"));
        send(ex, 200, "<cancelResponse>" + transferXml(t) + "</cancelResponse>");
        log("TCC CANCEL " + id + " -> " + t.state);
    }

    private static void transferStatus(HttpExchange ex) throws Exception {
        if (authenticate(ex, SERVICE) == null) return;
        String id = transferId(ex.getRequestURI().getPath().substring("/legacy/interbank/transfers/".length()));
        PartnerLedger.Transfer t = ledger.get(id);
        if (t == null) {
            send(ex, 404, error("Transferência desconhecida no banco parceiro"));
            return;
        }
        send(ex, 200, transferXml(t));
    }

    private static void statement(HttpExchange ex) throws Exception {
        String caller = authenticate(ex, SERVICE);
        if (caller == null) return;
        var j = ledger.journalInfo();
        StringBuilder sb = new StringBuilder("<statement bank=\"Banco Parceiro\" generatedAt=\"" + Instant.now() + "\">");
        sb.append("<journal><entries>").append(j.get("entries")).append("</entries><head>").append(j.get("head"))
          .append("</head><intact>").append(j.get("intact")).append("</intact></journal><transfers>");
        for (PartnerLedger.Transfer t : ledger.transfers()) sb.append(transferXml(t));
        send(ex, 200, sb.append("</transfers></statement>").toString());
        log("GET /legacy/interbank/statement por " + caller);
    }

    // ------------------------------------------------------------------ interbancário: Parceiro -> GSB (outbox)
    private static void sendToGsb(HttpExchange ex) throws Exception {
        if (!requirePost(ex)) return;
        String caller = authenticate(ex, ADMIN);
        if (caller == null) return;
        Map<String, String> in = parse(ex);
        PartnerLedger.Transfer t = ledger.send(in.getOrDefault("fromAccount", "").trim().toUpperCase(),
                in.getOrDefault("toAccount", "").trim().toUpperCase(), amount(in.get("amount")),
                in.getOrDefault("description", "").trim());
        log("SEND " + t.id + " " + t.partnerAccount + " -> " + t.gsbAccount + " " + t.amount + " " + t.currency
                + " (debitado; na outbox) por " + caller);
        deliver(t.id);                       // primeira tentativa imediata
        send(ex, 200, "<sendResponse>" + transferXml(ledger.get(t.id)) + "</sendResponse>");
    }

    /** Entrega uma transferência da outbox ao GSB (nunca em paralelo para o mesmo id). */
    private static void deliver(String id) {
        if (!DELIVERING.add(id)) return;
        try {
            PartnerLedger.Transfer t = ledger.get(id);
            if (t == null || !"PENDING_DELIVERY".equals(t.state)) return;
            if (!gsb.configured()) {
                ledger.markAttempt(id, "INTERBANK_HMAC_SECRET não configurado");
                return;
            }
            GsbConnector.Delivery d = gsb.deliver(t);
            String detail = GsbConnector.jsonField(d.body(), "detail");
            if (d.status() >= 200 && d.status() < 300) {
                ledger.markDelivered(id, GsbConnector.jsonField(d.body(), "gsb_reference"),
                        GsbConnector.jsonField(d.body(), "status"));
                log("OUTBOX " + id + " entregue ao GSB (HTTP " + d.status() + ")");
            } else if (d.status() == 422 || d.status() == 404) {
                ledger.markRejected(id, detail.isEmpty() ? "HTTP " + d.status() : detail);
                log("OUTBOX " + id + " recusada pelo GSB: " + detail + " -> reembolsada");
            } else {
                ledger.markAttempt(id, "HTTP " + d.status() + (detail.isEmpty() ? "" : " " + detail));
                log("OUTBOX " + id + " falhou (HTTP " + d.status() + "); nova tentativa mais tarde");
            }
        } catch (Exception e) {
            ledger.markAttempt(id, e.getClass().getSimpleName() + (e.getMessage() == null ? "" : ": " + e.getMessage()));
            log("OUTBOX " + id + " GSB inacessível (" + e.getClass().getSimpleName() + "); nova tentativa mais tarde");
        } finally {
            DELIVERING.remove(id);
        }
    }

    private static void returnTransfer(HttpExchange ex) throws Exception {
        if (!requirePost(ex)) return;
        if (authenticate(ex, SERVICE) == null) return;
        Map<String, String> in = parse(ex);
        PartnerLedger.Transfer t = ledger.returnTransfer(transferId(in.get("transferId")),
                in.getOrDefault("reason", "sem motivo"));
        send(ex, 200, "<returnResponse>" + transferXml(t) + "</returnResponse>");
        log("RETURN " + t.id + " -> " + t.state);
    }

    // ------------------------------------------------------------------ administração
    private static void chaos(HttpExchange ex) throws Exception {
        String caller = authenticate(ex, ADMIN);
        if (caller == null) return;
        if ("POST".equals(ex.getRequestMethod())) {
            CHAOS.put("failConfirm", "true".equalsIgnoreCase(parse(ex).getOrDefault("failConfirm", "false").trim()));
            log("CHAOS failConfirm=" + CHAOS.get("failConfirm") + " por " + caller);
        }
        send(ex, 200, "<chaos><failConfirm>" + CHAOS.get("failConfirm") + "</failConfirm></chaos>");
    }

    private static void journal(HttpExchange ex) throws Exception {
        if (authenticate(ex, ADMIN) == null) return;
        var j = ledger.journalInfo();
        List<String> tail = ledger.journalTail(30);
        StringBuilder sb = new StringBuilder("<journal>");
        for (var e : j.entrySet()) sb.append('<').append(e.getKey()).append('>').append(esc(e.getValue())).append("</").append(e.getKey()).append('>');
        sb.append("<tail>");
        for (String line : tail) sb.append("<line>").append(esc(line)).append("</line>");
        send(ex, 200, sb.append("</tail></journal>").toString());
    }

    // ------------------------------------------------------------------ JWT RS256
    /** Valida o JWT (RS256) do Nó 1 e o perfil. Devolve "ROLE:sub" ou null (resposta já enviada). */
    private static String authenticate(HttpExchange ex, Set<String> roles) throws IOException {
        String auth = ex.getRequestHeaders().getFirst("Authorization");
        if (auth == null || !auth.startsWith("Bearer ")) {
            send(ex, 401, error("JWT em falta"));
            return null;
        }
        String role;
        String sub;
        try {
            String[] parts = auth.substring(7).split("\\.");
            if (parts.length != 3) throw new IllegalArgumentException("formato");
            String header = new String(Base64.getUrlDecoder().decode(parts[0]), StandardCharsets.UTF_8);
            if (!header.contains("\"RS256\"")) throw new IllegalArgumentException("algoritmo não permitido");
            Signature sig = Signature.getInstance("SHA256withRSA");
            sig.initVerify(jwtKey);
            sig.update((parts[0] + "." + parts[1]).getBytes(StandardCharsets.US_ASCII));
            if (!sig.verify(Base64.getUrlDecoder().decode(parts[2]))) throw new IllegalArgumentException("assinatura");
            String payload = new String(Base64.getUrlDecoder().decode(parts[1]), StandardCharsets.UTF_8);
            long exp = Long.parseLong(claim(payload, "exp", "\\d+"));
            if (exp < Instant.now().getEpochSecond()) throw new IllegalArgumentException("token expirado");
            if (!payload.contains("\"iss\":\"gsb-node1-central\"")) throw new IllegalArgumentException("emissor");
            role = claim(payload, "role", "\"[A-Z]+\"").replace("\"", "");
            sub = claim(payload, "sub", "\"[^\"]+\"").replace("\"", "");
        } catch (Exception e) {
            send(ex, 401, error("JWT inválido: " + e.getMessage()));
            return null;
        }
        if (!roles.contains(role)) {
            send(ex, 403, error("Perfil " + role + " sem permissão para esta operação"));
            return null;
        }
        return role + ":" + sub;
    }

    private static String claim(String json, String name, String valueRegex) {
        Matcher m = Pattern.compile("\"" + name + "\"\\s*:\\s*(" + valueRegex + ")").matcher(json);
        if (!m.find()) throw new IllegalArgumentException("claim " + name + " em falta");
        return m.group(1);
    }

    private static PublicKey loadPublicKey(Path pem) throws Exception {
        String b64 = Files.readString(pem).replaceAll("-----[A-Z ]+-----", "").replaceAll("\\s", "");
        return KeyFactory.getInstance("RSA").generatePublic(new X509EncodedKeySpec(Base64.getDecoder().decode(b64)));
    }

    // ------------------------------------------------------------------ util
    private static boolean requirePost(HttpExchange ex) throws IOException {
        if ("POST".equals(ex.getRequestMethod())) return true;
        send(ex, 405, error("Método não permitido"));
        return false;
    }

    /** Lê o corpo XML (protegido contra XXE) e devolve o texto de cada elemento folha. */
    private static Map<String, String> parse(HttpExchange ex) {
        try {
            DocumentBuilderFactory f = DocumentBuilderFactory.newInstance();
            f.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
            f.setFeature(XMLConstants.FEATURE_SECURE_PROCESSING, true);
            f.setExpandEntityReferences(false);
            byte[] body = ex.getRequestBody().readAllBytes();
            var doc = f.newDocumentBuilder().parse(new ByteArrayInputStream(body));
            Map<String, String> out = new HashMap<>();
            var nodes = doc.getDocumentElement().getElementsByTagName("*");
            for (int i = 0; i < nodes.getLength(); i++) {
                var n = nodes.item(i);
                if (n.getChildNodes().getLength() <= 1) out.putIfAbsent(n.getNodeName(), n.getTextContent());
            }
            return out;
        } catch (Exception e) {
            throw new PartnerLedger.LedgerException(400, "XML inválido: " + e.getMessage(), null);
        }
    }

    private static BigDecimal amount(String raw) {
        try {
            BigDecimal v = new BigDecimal(raw == null ? "" : raw.trim());
            if (v.signum() <= 0 || v.scale() > 2) throw new NumberFormatException();
            return v.setScale(2);
        } catch (NumberFormatException e) {
            throw new PartnerLedger.LedgerException(422, "Montante inválido (positivo, até 2 casas decimais)", null);
        }
    }

    private static String transferId(String raw) {
        String id = raw == null ? "" : raw.trim();
        if (!TRANSFER_ID.matcher(id).matches()) throw new PartnerLedger.LedgerException(422, "transferId inválido", null);
        return id;
    }

    private static String transferXml(PartnerLedger.Transfer t) {
        return element("transfer", t.toMap());
    }

    private static String element(String name, Map<String, String> fields) {
        StringBuilder sb = new StringBuilder("<").append(name).append('>');
        for (var e : fields.entrySet()) {
            sb.append('<').append(e.getKey()).append('>').append(esc(e.getValue())).append("</").append(e.getKey()).append('>');
        }
        return sb.append("</").append(name).append('>').toString();
    }

    private static String error(String msg) {
        return "<error><message>" + esc(msg) + "</message></error>";
    }

    private static String esc(String s) {
        return s == null ? "" : s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\"", "&quot;");
    }

    private static void send(HttpExchange ex, int status, String xml) throws IOException {
        byte[] data = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>" + xml).getBytes(StandardCharsets.UTF_8);
        ex.getResponseHeaders().set("Content-Type", "application/xml; charset=utf-8");
        ex.getResponseHeaders().set("X-GSB-Node", "legacy-java");
        ex.sendResponseHeaders(status, data.length);
        try (OutputStream os = ex.getResponseBody()) {
            os.write(data);
        }
    }

    private static String env(String k, String d) {
        String v = System.getenv(k);
        return v == null || v.isBlank() ? d : v;
    }

    private static void log(String msg) {
        System.out.println("[" + Instant.now() + "] [legacy-java] " + msg);
    }
}
