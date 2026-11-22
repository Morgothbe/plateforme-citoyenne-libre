# Plateforme Citoyenne Libre

Une plateforme citoyenne à code source ouvert (usage non commercial libre) pour centraliser les réflexions et les décisions d'un groupe, avec une base simple et une modulation qui permet à chacun de créer ses propres espaces de réflexion et de prise de décision.

> Statut : **v1 (pilote)** — le cœur du cycle fonctionne.

## Principes

- **Le vote donne la parole à la minorité, il ne tranche pas.** L'objectif est l'unanimité de ceux qui argumentent encore.
- **Un refus n'est décompté qu'après une clarification complète.** Elle est constatée, pas décidée, et toujours contestable.
- **Frein d'urgence :** chacun a le droit d'exiger d'être entendu (danger imminent, argument, ressenti avec soutiens).
- **L'IA n'intervient pas en v1.** Elle aidera plus tard à comprendre et à faire l'état des lieux ; elle ne décidera jamais.
- **Cadre belge :** la plateforme porte la délibération ; l'organe statutaire (AG, conseil communal) pose l'acte juridique.

## Ce que fait la v1

| Fonction | Dans la v1 |
|---|---|
| Positionnement | D'accord / Pas d'accord / Pas encore décidé, modifiable à tout moment, par version du texte. Positions secrètes : chacun voit la répartition et la sienne. |
| Parole à la minorité | Tours de 7 jours (réglable) : le camp qui compte le moins de participants a la parole ; en cas d'égalité, les opposants d'abord. Fin anticipée avec « J'ai dit l'essentiel ». |
| Carte des arguments | Arguments signés par camp, réponses, ralliements ; sans réponse et contestés en tête ; regroupement fait par l'animateur avec l'accord des deux auteurs ; évolution dans le temps. |
| Unanimité et dernier appel | Unanimité des participants décomptés + quorum, puis 72 h de dernier appel : opposition ou frein relancent un tour, sinon adoption ou rejet. |
| Frein d'urgence | Trois types (danger imminent, argument, ressenti avec 2 soutiens). Remet la proposition en délibération, donne le premier tour à qui l'a tiré, suspend une décision déjà adoptée. |
| Clarification et constat | Dossier tenu à la main par un animateur ; constat possible seulement après au moins une reformulation soumise à la personne ; contestable par un frein. |
| Rôles | Membre, animateur, administrateur. Aucun ne décide à la place du groupe. Chaque acte d'animation est au journal. Aucun rôle ne peut modifier ou supprimer les propos d'autrui. |
| Responsabilité des propos | Seul l'auteur d'un message (argument ou réponse) peut le modifier ou le supprimer, ni un animateur ni un administrateur : le serveur refuse avec la règle. Modifier : l'ancien texte reste lisible dans un historique, pour que les réponses gardent leur sens. Supprimer : le texte et son historique sont effacés, une mention « supprimé par son auteur » demeure avec son nom. Un animateur peut seulement *replier* un message contraire à la charte, avec un motif visible : le texte reste lisible. |
| Journal | En ajout seul (interdit par la base elle-même de modifier ou supprimer). Les positions y figurent sans nom ni valeur. |
| Données personnelles | Nom affiché et e-mail seulement ; export et effacement en un clic (messages anonymisés, trace conservée). |
| Groupes liés | Un groupe peut s'inscrire volontairement dans un annuaire (nom, description, thèmes, nombre de membres : jamais de noms de personnes). On y cherche par texte ou par thème. Un lien exige l'accord des administrateurs des deux groupes ; l'un ou l'autre peut y mettre fin. Chaque étape est au journal des deux groupes. |
| Notifications | Par e-mail : parole, confirmation de position, dernier appel, frein tiré, fin de tour. |
| API | Le site passe uniquement par l'API publique (OpenAPI sur `/docs`). Chaque refus renvoie la règle qui l'explique dans le champ `regle`. |

Hors v1 (voir la spécification) : niveaux de décision, tirage au sort, IA, eID/itsme, application installable.

### Groupes liés : ce qui existe et ce qui vient ensuite

