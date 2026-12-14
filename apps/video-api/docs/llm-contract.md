# LLM Contract

L'API supporte n'importe quel endpoint compatible OpenAI, configure par :

```text
OPENAI_BASE_URL
OPENAI_API_KEY
OPENAI_MODEL
```

Le worker utilise le format Chat Completions.

## Objectif du LLM

Le LLM ne doit pas rendre la video directement.

Il doit produire un blueprint structure qui decrit :

- quoi enseigner ;
- quelles scenes creer ;
- quelle duree cible respecter ;
- quelle narration lire ;
- quelle composition visuelle suggerer par scene (`layout`, indicatif) ;
- quels beats visuels synchroniser avec la narration ;
- quelles sources du dossier fourni soutiennent chaque scene (`source_ids`).

Le code Manim est ensuite ecrit, scene par scene, par une seconde etape d'authoring LLM
(`scene_coder`, guidee par `manim-skill.md`) qui produit du vrai Manim (LaTeX, axes, code,
diagrammes). Si une scene generee echoue (securite AST, syntaxe, compilation), le worker
retombe sur un template deterministe pour cette scene uniquement.

## Format attendu

Le LLM doit retourner un objet JSON :

```json
{
  "title": "What Is A Derivative?",
  "theme": "math",
  "slug": "what-is-a-derivative",
  "target_duration_seconds": 240,
  "subject_area": "math",
  "difficulty": "intro",
  "audience": "STEM learners meeting calculus for the first time.",
  "teaching_goal": "Explain a derivative as an instantaneous rate of change.",
  "learning_objectives": [
    "Connect average rate of change to instantaneous rate.",
    "Explain why the limit process creates a tangent slope."
  ],
  "style_notes": "Dark academic style, stable diagrams, clear arrows, one active concept at a time.",
  "scenes": [
    {
      "key": "Scene1_HookEN",
      "title": "The changing quantity",
      "duration_seconds": 30,
      "layout": "concept_map",
      "text": "A derivative begins with a simple question: how fast is something changing right now?...",
      "visual_intent": "Build a concept map from changing quantities to the question of instant rate.",
      "source_ids": ["src_01", "src_03"],
      "beats": [
        {
          "key": "question",
          "at": 0.08,
          "text_hint": "how fast is something changing",
          "visual_action": "Reveal the central question and connect it to example quantities."
        }
      ]
    }
  ]
}
```

## Validation

Le blueprint est valide par Pydantic.

Regles principales :

- `slug` en kebab-case minuscule.
- le nombre de scenes suit la duree : le prompt (`duration_policy.scene_count`)
  demande une scene toutes les 20 a 25 secondes (`timing.scene_count_range`,
  minimum 3 : 7-9 a 180 s, 12-15 a 300 s, 24-30 a 600 s, 36-45 a 900 s) ; le
  schema accepte une fenetre plus large, une scene toutes les 12 a 30 s
  (`timing.accepted_scene_count_range`, 75 scenes au plus). En deux passes, le
  plan qui sort de cette fenetre est redemande une fois avec l'erreur.
- Manim ecrit tout le blueprint en un seul appel : son nombre de scenes garde le
  plafond historique de 14 (`timing.MANIM_SCENE_CAP`), au-dela la reponse ne
  tiendrait plus dans `VIDEO_API_LLM_MAX_TOKENS`. Une video Manim longue a donc
  des scenes plus longues : le prompt en demande assez pour rester sous 70 s par
  scene (13-14 scenes a 900 s), le schema accepte jusqu'a 75 s par scene
  (`timing.manim_scene_range`). Toute duree de 20 a 900 s reste faisable.
- une scene Remotion dure 45 s au plus (`timing.MAX_SCENE_SECONDS`) ; la
  normalisation ramene une duree planifiee plus longue a 45 s.
- par defaut, une video vise 240 secondes.
- `subject_area` vaut `math`, `physics`, `cs`, `biology`, `chemistry`, `engineering` ou `general_stem`.
- `difficulty` vaut `intro`, `intermediate` ou `advanced`.
- `learning_objectives` contient 1 a 5 objectifs concis.
- chaque scene a un `duration_seconds` coherent avec la duree cible.
- chaque scene choisit une primitive visuelle approuvee : `concept_map`, `process_flow`, `layered_system`, `timeline`, `equation_transform`, `graph_plot`, `comparison_table`, `cycle_diagram`, `spatial_model`, `recap_map`.
- chaque scene a une cle du type `Scene1_HookEN`.
- les numeros de scenes doivent etre ordonnes.
- chaque scene a 3 a 8 beats.
- les beats sont ordonnes par `at`.
- `at` est un ratio entre `0.0` et `1.0`.
- le dernier beat utile doit etre au moins vers `0.75`.
- `source_ids` ne peut contenir que des identifiants du `research_context` ; le
  worker supprime toute reference inventee.

## Contexte de production et de recherche

