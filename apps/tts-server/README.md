# Serveur vocal (Qwen3-TTS / MOSS-TTS)

Serveur de synthèse vocale de PromptLoom, service `tts` de la stack racine.
`TTS_SERVER_ENGINE` choisit le moteur d'un conteneur :

| Moteur | Modèle épinglé | Langues | Voix |
| --- | --- | --- | --- |
| `qwen3` (défaut) | [Qwen/Qwen3-TTS-12Hz-1.7B-Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base) `fd4b2543…` (Apache-2.0, ~4,5 Go) | zh, en, ja, ko, de, fr, ru, pt, es, it (pas d'arabe) | Clonage d'un WAV de référence **et de sa transcription exacte**, obligatoires à chaque requête. |
| `moss` | [OpenMOSS-Team/MOSS-TTS-v1.5](https://huggingface.co/OpenMOSS-Team/MOSS-TTS-v1.5) `cdd3b911…` (~8B, 16-18 Go de VRAM) | 31 langues, dont l'arabe | Référence optionnelle ; sinon le premier segment ancre la voix. |

`apps/video-api` l'utilise avec le moteur vocal `qwen3-remote` (défaut) ou
`moss-remote`. Qwen3 passe par le paquet officiel `qwen-tts` (PyTorch).
Le device est choisi automatiquement : CUDA si un GPU NVIDIA est visible, sinon
CPU, en BF16 dans les deux cas. Le log `engine.loaded … device=… dtype=…` et
`GET /healthz` (`device`, `dtype`, `model`) disent ce qui tourne.

- **CPU (Mac, Docker)** : mesuré ~19× plus lent que le temps réel, soit ~4 h
  pour 12 min de narration. Pic mémoire du conteneur ~5,5 Gio, mesuré avec
  7,75 Gio alloués à Docker pour toute la stack : en dessous, risque d'OOM.
- **GPU NVIDIA** : c'est le chemin rapide prévu (override `compose.gpu.yaml`),
  mais il **n'a pas encore été validé sur du vrai matériel** (ni vitesse, ni
  audio, ni roue `torch` arm64 sur DGX Spark).

Le checkpoint n'est **pas chargé en permanence** : il est chargé à la première
synthèse (cache miss), puis déchargé après une grâce d'inactivité
(`TTS_SERVER_MODEL_IDLE_SECONDS`, défaut 15 min) et chargé à nouveau à la
demande. La toute première synthèse télécharge aussi les poids (~4,5 Go pour
Qwen3) dans le volume `tts_data` ; `/healthz` répond alors `state: loading` et
les logs montrent la progression.

Ce comportement évite de consommer la VRAM 24/7 quand le serveur dort
entre deux jobs. Le profil de synthèse (device/dtype/attention/fréquence) est
résolu au démarrage sans charger les poids, donc le cache audio CAS fonctionne
même modèle froid : un job entièrement en cache ne relance jamais le GPU.
Mettre `TTS_SERVER_MODEL_IDLE_SECONDS=0` restaure l'ancien comportement
« modèle gardé chaud en VRAM en permanence ».

Le worker vidéo chargeait auparavant le checkpoint MOSS dans chaque processus et
pour chaque job. Déporter la synthèse sur un GPU dédié évite des rechargements
par job, et le cache audio partagé fait qu'une réparation ne resynthétise que
les segments modifiés.

## API

| Méthode | Chemin | Description |
| --- | --- | --- |
| `GET` | `/healthz` | État du moteur (`idle`/`loading`/`ready`/`error`), `model_loaded`, grâce d'inactivité, révisions épinglées, profil de synthèse, GPU/VRAM et profondeur de file. `200` dès que le serveur opérationnel (`idle`/`loading`/`ready`), `503` uniquement en erreur. Sans authentification. |
| `POST` | `/v1/tts/batch` | Soumet tous les segments d'une vidéo. Répond `202` avec un `job_id`. |
| `GET` | `/v1/jobs/{job_id}` | Progression par segment et URLs de téléchargement. |
| `GET` | `/v1/jobs/{job_id}/audio/{key}.wav` | Télécharge le WAV PCM16 canonique d'un segment. |
| `GET` | `/v1/jobs/{job_id}/audio/{key}.mp3` | Compatibilité : encode et publie le MP3 atomiquement à la première demande. |
| `POST` | `/v1/tts` | Synthèse synchrone d'un segment, réservée aux tests ; renvoie un WAV. |

Tous les endpoints `/v1/*` exigent `Authorization: Bearer <key>` ou
`X-API-Key: <key>` lorsque `TTS_SERVER_API_KEYS` est défini.

### Requête batch

```json
{
  "language": "en",
  "model": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
  "model_revision": "fd4b254389122332181a7c3db7f27e918eec64e3",
  "consistent_voice": false,
  "reference_audio_b64": "<WAV de la voix, base64>",
  "reference_text": "Transcription exacte du WAV de référence.",
  "segments": [
    {"key": "Scene1_IntroEN", "text": "The kernel sits between hardware and programs."},
    {"key": "Scene2_SyscallEN", "text": "A system call crosses that boundary."}
  ]
}
```

- `model` et `model_revision` sont des contrôles optionnels : une valeur
  différente du modèle ou du commit chargé renvoie `409` (le message nomme le
  `TTS_SERVER_ENGINE` actif). Le client `qwen3-remote` les envoie toujours.
- `reference_audio_b64` fournit un WAV de référence en base64 pour tous les
  segments. **Obligatoire avec `qwen3`** (`422` sinon) : chaque segment clone
  cette référence fixe, sans ancrage sur un segment généré.
- `reference_text` : transcription exacte de la référence. `qwen3` s'en sert
  (mode ICL, meilleure qualité) et l'inclut dans la clé de cache ; sans elle,
  il bascule explicitement, avec un avertissement dans les logs, sur le clonage
  par empreinte vocale seule (`x_vector_only_mode`, qualité moindre). MOSS
  l'ignore.
- `consistent_voice` (MOSS) synthétise les segments dans l'ordre. Le WAV
  fourni, ou le premier segment généré, devient la référence des suivants. Le
  worker vidéo peut envoyer son premier segment local afin qu'une réparation
  conserve le même timbre.
- Une langue que le moteur ne parle pas renvoie `422` (pour `qwen3`, le
  message indique `TTS_SERVER_ENGINE=moss`).

### État d'un job (extrait)

```json
{
  "job_id": "8c1f…",
  "status": "completed",
  "model_revision": "cdd3b911b1585e3f2dbc7775ef10f9926f58850a",
  "segments": [
    {"key": "Scene1_IntroEN", "status": "done", "cached": false,
     "synthesis_profile_id": "8b1f…",
     "duration_seconds": 6.42, "wav_url": "/v1/jobs/8c1f…/audio/Scene1_IntroEN.wav",
     "mp3_url": "/v1/jobs/8c1f…/audio/Scene1_IntroEN.mp3"}
  ]
}
```

États d'un job : `queued | running | completed | failed`. États d'un segment :
`pending | running | done | failed`. `cached: true` indique que le WAV vient du
cache CAS durci, sans passage sur le GPU.

`mp3_url` reste exposé pour compatibilité, mais la synthèse ne produit aucun MP3.
La première requête vers cette URL encode le WAV canonique dans un fichier
temporaire, puis le publie par renommage atomique. Le pipeline vidéo PromptLoom
ne consomme que les WAV et n'encode qu'une fois, en AAC dans le MP4 final.

Chaque segment expose son `wav_url` dès qu'il atteint `done` : le client
n'attend pas la fin du batch. PromptLoom télécharge progressivement chaque WAV
dans `.wav.part`, valide le PCM16 mono 24 kHz complet, puis le publie par
renommage atomique. Une erreur terminale du serveur fait toujours échouer
explicitement le job vidéo.

### Fast-path du cache MOSS

Lorsque la référence vocale est déjà connue, les hits CAS sont matérialisés dès
l'admission du batch et leurs URLs deviennent immédiatement disponibles. Seuls
les misses entrent dans la FIFO GPU.

Sans référence explicite et avec `consistent_voice=true`, le premier segment
reste une barrière car son WAV détermine les clés suivantes. S'il est lui-même
un hit, il résout immédiatement cette référence et permet de tester le reste du
batch. Un batch entièrement en cache passe directement à `completed` et
n'augmente jamais `queue_depth`.

### Clé de cache durcie

Le `synthesis_profile_id` versionné couvre :

- les commits épinglés du modèle, du code distant et du codec ;
- le digest immuable de l'image et les versions du runtime ;
- le dtype et le backend d'attention résolus ;
- les paramètres de génération, de budget de tokens et de batching ;
- la langue, le texte exact, espaces compris, et le SHA-256 de la référence ;
- avec `qwen3`, la transcription de la référence (absente = mode empreinte) ;
- le format de sortie PCM.

Toute variation produit donc un cache miss froid au lieu de réutiliser un audio
ambigu. L'endpoint synchrone renvoie cet identifiant dans
`X-Synthesis-Profile-ID` ; `/healthz` expose l'identifiant moteur
`engine_profile_id`.

## Dans la stack racine (défaut)

`docker compose up -d --build` à la racine démarre ce service (`tts`, moteur
`qwen3`) avec le reste ; le worker le joint sur `http://tts:8100` et le port
n'est publié que sur `127.0.0.1:8100`. Sans GPU NVIDIA il tourne sur CPU. Sur
un hôte NVIDIA, une ligne dans le `.env` racine suffit pour que la même
commande réserve le GPU :

```text
COMPOSE_FILE=compose.yaml:apps/tts-server/compose.gpu.yaml
```

Pour faire tourner MOSS à la place (arabe, etc.) : `TTS_SERVER_ENGINE=moss` et
`VIDEO_API_VOICE_ENGINE=moss-remote` dans le `.env` racine, puis
`docker compose up -d --build` (l'image est reconstruite avec les dépendances
MOSS ; ~16 Go de poids, GPU conseillé).

## Déploiement autonome sur un serveur GPU

Pour servir d'autres machines (un portable qui déporte sa synthèse), lancer ce
dossier seul. Prérequis : pilote NVIDIA, Docker,
[nvidia-container-toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
VRAM : quelques Go pour Qwen3 1.7B en BF16 ; ~16-18 Go pour MOSS (≥ 24 Go
conseillés).

```bash
cd apps/tts-server
cp .env.example .env        # clé API, digest immuable, et :
echo 'COMPOSE_FILE=compose.yaml:compose.gpu.yaml' >> .env
docker compose up --build -d
docker compose logs -f tts  # suivre le téléchargement et le chargement
```

Ici le port `8100` est publié sur toutes les interfaces : garder
`TTS_SERVER_API_KEYS` non vide (sinon le serveur est ouvert à tout le réseau).
Pour MOSS, mettre `TTS_SERVER_ENGINE=moss` dans ce `.env` **avant** le build
(l'image n'embarque que les dépendances de son moteur).

Sans la ligne `COMPOSE_FILE`, le conteneur démarre quand même, sur CPU
(`device: cpu` dans `/healthz`). `compose.gpu.yaml` fixe aussi
`TTS_SERVER_BATCH_SIZE=4` : Qwen3 génère plusieurs segments de même voix en une
passe (API batch officielle, padding à gauche). Gain non mesuré sur le DGX :
valider l'audio, revenir à `1` en cas de doute.

Aucun accélérateur compilé (flash-attn) n'est installé : l'attention passe par
PyTorch SDPA, sur x86-64 comme sur arm64. Points à vérifier sur un DGX arm64
(DGX Spark / GB10) : que la roue `torch` installée depuis PyPI voie bien le GPU
(`device: cuda` dans `/healthz`) ; sinon installer `torch`/`torchaudio` depuis
l'index CUDA de PyTorch correspondant au pilote. `onnxruntime` et `sox`
(dépendances de `qwen-tts`) existent pour arm64.

Le premier démarrage résout le profil de synthèse (codec, processeur,
device/dtype/attention) dans le volume `tts_data` (`/data/hf-cache`) ; le
checkpoint lui-même est téléchargé et chargé à la **première synthèse**. Le
serveur est opérationnel dès le profile résolu, avec le modèle `idle` ; le
healthcheck ne limite plus le démarrage au téléchargement du checkpoint.

```bash
curl http://localhost:8100/healthz   # state: idle | loading | ready | error
```

Smoke test d'une synthèse réelle : la première requête après le boot (ou après
une période d'inactivité) attend le chargement du checkpoint, généralement
quelques minutes selon le réseau. Avec `qwen3`, la requête porte la voix :

```bash
VOICE=../video-api/voice-bank/narrator-en
REF=$(base64 < "$VOICE.wav" | tr -d '\n')
TXT=$(python3 -c "import json;print(json.load(open('$VOICE.json'))['reference_text'])")
python3 -c "import json,sys;print(json.dumps({'text':'Speech synthesis is up.','language':'en','reference_audio_b64':sys.argv[1],'reference_text':sys.argv[2]}))" "$REF" "$TXT" > /tmp/tts.json
curl -s -X POST http://localhost:8100/v1/tts \
  -H 'Authorization: Bearer <key>' -H 'Content-Type: application/json' \
  -d @/tmp/tts.json -o /tmp/test.wav
ffprobe /tmp/test.wav
```

## Connexion de video-api

Dans la stack racine, rien à configurer : `qwen3-remote` et
`http://tts:8100` sont les défauts. Pour déporter sur un serveur GPU autonome,
dans le `.env` racine de la machine qui exécute le worker :

```bash
VIDEO_API_TTS_SERVER_URL=http://<gpu-host>:8100
VIDEO_API_TTS_SERVER_API_KEY=<key>
# MOSS au lieu de Qwen3 (serveur lancé avec TTS_SERVER_ENGINE=moss) :
# VIDEO_API_VOICE_ENGINE=moss-remote
```

Si le serveur est inaccessible ou si le job TTS échoue, le job vidéo **échoue
avec une erreur explicite** dans `logs/voice.log`. Il n'existe aucun fallback
silencieux vers une autre voix.

## Configuration

Voir `.env.example`. Variables principales :

| Variable | Défaut | Rôle |
| --- | --- | --- |
| `TTS_SERVER_API_KEYS` | vide | Clés séparées par des virgules. Vide désactive l'authentification ; réseau de confiance uniquement. |
| `TTS_SERVER_ENGINE` | `qwen3` | `qwen3` ou `moss`. Un conteneur = un moteur. Sert aussi d'argument de build : l'image n'installe que les dépendances de ce moteur, donc en changer exige `docker compose up -d --build`. |
| `TTS_SERVER_MODEL` | vide | Vide = dépôt par défaut du moteur (`Qwen/Qwen3-TTS-12Hz-1.7B-Base` ou `OpenMOSS-Team/MOSS-TTS-v1.5`). Chargé à la demande, déchargé après la grâce d'inactivité. |
| `TTS_SERVER_MODEL_REVISION` | vide | Vide = commit épinglé du moteur (`fd4b2543…` ou `cdd3b9…`). Un autre dépôt exige son commit exact sur 40 caractères ; tags et branches refusés. |
| `TTS_SERVER_CODEC_MODEL` | `OpenMOSS-Team/MOSS-Audio-Tokenizer` | MOSS seulement : dépôt du codec chargé par le processeur MOSS. |
| `TTS_SERVER_CODEC_REVISION` | `3cd226…ba782` | Commit exact du codec sur 40 caractères. Tags et branches refusés. |
| `TTS_SERVER_IMAGE_DIGEST` | vide | Identité immuable de l'image déployée : `sha256:<64-hex>` ou `image@sha256:<64-hex>`. Recommandée pour isoler le CAS entre rebuilds ; vide, une identité constante est utilisée. |
| `TTS_SERVER_DEVICE` / `TTS_SERVER_DTYPE` | `auto` / `auto` | `auto` : CUDA si visible, sinon CPU ; BF16 dans les deux cas. |
| `TTS_SERVER_MAX_NEW_TOKENS` | `4096` | Plafond absolu. Un plafond par segment est aussi dérivé de la longueur du texte. |
| `TTS_SERVER_BATCH_SIZE` | `1` (`4` via `compose.gpu.yaml`) | Segments de même référence par passe. Augmenter prudemment et valider l'audio. |
| `TTS_SERVER_JOB_TTL_HOURS` | `48` | Délai avant purge des jobs terminaux et de leurs WAV. |
| `TTS_SERVER_CACHE_TTL_DAYS` | `30` | Rétention du cache WAV ; `0` le conserve indéfiniment. |
| `TTS_SERVER_MODEL_IDLE_SECONDS` | `900` | Grâce d'inactivité : après ce délai sans synthèse, le checkpoint est déchargé de la VRAM et rechargé à la demande. `0` garde le modèle chaud en permanence (ancien comportement). |
| `TTS_SERVER_FAKE_ENGINE` | `0` | `1` active le moteur de test, sans GPU ni Torch. |

## Voix par défaut (VoiceDesign)

Les narratrices `narrator-<langue>` de `apps/video-api/voice-bank` sont des voix
synthétiques produites par la variante VoiceDesign de la même famille
(Apache-2.0) : aucune voix réelle n'est clonée. `scripts/design_voice.py`
refait une voix à partir d'une description et d'un texte, et écrit la paire
`<id>.wav` + `<id>.json` au format de la banque de voix (avec `reference_text`).
Il télécharge `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` (~4,5 Go, commit épinglé)
et tourne dans l'image du serveur :

```bash
docker compose run --rm -v "$PWD/apps/video-api/voice-bank:/out" tts \
  python /app/scripts/design_voice.py --voice-id narrateur-fr --language fr \
    --description "Voix masculine posée, la quarantaine, timbre chaud" \
    --text "Bonjour. Aujourd'hui, nous allons voir comment un programme parle au noyau." \
    --out-dir /out
```

Sans GPU NVIDIA (Mac), ajouter `--device cpu` (lent). Le script tourne dans l'image `qwen3` uniquement. Pour
*régénérer* une voix existante, `--force` réécrit la paire ; comme le cache
audio par segment de video-api est fingerprinté sur le chemin du WAV, préférer
un nouvel id si des jobs en cours utilisent l'ancienne voix.
Ce script n'a pas encore été exécuté contre le vrai modèle (il est testé avec un
modèle factice). Les huit voix livrées ont été générées avec le portage MLX du
même modèle (`mlx-audio`, sur Mac) ; leur `.json` garde la description, la
graine et le runtime utilisés, et chaque transcription a été vérifiée par
reconnaissance vocale.

## Tests

```bash
cd apps/tts-server
docker compose run --rm test
```

Ou localement sans Docker ni GPU, avec le moteur factice :

```bash
uv venv && uv pip install -e '.[test]' && uv run pytest -q
```

## Notes d'exploitation

- Le GPU est sérialisé : une synthèse à la fois, avec file et verrou.
  `queue_depth` ne compte que les jobs avec des misses non résolus. Les jobs
  entièrement en cache contournent la file.
- `VIDEO_API_WORKER_CONCURRENCY=1` correspond à cette sérialisation. Une
  concurrence supérieure ajoute simplement les misses à la file du serveur.
- Un job interrompu par un redémarrage devient
  `failed: interrupted by server restart`. Le job vidéo échoue alors
  clairement, sans réparation LLM (comme pour un serveur injoignable ou un
  `409`/`422`). Un nouveau job réutilise les segments du CAS
  (voir ci-dessous).
- L'échantillonnage MOSS est stochastique : le cache stabilise aussi les prises
  vocales entre réparations. Sans `TTS_SERVER_IMAGE_DIGEST` immuable, l'identité d'image est une
  constante (`unpinned-sha256:…`) : le CAS survit aux redémarrages, mais ne
  distingue pas deux builds de l'image qui auraient les mêmes révisions de
  modèle et les mêmes versions torch/transformers/qwen-tts. Fixe le digest pour
  isoler les rebuilds.
- Un segment dont l'audio atteint 95 % de son propre budget de tokens
  (`estimate_new_tokens`, soit ~20 s au minimum) est un modèle qui ne s'arrête
  pas : le job échoue (`failed`) et rien n'est mis en cache. Un narrateur
  chinois sous ~3,5 caractères/s pourrait déclencher ce garde à tort.
- Une clé de segment `reference` est refusée (`422`) : elle écraserait la voix
  de référence du job.
- `flash-attn` est optionnel et absent de l'image (il se compile). Sans lui, le
  moteur utilise PyTorch SDPA.
- Une image = un moteur. `qwen-tts==0.1.1` épingle `transformers==4.57.3`,
  alors que le code distant MOSS épinglé importe des API de transformers 5 :
  les deux ne cohabitent pas. L'argument de build `TTS_SERVER_ENGINE` (passé
  par Compose depuis la même variable) choisit l'extra installé (`qwen3` ou
  `moss`). Une image construite pour l'autre moteur échoue dès le démarrage
  (`/healthz` en `503`, message « Rebuild it… ») au lieu d'échouer au premier
  segment.
- Le modèle vit en VRAM seulement quand il sert une synthèse. Après
  `TTS_SERVER_MODEL_IDLE_SECONDS` sans génération, il est déchargé (GC +
  `torch.cuda.empty_cache()`) ; le profil de synthèse et les clés CAS
  survivent au déchargement, donc un réemploi ne re-synthétise que les vrais
  misses. Un chargement à la demande (dont le premier après le boot) peut
  prendre quelques minutes. Le worker vidéo attend tant que le serveur répond,
  quelle que soit sa lenteur ; `VIDEO_API_TTS_SERVER_TIMEOUT` (défaut 3600 s)
  borne seulement la durée pendant laquelle le serveur peut rester injoignable
  en cours de job. La durée totale est bornée par
  `VIDEO_API_COMMAND_TIMEOUT_SECONDS` (8 h) côté worker.
