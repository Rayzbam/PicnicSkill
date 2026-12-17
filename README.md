# Skill Alexa Picnic

Cette skill française propose jusqu'à trois résultats Picnic correspondant à la demande, avec les détails disponibles, puis demande à l'utilisateur de choisir le produit exact. Si un seul résultat est trouvé, elle passe directement à la quantité. Une quantité déjà fournie est conservée ; sinon, la skill la demande après le choix. Elle récapitule ensuite le produit et n'appelle l'ajout au panier qu'après un « oui » explicite. Un « non », un choix invalide, une recherche vide, une erreur ou une confirmation périmée ne déclenche aucun ajout. La skill ne valide pas de panier et ne passe jamais de commande.

Le service utilise l'API non officielle [`python-picnic-api2==2.0.4`](https://pypi.org/project/python-picnic-api2/2.0.4/) en lecture seule pour rechercher et vérifier les articles. L'ajout passe par le service Home Assistant [`picnic.add_product`](https://www.home-assistant.io/actions/picnic.add_product/), avec l'identifiant exact et la quantité ; le code ne modifie pas directement le panier par l'API Picnic. Les appels réseau ont des délais d'attente courts et ne sont pas automatiquement rejoués. Picnic peut modifier ses endpoints ou limiter l'accès ; le service échoue alors sans essayer un autre produit. Les prix et la disponibilité peuvent évoluer entre la recherche, la confirmation et la mise à jour du panier. Avant l'ajout, l'article correspondant à l'identifiant Picnic est relu et son format et son prix sont comparés à ceux précédemment présentés ; son nom et sa marque ne sont pas comparés.

Pour présenter les résultats, la skill utilise les données de recherche quand l'identifiant, le nom, le format et un prix unique sont disponibles. Si le nom, le format ou le prix manque, elle essaie de lire les détails de l'article ; sans identifiant valide, ou si le prix ou le format reste incertain, elle écarte le résultat. Les fourchettes de prix et les articles dont les détails ne donnent qu'un prix par unité de pack sont considérés comme ambigus et ne sont pas proposés.

Pour connaître le montant actuel du panier sans le modifier, dites « Alexa, demande à Courses Picnic quel est le prix de mon panier ». La skill lit le champ `total_price` renvoyé par Picnic, en centimes, puis termine la session. Ce montant peut évoluer ; la correspondance avec le montant final à payer, notamment les éventuels frais ou consignes, n'a pas été vérifiée.

## Déploiement dans Dockge

Le dépôt contient `compose.yaml` et un `Dockerfile`. Depuis un terminal de la VM, récupérez le dépôt dans un répertoire géré par Dockge, puis créez la configuration locale :

```sh
git clone --branch feature/french-alexa-picnic-skill https://github.com/Rayzbam/PicnicSkill.git
cd PicnicSkill
cp .env.example .env
```

Dans `.env`, gardez l'identifiant de skill déjà fourni, remplacez `ALEXA_SESSION_HMAC_KEY` par une clé aléatoire d'au moins 32 octets, puis renseignez `HOME_ASSISTANT_URL`, `HOME_ASSISTANT_TOKEN` et `PICNIC_CONFIG_ENTRY_ID`. Le premier est l'URL HTTPS de l'API Home Assistant ; le second est un jeton d'accès longue durée Home Assistant ; le dernier est l'identifiant de l'entrée Picnic que Home Assistant demande pour appeler le service. L'identifiant se trouve dans la fiche de l'intégration Picnic, sous **Paramètres > Appareils et services**. Configurez le même compte Picnic en France dans Home Assistant et lors de la connexion interactive ci-dessous. L'action HA reçoit `config_entry_id`, `product_id` et `amount` (la quantité) ; le code n'utilise pas la recherche par nom de Home Assistant, afin d'ajouter le résultat exact déjà confirmé. Ces secrets restent dans `.env`, jamais dans Git. Par exemple, générez une valeur avec :

```sh
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Collez la valeur directement dans le fichier `.env` sur la VM, puis protégez-le avec `chmod 600 .env`. Ne transmettez pas la clé dans une conversation, ne la mettez pas dans Git et ne remplacez pas la clé après qu'une conversation a commencé. Dans Dockge, ajoutez le stack en sélectionnant ce répertoire et démarrez-le ; le stack construit l'image et crée le volume persistant `picnic-data`.

Le jeton longue durée Home Assistant hérite des droits du compte qui l'a créé. Protégez-le comme un secret d'administration et révoquez-le si le fichier `.env` est compromis.

Par défaut, le port 8000 est lié à `127.0.0.1` seulement. Cela évite de publier le service sur le réseau local. Le proxy NGINX/Home Assistant n'est pas modifié par ce dépôt. Avant de le raccorder, coordonnez l'adresse privée et le routage : si le proxy se trouve sur une autre machine, une liaison réseau explicite sera nécessaire. N'exposez pas le port publiquement ; publiez uniquement une URL HTTPS destinée à Alexa et routez son chemin `/alexa` vers le service.

## Première connexion Picnic et code SMS

La connexion initiale Picnic est interactive pour que le mot de passe et le code SMS ne soient ni inscrits dans la configuration, ni affichés par l'application. Depuis un terminal SSH sur la VM, dans le répertoire du stack (arrêtez d'abord le service, surtout lors d'une réauthentification) :

```sh
docker compose run --rm --no-deps --entrypoint python picnic-skill -m picnic_skill.setup_picnic
```

Saisissez l'adresse e-mail, le mot de passe et le code reçu par SMS aux invites. Le mot de passe est demandé sans affichage et n'est pas conservé. Le jeton de session Picnic et l'identifiant d'appareil sont écrits atomiquement dans le volume `picnic-data`, avec les permissions `0600`; les réponses Picnic peuvent mettre à jour le jeton et le service le sauvegarde. Ce fichier donne accès au compte Picnic : protégez le volume et ses sauvegardes comme un secret.

La persistance et le renouvellement du jeton n'ont pas été vérifiés en conditions réelles dans cette livraison. Si le jeton expire ou est révoqué, le service échoue sans ajouter de produit ; relancez la configuration interactive pour refaire la connexion et la vérification SMS. Aucun mot de passe n'est stocké pour une reconnexion automatique.

## Diagnostic ponctuel de l'historique Picnic

Ce diagnostic sert uniquement à déterminer les données accessibles avant de concevoir les produits habituels. Il utilise l'API non officielle en lecture seule : liste des livraisons, puis détail d'au plus trois livraisons les plus récentes dont la date de création et l'identifiant sont présents. Les commandes à venir peuvent aussi figurer dans le résultat ; le statut et les mois sont ceux renvoyés par Picnic. L'absence de résultats ne prouve pas qu'aucune commande passée n'existe.

Après avoir déployé cette version, ouvrez un terminal SSH dans le dossier du stack. Arrêtez la skill depuis Dockge avant de lancer la commande, et ne la redémarrez pas avant la fin : deux processus ne doivent pas utiliser simultanément la session Picnic. La lecture peut renouveler le jeton enregistré dans le volume. Elle ne modifie ni le panier ni les commandes.

```sh
docker compose run --rm --no-deps --entrypoint python picnic-skill -m picnic_skill.diagnose_order_history
```

Le résultat est affiché dans le terminal, sans réponse brute, identifiant, nom de produit, prix, adresse ou données de paiement. Il indique les nombres, statuts, mois extrêmes et champs présents ; leur présence ne prouve ni que les identifiants sont réutilisables pour l'ajout, ni que les prix correspondent au prix unitaire payé. Ces statistiques et les dates restent personnelles : vérifiez-les avant tout partage. Ne partagez jamais le fichier de session, les jetons ou les données brutes. Redémarrez ensuite la skill dans Dockge, même si le diagnostic échoue.

### Comparer les produits et les prix

Le second diagnostic lit au plus les dix livraisons `COMPLETED` les plus récentes avec date et identifiant, ignore les commandes explicitement annulées et recherche au maximum cinq produits distincts par nom. Il compare les identifiants d'article et de ligne aux identifiants des résultats de recherche, sans appeler l'ajout au panier. Une correspondance est un indice utile, mais ne garantit pas la disponibilité ni l'ajout ; son absence ne prouve pas qu'un article est indisponible.

Après déploiement et reconstruction de l'image, arrêtez la skill et tout autre processus utilisant la même session Picnic, puis lancez depuis le dossier du stack :

```sh
docker compose run --rm --no-deps --entrypoint python picnic-skill -m picnic_skill.diagnose_history_products
```

Le rapport ne contient que des nombres. Les comparaisons de prix ne concernent que les lignes contenant un seul article avec quantité explicite ; elles ne suffisent pas à établir le prix réellement payé ni à interpréter remises et promotions. Pour comparer vous-même au reçu Picnic, vous pouvez ajouter `--examples` à la commande : les exemples montrent alors des noms, dates et prix d'achats privés dans votre terminal. **Ne les partagez pas sans les examiner et masquer les données que vous souhaitez garder privées.** Les commandes de diagnostic ne modifient pas le panier, mais peuvent renouveler la session. Redémarrez la skill après la fin, y compris en cas d'erreur.

## Configuration Alexa

Le fichier `models/fr-FR-intents.json` contient le modèle d'interaction complet au format JSON de la console Alexa Developer pour `fr-FR`, avec le nom d'invocation `courses picnic`, les intents, les slots, le dialogue et les prompts d'élicitation. Chaque slot marqué `elicitationRequired` doit référencer un prompt non vide déclaré dans `prompts`, sinon Alexa refuse de construire le modèle. Dans la console Alexa Developer, remplace le modèle `fr-FR` par ce JSON si tu n'y as pas d'autres intents ou réglages à conserver ; sinon, fusionne les entrées nécessaires et garde une copie de sauvegarde. Enregistre et reconstruis le modèle pour activer notamment la question sur le prix du panier.

Les directives `Dialog.ElicitSlot` nécessitent la configuration `dialog`, et l'exemple de slot `{choice}` permet à Alexa de reconnaître une réponse comme « un ». Alexa interdit de combiner le slot phrase `AMAZON.SearchQuery` avec un autre slot dans le même énoncé. Pour fournir une quantité dès la recherche, dis explicitement « ajoute deux unités de pain aux courses » ; la skill extrait la quantité du texte capturé dans `product`. Ne remets pas de slot `{quantity}` dans les énoncés `AddProductIntent`. Enregistre puis reconstruis le modèle dans la console : cette configuration Alexa est distincte du pull et du rebuild Docker. L'identifiant de skill reste `amzn1.ask.skill.0ec0a61b-9d46-42a6-b793-86e08adab36b`.

Configurez ensuite le point de terminaison de la skill vers `https://<nom-d-hote>/alexa` une fois que le proxy a été configuré et approuvé. Le SDK officiel Alexa vérifie la signature, la chaîne de certificats et l'horodatage ; le service vérifie également l'identifiant de skill et rejette les identifiants de requête réutilisés. La vérification est toujours active. L'environnement doit pouvoir joindre les URL de certificats Amazon, Home Assistant et Picnic en HTTPS.

## Données, sécurité et limites

- Les propositions en attente sont conservées au plus 10 minutes et liées à l'utilisateur et à la session Alexa. Une confirmation dans une autre session ne peut pas reprendre une ancienne proposition.
- Si Picnic ne trouve aucun résultat, la skill garde la session ouverte et demande un autre nom de produit ou un autre format.
- Une requête Alexa déjà traitée ne peut pas être rejouée pour ajouter une seconde fois le produit. Une opération Picnic interrompue au milieu d'un échange réseau peut avoir un résultat inconnu ; dans ce cas, la réponse demande de vérifier le panier avant toute nouvelle tentative.
- Un HTTP 2xx du service Home Assistant confirme que l'appel a été accepté ; la skill ne relit pas le contenu du panier. En cas d'erreur réseau après l'envoi, l'ajout peut donc avoir eu lieu malgré l'absence de réponse.
- La quantité est limitée à 1–20 par ajout. Aucun intent ne confirme un panier ou ne passe une commande.
- Le premier ajout peut être demandé dès l'invocation : « Alexa, ouvre Courses Picnic et ajoute du lait » ou « Alexa, dis à Courses Picnic d'ajouter du lait ». Le modèle accepte les formulations « Ajoute {product} » et « Ajouter {product} ».
- « Annule l'ajout » supprime l'action en attente et garde la session ouverte pour une nouvelle demande. Si l'ajout a déjà commencé, il ne peut pas être interrompu et l'utilisateur doit vérifier son panier. « Alexa, stop » conserve son comportement actuel de sortie du skill.
- La recherche vocale propose au maximum trois résultats Picnic après le filtrage de format. « Pack de 6 » (ou « pack de six ») filtre sur le nombre d'unités du conditionnement sans imposer leur contenance ; `6 x 50 cl` ou « cinquante cl » filtre sur les deux critères. Les contenances peuvent être dites en lettres, par exemple « cent cinquante cl » ou « huit cents cl ». Les volumes (`ml`, `cl`, `l`) et les masses (`mg`, `g`, `kg`), y compris leurs formes françaises, sont comparés sans tenir compte de la casse et après conversion dans une unité commune. Lorsqu'il y a plusieurs résultats, choisissez par leur numéro ; dès que le choix et la quantité sont explicites, l'article exact est ajouté sans confirmation supplémentaire. S'il n'y a qu'un seul résultat, la skill demande la quantité si nécessaire, puis une confirmation avant l'ajout.
- Le nombre d'éléments du pack est extrait de la recherche et utilisé comme filtre local ; le nom du contenant reste dans la recherche, mais le « de » qui le relie au produit est retiré (par exemple « bouteilles lait »). La contenance normalisée, par exemple `500g`, reste également dans la requête Picnic, puis les formats retournés sont filtrés exactement.
- La conversion des nombres exprimés en lettres et des signes de pourcentage est isolée dans un parseur sélectionné selon la locale Alexa de la requête. Chaque locale peut définir ses propres mots pour `+`, `-` et `%` ; en `fr-FR`, « positif/plus vingt-cinq pourcents » devient `+25%` et « négatif/moins vingt-cinq pourcents » devient `-25%`. Les autres locales n'interprètent pas ces formulations françaises.
- La quantité peut être exprimée dans la demande, par exemple « ajoute une baguette de pain » ou « ajoute un pack de lait ». Pour un résultat unique trouvé à partir de cette seule demande, la skill récapitule le produit et demande confirmation. Une quantité donnée après le choix d'un résultat parmi plusieurs suffit à déclencher l'ajout, sans étape de confirmation additionnelle.
- Le port est lié à `127.0.0.1` par défaut. Toute publication sur une adresse réseau ou modification du proxy nécessite une décision explicite et une configuration adaptée à l'environnement.
- L'intégration Picnic n'est ni officielle ni garantie. Elle dépend d'une API d'application mobile non officielle et peut cesser de fonctionner ou retourner des données incomplètes ; les prix et disponibilités changent.

## Tests

Les tests unitaires ciblés couvrent l'ajout après confirmation d'un résultat unique, l'ajout direct après choix et quantité, le filtrage des formats en pack, le refus, l'absence de résultat, les erreurs, les changements de produit, l'isolation des sessions, les doublons/rejeux et la persistance du jeton. `python-picnic-api2==2.0.4` requiert Python 3.13 ou supérieur ; utilisez cette version pour les exécuter localement :

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
```

Les tests ne se connectent ni à Alexa ni à un compte Picnic. Le test de signature vérifie le rejet d'une requête non signée via le vérificateur Alexa ; la validation effective du point de terminaison HTTPS, de la première connexion et du renouvellement de session nécessite un essai coordonné sur les comptes et l'infrastructure concernés.
