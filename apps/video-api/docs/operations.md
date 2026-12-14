# Operations

## Services Docker

La plateforme est lancee depuis le `compose.yaml` de la racine. Celui-ci inclut
les definitions de services maintenues dans `apps/video-api/compose.yaml` et
`apps/studio/compose.yaml`.

Services :

- `api`: FastAPI sur le port `8080`.
- `worker`: Celery worker.
- `redis`: broker.
- `postgres`: metadonnees.
- `studio`: front-end web (nginx) sur le port `3000`, modifiable avec
  `STUDIO_PORT`. Il sert le build statique et reverse-proxy `/v1` + `/healthz`
  vers `api` (meme origine : pas de CORS, `X-API-Key` transmis tel quel). Il
  demarre avec le reste de la stack et depend de la sante de `api`. Voir
  `apps/studio/README.md`.
- `test`: service profile pour lancer `pytest`.

Les services d'execution (`api`, `worker`, `redis`, `postgres` et `studio`)
utilisent la politique Compose `restart: unless-stopped` : Docker les relance
apres un echec ou le redemarrage du daemon, sauf s'ils ont ete arretes
explicitement. Le service ponctuel `test` ne redemarre jamais automatiquement.

## Commandes utiles

Les commandes suivantes sont a lancer depuis la racine du depot.

Build :

```bash
docker compose build
```

Lancer toute l'application :

```bash
docker compose up
```

Lancer en arriere-plan :

```bash
docker compose up -d
```

Voir les services :

```bash
docker compose ps
```

Logs API :

```bash
docker compose logs -f api
```

Logs worker :

```bash
docker compose logs -f worker
```

Les logs du worker sont volontairement verbeux. Ils montrent :

- `worker.task.received`: un job est pris par Celery.
- `job.state`: transition de statut et progression.
- `job.attempt.start`: debut d'une tentative de production.
- `llm.request.start` / `llm.request.done`: appel au modele.
- `materialize.start` / `materialize.done`: ecriture des sources.
- `command.start` / `command.done`: commande externe lancee, duree, et fichier de log complet.
- `verify.*`: controles `ffprobe`, `freezedetect`, snapshots.
- `job.completed`: MP4 final pret.
- `job.attempt.failed` / `job.failed`: erreur et chemin du rapport.

Pour augmenter ou reduire le niveau de logs :

```text
VIDEO_API_LOG_LEVEL=INFO
VIDEO_API_LOG_LEVEL=DEBUG
```

Arreter :

```bash
docker compose down
```

Arreter et supprimer les volumes :

```bash
docker compose down -v
```

## Variables d'environnement

### LLM

```text
OPENAI_BASE_URL=http://your-server/v1
OPENAI_API_KEY=...
OPENAI_MODEL=...
VIDEO_API_LLM_TEMPERATURE=0.35
VIDEO_API_LLM_TIMEOUT_SECONDS=180
VIDEO_API_LLM_RESPONSE_FORMAT=none
```

`VIDEO_API_LLM_RESPONSE_FORMAT=json_object` peut etre active si ton endpoint supporte le mode JSON OpenAI-compatible.

### Mode fake

```text
VIDEO_API_FAKE_LLM=1
```

Utile pour tester l'application sans modele.

### Jobs et infrastructure

```text
VIDEO_API_LOG_LEVEL=INFO
VIDEO_API_DATABASE_URL=postgresql+psycopg://video:video@postgres:5432/video_api
VIDEO_API_REDIS_URL=redis://redis:6379/0
VIDEO_API_JOBS_ROOT=/data/jobs
VIDEO_API_REPO_ROOT=/workspace
VIDEO_API_MAX_REPAIR_ATTEMPTS=2
VIDEO_API_WORKER_CONCURRENCY=1
```

### Voix

Par defaut, la narration vient de **Qwen3-TTS 1.7B** (clonage de voix, modele
`Qwen/Qwen3-TTS-12Hz-1.7B-Base`, Apache-2.0) servi par `apps/tts-server`, qui
fait partie de la stack racine (service `tts`, joint par le worker sur
`http://tts:8100`) :

```text
VIDEO_API_VOICE_ENGINE=qwen3-remote          # defaut
VIDEO_API_QWEN3_TTS_VOICE=narrator-{language} # defaut : narrateur natif par langue
VIDEO_API_TTS_SERVER_URL=http://tts:8100     # defaut : service de la stack
```

Sur une machine sans GPU NVIDIA (Mac), le service tourne sur CPU : ca marche,
mais plus lentement que le temps reel. Sur un hote NVIDIA (DGX), ajouter une
fois dans le `.env` racine :

```text
COMPOSE_FILE=compose.yaml:apps/tts-server/compose.gpu.yaml
```

