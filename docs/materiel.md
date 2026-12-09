# Commande des lumières — matériel

## Situation actuelle
L'éclairage des 2 terrains de padel est commandé par **télécommandes**.

## Option retenue en premier : reproduire les télécommandes depuis le PC

Le PC du club envoie les **mêmes signaux radio** que les télécommandes, via un petit émetteur. Aucun câblage dans le tableau électrique.

```
PC du club ──(réseau)──► émetteur radio ──((( ))) ──► récepteur des lumières (inchangé)
                          (apprend les codes            Beobank / Van der Valk
                           des télécommandes)
```

### À vérifier sur les télécommandes (photo recto/verso + intérieur si possible)
1. **Fréquence** : 433 MHz (le plus courant), 868 MHz, ou infrarouge. Souvent écrite au dos ou sur le circuit.
2. **Code fixe ou code tournant (rolling code)** :
   - code fixe : chaque appui envoie le même signal → **reproductible** ✅
   - code tournant (KeeLoq, type portail) : le signal change à chaque appui → **non reproductible** ❌ → passer à l'option relais
3. **Boutons séparés ON / OFF** ou **un seul bouton bascule** :
   - ON / OFF séparés : idéal (l'ordre est sans ambiguïté)
   - bascule : risque d'inverser l'état si quelqu'un a appuyé à la main → à éviter ou à compléter par un retour d'état
4. Marque / référence du **récepteur** (le boîtier qui commande les projecteurs).

### Émetteurs possibles
| Appareil | Fréquences | Commande depuis le PC | Remarque |
|---|---|---|---|
| **Broadlink RM4 Pro** | 433 MHz + infrarouge | bibliothèque Python `broadlink`, ou Home Assistant | apprend les codes ; le plus simple |
| Sonoff RF Bridge R2 (firmware Tasmota) | 433 MHz | adresse web locale | codes fixes simples seulement |
| Émetteur 868 MHz spécifique | 868 MHz | selon modèle | si la télécommande est en 868 MHz |

Limite commune : **pas de retour d'état** (on ne sait pas si la lumière s'est réellement allumée).

## Option robuste (plus tard) : relais dans le tableau
Relais **Shelly Pro** (ou équivalent) sur la commande des contacteurs de chaque terrain, posés par un électricien.
Avantages : très fiable, état réel connu, commande locale `http://<ip>/rpc/Switch.Set?id=0&on=true`.

## Ce que le script sait déjà faire (`"pilotage"` dans config.json)
- type `shelly` : relais Shelly Gen2/Gen3
- type `http` : n'importe quelle adresse web (Home Assistant, Tasmota, passerelle radio…)
- (à ajouter quand l'émetteur sera choisi : type `broadlink` pour envoyer directement les codes appris)

Règles de sécurité appliquées :
- on n'agit qu'aux **changements** (début / fin de réservation) ;
- **inconnu (orange) → on ne fait rien**, télécommandes ;
- au démarrage, on peut **allumer** si une réservation est en cours, **jamais éteindre** ;
- 3 essais en cas d'échec, puis alerte ;
- chaque ordre est noté dans `journal_lumieres.log`.

Mise en route conseillée : `"actif": true` avec `"simulation": true` pendant quelques jours (le journal montre ce qui *aurait* été fait), puis `"simulation": false`.
Test manuel : `py playtomic_lumieres.py --test-lumiere Beobank on`
