# Labeur

Noyau de recherche scientifique. Les agents proposent. Le registre, l'archive et les règles de propagation restent hors du modèle.

L'architecture est dans [ARCHITECTURE.md](ARCHITECTURE.md).

## Emplacement

Le dépôt est sur le disque JEUX :

```text
/media/sbstndbs/JEUX/labeur
```

Les données d'exécution, hors du dépôt git :

```text
/media/sbstndbs/JEUX/labeur-data
```

## Sans LLM

```bash
cd /media/sbstndbs/JEUX/labeur
uv sync --extra dev
uv run pytest
uv run labeur quest run scenarios/somme/quest.toml scenarios/somme/cycle.json --work scenarios/somme
vm/setup.sh
vm/system_check.sh
```

Le cycle scripté cadre, gèle un protocole, confirme, audite et réplique. Une prédiction fausse est réfutée. Lean 4.37.1 est dans `/media/sbstndbs/JEUX/labeur-data/lean`.

## VM et GPU

Les VM CPU et d'audit n'ont ni GPU ni réseau. Le calcul CUDA tourne sur l'hôte, pour que la session graphique garde la 3090.

```bash
uv run labeur vm up essai --role cpu
uv run labeur gpu status
uv run labeur gpu submit chemin/du/travail
uv run labeur gpu run
```

Un travail GPU est un dossier avec `job.json` : `commande`, `vram_mio`, `delai_s`.

Les essais avec un modèle viennent ensuite.