et la meme commande `docker compose up -d --build` reserve le GPU pour `tts`.
Le checkpoint (~4,5 Go) est telecharge a la premiere synthese dans le volume
`tts_data`, puis reutilise. Pendant ce temps `curl localhost:8100/healthz`
repond `state: loading` et `docker compose logs -f tts` montre le
telechargement ; `device`, `dtype` et `model` y indiquent ce qui tourne.
Le worker attend le serveur vocal tant qu'il repond, aussi lent soit-il :
`VIDEO_API_TTS_SERVER_TIMEOUT` (defaut 3600 s) borne seulement la duree
pendant laquelle le serveur peut rester **injoignable** en cours de job (un
serveur injoignable des l'envoi du batch fait echouer le job tout de suite).
La duree totale de l'etape voix est bornee par
`VIDEO_API_COMMAND_TIMEOUT_SECONDS`.

Mesure de reference (Mac Apple Silicon, Docker 15 CPU / 7,75 Gio, BF16, CPU) :
~18 a 20 s de calcul par seconde de voix (RTF ~19), pic memoire du service
`tts` ~5,5 Gio (prevoir cette marge dans la memoire allouee a Docker, sinon
risque d'OOM), premiere voix 5,5 min apres la demande (telechargement +
chargement ~3 min compris). Une narration de 12 min prend donc ~4 h sur CPU ;
les plafonds par defaut en tiennent compte (`VIDEO_API_COMMAND_TIMEOUT_SECONDS`
8 h, `VIDEO_API_TASK_TIME_LIMIT_SECONDS` 10 h). Le GPU est le chemin rapide
prevu, mais il **n'a pas encore ete valide sur du vrai materiel** (ni vitesse,
ni audio) ; une fois mesure, ces plafonds pourront etre baisses.

Pour deporter la synthese sur une autre machine (un portable vers un serveur
GPU) : lancer `apps/tts-server` seul sur cette machine, avec
`TTS_SERVER_API_KEYS` (voir `apps/tts-server/README.md`), puis dans le `.env`
racine du portable :

```text
VIDEO_API_TTS_SERVER_URL=http://<ip-serveur-gpu>:8100
VIDEO_API_TTS_SERVER_API_KEY=<cle>
```

Le service `tts` local demarre toujours mais reste froid : il ne charge son
modele qu'a la premiere synthese qu'on lui demande.

Une voix Qwen3 est une entree de la banque de voix (WAV + `reference_text`
exact). Sans champ `voice`, un job prend `narrator-<langue>` : huit narratrices
synthetiques (zh, en, de, fr, ru, pt, es, it) sont livrees dans
`apps/video-api/voice-bank`. Chaque segment clone la meme reference fixe : pas
d'ancrage sur un segment genere. Le worker envoie le modele et le commit
attendus (`VIDEO_API_QWEN3_TTS_MODEL`, `VIDEO_API_QWEN3_TTS_MODEL_REVISION`) :
un serveur qui fait tourner autre chose (MOSS par exemple) repond `409` et le
job echoue clairement. Une langue que Qwen3 ne parle pas (l'arabe, par
exemple) est refusee des `POST /v1/videos` (`422`, message nommant MOSS).
Ajouter une voix : deposer `<id>.wav` + `<id>.json` (avec `reference_text`)
dans `apps/video-api/voice-bank` (voir son `README.md`) ; en creer ou en
regenerer une : `apps/tts-server/scripts/design_voice.py` (voir
`apps/tts-server/README.md`).

Chatterbox reste disponible :

```text
VIDEO_API_VOICE_ENGINE=chatterbox
VIDEO_API_VOICE_COMMAND=python generate_voice_en.py --engine chatterbox --exaggeration 0.45 --cfg-weight 0.55 --temperature 0.55 --tail-padding 0.9
```

`VIDEO_API_VOICE_TAIL_PADDING` (defaut `0.9` s, tous moteurs sauf la commande
Chatterbox ci-dessus qui porte son propre `--tail-padding`) est le silence ajoute
apres la narration de chaque scene. Il fait partie de la duree de la scene : le
visuel reste complet pendant que la voix respire avant l'idee suivante (0,45 s
enchainait les scenes sans pause perceptible). Ce reglage n'entre pas dans
l'empreinte du cache audio : le modifier ne resynthetise aucune voix, seules les
copies `*.padded.wav`, `durations.json` et le rendu sont refaits.

Le champ API `language` choisit la langue de sortie demandee au LLM et
transmise au TTS. Pour l'arabe et les autres langues hors Qwen3, utiliser
`VIDEO_API_VOICE_ENGINE=moss-remote` (serveur vocal en `TTS_SERVER_ENGINE=moss`)
ou `moss`, et eviter `quality_profile=draft`, car `draft` force Kokoro pour
accelerer les iterations. `POST /v1/videos` refuse (`422`) une langue que le
moteur du profil demande ne parle pas.

Les moteurs `chatterbox`, `local` et `command` lancent tous
`VIDEO_API_VOICE_COMMAND`. La langue n'y est controlee que si cette commande
passe `--engine chatterbox` ou `--engine chatterbox-turbo` (aussi
`--engine=...`) au `generate_voice_en.py` du projet : ces modeles ne parlent
qu'anglais, quel que soit l'alias choisi. Toute autre commande est consideree
comme personnalisee : ses langues sont inconnues, aucune n'est refusee, et c'est
a elle de savoir dire la langue du job.

Le moteur decide des langues reellement disponibles; `GET /v1/capabilities`
expose la matrice effective (`languages_by_profile`), et le Studio grise ce que
le deploiement ne permet pas :

