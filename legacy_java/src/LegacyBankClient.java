import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;
import java.io.FileInputStream;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.security.KeyStore;
import java.security.cert.CertificateFactory;
import java.time.Duration;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Direcção Java -> Python da interoperabilidade.
 *
 * O sistema legado autentica-se na API REST do Nó 1 (FastAPI/Python) e
 * consulta dados em JSON, sobre HTTPS verificado com a CA do projecto.
 *
 * Uso (dentro do contentor legacy-java):
 *   java -cp /app/classes LegacyBankClient https://node1-central:8443 ana.silva@gsb.local Cliente@2026
 */
public class LegacyBankClient {
    public static void main(String[] args) throws Exception {
        String base = args.length > 0 ? args[0] : "https://node1-central:8443";
        String email = args.length > 1 ? args[1] : "ana.silva@gsb.local";
        String password = args.length > 2 ? args[2] : "Cliente@2026";
        String caFile = System.getenv().getOrDefault("CERT_DIR", "/certs") + "/ca.crt";

        KeyStore trust = KeyStore.getInstance(KeyStore.getDefaultType());
        trust.load(null, null);
        try (FileInputStream in = new FileInputStream(caFile)) {
            trust.setCertificateEntry("gsb-ca", CertificateFactory.getInstance("X.509").generateCertificate(in));
        }
        TrustManagerFactory tmf = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
        tmf.init(trust);
        SSLContext ssl = SSLContext.getInstance("TLS");
        ssl.init(null, tmf.getTrustManagers(), null);
        HttpClient http = HttpClient.newBuilder().sslContext(ssl).connectTimeout(Duration.ofSeconds(5)).build();

        String loginJson = "{\"email\":\"" + email + "\",\"password\":\"" + password + "\"}";
        HttpResponse<String> login = http.send(HttpRequest.newBuilder(URI.create(base + "/api/auth/login"))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(loginJson)).build(), HttpResponse.BodyHandlers.ofString());
        System.out.println("[Java -> Python] POST /api/auth/login -> HTTP " + login.statusCode());
        if (login.statusCode() != 200) {
            System.out.println(login.body());
            System.exit(1);
        }
        Matcher m = Pattern.compile("\"access_token\"\\s*:\\s*\"([^\"]+)\"").matcher(login.body());
        if (!m.find()) throw new IllegalStateException("Resposta sem access_token");
        String token = m.group(1);
        System.out.println("[Java -> Python] JWT recebido (" + token.length() + " caracteres)");

        HttpResponse<String> accounts = http.send(HttpRequest.newBuilder(URI.create(base + "/api/client/accounts"))
                .header("Authorization", "Bearer " + token).GET().build(), HttpResponse.BodyHandlers.ofString());
        System.out.println("[Java -> Python] GET /api/client/accounts -> HTTP " + accounts.statusCode());
        System.out.println("Resposta JSON: " + accounts.body());
        System.exit(accounts.statusCode() == 200 ? 0 : 1);
    }
}
