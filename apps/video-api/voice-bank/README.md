# Banque de voix (Qwen3-TTS, MOSS-TTS)

Ce dossier est monté en lecture seule dans les conteneurs `api` et `worker`
(`/data/voices`, configurable via `VIDEO_API_VOICE_BANK_DIR`). Chaque WAV
déposé ici devient une voix sélectionnable par requête quand le moteur vocal
est `qwen3-remote` (défaut), `moss` ou `moss-remote` : le modèle clone le
timbre du WAV de référence.

## Voix livrées

`narrator-<langue>` (zh, en, de, fr, ru, pt, es, it) : une narratrice calme,
native de chaque langue, **synthétique** (créée par Qwen3-TTS VoiceDesign à
partir d'une description, aucune personne réelle clonée ; détails et graine
dans chaque `.json`, script : `apps/tts-server/scripts/design_voice.py`). Avec
`qwen3-remote`, un job sans champ `voice` prend `narrator-<langue du job>`
(`VIDEO_API_QWEN3_TTS_VOICE=narrator-{language}`). Chaque `reference_text` a
été vérifié par reconnaissance vocale.

## Format

- `<voice-id>.wav` — obligatoire. 5 à 20 secondes de parole propre suffisent.
  `voice-id` = lettres/chiffres/`-`/`_` (max 64 caractères), c'est la valeur à
  passer dans le champ `voice` de `POST /v1/videos`.
- `<voice-id>.json` — optionnel, métadonnées affichées par `GET /v1/voices` :

```json
{
  "label": "Sarah — femme (FR)",
  "description": "Voix féminine posée, adaptée aux explications techniques.",
  "languages": ["fr", "en"],
  "reference_text": "Transcription exacte du WAV de référence."
}
```

`languages` omis = la voix est proposée pour toutes les langues (le clonage est
multilingue). `reference_text` doit être la **transcription exacte** du WAV :
Qwen3 s'en sert à chaque segment (mode ICL) ; sans elle, il bascule, avec un
avertissement dans les logs, sur un clonage par empreinte vocale seule, de
qualité moindre. MOSS l'utilise seulement si le modèle local en a besoin.

## Notes

- Qwen3 clone la même référence fixe pour chaque segment de la vidéo.
- Sans voix sélectionnée, MOSS reste en timbre « libre » : le premier segment
  échantillonne une voix non déterministe, clonée ensuite sur le reste de la
  vidéo. Déposer une référence ici est le seul moyen de fixer le timbre.
- Le cache audio par segment est fingerprinté sur le chemin de la référence :
  remplacer le *contenu* d'un WAV en gardant le même nom ne réinvalide pas les
  segments déjà synthétisés — renommez le fichier (nouvel id) dans ce cas.
- Ne rien mettre d'autre que des paires WAV/JSON ici ; pas de données de jobs.
