// Client minimal OptiDoc — Java 11+, sans dépendance (java.net.http).
// Exécution directe du source (Java 11+) :
//   java Normaliser.java piece.pdf archivage
// Variables : OPTIDOC_URL (défaut http://localhost:8127), OPTIDOC_API_KEY.
// Code retour : 0 PROCESSED, 10 REVIEW_REQUIRED, 1 erreur.
// Le rapport est un JSON dans l'en-tête X-OptiDoc-Rapport : en production,
// le désérialiser avec votre bibliothèque JSON (Jackson, Gson) selon le
// schéma RapportV1 de integration/openapi.json.

import java.io.ByteArrayOutputStream;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.UUID;

public class Normaliser {
    public static void main(String[] args) throws Exception {
        Path fichier = Path.of(args[0]);
        String profil = args.length > 1 ? args[1] : "kyc";
        String url = System.getenv().getOrDefault("OPTIDOC_URL", "http://localhost:8127");
        String cle = System.getenv("OPTIDOC_API_KEY");

        String frontiere = "optidoc-" + UUID.randomUUID();
        ByteArrayOutputStream corps = new ByteArrayOutputStream();
        String nom = fichier.getFileName().toString().replace("\"", "");
        corps.write(("--" + frontiere + "\r\nContent-Disposition: form-data; name=\"fichier\"; filename=\""
                + nom + "\"\r\nContent-Type: application/octet-stream\r\n\r\n").getBytes(StandardCharsets.UTF_8));
        corps.write(Files.readAllBytes(fichier));
        corps.write(("\r\n--" + frontiere + "--\r\n").getBytes(StandardCharsets.UTF_8));

        HttpRequest.Builder requete = HttpRequest.newBuilder(URI.create(url + "/v1/normaliser?profil=" + profil))
                .timeout(Duration.ofSeconds(330))
                .header("Content-Type", "multipart/form-data; boundary=" + frontiere)
                .header("X-Request-ID", UUID.randomUUID().toString())
                .POST(HttpRequest.BodyPublishers.ofByteArray(corps.toByteArray()));
        if (cle != null && !cle.isEmpty()) requete.header("X-API-Key", cle);

        HttpResponse<byte[]> reponse = HttpClient.newHttpClient()
                .send(requete.build(), HttpResponse.BodyHandlers.ofByteArray());

        if (reponse.statusCode() != 200) {
            // problem+json (RFC 9457) : brancher sur le champ "code"
            System.err.println(new String(reponse.body(), StandardCharsets.UTF_8));
            System.exit(1);
        }
        String nomSortie = nom.replaceFirst("\\.[^.]+$", "") + "_optidoc.pdf";
        Files.write(fichier.resolveSibling(nomSortie), reponse.body());
        String rapport = reponse.headers().firstValue("X-OptiDoc-Rapport").orElseThrow();
        System.out.println(rapport);
        System.exit(rapport.contains("\"decision\": \"REVIEW_REQUIRED\"") ? 10 : 0);
    }
}