| Moteur | Langues parlees | Note d'exploitation |
| --- | --- | --- |
| `qwen3-remote` | `zh`, `en`, `de`, `fr`, `ru`, `pt`, `es`, `it` | Defaut. Service `tts` de la stack (CPU, ou GPU via override); voix = banque de voix. |
| `chatterbox` | `en` (commande personnalisee : non controlees) | Ancien defaut, lent sur CPU, timbre unique. |
| `kokoro` | `en`, `fr` | ~5x temps reel sur CPU; moteur force par `draft`. |
| `moss` | Toutes celles acceptees par l'API | Local; prevoir un GPU. |
| `moss-remote` | Toutes | Modele charge a la demande sur `apps/tts-server`, decharge apres grace d'inactivite. |
| `openai` | Selon le serveur configure | Appel reseau facture, aucune charge locale. |

#### Selection de voix par requete

Le moteur reste un choix de deploiement, mais la *voix* est un choix par
requete : `GET /v1/voices` liste les voix selectionnables et `POST /v1/videos`
accepte un champ `voice` (voir `docs/api-reference.md`). Sources des voix :

- `kokoro` : catalogue statique cure (EN + FR, voix les mieux notees du modele).
  Sans champ `voice`, un job FR bascule automatiquement sur `ff_siwis` si la
  voix configuree (`VIDEO_API_KOKORO_VOICE`) ne couvre pas le francais.
- `openai` : les voix classiques de `/audio/speech`. Si ton serveur
  OpenAI-compatible expose d'autres noms, declare-les :

  ```text
  VIDEO_API_OPENAI_TTS_VOICES=narrator,calm-fr,studio-m
  ```

- `qwen3-remote`, `moss` / `moss-remote` : la **banque de voix** — un dossier de WAV de
  reference monte en lecture seule dans `api` et `worker`
  (`apps/video-api/voice-bank` -> `/data/voices` par defaut) :

  ```text
  VIDEO_API_VOICE_BANK_DIR=/data/voices
  ```

  Chaque `<id>.wav` (+ sidecar `<id>.json` optionnel : label, description,
  languages, reference_text) devient une voix ; format detaille dans
  `apps/video-api/voice-bank/README.md`. La reference est passee au moteur
  local ou uploadee au serveur GPU (`reference_audio_b64`, et pour Qwen3 sa
  transcription `reference_text`), ce qui fixe aussi le timbre MOSS, sinon non
  deterministe d'un job a l'autre. Qwen3 exige la transcription exacte du WAV ;
  sans elle, le serveur bascule explicitement (avertissement dans les logs) sur
  un clonage par empreinte vocale seule, de moindre qualite. Le cache audio par
  segment est fingerprinte sur le chemin de la reference : pour changer le
  contenu d'un WAV, renomme-le (nouvel id) plutot que de le remplacer en place.
- `chatterbox` : timbre unique, aucune voix selectionnable.

Pour utiliser un modele de
synthese vocale multilingue MOSS-TTS :

```text
VIDEO_API_VOICE_ENGINE=moss
VIDEO_API_MOSS_TTS_MODEL=OpenMOSS-Team/MOSS-TTS-v1.5
VIDEO_API_MOSS_TTS_DEVICE=auto       # auto | cpu | cuda | mps
VIDEO_API_MOSS_TTS_DTYPE=auto        # auto garde bf16 sur CPU/CUDA pour limiter la RAM
VIDEO_API_MOSS_TTS_VOICE=            # optionnel si le modele expose des voix nommees
VIDEO_API_MOSS_TTS_REFERENCE_AUDIO=  # optionnel, zero-shot cloning si supporte
VIDEO_API_MOSS_TTS_REFERENCE_TEXT=   # texte de la reference, si requis
VIDEO_API_MOSS_TTS_CONSISTENT_VOICE=1 # stabilise automatiquement la voix entre scenes
VIDEO_API_VOICE_TAIL_PADDING=0.9
```

La langue parlee vient du champ API `language` du job. Les fichiers restent
nommes `segments_en.json` et `audio/en/...` pour compatibilite avec le pipeline
existant, mais leur contenu narratif peut etre francais, espagnol, italien,
roumain, anglais, etc. Avec `VIDEO_API_MOSS_TTS_CONSISTENT_VOICE=1`, si
`VIDEO_API_MOSS_TTS_REFERENCE_AUDIO` est vide, le premier WAV de scene sert de
reference pour les scenes suivantes afin d'eviter de passer d'une voix masculine
a une voix feminine entre deux scenes. Si ton installation MOSS utilise une commande specifique,
tu peux fournir une commande par segment :

```text
VIDEO_API_MOSS_TTS_COMMAND=python -m moss_tts --model {model} --language {language} --text-file {text_file} --output {output}
```

Placeholders disponibles : `{text_file}`, `{text_json}`, `{output}`, `{language}`,
`{model}`, `{reference_audio}`, `{reference_text}`. Pour beneficier de
`VIDEO_API_MOSS_TTS_CONSISTENT_VOICE=1` avec une commande externe, la commande
doit transmettre `{reference_audio}` au moteur TTS si celui-ci accepte une
reference de voix.

Pour deporter MOSS-TTS sur un serveur GPU dedie, lance avec
`TTS_SERVER_ENGINE=moss` (positionne avant le build : l'image n'installe que
les dependances de son moteur ; voir `apps/tts-server/README.md`),
le moteur `moss-remote` envoie les textes des segments au serveur et telecharge
les WAV PCM16 ; le modele y est charge a la demande et decharge apres la grace
d'inactivite. Les WAV
sont paddés et concaténés directement, puis le mastering/loudnorm précède
l'unique encodage AAC final :