Aujourd'hui, un lien entre deux groupes est une **mise en relation consentie** : chacun voit l'autre dans « Groupes liés », et les membres des deux groupes le voient au journal. Il ne donne encore aucun droit sur les délibérations de l'autre groupe. Les suites possibles, à décider avec les groupes pilotes : partager une proposition en lecture seule avec un groupe lié, délibérer à plusieurs groupes sur un texte commun, tirage au sort entre groupes liés. Ce sont des décisions politiques autant que techniques : on ne les code qu'une fois tranchées.

Choix actuel à discuter : ce sont les **administrateurs** qui demandent et acceptent un lien, au nom du groupe. Une version ultérieure pourrait exiger que le groupe en délibère d'abord.

## Lancer en local

Python 3.12 ou plus.

```bash
pip install -r requirements.txt
PCL_DEV=1 uvicorn app.main:app --reload
```

Puis ouvrir http://localhost:8000. En mode développement (`PCL_DEV=1`), le lien de connexion s'affiche directement à l'écran au lieu d'être envoyé par e-mail ; la boîte d'envoi est lisible sur `/dev/courriels`. Ne jamais activer ce mode en production.

Tests : `pytest`.

### Configuration

| Variable | Rôle | Défaut |
|---|---|---|
| `PCL_DB` | Chemin de la base SQLite | `pcl.sqlite3` |
| `BASE_URL` | Adresse publique, utilisée dans les liens des e-mails | `http://localhost:8000` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Envoi réel des e-mails | non défini : e-mails mis en attente |

Docker : `docker build -t pcl . && docker run -p 8000:8000 -v pcl-data:/data -e BASE_URL=https://… pcl`

## Organisation du code

- `app/rules.py` : règles pures du cycle (camps, unanimité, quorum), sans base de données.
- `app/service.py` : toutes les règles métier, appliquées côté serveur, et le journal.
- `app/main.py` : l'API.
- `app/static/index.html` : le site, une page adaptée au téléphone qui n'utilise que l'API.
- `tests/` : règles pures, scénarios complets (adoption, opposition, clarification, frein, version, effacement) et parcours par l'API.

## Choix techniques de la v1

Ces choix répondent à la question « qui développe, dans quel langage » et se changent facilement : l'API est documentée et les règles sont isolées.

- Python, FastAPI, SQLite : un seul fichier de base, rien à installer, adapté à un groupe de 10 à 50 personnes. Le passage à PostgreSQL se fera au besoin de montée en charge.
- Le journal est une table en ajout seul ; l'état courant est tenu à jour à côté dans des tables ordinaires, dans la même transaction. Les positions, elles, ne sont jamais modifiées : chaque changement ajoute une ligne.
- Hébergement dans l'Union européenne, connexions chiffrées et sauvegardes sont à la charge de l'hébergeur choisi par l'association pilote.

## Questions encore ouvertes

Voir la section « Questions à trancher » de la spécification : quorum pour les membres silencieux, position « Je ne bloque pas », coût d'un frein abusif, regroupement dont un auteur ne répond pas. La v1 garde pour chacune le comportement le plus simple.

## Contribuer

Tout le monde peut participer à l'élaboration du projet : ouvrez une *issue* pour discuter d'une idée, d'un argument ou d'une critique. Voir [CONTRIBUTING.md](CONTRIBUTING.md), qui contient aussi l'accord de contribution.

## Licence

[PolyForm Noncommercial 1.0.0](LICENSE) : **usage non commercial libre, usage commercial non accordé pour l'instant** (il reste à décider).

- Libre pour tout usage non commercial : recherche, étude, projets personnels, et usage par une association caritative, un établissement d'enseignement, un organisme public ou de recherche, de santé ou de sécurité publique, de protection de l'environnement, ou une institution publique. On peut lire le code, le modifier et le redistribuer à ces fins.
- L'usage commercial n'est pas accordé. Le titulaire du projet reste libre d'accorder d'autres licences plus tard, y compris commerciales.
- C'est une licence « à code source disponible », pas une licence *open source* au sens de l'Open Source Initiative, qui n'autorise pas d'exclure l'usage commercial. Si le projet devait un jour devenir open source (par exemple sous AGPL-3.0), ce serait possible parce que les contributions sont soumises à l'accord de contribution.
