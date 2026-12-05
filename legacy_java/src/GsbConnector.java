import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;
import java.io.FileInputStream;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.cert.CertificateFactory;
import java.time.Duration;
import java.time.Instant;
import java.util.HexFormat;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Entrega de transferências Parceiro -> Global-Scale Bank (direcção Java -> Python).
 *
 * A mensagem segue em JSON por HTTPS (CA do projecto) e é ASSINADA com HMAC-SHA256 sobre
 * "timestamp\ncorpo", com um segredo partilhado entre os dois bancos (INTERBANK_HMAC_SECRET).
 * O GSB rejeita assinaturas inválidas e mensagens com mais de 5 minutos (anti-replay); repetições
 * legítimas da outbox são idempotentes do lado do GSB (chave = partner_transfer_id).
 */
final class GsbConnector {

    record Delivery(int status, String body) {}

    private final HttpClient http;
    private final String baseUrl;
    private final byte[] secret;

    GsbConnector(String baseUrl, String caFile, String secret) throws Exception {
        KeyStore trust = KeyStore.getInstance(KeyStore.getDefaultType());
        trust.load(null, null);
        try (FileInputStream in = new FileInputStream(caFile)) {
            trust.setCertificateEntry("gsb-ca", CertificateFactory.getInstance("X.509").generateCertificate(in));
        }
        TrustManagerFactory tmf = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
        tmf.init(trust);
        SSLContext ssl = SSLContext.getInstance("TLS");
        ssl.init(null, tmf.getTrustManagers(), null);
        this.http = HttpClient.newBuilder().sslContext(ssl).connectTimeout(Duration.ofSeconds(3)).build();
        this.baseUrl = baseUrl;
        this.secret = secret.getBytes(StandardCharsets.UTF_8);
    }

    boolean configured() {
        return secret.length >= 16;
    }

    Delivery deliver(PartnerLedger.Transfer t) throws Exception {
        String json = "{" + field("partner_transfer_id", t.id) + "," + field("from_account", t.partnerAccount) + ","
                + field("from_holder", t.counterpartyName) + "," + field("to_account", t.gsbAccount) + ","
                + field("amount", t.amount.toPlainString()) + "," + field("currency", t.currency) + ","
                + field("description", t.description) + "," + field("created_at", Instant.ofEpochSecond(t.createdAt).toString()) + "}";
        String ts = String.valueOf(Instant.now().getEpochSecond());
        HttpRequest req = HttpRequest.newBuilder(URI.create(baseUrl + "/api/interbank/inbound"))
                .timeout(Duration.ofSeconds(10))
                .header("Content-Type", "application/json")
                .header("X-Partner-Id", "PRT")
                .header("X-Partner-Timestamp", ts)
                .header("X-Partner-Signature", "sha256=" + hmac(ts + "\n" + json))
                .POST(HttpRequest.BodyPublishers.ofString(json, StandardCharsets.UTF_8)).build();
        HttpResponse<String> r = http.send(req, HttpResponse.BodyHandlers.ofString());
        return new Delivery(r.statusCode(), r.body());
    }

    String hmac(String data) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(secret, "HmacSHA256"));
        return HexFormat.of().formatHex(mac.doFinal(data.getBytes(StandardCharsets.UTF_8)));
    }

    static String jsonField(String body, String name) {
        Matcher m = Pattern.compile("\"" + name + "\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"").matcher(body == null ? "" : body);
        return m.find() ? m.group(1).replace("\\\"", "\"").replace("\\\\", "\\") : "";
    }

    private static String field(String name, String value) {
        StringBuilder sb = new StringBuilder("\"").append(name).append("\":\"");
        for (char c : (value == null ? "" : value).toCharArray()) {
            switch (c) {
                case '"' -> sb.append("\\\"");
                case '\\' -> sb.append("\\\\");
                default -> {
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
                }
            }
        }
        return sb.append('"').toString();
    }
}
