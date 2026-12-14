# Moteur de rendu Remotion (video-api)

Moteur de rendu par défaut (`VIDEO_API_RENDER_ENGINE=remotion`, valeur par défaut
du code). Une requête API → un blueprint LLM → TTS → rendu Remotion → assemble
ffmpeg → vérif → MP4. Manim reste disponible sur demande : `render_engine: "manim"`
dans la requête ou `VIDEO_API_RENDER_ENGINE=manim` côté serveur.

## Principe : même couture que Manim

Le pipeline shell-out sur des scripts d'un `video_dir`. Le moteur Remotion écrit le
**même contrat** que Manim ; seul `render_en.sh` change. Voice / assemble / verify /
visual_review sont partagés (`pipeline/engine.py` sélectionne le moteur, le reste de
`production.py` est commun).

```
video_dir/
  segments_en.json      # {segments:[{key,title,text}]}  -> generate_voice_en.py (Chatterbox)
  generate_voice_en.py  # copié à l'identique -> audio/en/durations.json + voiceover_en.wav PCM16
  scenes_map.json       # {fps, direction, scenes:[{key, component, custom, props}]} (ordonné)
  build_video_json.py   # durations.json + scenes_map.json -> video.json
  render_en.sh          # build video.json, injecte l'entrée par job, npx remotion render -> final/<slug>-en-silent.mp4
  assemble_en.sh        # partagé avec Manim : mux silent + voiceover -> final/<slug>-en-final.mp4
  remotion_scenes/*.tsx # composants Custom générés (scene-coder)
  jobScenes_index.ts    # re-exporte les Custom -> COMPONENTS
```

`durationInFrames` par scène = `round(durations[key] * render_fps)` (fps configurable,
défaut **30** via `VIDEO_API_RENDER_FPS`). Le rendu est **silencieux**
(`embedAudio:false`) ; `assemble_en.sh` muxe la voix off globale.

## Blueprint (contrat LLM)

`schemas.RemotionBlueprint` / `RemotionScene`. Champs miroir de Manim (key ordonnée
`Scene1_…EN`, `title`, `narration`, `duration_seconds`) + `component` + `props` +
`visual_intent` + `source_ids`. Les gates de durée/narration sont partagées avec Manim via
`video_api.timing` : un blueprint qui valide ici a assez de narration pour passer
`verify_mp4`. Prompt + normalisation : `pipeline/remotion_blueprint.py`
(`expr → points` échantillonnés en sandbox, clamp des ranges, alias de champs).

### Rythme : pas de diaporama commenté

- **Nombre de scènes** : une scène toutes les 20 à 25 s, à toute durée
  (`duration_policy.scene_count`, voir `llm-contract.md`), 45 s au plus par scène.
  En deux passes, chaque scène est un appel LLM (parallélisés par
  `VIDEO_API_LLM_PARALLEL`, 3 par défaut) : une vidéo de 10 min fait 1 appel de
  plan + 24 à 30 appels de scène, contre 1 + 9 à 14 avant.
- **Ancres réparties** (`validate_scene_payload`) : une scène à 2 ancres ou plus
  est rejetée s'il reste plus de 12,5 s de narration estimée après sa dernière
  ancre (mots restants à `timing.ESTIMATION_WPM`). Sinon l'image se figeait
  pendant que la voix continuait. Une phrase de conclusion naturelle passe.
  La recherche d'ancre suit l'écriture de la narration : latin par le même
  appariement que l'audio aligné ; arabe et autres écritures par mots entiers
  normalisés (NFKC, sans harakat ni tatweel) ; CJK/thaï par caractères.
- **Arabe et CJK** : l'aligneur ne garde que l'alphabet latin, ces narrations
  n'ont donc pas d'horodatage de mots. Leurs repères restent au timing par
  défaut (les quelques mots latins, « TCP », « 1991 », ne sont pas utilisés).
- **Libellés courts** : un libellé d'item (puces, couches, étapes, nœuds,
  colonnes, annotations, barres) de plus de 12 mots alphabétiques (opérateurs
  et nombres exclus), ou de plus de 20 caractères CJK/thaï, est rejeté comme
  phrase recopiée. QuoteScene sans citation,
  SplitFocusScene sans deux panneaux valides et ZoomNarrative/NetworkMap à moins
  de 2 items sont aussi renvoyés au LLM au lieu de tomber en silence sur une liste.