Le prompt recoit deux objets controles par le worker :

- `production_context` : mode, moteur, politique de medias, captions et promesse
  de livraison ;
- `research_context` : extraits bornes et IDs stables produits par Tavily ou Exa.
  Quand le job porte un `document_id`, il contient aussi `document` (titre,
  resume), les sections du PDF comme sources `doc_NN` (budget
  `VIDEO_API_DOCUMENT_PROMPT_CHARS`) et, pour Remotion seulement, `figures` :
  `id` (`fig_NN`), legende, page, ratio, et si l'analyse vision a tourne une
  description et des `regions` (`r1`...). Les regles changent alors : la video
  explique CE document, fidelement, avec sa terminologie.

Le modele ne doit jamais inventer une URL. Pour `ImageScene` et
`FootageScene`, il fournit seulement un `asset_query` semantique. Le worker
resout le media, remplace la prop par un chemin local et ecrit la provenance.
Pour `FigureScene`, il fournit un `figure_id` de la liste et des `callouts`
(`label`, `region?`). Le worker copie la figure, calcule les cadres depuis les
regions connues et ignore toute region inventee ; un `figure_id` inconnu
retombe sur `BulletScene`.

## Python Manim genere, mais sous garde-fous

Le LLM ecrit maintenant du vrai Manim par scene (pour la variete et le LaTeX), mais on
encadre le risque (code fragile ou dangereux : imports invalides, acces fichier/reseau,
scenes qui ne compilent pas) :

- LLM -> blueprint JSON structure ; Pydantic valide le JSON.
- `scene_coder` -> corps de `construct()` par scene, guide par `manim-skill.md`.
- `validate_scene_ast_security` : rejette imports interdits (`os`, `subprocess`, ...),
  `eval`/`exec`/`open`, et tout import hors liste blanche.
- `_validate_body_contract` : impose le contrat de synchro (`begin_sync` / `play_until` /
  `finish_sync`, pas de `self.wait`/`self.time`).
- `validate_scene_names` : rejette les noms indefinis (symbole Manim hallucine type
  `GlowDots`, helper inexistant) en les comparant a `dir(manim)` + helpers + locaux.
- `smoke_render_scene` : rend une frame de la scene isolee (`manim -ql -s`) pour prouver
  que `construct()` s'execute vraiment — attrape `NameError`, mauvais arguments, erreurs
  LaTeX, avant le render global. Desactivable via `VIDEO_API_SCENE_CODER_SMOKE_RENDER=0`.
  Ces deux checks ne tournent que la ou manim est installe (worker Docker).
- boucle de reparation par scene (`VIDEO_API_SCENE_CODER_ATTEMPTS`), puis fallback template
  deterministe si la scene ne passe toujours pas. C'est ce filet qui garantit qu'une scene
  fautive ne fait pas echouer tout le job (`failed_render`).
- `validate_static_video_source` + `py_compile` avant tout rendu.

Pour forcer l'ancien comportement 100% deterministe : `VIDEO_API_SCENE_CODER_ENABLED=0`.

## Reparation

Si le blueprint est invalide ou si une etape echoue, le worker peut appeler le LLM en mode reparation.

Il fournit :

- prompt original ;
- blueprint precedent ;
- type d'erreur ;
- message d'erreur.

Le nombre de tentatives est controle par :

```text
VIDEO_API_MAX_REPAIR_ATTEMPTS=2
```

La famille de l'erreur vient de l'etape qui a echoue, pas du message. Seule
une erreur de narration ou de duree (blueprint invalide, video finale trop
courte ou figee, revue visuelle, `MotionQualityError`) peut reecrire une
narration. Toute autre erreur (code de scene, rendu, voix, assemblage) garde la
narration mot pour mot ; si elle ne nomme aucune scene, le blueprint revient
inchange et la tentative suivante relance l'etape echouee, puis le job echoue
avec cette erreur si elle se reproduit.

Remotion : une reparation ne redemande jamais tout le blueprint en un appel
(au-dela d'environ 6 scenes la reponse serait tronquee). Si le blueprint
precedent est valide, son plan est garde et ses scenes sont reecrites une par
une, en parallele (`VIDEO_API_LLM_PARALLEL`), avec l'erreur : seulement les
scenes que l'erreur nomme (`Scene4_...EN`), sinon toutes (erreur de narration
ou de duree seulement). Les autres scenes restent identiques, donc leur voix en
cache est reutilisee. Une `MotionQualityError` (melange de composants) ou un
blueprint jamais valide refait le plan puis toutes les scenes par la generation
en deux passes. Un plan hors de la fenetre de scenes apres ses 2 essais fait
echouer la passe tout de suite. Le repli en une passe n'est tente que si
toutes les scenes tiennent dans une reponse (`VIDEO_API_LLM_MAX_TOKENS // 1200`
scenes, soit les cibles de moins de 175 s par defaut) ; sinon l'erreur de la
passe en deux temps remonte telle quelle. La reparation Manim reste un appel
unique, borne par le plafond de 14 scenes ci-dessus ; hors erreur de narration,
elle recopie la narration precedente.

