# API Reference

Base URL locale :

```text
http://localhost:8080
```

## Authentification (optionnelle)

Si `VIDEO_API_KEYS` est defini (liste de cles separees par des virgules), tous
les endpoints `/v1/*` exigent l'en-tete `X-API-Key`. Sans cette variable,
l'API reste ouverte (comportement historique). `/healthz` reste toujours
ouvert pour les probes.

## `GET /healthz`

Verifie l'API ET ses dependances (ping Postgres + Redis).

```bash
curl http://localhost:8080/healthz
```

Reponse :

```json
{"status":"ok","checks":{"database":"ok","redis":"ok"}}
```

HTTP `503` avec `"status":"degraded"` si une dependance ne repond pas.

## `GET /v1/capabilities`

Expose l'etat effectif du deploiement, derive de l'environnement du serveur.
Un client (le Studio en particulier) devrait construire son formulaire de
creation a partir de cette reponse au lieu de coder en dur ce que le serveur
supporte peut-etre. Aucun secret n'est expose : les noms de fournisseurs
sortent, jamais les cles.

```bash
curl http://localhost:8080/v1/capabilities -H 'X-API-Key: <cle>'
```

Reponse (extrait) :

```json
{
  "engine": "moss",
  "engine_by_profile": {"draft": "kokoro", "standard": "moss", "high": "moss", "final": "moss"},
  "languages": [{"code": "en", "name": "English"}, {"code": "fr", "name": "French"}],
  "languages_by_profile": {"draft": ["en", "fr"], "standard": ["zh", "yue", "en", "..."]},
  "voice_selection_by_profile": {"draft": true, "standard": true, "high": true, "final": true},
  "render_engines": ["manim", "remotion"],
  "features": {
    "research": {"available": true, "provider": "tavily"},
    "stock_assets": {"available": false, "provider": null},
    "visual_review": {"available": false, "provider": null}
  },
  "limits": {
    "prompt_max_chars": 4000,
    "theme_max_chars": 80,
    "max_batch_languages": 8,
    "target_duration_seconds": {"min": 20, "max": 900, "default": 240},
    "research_max_sources": {"min": 3, "max": 20, "default": 10},
    "visuals_max_assets": {"min": 0, "max": 12, "default": 4}
  },
  "defaults": {
    "production_mode": "technical",
    "caption_mode": "off",
    "quality_profile": "standard",
    "render_engine": "remotion"
  }
}
```

- `languages` : toutes les langues que l'API accepte ; `languages_by_profile`
  restreint cette liste a ce que le moteur TTS effectif de chaque profil sait
  reellement parler (`chatterbox` = EN seul, `kokoro` = EN + FR, `qwen3` =
  zh, en, de, fr, ru, pt, es, it, `moss`/`openai` = tout le catalogue ; une
  `VIDEO_API_VOICE_COMMAND` personnalisee = tout le catalogue, voir
  `operations.md`).
- `voice_selection_by_profile` : `false` quand `GET /v1/voices` ne renverra
  aucune voix selectionnable pour ce profil (`chatterbox`, ou banque de voix
  vide pour `qwen3`/`moss`).
- `features.research` / `features.stock_assets` : disponibles seulement si un
  fournisseur est configure (`VIDEO_API_RESEARCH_PROVIDER`,
  `VIDEO_API_ASSET_PROVIDER`). Demander `research.required=true` sans
  fournisseur fait echouer le job — un client devrait griser l'option.
- `features.visual_review` : `true` si un modele vision est configure
  (`VIDEO_API_VISION_MODEL`) ; sans lui, le profil `high` est equivalent a
  `standard`.
- `limits` : bornes du contrat `POST /v1/videos` (elles ne peuvent pas deriver,
  ce sont les memes constantes cote serveur) ; `defaults` : valeurs choisies
  par le serveur quand la requete omet le champ.

## `GET /v1/voices`

Liste les voix de narration selectionnables pour le(s) moteur(s) TTS deployes.
Le client devrait piocher ici avant de renseigner le champ `voice` de
`POST /v1/videos`.

```bash
curl http://localhost:8080/v1/voices -H 'X-API-Key: <cle>'
```

Reponse :

```json
{
  "engine": "moss",
  "engine_by_profile": {"draft": "kokoro", "standard": "moss", "high": "moss", "final": "moss"},
  "voices": [
    {"id": "sarah", "label": "Sarah — femme (FR)", "engine": "moss",
     "languages": null, "description": "Voix clonee depuis la banque de voix.",
     "is_default": false},
    {"id": "af_bella", "label": "Bella — femme (EN)", "engine": "kokoro",
     "languages": ["en"], "description": "...", "is_default": true}
  ]
}
```

