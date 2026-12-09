# Lumière padel — Royal Smashing Club Nivellois

Voyants et planning d'éclairage des 2 terrains de padel (**Beobank** et **Van der Valk**), calculés à partir des réservations Playtomic.

- 🟢 **vert** : lumière allumée (terrain réservé, de 5 min avant à 5 min après)
- 🔴 **rouge** : lumière éteinte (terrain libre)
- 🟠 **orange** : inconnu (pas de relevé fiable → télécommande)

Étape actuelle : **affichage** (page locale + page publiée sur un site web). Le pilotage réel des lumières (relais) viendra ensuite.

> ⚠️ **Aucun mot de passe dans ce dépôt.** Les accès (SFTP, API…) vont uniquement dans `config.json`, sur la machine locale. Ce fichier est exclu par `.gitignore`.

---

## Schéma de principe

```
 ┌──────────────────────────────────────────────────────────────────────────┐
 │  PLAYTOMIC  (internet)                                                   │
 │  Page publique du club : créneaux LIBRES de Beobank et Van der Valk      │
 └──────────────────────────────────┬───────────────────────────────────────┘
                                    │  ① lecture de la page, 8 fois par jour
                                    │     (40 min avant chaque créneau)
 ┌──────────────────────────────────▼───────────────────────────────────────┐
 │  PC  (allumé, application Claude ouverte)                                │
 │                                                                          │
 │   Application Claude + navigateur intégré  (tâches planifiées)           │
 │                   │ ② écrit                                              │
 │                   ▼                                                      │
 │   releve_padel.json   (créneaux libres + heure du relevé)                │
 │                   │ ③ lit                                                │
 │                   ▼                                                      │
 │   playtomic_lumieres.py  ④ déduit les réservations (libre disparu)       │
 │                          ⑤ calcule les voyants                           │
 │          │ ⑥ pages locales              │ ⑦ envoi SFTP                   │
 │          ▼                              │                                │
 │   http://localhost:8080/  (voyants)     │                                │
 │   http://localhost:8080/planning        │                                │
 └─────────────────────────────────────────┼────────────────────────────────┘
                                           ▼
                        Hébergement web : /smashing/  (planning padel + tennis)
                                          /smashing/voyants.html

 PLUS TARD :  PC du club ──⑧──► relais (ex. Shelly) ──► LUMIÈRES
              en cas de doute (orange) : on n'éteint rien → télécommandes
```

---

## Pourquoi ce fonctionnement

