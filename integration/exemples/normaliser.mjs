// Client minimal OptiDoc — Node.js 18+, sans dépendance (fetch, FormData, Blob natifs).
//   node normaliser.mjs piece.png archivage
// Variables : OPTIDOC_URL (défaut http://localhost:8127), OPTIDOC_API_KEY.
// Code retour : 0 PROCESSED, 10 REVIEW_REQUIRED, 1 erreur.
import { createHash, randomUUID } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { basename, extname } from "node:path";

const URL_BASE = process.env.OPTIDOC_URL ?? "http://localhost:8127";
const CLE = process.env.OPTIDOC_API_KEY;
const sha256 = (octets) => createHash("sha256").update(octets).digest("hex");

export class ErreurOptiDoc extends Error {
  constructor(probleme) {
    super(`${probleme.code}: ${probleme.detail}`);
    Object.assign(this, { code: probleme.code, requeteId: probleme.requete_id });
  }
}

export async function normaliser(chemin, profil = "kyc", { requeteId = randomUUID(), tentatives = 5 } = {}) {
  const octets = await readFile(chemin);
  const entetes = { "X-Request-ID": requeteId, ...(CLE ? { "X-API-Key": CLE } : {}) };
  for (let essai = 0; essai < tentatives; essai++) {
    const formulaire = new FormData();
    formulaire.append("fichier", new Blob([octets]), basename(chemin));
    const reponse = await fetch(`${URL_BASE}/v1/normaliser?profil=${profil}`, {
      method: "POST", headers: entetes, body: formulaire, signal: AbortSignal.timeout(330_000),
    });
    if (reponse.status === 503 && reponse.headers.has("retry-after")) {
      await new Promise((r) => setTimeout(r, Number(reponse.headers.get("retry-after")) * 1000));
      continue;
    }
    if (!reponse.ok) throw new ErreurOptiDoc(await reponse.json()); // problem+json
    const pdf = Buffer.from(await reponse.arrayBuffer());
    const rapport = JSON.parse(reponse.headers.get("x-optidoc-rapport"));
    // Chaîne de preuve : ce que le serveur dit avoir reçu et livré
    if (rapport.empreintes.entree_sha256 !== sha256(octets) || rapport.empreintes.sortie_sha256 !== sha256(pdf)) {
      throw new Error("empreintes incohérentes : réponse altérée en transit ?");
    }
    if (reponse.headers.get("x-request-id") !== requeteId) {
      console.warn(`identifiant de requête remplacé par le serveur (format invalide ?) : ${rapport.requete_id}`);
    }
    return { pdf, rapport };
  }
  throw new ErreurOptiDoc({ code: "CAPACITE_ATTEINTE", detail: "toujours saturé" });
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const [chemin, profil = "kyc"] = process.argv.slice(2);
  try {
    const { pdf, rapport } = await normaliser(chemin, profil);
    const sortie = chemin.slice(0, -extname(chemin).length) + "_optidoc.pdf";
    await writeFile(sortie, pdf);
    console.log(`${sortie} : ${rapport.taille_avant} → ${rapport.taille_apres} octets, décision ${rapport.decision}`);
    for (const motif of rapport.motifs) console.log(`  revue : ${motif.code} — ${motif.libelle}`);
    process.exit(rapport.decision === "PROCESSED" ? 0 : 10);
  } catch (erreur) {
    console.error(`refusé [${erreur.code ?? "?"}] requête ${erreur.requeteId ?? "?"} : ${erreur.message}`);
    process.exit(1);
  }
}