- `engine` : famille de moteur effective sous le profil `standard`
  (`qwen3` — moteur `qwen3-remote`, defaut —, `kokoro`, `openai`, `moss` —
  cette famille couvre `moss` local et `moss-remote` —, ou `chatterbox`).
- `engine_by_profile` : la famille reellement utilisee par profil de qualite —
  le profil `draft` force Kokoro, donc les voix selectionnables en draft ne
  sont pas celles du moteur principal.
- `voices[].languages` : `null` signifie que la voix couvre toutes les langues
  acceptees par l'API (clonage MOSS, voix OpenAI multilingues) ; sinon la liste
  des codes couverts.
- `voices[].is_default` : voix utilisee quand la requete n'en precise aucune.
- Provenance des voix : `kokoro` = catalogue statique cure (EN + FR) ;
  `openai` = voix classiques de `/audio/speech`, surchargable via
  `VIDEO_API_OPENAI_TTS_VOICES` ; `qwen3` et `moss` = un WAV de reference par
  voix dans la banque de voix serveur (`VIDEO_API_VOICE_BANK_DIR`, voir
  `apps/video-api/voice-bank/README.md`). Pour `qwen3`, `is_default` marque les
  narratrices `narrator-<langue>` (une par langue). `chatterbox` n'expose
  aucune voix.

## `POST /v1/videos`

Cree un job de generation video.

### Requete minimale

```bash
curl -X POST http://localhost:8080/v1/videos \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Make a short video explaining derivatives intuitively","theme":"math"}'
```

Exemple multilingue :

```bash
curl -X POST http://localhost:8080/v1/videos \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explique les appels systeme Linux","theme":"cs","language":"fr"}'
```

### Corps JSON

```json
{
  "prompt": "Explique intuitivement ce qu est un appel systeme Linux",
  "theme": "linux-fondamentaux",
  "language": "it",
  "target_duration_seconds": 240,
  "quality_profile": "standard",
  "render_engine": "remotion",
  "production_mode": "cinematic",
  "research": {"enabled": true, "required": true, "max_sources": 10},
  "visuals": {"strategy": "hybrid", "allow_stock": true, "max_assets": 4},
  "captions": "full",
  "callback_url": null
}
```

Champs :

- `prompt` obligatoire, entre 10 et 4000 caracteres. Il peut etre ecrit dans
  n'importe quelle langue. Ce n'est pas lui qui choisit la langue finale de la
  video ; c'est le champ `language`.
- `theme` optionnel, aide a classer le job et a nommer les artefacts. Exemples :
  `math`, `cs`, `linux-fondamentaux`, `physics`.