- Ces rejets passent par les nouveaux essais existants
  (`VIDEO_API_BLUEPRINT_SCENE_ATTEMPTS`). Après le dernier essai, la scène est
  gardée et tracée dans `degradations` ; si la normalisation doit inventer une
  liste, elle prend les 5 premiers mots de chaque phrase (« … »), jamais la
  phrase entière, et l'écrit aussi dans `degradations`.
- **Mesure** : `report.json` → `rhythm` (voir `advanced-production.md`).

### Palette de composants testés (`remotion/src/scenes/data/scenes.tsx`)

| Composant            | Props clés |
|----------------------|------------|
| `TitleScene`         | `title, subtitle?, accent?` (carte de section ; jamais en scène 1) |
| `BulletScene`        | `title, bullets[2-5], icons?, caption?, accent?` (avec icônes : liste d'un côté, grand médaillon de l'icône en cours de l'autre) |
| `FormulaScene`       | `title, formulas[1-3] (LaTeX/KaTeX), caption?` |
| `CodeScene`          | `title, code, lang, codeTitle?, caption?` ; `lang` parmi `python, c, cpp, bash, tsx, javascript, typescript, sql, rust, go, java, json, yaml` (coloration), tout autre langage s'affiche en texte brut |
| `PlotScene`          | `title, expr|points|curves[{expr\|points,label,dash?,color?}], markers?[{x,y,label?,guides?}], xRange, yRange? (omit → auto-fit), sweep?, area?, xLabel?, yLabel?` |
| `DiagramScene`       | `title, nodes[{id,label,x(-6..6),y(-3..3),color?}], edges[{from,to,label?}]` |
| `ComparisonScene`    | `title, left{label,items[2-5]}, right{label,items[2-5]}, caption?` |
| `LayeredSystemScene` | `title, layers[{label,sub?,color?}][2-5], caption?` |
| `TimelineScene`      | `title, steps[{label,sub?}][2-5], caption?` |
| `TerminalScene`      | `title, command, output?, caption?` |
| `MemoryScene`        | `title, cells[{label?,sub?,color?,highlight?}][≤12], cols?(1-6), caption?` |
| `FlowScene`          | `title, stages[{label,sub?}][2-5], caption?` (paquet qui traverse) |
| `BarChartScene`      | `title, bars[{label,value,color?}][2-6]` ou groupé `groups[2-6]` + `series[{label,values[],color?}][1-4]` (légende auto), `unit?, caption?` ; une barre (ou un groupe) par ancre ; bascule en barres horizontales si les libellés sont longs |
| `CounterScene`       | `title, value, prefix?, suffix?, label?, decimals?, caption?` |
| `QuoteScene`         | `quote, author?, accent?` (citation plein écran mot-à-mot) |
| `SplitFocusScene`    | `title?, left{kind,…}, right{kind,…}, caption?` ; kinds: `code\|plot\|formula\|bullets\|terminal` |
| `ZoomNarrativeScene` | `canvas[{id,label,x(-6..6),y(-3..3),sub?,detail?}], path?, accent?` (caméra zoom/pan) |
| `NetworkMapScene`    | `nodes[{id,label,group?}], links[{a,b,label?}]` (positions auto-calculées en Python) |
| `ImageScene`         | `title, asset_query` puis `src` local, `motion?, credit?` |
| `FootageScene`       | `title, asset_query` puis `src` local, `mediaDurationSeconds, credit?` |
| `FigureScene`        | `title, figure_id, callouts[{label, region?}][1-5], caption?` puis `src` local, `aspect`, `credit`, `callouts[].box` (figure d'un PDF envoye, jamais rognee ; zoom + projecteur sur la zone de chaque annotation ; annotations en une seule rangée pour une figure large ; le préfixe « Fig. N — » de la légende est retiré, le crédit le porte déjà) |

### Mise en page : le texte s'adapte à sa boîte

Les libellés viennent du LLM, leur longueur est inconnue : aucune scène de la
palette ne donne une taille fixe à un texte placé dans une boîte fixe.
`remotion/src/style/fit.ts` mesure le texte (canvas, même Chromium et même pile
de polices que le DOM) et `fitText`/`fitTogether` renvoient la plus grande
taille, bornée, à laquelle il tient dans la largeur sur N lignes ; `FitText`
(primitives) l'applique. `TitleBar` tient toujours sur une ligne, `Caption` sur
deux lignes équilibrées, un enfant texte de `Card` est ajusté automatiquement.
Les scènes placent leur contenu dans la bande libre entre le titre et la
légende (`STAGE_TOP`/`stageBottom`).

Échelle vidéo, pas diapositive : les plafonds typographiques (`fontSize` dans
`tokens.ts` : texte 40, légende 32, titres 48/72 px à 1080p) et les bornes de
chaque scène visent la lecture sur téléphone ; le contenu occupe la bande
entière (courbes, grilles mémoire, couches, frises, barres, figures). Les nœuds
de `DiagramScene` sont recentrés et étirés (×1,7 max par axe) pour remplir la
bande quand le LLM les a groupés au milieu. Formules et code sont dimensionnés
d'après leur longueur (le code ne revient jamais à la ligne).

Titre de scène : `TitleBar` est un titre compact en haut à gauche (à droite en
RTL). Chaque scène de la palette passe à `Shell` le moment d'apparition de son
premier visuel (`reveal0`, en général son premier cue) : tant que rien n'est
encore montré, le titre occupe le cadre en grand, centré, puis glisse à sa place
quand le visuel arrive. Une scène ne s'ouvre donc plus sur une scène vide pendant
que la narration l'introduit. En dessous d'environ 1,1 s d'avance, le titre part
directement à sa place.

Durée des apparitions : le début d'une apparition suit la narration (cue, en
fraction de scène), mais sa durée est plafonnée en secondes (`w(frac, maxSec)`
de `useP`, 0,7 s par défaut). Une fenêtre `p..p+0.1` durait 6-7 s dans une scène
d'une minute : l'élément restait presque transparent et le cadre paraissait vide. Nœuds de `DiagramScene` dimensionnés à
leur libellé (bornés par le voisin), flèches arrêtées au bord des cartes (pointe
visible) et libellés d'arêtes affichés ; libellés de `TimelineScene`/`FlowScene`
bornés à leur emplacement ; colonnes de `ComparisonScene` dimensionnées au
contenu et centrées.

Caméra qui suit la voix (`remotion/src/style/camera.ts`) : le mécanisme de
`FigureScene` (keyframes par cue, `translate + scale`, déplacement adouci,
cadre borné à la zone de rendu) est partagé avec les scènes palette. Un
mouvement dure 0,8 s dans une scène palette quelle que soit sa longueur (au
plus 10 % d'une scène très courte) ; dans `FigureScene`, 12 images de part et
d'autre du cue, entre 1,5 % et 5 % de la scène.
`DiagramScene`, `NetworkMapScene` (nœud + voisins déjà montrés),
`TimelineScene`, `FlowScene` (étape atteinte par le jeton), `MemoryScene`
(cellule citée), `LayeredSystemScene` (centre de la couche), `ComparisonScene`
(colonne) et `BulletScene` en colonne unique (puce avec la précédente) cadrent
l'élément qui vient d'apparaître à chacun de ses cues, puis reviennent au plan
large ~6 s après le
dernier (au plus tard 1,2 s avant la fin). Cues à moins de 4 s : un seul cadre
qui les englobe ; cadre tenu plus de 10 s : retour au plan large à mi-chemin.
Plan large (`baseShot`) : le contenu final de la scène (union de ses boîtes)
est centré et agrandi pour occuper ~0,86 de la largeur ou ~0,72 de la hauteur
de la bande (×1,7 au plus ; identité s'il remplit déjà la bande). Les scènes
en rangée, limitées par la largeur, agrandissent plutôt leurs éléments quand
ils sont peu nombreux : cartes et texte de `DiagramScene` jusqu'à ×1,6 selon
l'écart entre voisins d'une même rangée, `TimelineScene` et `FlowScene`
jusqu'à ×1,45 selon le nombre d'étapes, items de `ComparisonScene` jusqu'à
60 px tant que la grille tient dans ~3/4 de la hauteur ; leurs cadres par cue
zooment d'autant moins. `BulletScene` prend la plus grande taille (≤ 54 px)
qui tient en largeur et en hauteur, puis le plan large l'agrandit ; aucun
cadre n'y dépasse ~96 px de texte.
Choix du cadre (`frameSubject`) : le sujet est centré dans la bande visible
(la vue peut déborder de la bande, elle ne montre alors que du fond) et occupe
environ 0,42 de sa largeur (au plus 0,62 de sa hauteur), zoom d'au moins ×1,12
au-delà du plan large et d'au plus ×2,2. Aucune boîte ni aucun texte visible pendant le cadre n'est coupé par le
bord : une boîte traversée rejoint le sujet si un zoom utile reste possible,
sinon le zoom change jusqu'à la laisser nettement dedans ou dehors ; à défaut,
plan large. Seule la bande de contenu zoome, découpée entre titre et légende ;
le fond ne bouge pas. Sans cue, avec moins de deux cadres, ou si
aucun cadre n'est retenu (scène trop courte), la scène reste fixe sur son plan
large ; sans transformation ni découpe si celui-ci est l'identité. Pas de caméra pour `CodeScene`,
`FormulaScene`, `TerminalScene`, `PlotScene`, `BarChartScene`, `SplitFocusScene`
(texte pleine largeur ou géométrie calculée dans le composant). Les fenêtres
d'animation construites à partir d'un cue (`beat`/`appear`/`dimAt`/`tailFade`)
deviennent un échelon au lieu de lever l'erreur Remotion quand elles
s'effondrent (cue tardif).

Côté Python, `normalize_remotion_blueprint` ne coupe plus un libellé au milieu
d'un mot : `_clip` coupe au dernier mot entier avec « … » et ses bornes sont
larges (libellé de barre 40 caractères, légende 160), le rendu se chargeant de
l'ajustement. Toute couleur hexadécimale d'un blueprint (`color`, `accent`)
illisible sur le thème choisi est corrigée à teinte constante jusqu'à un
contraste 3:1 (`_readable_color`, voir « Direction artistique »).

Transitions inter-scènes : le fond `AmbientBackground` reste persistant et des
overlays de coupe (`minimal`, `editorial`, `cinematic`) sont poses a la frontiere
des sequences. L'enveloppe de chaque scène est courte (entrée ≤ 0,4 s, sortie
≤ 0,3 s) : un long fondu à chaque scène se lit comme « diapo suivante ». La pause
de voix de fin de scène (`VIDEO_API_VOICE_TAIL_PADDING`, 0,9 s) est tenue sur le
visuel complet. Les scenes ne se chevauchent pas : la voix muxee sequentiellement
reste exactement synchro. Les sous-titres sont une **piste unique continue**
(`SubtitleTrack`) posee au niveau composition, au-dessus de toutes les scenes,
donc elle ne fond jamais avec les transitions et ne depend pas des beats.
`pipeline/captions.py` regroupe les mots alignes en cues globales (1-2 lignes
equilibrees, coupees sur la ponctuation, duree bornee) affichant le **vrai texte**
(casse, ponctuation, accents, chiffres reels) avec surlignage karaoke ; il ecrit
la liste dans `subtitles.json` (lue par le rendu) et le meme contenu en sidecar
`final/<slug>-<lang>.srt` + `.vtt`, donc incruste et fichier ne peuvent pas
diverger. `captionMode` vaut `off` (masque) ou `full`/`keywords` (continu). Les
transitions de scene sont purement visuelles : aucun effet sonore n'est ajoute
aux coupes.

La chaîne audio interne reste en WAV PCM16 depuis les segments TTS jusqu'au
mastering/loudnorm. L'assembleur encode ensuite directement l'unique piste AAC
192 kb/s du MP4 final ; aucun MP3 intermédiaire n'est produit.

### Direction du texte (arabe, hébreu, persan)

`pipeline/languages.py::text_direction` traduit la langue du job en `direction`
(`ltr`/`rtl`), écrit dans `scenes_map.json` puis recopié dans `video.json` par
`build_video_json.py`. La racine `MainComposition` pose `dir` sur son
`AbsoluteFill`, donc toutes les scènes (palette **et** Custom) héritent de la
bonne direction.

C'est indispensable : Chromium place les enfants d'un flex en LTR par défaut,
donc une phrase découpée en un élément par mot (révélations mot-à-mot,
sous-titres, rangées de libellés) s'affiche avec les mots **à l'envers** en
arabe. `TextReveal`/`BlurReveal`/`TypewriterText` et `SubtitleTrack` posent en
plus `dir="auto"`, ce qui les rend corrects même quand la direction du job n'est
pas passée. Le code (`CodeBlock`, `Terminal`) et les formules (`MathFormula`)
forcent `direction: ltr` : le contenu technique reste lisible tel quel dans une
vidéo RTL.

Polices : Inter n'a **aucun** glyphe arabe. Le rendu demande donc
`'Noto Sans Arabic'` en second dans `fonts.sans` (`remotion/src/style/tokens.ts`)
et l'image worker installe `fonts-noto-core` ; côté Manim, `FONT` devient
`"Inter, Noto Sans Arabic"` pour les jobs RTL (Pango résout la liste par
glyphe). Sans cela, fontconfig retombe sur DejaVu Sans, à la couverture arabe
partielle.

### Direction artistique (thèmes bornés)

Le blueprint choisit une palette via le champ `art_direction` (un de `default`,
`blueprint`, `forest`, `synthwave`, `carbon`, `plum`, `paper` — defini dans
`THEMES` de `remotion/src/style/tokens.ts`, miroir Python `REMOTION_THEMES`,
parite testee). `default` reproduit l'ancien look dark-academic ; un thème
invalide est ramene a `default` (`normalize_remotion_blueprint`). Le LLM en
choisit un selon le sujet/ton ; c'est une palette par video, complementaire de
`accent` (toujours par scene). En generation deux passes, `art_direction` vient
du plan (il etait perdu entre le plan et le blueprint final jusqu'au 2026-09-26 :
toutes les videos sortaient en `default`).

`paper` est le seul thème clair (encre sur papier chaud, `LIGHT_THEMES` /
`LIGHT_REMOTION_THEMES`) ; le prompt le recommande quand le job explique un PDF,
dont les figures blanches s'y posent naturellement. `applyThemeVars` y bascule
aussi les ombres (`shadows.card`/`shadows.lift`), les points du fond (`--dot`)
et les overlays de coupe (`multiply` au lieu de `screen`). Les surfaces sombres
dans tous les thèmes (terminal, `CodeCard`, pastille de sous-titres, texte sur
photo) posent `ON_DARK`, qui garde `colors.text`/`colors.muted` clairs.

Couleurs du LLM : un hex des « palette hints » du prompt (`#3A86FF`, `#FFBE0B`,
`#06D6A0`, `#9B5DE5`, `#FB5607`) devient le jeton de thème correspondant
(`var(--c-user, #3A86FF)`…), donc suit la palette choisie ; un autre hex est
eclairci sur les thèmes sombres ou assombri sur `paper` jusqu'a un contraste 3:1
(`_readable_color`). `Icon` applique sa couleur via CSS (`currentColor`), ce qui
permet les jetons de thème.

Mecanique : `colors.*` sont des variables CSS (`var(--c-x, <defaut>)`) ; la racine
`MainComposition` pose les `--c-*` du thème actif via `applyThemeVars(theme)`. Les
~112 usages `colors.x` restent inchanges. **Regles d'authoring** (palette comme
Custom) : pour la translucidite utiliser `alpha(color, 0.2)` (depuis `../../lib`,
base `color-mix`) — jamais `${color}33` (invalide sur une variable CSS) ; en SVG
appliquer les couleurs via `style={{ stroke, fill }}`, pas via les attributs
`stroke=`/`fill=` (les variables CSS n'y resolvent pas).

### Escape hatch `Custom` (code libre encadré)

Quand aucune palette ne convient, le blueprint met `component:"Custom"` + un
`visual_intent`. `pipeline/remotion_scene_coder.py` fait écrire au LLM un composant
TSX autonome (`export const Scene3_…EN: React.FC<any> = ({dur, ...props}) => …`),
puis l'**encadre** (analogues des gardes Manim) :

1. allow-list d'imports : seulement `react`, `remotion`, et le barrel `../../lib` ;
2. scan d'API interdites (`eval`/`Function`/`fetch`/`require`/`import()`/`process`/`fs`/…) ;
3. export du nom exact = clé de scène ;
4. `tsc --noEmit` avec un `tsconfig` éphémère limité aux candidats de la vague ;
5. smoke `remotion still` d'une frame de la scène isolée, avec le `publicDir`
   propre au job.

Échec après `VIDEO_API_SCENE_CODER_ATTEMPTS` tentatives → **fallback déterministe**
vers une `BulletScene` construite depuis la narration (`fallback_custom_to_palette`).
Le rendu global réussit toujours. Lors d'une réparation, le code TSX validé d'une
scène Custom est repris tel quel (sans appel LLM ni smoke check) tant que l'entrée
du scene coder de cette scène n'a pas changé ; les scènes signalées par la revue
visuelle sont recodées, et toutes le sont après un échec de rendu ou de
vérification. Désactiver le code libre :
`VIDEO_API_SCENE_CODER_ENABLED=0` (toutes les scènes Custom retombent sur la palette).

Surface autorisée pour le code libre : le barrel `remotion/src/lib.ts` (catalogue +
primitives + style + hooks Remotion courants). Skill LLM : `docs/remotion-skill.md`.

## Isolation TypeScript et médias par job

`render_en.sh` injecte les scènes Custom + une **entrée par job** dans le projet
Remotion partagé sous un id unique : `src/jobScenes/<id>/` et
`src/entries/<id>.tsx`, nettoyés via `trap` en fin de rendu.

Le scene-coder crée aussi un `tsconfig.json` éphémère dans le dossier unique de
chaque vague. Sa liste `files` contient uniquement les candidats de cette vague :
`tsc --noEmit` ne voit donc ni les sources temporaires ni les erreurs d'un autre
job, et le `tsconfig` racine partagé n'est jamais modifié.

Les médias sont copiés sous
`<video_dir>/remotion_public/job-assets/<id>/`. Les commandes `remotion still`
et `remotion render` reçoivent toutes les deux ce dossier avec `--public-dir` :
un smoke check ou un bundle ne peut pas charger les médias d'un autre job. Seuls
le runtime et `node_modules` restent partagés en lecture seule.
`$VIDEO_API_REMOTION_DIR` remplace le chemin du runtime partagé (défaut
`repo_root/apps/video-api/remotion`).

## Qualité / verify

`verify_mp4` ne vérifie 1920×1080 + `render_fps` (défaut 30) et le gate de freeze qu'au
**pass final** (`final_quality=True`). Donc `QUALITY=ql` rend en `--scale=0.5` (preview
rapide) et `QUALITY=qh` en `--scale=1 --crf=18`. Les frames passent de Chrome à x264
en JPEG : qualité 92 en `qm`/`qh` (au défaut Remotion de 80, x264 dépense ses bits sur
les artefacts JPEG autour du texte : PSNR +3 dB et MP4 ~10 % plus petit pour ~8 % de
temps de rendu), 80 en `ql`.

**GL : aucun renderer forcé** (`remotion.config.ts`). Sans GPU, Chrome compose et
rastérise alors sur CPU avec Skia et ne garde SwiftShader que pour WebGL
(`--use-angle=swiftshader-webgl`), ce que la doc Remotion recommande quand il n'y a
pas de WebGL/Three.js. Ne pas remettre `swangle` : il fait passer toute la composition
par SwiftShader. Mesuré sur un vrai job (worker Docker, 15 vCPU) : 17,9 → 53 frames/s
à image identique (SSIM ≥ 0,997), et 4× moins de temps CPU. Avec sous-titres et
transitions `cinematic` (flou, `backdrop-filter`, `mix-blend-mode`) : 11 → 40 frames/s.

**Leviers vitesse (VM sans GPU, rendu CPU-bound)** — toutes les passes en profitent :
`--concurrency=$VIDEO_API_REMOTION_CONCURRENCY` (défaut `"75%"` ; mesuré optimal sur
15 vCPU : 11 onglets 53 fps, 8 → 46, 4 → 42, 15 → 50 ; le temps CPU total par frame
ne dépend presque pas de la concurrence, qui règle surtout la vitesse contre la charge
instantanée), `--x264-preset=$VIDEO_API_RENDER_X264_PRESET` (défaut `faster` ; l'encodage
n'est pas le goulot : `ultrafast` ne rend pas plus vite), et `VIDEO_API_RENDER_FPS`
(défaut 30, ~2× moins de frames que 60).

## Docker

Le `Dockerfile` ajoute Node 20, les libs de Chrome headless, `npm ci` du projet
Remotion et `npx remotion browser ensure` (Chrome Headless Shell pré-téléchargé).
Image partagée api/worker/test → le flag marche sans rebuild.

## Activation

```bash
# .env a la racine ou environnement Compose ; remotion est deja le defaut
VIDEO_API_RENDER_ENGINE=remotion
# (optionnel) forcer 100% palette, sans code libre
VIDEO_API_SCENE_CODER_ENABLED=0
```

```bash
docker compose -f apps/video-api/compose.yaml up -d
curl -X POST localhost:8080/jobs -H 'content-type: application/json' \
  -d '{"prompt":"Explain virtual memory and page tables","theme":"cs"}'
```
