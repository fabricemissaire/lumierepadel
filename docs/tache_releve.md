# Tâche planifiée « Relevé planning padel »

À recréer dans l'application Claude du PC qui fait les relevés (deux tâches, même instructions) :

| Nom | Planification (Europe/Brussels) |
|---|---|
| Relevé planning padel (h50) | `50 8,11,14,17 * * *` |
| Relevé planning padel (h20) | `20 10,13,16,19 * * *` |

Options : « Nécessite cet ordinateur », approbation automatique, dossier du script ajouté à la tâche
(sinon la tâche ne peut pas écrire `releve_padel.json`).
Adapter le chemin `C:\...\releve_padel.json` ci-dessous au PC utilisé.

---

## Instructions de la tâche

Relevé du planning padel du Royal Smashing Club Nivellois. But : écrire les créneaux LIBRES du jour dans `C:\...\playtomic\releve_padel.json`, lu ensuite par le script de voyants (`playtomic_lumieres.py`, source `"fichier"`).

Règles : une seule lecture de la page publique, dans le navigateur intégré (outils `mcp__remote-devices__Claude_Browser__*`, chargés via ToolSearch avec la requête `mcp__remote-devices__Claude_Browser__`). Pas de connexion à un compte, pas d'appel direct à l'API Playtomic (pas de fetch), pas de contournement si la page est refusée : dans ce cas, ne rien écrire et le signaler avec SendUserMessage.

Étapes :
1. Ouvrir https://playtomic.com/clubs/royal-smashing-club-nivellois (preview_start ou navigate).
2. Exécuter avec javascript_tool ce code, qui lit seulement la page affichée :
   ```js
   await new Promise(r=>setTimeout(r,2000));
   const libres={};
   for (const e of document.querySelectorAll('[data-slot-id]')){const m=e.getAttribute('data-slot-id').match(/^([0-9a-f-]{36})-(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})Z-(\d+)$/); if(m) (libres[m[1]] ||= []).push([m[2], m[3]+':'+m[4], +m[5]]);}
   ({capture_utc:new Date().toISOString(), libres})
   ```
3. Construire ce JSON (heures en UTC, telles que dans data-slot-id ; garder seulement les créneaux dont la date est celle d'aujourd'hui en heure de Bruxelles) :
   ```json
   {"capture_utc": "<capture_utc>", "jour": "<AAAA-MM-JJ du jour, heure de Bruxelles>", "source": "page publique playtomic", "libres": {"<resource_id>": [["HH:MM", 90], ...], ...}}
   ```
   Les deux terrains attendus : `4da94613-e921-4f4c-abd8-cbc05e681cbc` (Beobank) et `33227dac-b2f9-40a5-9700-cc4e225d6e89` (Van der Valk). Un terrain entièrement réservé n'a aucun créneau libre : mettre une liste vide pour lui.
   Si la page ne contient AUCUN élément data-slot-id : vérifier avec get_page_text que la grille des terrains est bien affichée (noms Beobank et Van der Valk et ligne des heures). Si oui, tous les créneaux restants sont réservés : écrire le fichier avec des listes vides. Si la grille n'est pas affichée, la page a peut-être changé : ne pas écrire le fichier et prévenir avec SendUserMessage.
4. Écrire le JSON dans `/mnt/user-data/outputs/releve_padel.json`, puis le copier sur l'ordinateur : d'abord `mcp__remote-devices__device_stage_files` sur le chemin de `releve_padel.json` pour obtenir son mtimeMs, puis `mcp__remote-devices__device_commit_files` vers ce même chemin avec expectedMtimeMs = ce mtimeMs (si le fichier n'existe pas encore, commit sans expectedMtimeMs). Si le dossier n'est pas connecté à la tâche, demander l'accès avec `mcp__remote-devices__device_request_folder_access`.
5. Terminer par un résumé d'une ligne en français : nombre de créneaux libres par terrain (Beobank, Van der Valk).

Si l'ordinateur ou le navigateur intégré est injoignable, ne pas réessayer en boucle : le signaler en une phrase.