```text
VIDEO_API_VOICE_ENGINE=moss-remote
VIDEO_API_TTS_SERVER_URL=http://<ip-serveur-gpu>:8100
VIDEO_API_TTS_SERVER_API_KEY=<cle>
VIDEO_API_TTS_SERVER_TIMEOUT=3600
```

Sur le serveur GPU, les poids, le code distant et le codec doivent être épinglés
à des commits immuables. Configurer ces variables dans
`apps/tts-server/.env` (vides, `TTS_SERVER_MODEL*` prennent le depot et le
commit epingles du moteur choisi) :

```text
TTS_SERVER_ENGINE=moss
TTS_SERVER_MODEL=OpenMOSS-Team/MOSS-TTS-v1.5
TTS_SERVER_MODEL_REVISION=cdd3b911b1585e3f2dbc7775ef10f9926f58850a
TTS_SERVER_CODEC_MODEL=OpenMOSS-Team/MOSS-Audio-Tokenizer
TTS_SERVER_CODEC_REVISION=3cd226ba2947efa357ef453bcad111b6eafba782
TTS_SERVER_IMAGE_DIGEST=sha256:<64-hex>
```

Les deux révisions doivent être des SHA de commit complètes sur 40 caractères.
`TTS_SERVER_IMAGE_DIGEST` doit identifier l'image réellement déployée. Sans
digest OCI immuable, le serveur isole volontairement le cache CAS au démarrage
courant : les WAV restent sur disque, mais ne sont pas réutilisés après un
redémarrage. Voir `apps/tts-server/README.md` pour le contenu exact de
`synthesis_profile_id`.

La voix coherente fonctionne comme en local : si une partie des WAV existe deja
(reparation), le premier WAV local est envoye comme reference de clonage pour que
le timbre ne change pas. Le serveur a aussi son propre cache par contenu : seuls
les segments modifies sont resynthetises. Les hits CAS dont la référence vocale
est déjà connue sont publiés avant la FIFO GPU ; seuls les misses y entrent. À
chaque poll, le worker télécharge
immédiatement les segments prêts dans `<clé>.wav.part`, vérifie le conteneur
RIFF/WAVE et le PCM16 mono 24 kHz complet, puis publie le WAV par renommage
atomique. Si le serveur est injoignable, refuse le batch (`409`, `422`, toute
erreur HTTP sauf `413`), fait echouer son job ou le perd (redemarrage), le job
video echoue tout de suite, sans reparation LLM (reecrire la narration ne
repare pas un serveur) : le message du serveur devient l'erreur du job, le
detail reste dans `logs/voice.log`, même si certains WAV avaient déjà été
téléchargés — il n'y a pas de bascule silencieuse vers une autre voix. Seul un
`413` (segment trop long, trop de segments) part en reparation, car une
narration plus courte le corrige.

Pour utiliser un modele de synthese vocale expose par le meme endpoint
OpenAI-compatible que le LLM :

```text
VIDEO_API_VOICE_ENGINE=openai
VIDEO_API_OPENAI_TTS_MODEL=<modele-tts-expose-par-ton-serveur>
VIDEO_API_OPENAI_TTS_VOICE=<voix-supportee>
VIDEO_API_OPENAI_TTS_FORMAT=wav
VIDEO_API_OPENAI_TTS_SPEED=1.0
VIDEO_API_VOICE_TAIL_PADDING=0.9
```

Le worker reutilise `OPENAI_BASE_URL` et `OPENAI_API_KEY`. La cle est transmise en
variable d'environnement au script de voix, pas dans la commande loggee. Pour revenir
a Chatterbox, remettre `VIDEO_API_VOICE_ENGINE=chatterbox`.

Voix locale rapide (Kokoro, ~5x temps reel CPU vs Chatterbox, EN + FR) :

```text
VIDEO_API_VOICE_ENGINE=kokoro
VIDEO_API_VOICE_LANGUAGE=en        # en (lang_code "a") | fr (lang_code "f")
VIDEO_API_KOKORO_VOICE=af_bella    # voix Kokoro ; FR p.ex. ff_siwis
```

Kokoro et ses deps (`kokoro`, `misaki[en,fr]`) sont dans l'image worker ; le paquet
systeme `espeak-ng` (G2P, requis surtout pour le francais) est dans le `Dockerfile`.

### Manim

```text
MANIM_USE_UV=0
```

Dans Docker, Manim est deja installe dans l'image. `MANIM_USE_UV=0` evite de relancer `uv run --with manim` pendant les jobs.

### Moteur de rendu

```text
VIDEO_API_RENDER_ENGINE=remotion  # remotion (defaut) | manim
VIDEO_API_REMOTION_DIR=           # optionnel, defaut <repo>/apps/video-api/remotion
```

Leviers vitesse du rendu **Remotion** (VM sans GPU, rendu CPU-bound ; toutes les passes
en profitent) :

```text
VIDEO_API_RENDER_FPS=30           # 30 (defaut) ~= 2x moins de frames qu'en 60
VIDEO_API_REMOTION_CONCURRENCY=75%  # entier ou %, "75%" ~= 12 tabs/16 coeurs ; "50%" si OOM ou machine qui chauffe
VIDEO_API_RENDER_X264_PRESET=faster # encode plus vite, qualite ~identique a crf 18
```