- `language` optionnel, defaut `en`. C'est la langue de sortie : narration TTS,
  texte visible, labels et beats. Codes supportes par MOSS-TTS v1.5 :
  `zh`, `yue`, `en`, `ar`, `cs`, `da`, `de`, `nl`, `es`, `fr`, `fi`, `el`,
  `he`, `hi`, `hu`, `it`, `ja`, `ko`, `mk`, `ms`, `fa`, `pl`, `pt`, `ro`,
  `ru`, `sw`, `sv`, `tl`, `th`, `tr`, `vi`. Pour les langues europeennes, cela
  couvre notamment anglais, francais, espagnol, italien, portugais, allemand,
  neerlandais, roumain, polonais, tcheque, danois, suedois, finnois, grec,
  hongrois, macedonien, russe et turc. La narration
  et les textes visibles sont generes dans cette langue, meme si le prompt est dans
  une autre langue. Les tags regionaux comme `fr-FR` ou `it-IT` sont normalises en
  `fr` et `it`. Le moteur vocal effectif du profil doit parler la langue :
  sinon `422` des la creation, avec un message qui nomme un moteur qui la parle
  (Qwen3, le defaut, ne parle pas l'arabe : `moss-remote`). La liste par profil
  est dans `GET /v1/capabilities` (`languages_by_profile`).
- `languages` optionnel, liste de codes (max 8), ex. `["fr", "en", "es"]`. Quand
  elle contient plus d'une langue, l'API cree un **batch** : une video par langue,
  **contenu et script identiques**, seules la narration et les textes a l'ecran
  sont traduits. La premiere langue est la primaire (elle genere le blueprint
  maitre) ; les autres traduisent ce maitre une fois la primaire terminee. Voir
  la section *Videos multilingues (batch)* ci-dessous. Si absent, `language`
  pilote une seule video (comportement inchange).
- `target_duration_seconds` optionnel, entre 20 et 900 secondes. C'est une cible
  pedagogique pour le LLM, pas une duree garantie a l'image pres : le pipeline
  ecrit assez de narration pour s'approcher de cette duree, puis la duree reelle
  vient des WAV generes et de `audio/en/durations.json`. S'il est absent, l'API
  vise 240 secondes et rejette les rendus anormalement courts.
- `quality_profile` optionnel, defaut `standard` :
  `draft` = iteration rapide, force Kokoro, rendu demi-resolution, pas de revue
  visuelle. A utiliser surtout pour EN/FR ; pour italien, espagnol, roumain, etc.,
  prefere `standard` avec `VIDEO_API_VOICE_ENGINE=moss`.
  `standard` = profil de production avec les reglages voix/rendu configures.
  `high` = `standard` + revue visuelle forcee si `VIDEO_API_VISION_MODEL` est defini
  + controle de gel fatal.
  `final` = ancien nom, alias de `standard`.
- `render_engine` optionnel : `manim` ou `remotion`. Sans valeur, le mode
  `technical` conserve le moteur configure sur le serveur (Remotion par
  defaut) ; `editorial` et
  `cinematic` choisissent Remotion. `cinematic` refuse explicitement Manim.
  Le statut renvoie toujours le moteur effectivement utilise (resolu a la creation) ; `null` seulement pour un job cree avant ce champ.
- `production_mode` optionnel : `technical` (compatibilite historique),
  `editorial` ou `cinematic`. Les deux modes avances activent par defaut la
  recherche et le gate anti-diaporama. Le mode cinematique rend Remotion en
  60 fps.
- `research` controle l'etape de recherche : `enabled`, `required` et
  `max_sources` (3 a 20). Les credentials et endpoints restent exclusivement
  cote serveur. En mode avance, `enabled` et `required` valent `true` par defaut.
- `visuals.strategy` vaut `diagrams`, `hybrid` ou `motion_first` ;
  `allow_stock` autorise les requetes de medias et `max_assets` (0 a 12) borne
  leur nombre. Une acquisition impossible produit un fallback diagrammatique.
- `captions` vaut `off`, `keywords` ou `full` (defaut `off` dans tous les modes). Les
  sous-titres sont une piste continue homogene affichant le vrai texte parle
  (casse, ponctuation, accents, chiffres reels) regroupe en cues lisibles ; `full`
  et `keywords` la rendent en continu, `off` la masque. Quand l'alignement tourne,
  le job exporte aussi un sidecar `.srt` + `.vtt` (voir `report.subtitles`).
- `voice` optionnel : id d'une voix de `GET /v1/voices`, pour le moteur qui
  tournera reellement sous le `quality_profile` demande (`draft` force Kokoro).
  Omis = voix par defaut du moteur (pour Qwen3 : `narrator-<langue>` de la
  banque, donc une narratrice native par video d'un batch ; pour MOSS : timbre
  libre non deterministe, echantillonne au premier segment puis clone sur le
  reste de la video). Dans un batch multilingue, une voix explicite narre toutes
  les videos : elle doit couvrir toutes les langues demandees. Voix inconnue ou incompatible = `422` avec le
  detail. Si le WAV de reference d'une voix MOSS disparait entre la creation et
  l'execution, le job echoue clairement (pas de fallback de voix silencieux).
- `document_id` optionnel : id d'un PDF envoye par `POST /v1/documents` (voir
  *Documents sources* ci-dessous). La video explique ce document : ses sections
  deviennent les sources citees (`doc_01`, `doc_02`...) et ses figures peuvent
  apparaitre a l'ecran via `FigureScene`. Sans `render_engine`, le moteur devient
  Remotion (les figures n'existent que la) ; la recherche web reste desactivee
  sauf `research.enabled=true` explicite. Id inconnu = `422`.
- `callback_url` : si fourni, l'API POSTe un webhook JSON a la fin du job
  (completed / failed_* / cancelled), avec 3 tentatives et signature HMAC-SHA256
  dans `X-Video-API-Signature` quand `VIDEO_API_WEBHOOK_SECRET` est defini.

Exemple conseille pour une video italienne avec un prompt francais :

```bash
curl -X POST http://localhost:8080/v1/videos \
  -H 'Content-Type: application/json' \
  -d '{
    "prompt": "Explique pourquoi un programme utilisateur Linux passe par un appel systeme pour lire un fichier",
    "theme": "linux-fondamentaux",
    "language": "it",
    "target_duration_seconds": 240,
    "quality_profile": "standard"
  }'
```

### Reponse

```json
{
  "job_id": "c52681fd-6cd3-4538-9a2f-c5a199186585",
  "status_url": "/v1/videos/c52681fd-6cd3-4538-9a2f-c5a199186585",
  "download_url": null
}
```

HTTP `202 Accepted` signifie que le job est accepte et execute en asynchrone.

`503` si le broker de taches (Redis) est injoignable : la ligne creee passe en
`failed_generation` (tous les jobs d'un batch) au lieu de rester `queued`. `503`
aussi si `OPENAI_API_KEY` est vide ou vaut `change-me` sans `VIDEO_API_FAKE_LLM=1`.

## Documents sources (PDF)

Pour faire une video *sur un document* (article scientifique, cours, rapport),
envoyer d'abord le PDF, puis creer la video avec son `document_id`.

### `POST /v1/documents`

Upload `multipart/form-data`, champ `file`. L'extraction se fait pendant la
requete (quelques secondes pour un article) : la reponse liste deja ce qu'une
video pourra utiliser.

```bash
curl -X POST http://localhost:8080/v1/documents \
  -H 'X-API-Key: <cle>' \
  -F 'file=@attention.pdf'
```

```json
{
  "document_id": "doc_3f9c0e5b7a1d4c2e8f6a0b9d",
  "filename": "attention.pdf",
  "title": "Attention Is All You Need",
  "page_count": 15,
  "pages_analyzed": 15,
  "char_count": 28706,
  "abstract": "The dominant sequence transduction models are based on...",
  "sections": [{"id": "doc_01", "heading": "Abstract", "page": 1, "chars": 2218}],
  "figures": [
    {
      "id": "fig_01",
      "label": "Figure 1",
      "caption": "Figure 1: The Transformer - model architecture.",
      "page": 3,
      "width": 1136,
      "height": 1653,
      "regions": [],
      "image_url": "/v1/documents/doc_3f9c0e5b7a1d4c2e8f6a0b9d/figures/fig_01"
    }
  ],
  "warnings": [],
  "created_at": "2026-09-24T12:00:00+00:00"
}
```

- L'id est le hash du contenu : renvoyer le meme fichier renvoie le meme
  document, sans nouvelle extraction.
- Le texte est decoupe par titres de section ; la bibliographie est exclue.
- Une figure est detectee par sa legende (`Figure N`, `Fig. N`...) et decoupee
  depuis la page en haute resolution. Une figure sans legende reconnaissable est
  ignoree plutot que devinee.
- `regions` se remplit apres le premier job qui utilise le document, si un
  modele vision est configure (`VIDEO_API_VISION_MODEL`).
- Erreurs : `413` au-dela de `VIDEO_API_DOCUMENT_MAX_MB`, `415` si ce n'est pas
  un PDF, `422` si le PDF est protege, illisible ou sans texte (scan : l'OCR
  n'est pas pris en charge).

### `GET /v1/documents/{document_id}`

Meme reponse que l'upload. `404` si le document n'existe pas (ou a ete purge
par la retention, voir `VIDEO_API_JOB_TTL_DAYS`).

### `GET /v1/documents/{document_id}/figures/{figure_id}`

PNG de la figure (apercu dans Studio, verification avant de lancer une video).

### Creer la video

```bash
curl -X POST http://localhost:8080/v1/videos \
  -H 'Content-Type: application/json' \
  -d '{
    "prompt": "Explique ce papier a des etudiants de licence : le probleme, l idee cle, les resultats",
    "document_id": "doc_3f9c0e5b7a1d4c2e8f6a0b9d",
    "language": "fr",
    "production_mode": "editorial",
    "quality_profile": "high"
  }'
```

Le prompt donne l'angle (public, niveau, ce qu'il faut retenir) ; le contenu
vient du document. `report.json` contient un bloc `document` (id, titre, figures
disponibles et figures effectivement montrees).

## Videos multilingues (batch)

Pour produire la meme video en plusieurs langues, passer `languages` :

```bash
curl -X POST http://localhost:8080/v1/videos \
  -H 'Content-Type: application/json' \
  -d '{
    "prompt": "Explique ce qu est un appel systeme Linux",
    "theme": "linux-fondamentaux",
    "languages": ["fr", "en", "es"],
    "target_duration_seconds": 240,
    "quality_profile": "standard"
  }'
```

Reponse (`202`) : la premiere langue (`fr`) est la primaire, deja en file ; les
autres sont creees en attente et lancees automatiquement quand la primaire est
terminee.

```json
{
  "job_id": "<id de la video fr>",
  "status_url": "/v1/videos/<id fr>",
  "batch_id": "9d1c...",
  "jobs": [
    {"job_id": "<id fr>", "language": "fr", "is_primary": true,  "status_url": "/v1/videos/<id fr>"},
    {"job_id": "<id en>", "language": "en", "is_primary": false, "status_url": "/v1/videos/<id en>"},
    {"job_id": "<id es>", "language": "es", "is_primary": false, "status_url": "/v1/videos/<id es>"}
  ]
}
```

Chaque entree de `jobs` est une video normale : statut, download et report via
les endpoints `/v1/videos/{job_id}`. Le contenu (scenes, visuels, structure) est
identique a la primaire ; seuls la voix et les textes a l'ecran changent de
langue. Le fichier telecharge porte la langue dans son nom
(`<slug>-<lang>-final.mp4`).

Garanties : les secondaires ne demarrent qu'apres une primaire **terminee** (on
ne traduit qu'un maitre qui a deja rendu). Si la primaire echoue, les secondaires
en attente passent en `failed_generation`.

## `GET /v1/batches/{batch_id}`

Etat consolide de toutes les videos d'un batch (primaire en tete).

```bash
curl http://localhost:8080/v1/batches/<batch_id>
```

```json
{
  "batch_id": "9d1c...",
  "languages": ["fr", "en", "es"],
  "jobs": [
    {"job_id": "<id fr>", "language": "fr", "batch_id": "9d1c...", "status": "completed", "progress": 100, "download_url": "/v1/videos/<id fr>/download"},
    {"job_id": "<id en>", "language": "en", "batch_id": "9d1c...", "status": "render_final", "progress": 78}
  ]
}
```

`404` si aucun job ne porte ce `batch_id`.

## `GET /v1/videos/{job_id}`

Retourne l'etat d'un job.

```bash
curl http://localhost:8080/v1/videos/<job_id>
```

Reponse typique :

```json
{
  "job_id": "<job_id>",
  "status": "render_final",
  "progress": 78,
  "current_step": "render_final",
  "render_engine": "remotion",
  "production_mode": "cinematic",
  "error_message": null,
  "download_url": null,
  "report_url": null
}
```

Quand la video est prete :

```json
{
  "job_id": "<job_id>",
  "status": "completed",
  "progress": 100,
  "current_step": "completed",
  "error_message": null,
  "download_url": "/v1/videos/<job_id>/download",
  "report_url": "/v1/videos/<job_id>/report"
}
```

## `GET /v1/videos`

Liste les jobs (tries du plus recent au plus ancien).

```bash
curl 'http://localhost:8080/v1/videos?status=completed&limit=20&offset=0'
```

## `DELETE /v1/videos/{job_id}`

Annule un job en file ou en cours. Le worker s'arrete a la prochaine frontiere
d'etape (une sous-commande longue finit son etape en cours). L'arret est cooperatif : le worker ne consulte le statut qu'entre deux etapes, donc un rendu en cours (plusieurs minutes) va a son terme avant l'arret, et la purge n'est possible qu'ensuite. Annuler le job
primaire d'un batch fait echouer (`failed_generation`) les jobs secondaires encore
en attente. Sur un job deja terminal, DELETE le purge (ligne en base + workspace).

`?purge=true` sur un job actif est refuse avec `409` : annulez d'abord, puis
supprimez. Les jobs `cancelled` ne sont jamais reecrits en `failed_stale` par le reaper.

```bash
curl -X DELETE http://localhost:8080/v1/videos/<job_id>
```

## `GET /v1/videos/{job_id}/artifacts/{chemin}`

Sert n'importe quel fichier du workspace du job (protection path-traversal) :
`blueprint.json`, `logs/render-low.log`, `reports/final/freeze.json`,
`reports/final/snapshots/check_01_0010.png`, ...

C'est aussi par cet endpoint qu'on telecharge les **sous-titres sidecar** quand
`captions != off` : les chemins exacts (relatifs au workspace) sont publies dans
`report.subtitles` (`{"srt": "...", "vtt": "..."}`).

```bash
curl http://localhost:8080/v1/videos/<job_id>/artifacts/blueprint.json
curl http://localhost:8080/v1/videos/<job_id>/artifacts/logs/render-final.log
# sous-titres (chemin lu depuis report.subtitles) :
curl http://localhost:8080/v1/videos/<job_id>/artifacts/videos/<theme>/<slug>/final/<slug>-<langue>.srt
```

## `GET /v1/videos/{job_id}/download`

Telecharge le MP4 final.

```bash
curl -L http://localhost:8080/v1/videos/<job_id>/download -o video.mp4
```

Reponses possibles :

- `200 OK`: MP4 disponible.
- `404 Not Found`: job ou fichier introuvable.
- `409 Conflict`: la video n'est pas encore prete.
- `410 Gone`: la video a ete supprimee par la retention (`VIDEO_API_JOB_TTL_DAYS`,
  15 jours par defaut apres la derniere mise a jour du job). `download_url` n'est
  alors plus annonce dans le statut, meme si le statut reste `completed`.

## `GET /v1/videos/{job_id}/report`

Telecharge le rapport JSON de verification.

```bash
curl http://localhost:8080/v1/videos/<job_id>/report
```

Le rapport peut contenir :

- duree ;
- infos `ffprobe` ;
- stream video ;
- stream audio ;
- resume `freezedetect` ;
- chemins de snapshots.
- configuration `production`, resume `research`, `motion_plan` et resultat du
  gate final `delivery` ;
- `subtitles` : chemins workspace des sidecars `.srt`/`.vtt` (vide si
  `captions: "off"` ou si l'alignement n'a rien produit).
- `timings` : duree en secondes de chaque etape (`steps_seconds`, cumulee sur
  les tentatives de reparation) et `total_seconds` ;
- `llm_usage` : appels et tokens (`prompt_tokens`, `completion_tokens`) du job,
  au total et par etape avec les modeles utilises : `by_stage.<etape>.calls`,
  `.prompt_tokens`, `.completion_tokens`, `.models`. Chaque appel est facture a son
  etape reelle : `blueprint` (generation), `blueprint_outline` (passe 1 Remotion),
  `blueprint_scenes` (passe 2 Remotion), `blueprint_scenes_repair` (reecriture des
  scenes signalees par la revue), `blueprint_repair` (reparation du JSON),
  `translate` (jobs secondaires d'un batch multilingue), `scene_coder` et
  `visual_review`. Aussi present dans `error.json` d'un job en echec ;
- `voice` : `overlap` (`scene_codegen` si la voix a tourne pendant le scene
  coding, `off` sinon), `seconds` (duree de la voix) et `wait_seconds` (temps
  passe a attendre la voix apres le scene coding) ;
- `render` (moteur Manim) : parallelisme, secondes par scene rendue et scenes
  reprises du cache ; `render.overlap` detaille les scenes rendues pendant la
  voix (`reused` reprises par le rendu final, `wasted` re-rendues, `failed`,
  `skipped` si la scene depend d'une autre scene et n'est jamais speculee,
  `speculative_seconds` par scene).

Les artefacts avances inspectables incluent `research.json`, `proposal.json`,
`scene_plan.json`, `asset_manifest.json` et `motion_plan_report.json`.

## Polling recommande cote client

Exemple shell :

```bash
JOB_ID="<job_id>"

while true; do
  STATUS_JSON="$(curl -fsS "http://localhost:8080/v1/videos/${JOB_ID}")"
  echo "${STATUS_JSON}"

  STATUS="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])' <<< "${STATUS_JSON}")"

  if [ "${STATUS}" = "completed" ]; then
    curl -L "http://localhost:8080/v1/videos/${JOB_ID}/download" -o video.mp4
    break
  fi

  case "${STATUS}" in
    failed_generation|failed_render|failed_quality)
      echo "Job failed"
      exit 1
      ;;
  esac

  sleep 10
done
```

## Statuts d'erreur

- `failed_generation`: erreur de blueprint, validation ou generation des sources
  (y compris un `document_id` purge entre la creation et l'execution du job).
- `failed_render`: erreur pendant voix, rendu Manim ou assemblage.
- `failed_quality`: la video a ete produite mais les controles finaux ont echoue.

Dans tous les cas, consulte `report_url` si disponible.
