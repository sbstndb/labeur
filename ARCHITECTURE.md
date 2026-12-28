# Architecture de Labeur

Labeur est un système de recherche scientifique. Les agents proposent. Le noyau enregistre. Seule une preuve vérifiée change l'état d'une affirmation.

Le but est une trouvaille : une affirmation reliée à des preuves, rejouable, qu'un relecteur indépendant peut montrer fausse. Un score peut exister pour une hypothèse. Il n'est pas la note de la science. L'humain peut fixer le sujet et les capacités activées.

## Vue d'ensemble

```text
HÔTE
  quest.toml ──> Noyau : budget, sessions, règles
                   ├── Registre (SQLite) : graphe, événements
                   ├── Archive : code, logs, empreintes
                   └── Passerelle : modèles, littérature, clés API
                         │ brief        ▲ artefacts
VM                       ▼              │
  VM CPU         exploration, code, Lean
  VM d'audit     neuve, évaluateur scellé
  File GPU       calcul CUDA sur l'hôte, carte laissée à la session
```

- Les clés API restent sur l'hôte. La passerelle enregistre chaque appel au modèle. L'agent ne réécrit pas sa trace.
- La RTX 3090 reste au pilote de l'hôte. La session graphique continue. Un travail GPU tourne sur l'hôte, un seul à la fois, et seulement si la VRAM libre couvre sa demande plus une réserve pour le bureau.
- L'exploration et l'audit se font dans une VM sans GPU et sans réseau. Le calcul GPU n'est pas isolé par la VM.

Sur cette machine, le dépôt et les données vivent sur le disque JEUX :

- dépôt : `/media/sbstndbs/JEUX/labeur`
- données d'exécution : `/media/sbstndbs/JEUX/labeur-data`

## Le graphe

Chaque affirmation a un état et un niveau de preuve.

États : `ouverte`, `en_test`, `soutenue`, `refutee`, `non_concluante`, `suspendue`.

Niveaux de preuve : `exploratoire`, `confirmee`, `rejouee`, `repliquee`.

Elle repose sur une ou plusieurs justifications. Chaque justification a des prémisses et des preuves.

- Prémisse réfutée ou suspendue : la justification tombe. S'il n'en reste aucune, l'affirmation passe à `suspendue`. Elle n'est pas déclarée fausse.
- Conséquence réfutée : au moins une prémisse est fausse. Le noyau signale le conflit et ouvre une question. Il ne choisit pas tout seul la prémisse coupable.
- Si la réfutation contredit des prémisses toutes soutenues, le conflit est explicite : la réfutation ou une prémisse est fausse.
- Liens `inspire` et `raffine` : ils ne propagent rien.
- Une réfutation reste en place tant qu'une preuve nouvelle ne la rouvre pas. La réouverture d'une prémisse remet ses dépendants suspendus à `ouverte`. Ils ne redeviennent pas soutenus tout seuls.
- L'historique est un journal d'événements. La mémoire ne récrit pas l'histoire.

La propagation est faite par le noyau, avec ces règles. L'agent propose les liens. Il ne décide pas des conséquences.

Un score local n'est admis que si un protocole gelé l'a défini. Une hypothèse peut être réfutée sans score. Une autre peut avoir un score et rester suspendue.

## Lean

Lean 4 est un type de preuve, pas le juge de toute la science.

- Une observation pointe vers des logs et un audit.
- Un théorème pointe vers un fichier Lean accepté par le noyau, plus la liste de ses axiomes.
- Si un axiome de ce théorème est une hypothèse empirique réfutée, le théorème reste formellement valide sous ses axiomes. Son usage scientifique passe à suspendu.
- Un audit séparé vérifie que l'énoncé Lean correspond à l'affirmation. La validité formelle, la fidélité de l'énoncé et l'importance du résultat restent trois questions distinctes.

Lean 4.37.1 est installé hors du dépôt, dans `labeur-data/lean`. Une preuve qui contient `sorry` ou `axiom`, ou que Lean refuse, ne soutient pas un théorème.

## Le cycle

1. Cadrer : transformer le sujet en questions et hypothèses concurrentes.
2. Choisir : sélectionner une branche, en gardant une part du budget pour les pistes improbables.
3. Explorer : essayer librement, sans score. Le résultat reste exploratoire.
4. Geler : fixer la prédiction, les contrôles, la règle de décision et le plus petit effet utile.
5. Confirmer : tester dans une VM neuve, avec d'autres seeds ou données.
6. Auditer : chercher l'erreur, puis vérifier la nouveauté et la taille de l'effet.
7. Répliquer : réécrire le code depuis le protocole seul, si le résultat compte.
8. Propager : mettre à jour le graphe, puis recommencer.

Environ 30 % du budget total est réservé à l'audit et à la réplication. L'exploration ne peut pas y toucher.

## Les rôles

Chaque rôle est une session neuve, avec une vue limitée.

| Rôle | Voit | Ne voit pas |
|---|---|---|
| Directeur | graphe entier, budget | conversations |
| Chercheur | sa branche, les échecs proches | évaluateur scellé |
| Auditeur | affirmation, protocole, artefacts bruts | récit du chercheur |
| Réplicateur | protocole | code et résultats d'origine |
| Relecteur aveugle | questions, preuves | états et classement |

Une session s'arrête à la fin de son budget ou quand elle n'avance plus. Un reset relit le graphe et les preuves, pas le récit de la session précédente. Le relecteur aveugle peut ignorer les scores courants et repartir des énoncés et des artefacts, pour limiter le biais de la mémoire.

## Ce que l'humain règle

```toml
sujet = "..."
interdits = ["..."]
budget_heures = 48
creneaux_gpu = ["01:00-08:00"]
validation_humaine = ["cadrage", "acceptation"]  # vide = autonome

[capacites]
lean = true
replication = true
relecture_aveugle = true
```

## Briques

En place : QEMU local, VM CPU et d'audit, file GPU sur l'hôte, Lean. Le harness de modèle et PaperQA viennent ensuite. VFIO n'est pas utilisé : la 3090 reste à la session.

Hors de la v1 : LangGraph, Graphiti, Mem0, Letta, CrewAI, AutoGen, Firecracker. Le registre est SQLite et des règles fixes. Un second état à synchroniser n'apporte rien tant que le graphe tient dans ce registre.

## État

Le cycle sans modèle est en place : cadrage, choix, exploration, protocole gelé, confirmation, audit, réplication, propagation, vues de rôles, budget avec 30 % réservés. Les sessions de modèle ne sont pas branchées.

Avant toute vraie découverte, Labeur doit réussir deux épreuves : repérer des erreurs glissées exprès dans une archive, et retrouver un résultat connu sans qu'on le lui montre. L'étude P002 de `asic-agent-research` s'y prête : preuves finies et contre-exemple reproductible.