Chrome compose sur CPU (aucun renderer GL force dans `remotion.config.ts`) ; forcer
`swangle` rend le meme film 3x plus lentement. Baisser la concurrence reduit la charge
instantanee (chaleur, bruit) sans changer le temps CPU total d'un rendu. Details et
mesures : [Remotion Engine](remotion-engine.md#qualité--verify).

Levier vitesse du rendu **Manim** (un process par scene, cache par scene entre
tentatives de reparation) :

```text
VIDEO_API_MANIM_RENDER_JOBS=auto  # "auto" = moitie des CPU du worker, max 6 ; entier sinon
VIDEO_API_MANIM_RENDER_FPS=60     # fps du final Manim ; 60 (defaut) = preset qh inchange, 30 = encode 2x plus vite
VIDEO_API_VOICE_RENDER_OVERLAP=0  # rendu speculatif pendant la voix ; 0 par defaut (non mesure)
```

`VIDEO_API_MANIM_RENDER_JOBS` est valide au chargement des reglages : une valeur
non entiere ou negative retombe sur `auto` avec un `config.manim_render_jobs.invalid`
dans les logs, au lieu de faire echouer le rendu. Les deux fps
(`VIDEO_API_RENDER_FPS`, `VIDEO_API_MANIM_RENDER_FPS`) suivent la meme regle
(`config.int.invalid` dans les logs, retour au defaut documente).

Le fps du final Manim est un choix de qualite : `60` (defaut) ne change rien a la
sortie d'avant le rendu parallele, `30` divise par deux le temps d'encodage comme
Remotion. Pour mesurer le gain du parallelisme seul, fixer le fps des deux cotes.

`VIDEO_API_VOICE_RENDER_OVERLAP` (rendu speculatif) est **desactive par defaut** :
la fenetre utile ne s'ouvre que si la voix tourne encore quand le scene coding se
termine, et le gain n'a pas encore ete mesure sur un job reel. Pour le mesurer,
mettre `1` et comparer `render.overlap.reused` / `render.overlap.wasted` dans
`report.json`. C'est une optimisation pure : si elle ne peut pas demarrer, le job
continue (`render.overlap.skip reason=start_failed` dans les logs).

Chevauchement voix/scene coding (**Remotion et Manim**) :

```text
VIDEO_API_VOICE_CODEGEN_OVERLAP=1 # voix lancee pendant le scene coding ; 0 = voix apres la validation statique
```

Le gain est maximal avec un TTS distant ou GPU (`moss-remote`, `openai`) et des
scenes Custom a coder. Avec un TTS CPU, voix et smoke checks se partagent les
coeurs. Mesurer avec `voice.seconds` et `voice.wait_seconds` dans `report.json`.

Cout cote reparation : si le scene coding echoue pendant que la voix tourne, le
worker attend la fin de la voix avant de reparer, pour ne jamais laisser un
process ecrire dans `video_dir` derriere une nouvelle tentative (les segments
deja produits restent en cache et sont reutilises). Cette attente est mesuree :
`job.repair.voice_drain ... seconds=` dans les logs, et
`repair_voice_drain_seconds` a la fin de `attempt_<n>_error.txt`. Si elle
s'avere couteuse en pratique, tuer le process devient l'option a etudier.

Le chevauchement voix/rendu est speculatif : la duree d'une scene est calculee
comme le fait `generate_voice_en.py`, et le rendu final reutilise la scene
seulement si `durations.json` donne exactement la meme duree ; sinon elle est
re-rendue. Une erreur TTS tue les rendus en cours et fait echouer le job comme
avant. Avec un TTS sur CPU (Kokoro, Chatterbox sans GPU), voix et rendu se
partagent les coeurs : mesurer avec `0` et `1` avant de choisir.

Compter ~0,5 Go de RAM par process Manim. Le detail (scenes rendues, reprises du
cache, secondes par scene) est ecrit dans `render_stats.json` et sous `render`
dans `report.json`.

`verify.py` controle le fps du moteur au pass final. Manim rend le final en
`-qh --fps <VIDEO_API_MANIM_RENDER_FPS>` (1080p60 par defaut, soit le preset
inchange) et Remotion a `VIDEO_API_RENDER_FPS` ; le profil `draft` garde le preset
`-ql` (480p15).

`remotion` bascule le rendu vers React/Remotion (palette de composants testes + code
libre encadre par scene), en gardant TTS Chatterbox, `assemble_en.sh` et `verify.py`.
L'image Docker embarque deja Node 20 + Chrome headless. Detail complet :
[Remotion Engine](remotion-engine.md). Rappel : chaque service compose a sa propre
image, donc apres un edit du `Dockerfile` rebuild explicitement (`docker compose ...
build worker api test`).

### Production avancee : recherche et medias

Les modes `editorial` et `cinematic` sont choisis dans le JSON de
`POST /v1/videos`, pas avec une bascule globale. Ils exigent par defaut une
recherche disponible :

```text
VIDEO_API_RESEARCH_PROVIDER=tavily       # tavily | exa | none
VIDEO_API_RESEARCH_API_KEY=
VIDEO_API_RESEARCH_TIMEOUT_SECONDS=45
```

Les medias stock sont opt-in par requete (`visuals.allow_stock`) et par
configuration serveur :

```text
VIDEO_API_ASSET_PROVIDER=pexels          # pexels | none
VIDEO_API_PEXELS_API_KEY=
VIDEO_API_ASSET_MAX_DOWNLOAD_MB=80
```

Le worker telecharge avant le rendu et n'accepte que les domaines Pexels. En
cas d'echec, la scene devient un diagramme ; le job ne rend jamais une URL
distante. Pour un environnement sans provider, utiliser le mode `technical` ou
envoyer `research: {"enabled": false}` / `visuals: {"allow_stock": false}`.

### Documents sources (PDF)

`POST /v1/documents` extrait un PDF cote API ; le worker le relit au moment du
job. Les deux services doivent donc partager le dossier (volume
`video_documents`, deja monte par Compose) :

```text
VIDEO_API_DOCUMENTS_ROOT=/data/documents   # defaut hors Docker : apps/video-api/data/documents
VIDEO_API_DOCUMENT_MAX_MB=40               # taille max d'upload (413 au-dela)
VIDEO_API_DOCUMENT_MAX_PAGES=60            # pages analysees (les suivantes sont ignorees, avec un warning)
VIDEO_API_DOCUMENT_PROMPT_CHARS=24000      # texte du document confie au LLM, reparti entre les sections
VIDEO_API_DOCUMENT_FIGURE_ANALYSIS=1       # avec VIDEO_API_VISION_MODEL : zones nommees par figure
```

L'extraction est locale (PyMuPDF, aucune dependance reseau) et ne fait pas
d'OCR : un PDF scanne sans couche texte est refuse en `422`. Si
`VIDEO_API_VISION_MODEL` est defini, le premier job qui utilise un document
demande au modele vision une description et 2 a 6 zones par figure (12 figures
max), mises en cache dans `document.json` : c'est ce qui permet aux annotations
de `FigureScene` de zoomer sur la bonne partie. Sans modele vision, les figures
s'affichent entieres avec leurs annotations listees a cote. Un echec de
l'analyse vision n'echoue jamais le job.

Sur disque, un document vit dans `/data/documents/<document_id>/` :
`source.pdf`, `document.json` et `figures/fig_NN.png`. Dans le job, la figure
copiee est tracee dans `asset_manifest.json` (`provider: document`) et le
dossier de sources dans `research.json` (sections `doc_NN`, figures).

Les artefacts de diagnostic sont `research.json`, `asset_manifest.json` et
`motion_plan_report.json`. Un echec de recherche requise ou de promesse de
mouvement finit en `failed_generation`. Un echec du delivery gate apres rendu
finit en `failed_quality`.

### Synchro narration <-> visuel + sous-titres (Remotion)

```text
VIDEO_API_ALIGN_ENABLED=1         # alignement force mot a mot (torchaudio MMS_FA)
VIDEO_API_ALIGN_DEVICE=auto       # auto | cpu | cuda
VIDEO_API_CAPTION_MODE=off        # defaut serveur : off | full | keywords
```

Apres le TTS, le worker aligne chaque WAV sur sa narration et resout les
`beats[].anchor` du blueprint en `props.cues` : chaque item visuel apparait
quand ses mots sont prononces. Non fatal : sans alignement, les scenes gardent
leurs timings par defaut. Le cache (`audio/en/cache.json`) evite de realigner
les segments inchanges.

Le **sous-titrage** est opt-in (champ `captions` de la requete ;
`VIDEO_API_CAPTION_MODE` n'est que le defaut serveur, surcharge par la requete et
par le mode de production). Quand `captions != off`, `pipeline/captions.py`
projette les timings d'alignement sur le vrai texte (casse, ponctuation, accents,
chiffres reels), regroupe en cues lisibles (1-2 lignes equilibrees) et ecrit :

