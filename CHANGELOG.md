# Journal des versions

Le format suit [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) et le
versionnage [SemVer](https://semver.org/lang/fr/).

## [Non publié]

## [0.3.1] — 2026-12-13

### Modifié

- Python 3.14 déclaré et testé : c'est celui de l'onglet Chrome (Alpine
  3.24). La CI rejoue aussi toute la suite avec les versions de paquets de
  l'onglet (`requirements-guest.txt`), et non les dernières de PyPI.
- La CI vérifie la roue telle qu'un utilisateur l'installe : environnement
  vierge, vrais téléchargements de `dsup --install-web`, chaque fichier
  référencé par l'extension présent, pont natif qui répond quand on le lance
  comme Chrome (`scripts/check_extension.py`), sous Linux et macOS. La
  publication sur PyPI attend ces vérifications, faites sur la roue même qui
  part.
- README et fiche PyPI : nouvelle accroche, qui dit pourquoi dsup existe —
  jeter un œil aux conteneurs de son VPS d'une commande locale par SSH, sans
  rien installer sur le serveur.

### Corrigé

- Releases GitHub : les notes reprises du CHANGELOG ne sont plus coupées en
  colonne étroite (GitHub y garde chaque retour à la ligne). Une version sans
  section dans le CHANGELOG arrête désormais la publication avant l'envoi sur
  PyPI, et non après.

## [0.3.0] — 2026-12-12

### Ajouté

- Logs : défilement horizontal. Sans wrap, `→`/`←` (ou `l`/`h`) décalent la
  vue de huit colonnes, `$` montre la fin de la plus longue ligne à l'écran et
  `0` ramène à la première colonne. Un glisser latéral au trackpad, ou
  `Shift` + molette, fait de même dans l'onglet Chrome et dans les terminaux
  qui transmettent ces gestes ; pas dans celui de VS Code. La barre du haut
  affiche la première colonne visible (`col 41`), et une recherche décale la
  vue jusqu'au résultat. En wrap, tout tient : le décalage est ignoré.
- Onglet Chrome : xterm.js ne transmet à l'application ni le glisser latéral
  ni la molette tenue avec Shift, et la verticale au plus un cran par
  mouvement, en atténuant les petits. L'onglet traduit lui-même la molette et
  le trackpad pour dsup (`extension/wheel.js`), dans les deux sens : le texte
  suit le doigt, et un lancer rapide va aussi loin que le geste. Un glisser
  latéral n'y déclenche plus « page précédente », qui perdait la session.
- README : logo (`docs/logo.svg`, et `docs/logo.png` pour PyPI) et en-tête
  centré, avec liens vers les sections.

### Modifié

- Logs : défilement vertical bien plus fluide. Défiler d'une ligne change
  toutes les lignes de l'écran, que dsup reconstruisait en partie et que
  Textual restylait toutes ; une ligne déjà vue ressort désormais telle
  quelle du cache, et seule la nouvelle est construite. Une rafale de touches
  ou de crans de molette (touche maintenue, trackpad) ne coûte plus qu'un
  repeint et un calcul des barres. En natif, un pas de défilement passe de
  ~4,3 ms à ~1,4 ms de calcul ; c'est dans l'onglet du navigateur, où Python
  tourne sur un processeur émulé, que la différence se voit le plus.
- Logs : défilement horizontal allégé. Décaler la vue change toutes les
  lignes de l'écran : chacune est désormais découpée dans la ligne entière,
  construite et mise aux couleurs du terminal une seule fois, au lieu d'être
  reconstruite à chaque cran (~0,8 ms → ~0,3 ms par écran en natif). La
  colonne affichée en haut suit le repeint de la vue : un cran de molette
  latérale ne coûte plus qu'une image au lieu de deux.
- Dépendance : `textual>=6.0` (au lieu de `>=1.0`), première version à offrir
  `Widget.get_line_filters` et la molette horizontale. La suite de tests passe
  sur la 6.0.0 comme sur la dernière.

## [0.2.1] — 2026-12-09

### Corrigé

- Ouverture du détail : un lecteur de logs calé un instant (machine chargée,
  onglet du navigateur) passait pour la fin de l'historique, d'où un rendu
  partiel puis un défilement. Il faut désormais deux relevés de suite sans
  ligne nouvelle (~0,2 s) pour clore le chargement.
- Liste : après un redimensionnement ou la fin d'un message plein écran, le
  rafraîchissement suivant repeignait tout l'écran, même sans changement.
- CI : deux tests échouaient par intermittence. Sur Ubuntu, la course du
  repeint ci-dessus. Sur macOS, le test d'ouverture des logs atteignait le
  plafond de chargement (1,5 s), son faux flux lent durant plus longtemps
  là-bas (`sleep(0.001)` y prend 4 à 5 ms) : le test relève désormais ce
  plafond, qui n'est pas son objet. Les deux correctifs ci-dessus ont aussi
  leurs tests, sans dépendance à la vitesse de la machine.

## [0.2.0] — 2026-12-09

### Ajouté

- Mode navigateur : `dsup --install-web` installe une extension Chrome dont le
  bouton demande hôte, utilisateur et mot de passe SSH, puis ouvre dsup dans
  un onglet. dsup y tourne dans Alpine, sur Linux compilé en WebAssembly
  ([unkernel](https://github.com/pithings/unkernel)) ; le réseau passe par
  `dsup.bridge`, un hôte de messagerie native que Chrome lance avec l'onglet,
  sans port ouvert ni proxy tiers. Le mot de passe est donné à ssh par
  `SSH_ASKPASS`, sans jamais toucher le disque. Téléchargements épinglés par
  version et SHA-256. `dsup --uninstall-web` retire le tout.
- Copie des logs, au clavier ou à la souris. Au clavier, `v` ouvre une
  sélection de lignes, `j`/`k`/`g`/`G` l'étendent, `a` prend tout le tampon,
  `y` copie : les lignes arrivent entières, ni tronquées à la largeur de
  l'écran ni coupées par le wrap. À la souris, un glisser sélectionne au
  caractère près et copie au relâchement ; au-delà du bord, la vue défile.
  Copie par `pbcopy`, `wl-copy`, `xclip` ou `xsel`, avec repli sur OSC 52
  quand aucun ne convient (dsup lancé dans une session SSH).
- La molette fait défiler les logs.
- `PgUp`/`PgDn` font défiler d'un écran, dans la liste comme dans les logs ;
  `Home`/`End` équivalent à `g`/`G`. La barre des logs affiche `PgUp` à la
  place de `g/G`, qui reste actif.

### Modifié

- Mode navigateur : plus besoin de relancer `dsup --install-web` après une
  mise à jour de dsup. Le pont, que Chrome lance avec le Python où dsup est
  installé à chaque ouverture de la popup ou d'un onglet, remet d'abord
  l'extension au niveau du dsup installé — seuls les fichiers changés sont
  réécrits, sans réseau. Une nouvelle version d'unkernel, à télécharger,
  reste du ressort de `--install-web`. L'archive de dsup pour l'invité est
  désormais reproductible (dates et en-têtes fixes).
- Liste : taper une lettre filtre aussitôt, sans passer par `/`. Le filtre
  garde les conteneurs dont le nom, ou l'un de ses mots (séparés par `-`, `_`
  ou `.`), commence par le texte tapé : `re` trouve `recette-api` comme
  `mariadb-recette`, mais plus `preprod-crm` ni les images. `⌫` corrige,
  `Esc` efface puis quitte, le curseur se place sur le premier résultat.
  `--filter` suit la même règle.
- Les actions de la liste passent sur Ctrl, pour qu'un nom tapé ne déclenche
  jamais rien : `^S` stop, `^R` restart, `^K` kill, `^D` rm, `^U` start, `^L`
  rafraîchir. Toutes demandent confirmation, restart et start compris, et
  c'est `↵` qui confirme, plus `y` : une lettre tapée après un Ctrl
  accidentel annule au lieu de valider. `q`, `j`/`k`, `g`/`G` quittent la liste (flèches, `Home`/`End`,
  `Esc`) ; l'écran de logs garde les siennes.
- Colonne NOM : elle s'élargit jusqu'au plus long nom tant que l'image garde
  20 colonnes, et deux espaces la séparent toujours de l'image — un nom
  tronqué se collait à l'image (« infra-cms-trae…traefik:v3.7 »). Sa largeur
  ne dépend pas du filtre : les colonnes ne bougent pas pendant la frappe.
- Barre de l'écran de logs : `j/k` et `g/G` regroupés pour faire place à
  `v copier` sur 80 colonnes.
- Les barres du bas affichent `↑↓` au lieu de `j/k` : les flèches marchaient
  déjà partout, mais rien ne le disait. `j`/`k` restent actifs.
- Plus de panneau détail à droite des grands terminaux : il ouvrait un flux de
  logs à chaque arrêt du curseur, ce qui rendait la navigation lente, surtout
  dans l'onglet du navigateur (un aller-retour par le tunnel SSH par ligne
  survolée). La liste ne fait plus que déplacer le curseur ; `↵` ouvre
  l'écran détail, où la fiche du conteneur (id, création, restart, santé,
  ports, CPU, RAM) précède ses logs, quelle que soit la largeur.