Un job a un budget d'appels LLM (`llm_call_budget`) : 10 par scene planifiee
plus 30, soit 330 a 600 s. Il compte tous les appels du job (`llm_usage`, toutes
tentatives confondues) ; au-dela, le prochain appel du blueprint, de la
reparation ou de la traduction fait echouer le job avec un message explicite,
sans nouvelle reparation.

Pas de reparation quand le fournisseur refuse la requete elle-meme (HTTP 401,
403 ou 404 : cle invalide ou expiree, droits, modele ou URL inconnus) : le job
echoue tout de suite en `failed_generation` (`LLMConfigurationError`), avec un
message qui demande de verifier `OPENAI_API_KEY`, `OPENAI_BASE_URL` et
`OPENAI_MODEL`. Les erreurs transitoires (429, 5xx, timeout) gardent les
nouveaux essais du client et la reparation. Une reponse coupee par
`VIDEO_API_LLM_MAX_TOKENS` (`finish_reason=length`) leve une erreur explicite au
lieu d'un JSON tronque.

## Traduction d'un batch

Une langue secondaire traduit le blueprint maitre par groupes de scenes
(`VIDEO_API_LLM_MAX_TOKENS // 1200` scenes par appel, 6 par defaut), en
parallele (`VIDEO_API_LLM_PARALLEL`) : une video de 10 min (24 a 30 scenes)
fait 4 a 5 appels. La structure est recopiee du maitre (cles, composants,
durees, props) : de la traduction, seules les chaines affichables des props
sont reprises (titres, libelles, legendes, puces), sur les cles du maitre ; le
code, les commandes, les identifiants, `figure_id`, les nombres, formules,
icones et couleurs restent ceux du maitre. Un groupe qui change le nombre de
scenes, d'items ou d'ancres est redemande (`VIDEO_API_BLUEPRINT_SCENE_ATTEMPTS`)
puis fait echouer la traduction. Une ancre absente de la narration traduite est
redemandee, puis gardee et tracee dans `degradations` (l'item retombe sur son
timing par defaut).

Une traduction qui echoue (groupe en echec ou blueprint traduit invalide) n'est
jamais reparee : la tentative suivante du job retraduit le maitre, et le job
echoue clairement si l'echec persiste. Il en va de meme pour toute autre erreur
d'un job secondaire, Manim comme Remotion : aucune langue secondaire ne
replanifie un contenu different.

## Conseils pour choisir un modele

Le modele doit etre bon en :

- JSON strict ;
- structuration pedagogique ;
- anglais narratif ;
- decomposition scene par scene ;
- description visuelle concrete.

Si le modele ne respecte pas bien le JSON, essayer :

```text
VIDEO_API_LLM_RESPONSE_FORMAT=json_object
```

seulement si l'endpoint le supporte.

## Mode fake

Pour tester sans LLM :

```text
VIDEO_API_FAKE_LLM=1
```

Le worker utilise alors un blueprint local deterministe.

## Contrat vision (revue visuelle)

Quand `VIDEO_API_VISION_ENABLED=1`, le worker appelle un second modele (vision) via le meme endpoint OpenAI-compatible.

### Entree

Un seul message utilisateur multimodal contenant :

1. Un bloc texte :
   - contexte JSON avec la liste des scenes : `scene_key`, `narration`, `visual_intent`, `active_beat`, `timestamp_seconds`.
   - instruction de notation (5 dimensions).
2. N blocs `image_url` (base64 PNG), un par scene, dans le meme ordre que la liste.

### Sortie attendue

Un objet JSON strict :

```json
{
  "scene_scores": [
    {
      "scene_key": "Scene1_HookEN",
      "dimensions": {
        "narration_match": 8,
        "readability": 9,
        "framing": 10,
        "density": 7,
        "not_blank": 10
      }
    }
  ],
  "issues": [
    {
      "scene_key": "Scene1_HookEN",
      "dimension": "readability",
      "severity": "blocker",
      "message": "Label clipped at right edge",
      "suggestion": "Shorten label to under 35 characters"
    }
  ],
  "summary": "Synthese courte en une phrase."
}
```

Chaque dimension est notee de 0 a 10. Les severites valides sont `blocker`, `major`, `minor`.

### Decision pass/fail (cote Python, pas LLM)

Le worker calcule :

```
score_scene = 10 * (narration_match*0.35 + readability*0.20 + framing*0.20 + density*0.15 + not_blank*0.10)
score_global = moyenne des scores de scene
passed = (score_global >= VIDEO_API_VISION_MIN_SCORE) ET (aucune issue severity=blocker)
```

Si `passed=False` : le `repair_hint()` (liste des issues blocker/major par scene) est injecte comme message d'erreur dans le prompt de reparation `repair_blueprint`.