| Piste | Résultat |
|---|---|
| API officielle Playtomic | Réservée aux plans Champion / Master (le club est en Professional). Demande de dérogation en cours. |
| Lecture de Playtomic par script | Refusée par Playtomic (HTTP 403). **Choix : ne pas contourner.** |
| Relevé de la page publique | Fait par Claude dans le navigateur, **8 fois par jour, à rythme humain, sans connexion à un compte**. ✅ |
| i-Club | Uniquement le tennis (le padel n'y est pas). Utilisable pour le tennis. |

Dès que l'API officielle est disponible : `"source": "api"` dans `config.json` → plus besoin de Claude ni du relevé.

---

## Données du club

- Page publique : https://playtomic.com/clubs/royal-smashing-club-nivellois
- `tenant_id` : `69e40133-ffd5-4685-9237-04b212371617`
- Terrains : Beobank `4da94613-e921-4f4c-abd8-cbc05e681cbc` · Van der Valk `33227dac-b2f9-40a5-9700-cc4e225d6e89`
- Ouverture 9:30 – 21:30, créneaux de 90 min : 9:30, 11:00, 12:30, 14:00, 15:30, 17:00, 18:30, 20:00
- Heures Playtomic en **UTC** (le script convertit en heure belge, été/hiver compris)

### Logique
- Un créneau qui n'apparaît plus comme libre = **réservé**.
- Playtomic cache un créneau dès qu'il a commencé → son état est **figé au dernier relevé fait avant son début** (`observations.json`).
- Créneau jamais relevé avant son début → **inconnu**.
- Limite : une réservation faite moins de 40 min avant un créneau n'est vue qu'au relevé suivant.

---

## Installation

1. Python 3.9+ (Windows : `py --version`). Rien d'autre à installer, sauf pour la publication : `py -m pip install paramiko`.
2. Copier `config.exemple.json` en **`config.json`** et compléter (mot de passe SFTP, etc.) — **en local uniquement**.
3. Lancer : `py playtomic_lumieres.py` puis ouvrir http://localhost:8080 et http://localhost:8080/planning.

### Commandes

```
py playtomic_lumieres.py                     # pages locales + publication (laisser la fenêtre ouverte)
py playtomic_lumieres.py --publier           # publie le dernier relevé s'il est nouveau, puis s'arrête
py playtomic_lumieres.py --demo              # fausses données, pour voir l'affichage
py playtomic_lumieres.py --test-publication  # teste la connexion SFTP et affiche les dossiers
py playtomic_lumieres.py --test-alerte       # teste les alertes (Telegram / Home Assistant)
py playtomic_lumieres.py --diagnostic        # diagnostic de la source configurée
py playtomic_lumieres.py --config config_tennis.json             # tennis via i-Club (port 8081)
py playtomic_lumieres.py --config config_tennis.json --publier   # publie le planning tennis s'il a changé
py playtomic_lumieres.py --test-lumiere Beobank on     # ordre manuel à un relais / émetteur
```

### Sources (`"source"` dans config.json)

| Source | Usage |
|---|---|
| `fichier` | **actuelle** — lit `releve_padel.json` écrit par les tâches planifiées |
| `api` | API officielle Playtomic (`client_id` + `secret`) |
| `iclub` | tennis, page publique i-Club |
| `public` | lecture directe de Playtomic — **bloquée (403), ne pas utiliser** |

### Publication automatique sans fenêtre ouverte (Windows)

Tâche Windows qui lance `--publier` toutes les 30 min de 8:55 à 22:25 (ne publie que si le relevé a changé) — adapter les chemins :

```
schtasks /create /tn "Publication planning padel" /tr "\"C:\chemin\vers\pythonw.exe\" \"C:\chemin\vers\playtomic_lumieres.py\" --publier" /sc daily /st 08:55 /ri 30 /du 13:30 /f
```

---

## Tâches planifiées Claude (relevés)

Deux tâches, liées au PC qui fait les relevés (application Claude ouverte, accès au dossier du script accordé) :

| Tâche | Heures |
|---|---|
| Relevé planning padel (h50) | 8:50, 11:50, 14:50, 17:50 |
| Relevé planning padel (h20) | 10:20, 13:20, 16:20, 19:20 |

Les instructions complètes des tâches sont dans [`docs/tache_releve.md`](docs/tache_releve.md) (pour les recréer sur un autre PC).

---

## Commande des lumières (préparée, désactivée)

Partie `"pilotage"` de `config.json` : relais **Shelly** ou n'importe quelle **adresse web** (Home Assistant, Tasmota, passerelle radio). Mode **simulation** pour tester sans rien commander, journal dans `journal_lumieres.log`. Règles : action seulement aux changements, rien en « inconnu », jamais d'extinction au démarrage.

Voir [`docs/materiel.md`](docs/materiel.md) (télécommandes, émetteurs, relais) et [`docs/installation_pc_club.md`](docs/installation_pc_club.md).

## Fichiers

| Fichier | Dans Git ? | Rôle |
|---|---|---|
| `playtomic_lumieres.py` | ✅ | le script |
| `config.exemple.json`, `config_tennis.exemple.json` | ✅ | modèles de configuration |
| `config.json` | ❌ | configuration réelle (**contient des accès**) |
| `releve_padel.json` | ❌ | dernier relevé |
| `observations.json` | ❌ | mémoire des créneaux relevés |
| `sftp_hote_connu.txt` | ❌ | empreinte du serveur SFTP |
| `derniere_publication.txt`, `diagnostic.json`, `journal_lumieres.log` | ❌ | fonctionnement |

---

## Prochaines étapes

1. Passer à `--publier` + tâche Windows (plus besoin de terminal ouvert).
2. Dérogation API Playtomic → `"source": "api"`.
3. PC du club (Ryzen) : relevés + script + télé en HDMI.
4. Pilotage réel par relais, avec la règle de sécurité : en cas de doute, on n'éteint rien.
5. Tennis : voyants i-Club en attendant BigCaptain.
