# Journal des versions

Le format suit [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) et le
versionnage [SemVer](https://semver.org/lang/fr/).

## [Non publié]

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

### Modifié

- Barre de l'écran de logs : `j/k` et `g/G` regroupés pour faire place à
  `v copier` sur 80 colonnes.

### Corrigé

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

[Non publié]: https://github.com/ainayves/docker-tui/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/ainayves/docker-tui/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/ainayves/docker-tui/releases/tag/v0.1.0