- Rendu : un déplacement du curseur ne redessine plus que la ligne quittée et
  la ligne atteinte ; la liste et les barres ne se redessinent plus quand rien
  ne change, les relevés stats/inspect d'un même cycle ne font qu'un rendu,
  et l'horloge (UP, compte à rebours) passe à la seconde. Dans l'onglet du
  navigateur, une touche coûte ~25 ms au lieu de ~160 ms, et le repos 4 % du
  processeur au lieu de 35 à 50 %.
- Écran détail : il s'ouvre directement en bas, sur l'historique complet
  (500 lignes) affiché d'un coup, au lieu de défiler pendant le chargement ;
  ensuite, au plus quatre rendus par seconde, quel que soit le débit du
  conteneur, et aucun quand la vue est remontée. L'écran est créé une fois
  puis réutilisé. Dans l'onglet du navigateur : 0,7 s à la première
  ouverture et 0,25 s ensuite, au lieu de 2,5 s.

### Corrigé

- Tous les conteneurs étaient réinspectés à chaque cycle de 2 s : inspect
  renvoie « running » là où la liste renvoie « Up 3 days », et dsup prenait
  chaque statut pour un changement. Avec 25 conteneurs : 12 requêtes par
  seconde et la moitié du processeur de fond, pour rien.
