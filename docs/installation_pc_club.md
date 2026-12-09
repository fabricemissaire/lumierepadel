# Installation du PC du club

Matériel : mini-PC **SHS Ryzen 5 5500U** (même modèle que Jarvis), **Windows 11 Pro**, Ethernet, HDMI vers la télé.

## 1. Avant livraison (demander au vendeur)
- [ ] Dans le BIOS : **« Restore on AC power loss » / « Power On »** activé (redémarrage automatique après coupure)

## 2. Windows
- [ ] Compte local avec mot de passe ; **ouverture de session automatique** (`netplwiz`)
- [ ] Alimentation : veille **Jamais**, arrêt de l'écran **Jamais**, pas d'écran de veille
- [ ] Windows Update : heures d'activité 8:00 – 23:00 (pas de redémarrage pendant l'ouverture)
- [ ] Câble Ethernet ; adresse IP fixe (réservation DHCP sur la box du club)

## 3. Logiciels
- [ ] Python 3 (`py --version`)
- [ ] `py -m pip install paramiko` (seulement si publication sur un site web)
- [ ] (selon l'émetteur choisi) `py -m pip install broadlink`
- [ ] Récupérer ce dépôt GitHub dans `C:\padel` (bouton *Code > Download ZIP*, ou GitHub Desktop)
- [ ] Copier `config.exemple.json` en `config.json` et le compléter

## 4. Application Claude
- [ ] Installer l'application de bureau Claude, se connecter (plan payant : nécessaire pour les tâches planifiées)
- [ ] Démarrage automatique de l'application avec Windows
- [ ] Recréer les deux tâches de relevé depuis ce PC (voir `docs/tache_releve.md`), avec le dossier `C:\padel` ajouté à chaque tâche
- [ ] Supprimer les anciennes tâches liées au PC de Fab

## 5. Démarrage automatique du script et de la télé
- [ ] Planificateur de tâches : à l'ouverture de session, `pythonw.exe C:\padel\playtomic_lumieres.py` (page locale + pilotage)
- [ ] Navigateur en plein écran sur la télé, à l'ouverture de session :
  `msedge --kiosk http://localhost:8080/planning --edge-kiosk-type=fullscreen`

## 6. Mise en service de la commande des lumières
- [ ] Émetteur / relais installé et joignable depuis le PC
- [ ] `py playtomic_lumieres.py --test-lumiere Beobank on` puis `off` (idem Van der Valk)
- [ ] `"pilotage": {"actif": true, "simulation": true}` quelques jours → vérifier `journal_lumieres.log`
- [ ] `"simulation": false`