- `subtitles.json` : la liste globale lue par Remotion et rendue comme **une
  seule piste continue** au-dessus de toute la video (jamais coupee par les
  scenes/transitions) ;
- `final/<slug>-<langue>.srt` + `.vtt` : sidecar (meme contenu) liste dans
  `report.subtitles`.

`captions: "off"` ne produit aucun sous-titre (ni incruste, ni fichier).
L'alignement, lui, tourne quand meme s'il est active (il pilote les `cues`).

### Generation LLM

```text
VIDEO_API_BLUEPRINT_TWO_PASS=1    # outline puis 1 appel par scene en parallele
VIDEO_API_BLUEPRINT_SCENE_ATTEMPTS=2  # retries cibles par scene invalide
VIDEO_API_LLM_PARALLEL=3          # appels LLM concurrents (scene coders + pass 2)
```

### Mastering voix et loudness (bande-son 100 % voix)

La bande-son est volontairement voix seule : pas de musique, pas d'effets
sonores. Tout l'effort porte sur la voix, en deux etages appliques par
`assemble_en.sh` au voiceover concatene (jamais aux WAV par segment, dont le
cache reste intact) :

1. **Mastering** — chaine de diffusion classique : high-pass 80 Hz (coupe le
   rumble sous les fondamentales de la voix), de-esser (adoucit les sibilantes
   du TTS), compression douce 2.5:1 (les syllabes faibles restent intelligibles,
   sans pompage). Aucun gain de rattrapage : le niveau final appartient au
   loudnorm. La chaine complete est surchargeable via `VOICE_MASTER_CHAIN`
   (variable du script, pour le tuning manuel d'une production).
2. **Normalisation** — `loudnorm` en deux passes (EBU R128) pour que chaque
   video sorte au meme niveau percu, independamment du moteur TTS. La passe de
   mesure analyse le graphe exact qui sera livre (mastering inclus), puis la
   passe finale reinjecte ces mesures avec `linear=true` (gain lineaire vers la
   cible plutot que la compression dynamique d'un passage unique) : plus precis
   et sans pompage. Si la mesure ou son parsing echoue (sortie non nulle, cles
   manquantes, valeurs `-inf`), le script bascule automatiquement sur le
   `loudnorm` single-pass et le signale dans les logs d'assemblage.

```text
VIDEO_API_VOICE_MASTERING_ENABLED=1  # 0 = voix brute sans mastering
VIDEO_API_AUDIO_LOUDNORM_ENABLED=1   # 0 = mux brut sans normalisation (comportement historique)
VIDEO_API_AUDIO_LOUDNESS_TARGET=-14  # loudness integre cible en LUFS (-14 = norme YouTube/streaming)
VIDEO_API_AUDIO_TRUE_PEAK=-1.5       # plafond true-peak en dBTP
VIDEO_API_AUDIO_QC_FATAL=1           # defaut : un clipping / quasi-silence mesure fait echouer le job ; 0 = avertir seulement
```

Le QC audio mesure le rendu final (loudness integre + true peak), ecrit
`reports/final/audio_stats.json`, et signale un true peak > 0 dBTP (clipping) ou un
quasi-silence (< -45 LUFS). Ces conditions sont des defauts non ambigus que loudnorm
garantit normalement d'eviter, donc le gate est **bloquant par defaut** : le profil
`draft` l'assouplit (avertissement) et `VIDEO_API_AUDIO_QC_FATAL=0` desactive la
fatalite ailleurs.

### API et exploitation

```text
VIDEO_API_KEYS=                   # cles API (separees par des virgules) ; vide = ouvert
VIDEO_API_WEBHOOK_SECRET=         # signe les webhooks callback_url (HMAC-SHA256)
VIDEO_API_TASK_TIME_LIMIT_SECONDS=36000  # plafond Celery par job (soft ; hard = +300s)
VIDEO_API_COMMAND_TIMEOUT_SECONDS=28800  # plafond par commande (voix, rendu)
VIDEO_API_STALE_JOB_HOURS=6       # reaper au demarrage de l'API (jobs figes -> failed_stale), voir ci-dessous
VIDEO_API_JOB_TTL_DAYS=15         # retention : supprime /data/jobs/<id> des jobs terminaux > 15j ; 0 = jamais
VIDEO_API_GC_INTERVAL_HOURS=6     # cadence du GC periodique (Celery beat dans le worker)
```

Le reaper ne marque jamais `failed_stale` un job immobile depuis moins de deux
limites dures (`2 x (VIDEO_API_TASK_TIME_LIMIT_SECONDS + 300 s)`, ~20 h par
defaut) : un job peut rester sans progres une limite entiere pendant qu'il
tourne ou qu'il attend derriere le job en cours, et une langue secondaire
attend un job maitre qui a pu lui-meme attendre. `VIDEO_API_STALE_JOB_HOURS`
ne compte que s'il est plus grand (limite courte sur GPU, par exemple). Avec
plus d'un job en attente devant lui (concurrence 1), un job peut encore etre
marque a tort.

### Retention des artefacts

Les workspaces de jobs (`/data/jobs/<job_id>/`) sont supprimes automatiquement
au-dela de `VIDEO_API_JOB_TTL_DAYS` (defaut 15 jours). Seuls les jobs terminaux
sont concernes (`completed`, `cancelled`, `failed*`) ; la ligne en base est
conservee pour l'historique, mais ses chemins d'artefacts sont remis a vide
(`download` renvoie `410 Gone` avec un message explicite, `report` un 404 propre,
et le statut n'annonce plus de `download_url`). Retention par defaut : 15 jours.

Le balayage tourne a deux endroits, de facon idempotente :

- au demarrage de l'API (immediat apres un deploiement / restart) ;
- periodiquement dans le worker via Celery beat (`video_api.gc_job_artifacts`,
  toutes les `VIDEO_API_GC_INTERVAL_HOURS`, defaut 6h), pour qu'un serveur qui
  ne redemarre jamais respecte quand meme la limite.

Les documents PDF (`/data/documents/<document_id>/`) suivent la meme duree,
comptee depuis leur derniere utilisation par un job (ou leur upload) : les deux
balayages les purgent aussi.

Mettre `VIDEO_API_JOB_TTL_DAYS=0` desactive completement la retention (les
artefacts sont gardes indefiniment).

## Securite du code genere

Le code Manim/TSX ecrit par le LLM est controle par une liste noire statique et
s'execute sans les variables d'environnement sensibles, mais il n'est pas isole du
worker : il tourne sous le meme uid (root dans l'image) et peut lire `/proc/1/environ`.
Ne pas exposer l'API a des prompts non fiables, surtout avec le moteur Manim ; une vraie
isolation demande d'executer le code genere sous un uid distinct.

## Volumes

```text
video_jobs
video_documents
postgres_data
model_cache
```

`video_documents` contient les PDF envoyes et leur extraction
(`/data/documents/<document_id>/`), partages entre l'API et le worker.

`video_jobs` contient :

```text
/data/jobs/<job_id>/
  blueprint.json
  docs/
  videos/
  logs/
  reports/
```

`postgres_data` contient la base locale.

`model_cache` contient les caches de modeles du worker (`HF_HOME` et
`TORCH_HOME` pointent dedans) : poids MOSS-TTS (~17 Go), modeles d'alignement,
etc. Sans ce volume, chaque recreation du conteneur (`docker compose up
--build`) retelechargait tout depuis Hugging Face. Le premier job apres un
`docker compose down -v` repaie donc le telechargement complet.

## Trouver les artefacts d'un job

Depuis un conteneur :

```bash
docker compose exec api ls -la /data/jobs
```

Pour inspecter un job :

```bash
docker compose exec api find /data/jobs/<job_id> -maxdepth 4 -type f
```

## Tests

```bash
docker compose run --rm test
```

Ce test ne lance pas un rendu complet. Il verifie la logique Python rapide.

Pour un smoke test HTTP :

```bash
docker compose up -d redis postgres api
curl http://localhost:8080/healthz
docker compose down
```

## GPU

Une base `compose.gpu.yaml` existe :

```bash
docker compose -f compose.yaml -f apps/video-api/compose.gpu.yaml up
```

Elle reserve des devices NVIDIA pour le worker.

Le serveur vocal `tts` (Qwen3 par defaut) a sa propre surcouche,
`apps/tts-server/compose.gpu.yaml`. Pour qu'un simple `docker compose up -d`
l'utilise sur un hote NVIDIA, la declarer une fois dans le `.env` racine
(ajouter `:apps/video-api/compose.gpu.yaml` pour aussi donner le GPU au worker) :

```text
COMPOSE_FILE=compose.yaml:apps/tts-server/compose.gpu.yaml
```

Sur Apple Silicon, ces configs GPU ne sont pas utiles : le serveur vocal tourne
sur CPU (`device: cpu` dans `curl localhost:8100/healthz`).

## Depannage

### L'API ne repond pas

Verifier :

```bash
docker compose ps
docker compose logs api
```

Si Postgres n'est pas healthy, l'API attendra ou echouera au demarrage.

### Un job reste en `queued`

Verifier que le worker tourne :

```bash
docker compose ps worker
docker compose logs worker
```

Si seul `api` est lance, les jobs peuvent etre crees mais ne seront pas executes.

### Erreur LLM

Verifier :

```text
OPENAI_BASE_URL
OPENAI_API_KEY
OPENAI_MODEL
```

Pour isoler le probleme :

```text
VIDEO_API_FAKE_LLM=1
```

### Erreur pendant Chatterbox

Consulter :

```text
/data/jobs/<job_id>/logs/voice.log
```

Ca peut venir :

- d'un modele non telechargeable ;
- d'un manque de RAM ;
- d'un probleme Torch ;
- d'une absence d'acces reseau si le modele doit etre recupere.

### Erreur Manim

Consulter :

```text
/data/jobs/<job_id>/logs/render-final.log
```

Verifier aussi les fichiers generes :

```text
/data/jobs/<job_id>/videos/<theme>/<slug>/<slug>_en.py
```

### Erreur qualite

Consulter :

```text
/data/jobs/<job_id>/reports/
```

Le job peut finir en `failed_quality` si `ffprobe` (pistes manquantes, resolution/fps,
duree sous le minimum) ou les snapshots echouent. Ces controles techniques restent bloquants.

Le `freezedetect`, lui, est **bloquant par defaut** sur les deux moteurs (Manim comme
Remotion). Les seuils restent tolerants des formules maths tenues immobiles (total gele >
`max(VIDEO_API_FREEZE_FLOOR_SECONDS, duree * VIDEO_API_MAX_FREEZE_RATIO)` OU un seul gel >
`VIDEO_API_MAX_FREEZE_SINGLE_SECONDS`, tous deux genereux), donc un declenchement signale une
scene reellement morte plutot qu'un visuel tenu. Le detail va dans `report.json` ->
`quality_warnings` et dans `reports/final/freeze.json` (nombre, total, plus long gel +
timestamp). Le profil `draft` assouplit le gate pour l'iteration, et `VIDEO_API_FREEZE_FATAL=0`
desactive la fatalite. Pour des videos legitimement statiques, augmente plutot
`VIDEO_API_MAX_FREEZE_RATIO` et/ou `VIDEO_API_MAX_FREEZE_SINGLE_SECONDS`.

## Notes de performance

L'image Docker actuelle est lourde parce que le worker embarque :

- Manim ;
- ffmpeg ;
- TeX minimal ;
- Chatterbox ;
- Torch ;
- dependances audio ;
- polices (`fonts-inter`, `fonts-jetbrains-mono` et `fonts-noto-core` pour les
  scripts non latins — arabe, hebreu, devanagari, thai).

Pour accelerer les boucles de tests futures, une evolution utile serait de separer :

- image `api-test` legere ;
- image `worker-render` lourde.

Pour la v1, une seule image garde le deploiement plus simple.