- Logs en pause (suivi coupé) : la vue glissait toute seule dès que le tampon
  plein évinçait ses lignes les plus anciennes.

## [0.1.1] — 2026-08-15

Version de documentation : le code n'est pas modifié.

### Modifié

- README réécrit en anglais, avec deux sections nouvelles — *Key features* et
  *Use cases* — et le tunnel SSH mis en avant : rien n'est installé ni exécuté
  sur le serveur, pas même le CLI `docker`.
- Résumé du paquet traduit en anglais, pour s'accorder à la fiche PyPI.

### Corrigé

- Adresse de clonage : l'espace réservé `github.com/<vous>/dsup` pointe
  désormais sur le vrai dépôt.
- Procédure de publication : `git push origin master --tags` poussait code et
  tags d'un seul geste, donc publiait sans le vouloir. Les deux gestes sont
  séparés.

## [0.1.0] — 2026-08-15

Première version publiée.

### Ajouté

- Écran unique de supervision : états, CPU, RAM, ports, uptime, logs en direct.
- Actions sur les conteneurs — `start`, `restart`, `stop`, `kill`, `rm` — les
  destructives derrière une confirmation.
- Écran de logs avec suivi temps réel, recherche et retour à la ligne.
- Panneau détail au-delà de 110 colonnes.
- **Mode remote par tunnel SSH** : `dsup user@hôte` ouvre un forwarding de
  socket Unix vers le daemon distant. Rien n'est installé ni exécuté sur le
  serveur — pas même le CLI `docker`, contrairement à la méthode
  `DOCKER_HOST=ssh://…` qui repose sur `docker system dial-stdio`.
  L'authentification n'est demandée qu'une fois, avant l'affichage, et le
  tunnel survit à la fermeture (`dsup --disconnect` y met fin).
- `--remote-socket` pour Docker rootless.
- État dégradé avec reconnexion automatique quand le daemon devient
  injoignable.

### Sécurité

- La socket locale du tunnel donne un accès complet au daemon distant,
  équivalent à root sur ce serveur : `~/.dsup/` est créé en `0700`.
- Les reconnexions automatiques passent en `BatchMode`, donc aucune invite SSH
  ne peut surgir pendant que l'interface occupe le terminal.

[Non publié]: https://github.com/ainayves/docker-tui/compare/v0.3.1...HEAD
[0.3.1]: https://github.com/ainayves/docker-tui/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/ainayves/docker-tui/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/ainayves/docker-tui/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/ainayves/docker-tui/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/ainayves/docker-tui/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/ainayves/docker-tui/releases/tag/v0.1.0
