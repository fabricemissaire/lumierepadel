#!/usr/bin/env python3
"""
Lumières padel du Smashing : vert = allumé, rouge = éteint, orange = inconnu.

Deux sources possibles (dans config.json, "source") :
  "public" : lit les créneaux LIBRES affichés publiquement par Playtomic
             (comme la page du club). Un créneau qui disparaît = réservé.
             Aucun identifiant du club n'est utilisé. Non officiel : peut
             casser si Playtomic change son site -> alertes prévues.
  "fichier": relevé fait par Claude dans ton navigateur (releve_padel.json),
             une à quelques fois par jour.
  "iclub"  : page publique de réservation i-Club (tennis du Smashing).
  "api"    : API officielle (plan Champion/Master requis). Prêt pour plus tard.

Commandes :
  python3 playtomic_lumieres.py --diagnostic   # 1er test : vérifie le format, écrit diagnostic.json
  python3 playtomic_lumieres.py                # lance la page http://localhost:8080
  python3 playtomic_lumieres.py --demo         # fausses données, sans Internet
  python3 playtomic_lumieres.py --test-alerte  # envoie une alerte de test
  python3 playtomic_lumieres.py --test-publication   # teste l'envoi vers le site web (SFTP)
  python3 playtomic_lumieres.py --publier            # publie le dernier relevé s'il est nouveau, puis s'arrête
  python3 playtomic_lumieres.py --test-lumiere Beobank on    # ordre manuel à un relais
  python3 playtomic_lumieres.py --config config_tennis.json   # tennis via i-Club

Python 3.9+ standard uniquement, rien à installer.
"""

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo as _ZoneInfo, ZoneInfoNotFoundError
from datetime import tzinfo


class _HeureEurope(tzinfo):
    """Heure belge (CET/CEST, règles UE) si Windows n'a pas la base tzdata."""
    def _ete(self, dt_utc):
        def dernier_dimanche(annee, mois):
            d = datetime(annee, mois, 31, 1, tzinfo=timezone.utc)
            return d - timedelta(days=(d.weekday() + 1) % 7)
        a = dt_utc.year
        return dernier_dimanche(a, 3) <= dt_utc < dernier_dimanche(a, 10)

    def utcoffset(self, dt):
        if dt is None:
            return timedelta(hours=1)
        approx = (dt.replace(tzinfo=None) - timedelta(hours=1)).replace(tzinfo=timezone.utc)
        return timedelta(hours=2 if self._ete(approx) else 1)

    def dst(self, dt):
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt):
        return "CEST" if self.dst(dt) else "CET"

    def fromutc(self, dt):
        u = dt.replace(tzinfo=timezone.utc)
        return (u + timedelta(hours=2 if self._ete(u) else 1)).replace(tzinfo=self)


_CACHE_TZ = {}


def ZoneInfo(nom):
    if nom not in _CACHE_TZ:
        try:
            _CACHE_TZ[nom] = _ZoneInfo(nom)
        except ZoneInfoNotFoundError:
            if nom != "Europe/Brussels":
                raise
            _CACHE_TZ[nom] = _HeureEurope()
    return _CACHE_TZ[nom]

ICI = os.path.dirname(os.path.abspath(__file__))
FICHIER_CACHE = os.path.join(ICI, "observations.json")
UA = "SmashingLumieres/1.0 (eclairage terrains du club)"

CONFIG_DEFAUT = {
    "source": "public",
    "tenant_id": "69e40133-ffd5-4685-9237-04b212371617",   # Royal Smashing Club Nivellois
    "sport_id": "PADEL",
    "ouverture": "09:30",
    "fermeture": "21:30",
    "minutes_avant": 5,
    "minutes_apres": 5,
    "intervalle_sync_s": 180,
    "pas_minutes": 30,            # taille des blocs (les créneaux Playtomic sont à :00 / :30)
    "duree_creneau": 90,          # grille des créneaux du club (depuis l'ouverture)
    "gel_avant_min": 5,           # l'état d'un créneau est figé X min avant son début
    "heures_slots": "utc",        # vérifié : Playtomic renvoie les heures en UTC ("auto" pour détecter)
    "noms_terrains": {            # identifiants relevés sur la page publique du club
        "4da94613-e921-4f4c-abd8-cbc05e681cbc": "Beobank",
        "33227dac-b2f9-40a5-9700-cc4e225d6e89": "Van der Valk",
    },
    "fuseau": "Europe/Brussels",
    "sport": "padel",             # texte affiché dans les titres (padel / tennis)
    "port": 8080,
    "alertes": {
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "home_assistant_webhook": "",   # ex. http://homeassistant.local:8123/api/webhook/lumieres_padel
        "erreurs_avant_alerte": 3,
    },
    # Commande des lumières (relais). Désactivée par défaut ; "simulation" = journal seulement.
    "pilotage": {
        "actif": False,
        "simulation": True,
        "intervalle_s": 30,
        "terrains": {
            # "<resource_id>": {"type": "shelly", "adresse": "192.168.1.50", "canal": 0}
            # "<resource_id>": {"type": "http", "url_allumer": "http://...", "url_eteindre": "http://..."}
        },
    },
    # Publication des pages sur un hébergement web (one.com) par SFTP
    "publication": {
        "active": False,
        "hote": "ssh.exemple.service.one",
        "port": 22,
        "utilisateur": "",
        "mot_de_passe": "",
        "dossier": "padel",          # dossier sur l'hébergement (créé si besoin)
        "intervalle_s": 300,
    },
    # Uniquement pour "source": "iclub" (page publique de réservation i-Club, tennis)
    "iclub": {"club_id": 80, "activite_id": 108, "noms_terrains": [], "terrains_attendus": 6,
              "terrains_eclaires": []},   # vide = tous ; sinon seulement ces terrains (ex. les bulles)
    # Uniquement pour "source": "api"
    "client_id": "",
    "secret": "",
}


def charger_config(chemin=None):
    cfg = json.loads(json.dumps(CONFIG_DEFAUT))
    chemin = chemin or os.path.join(ICI, "config.json")
    if os.path.exists(chemin):
        with open(chemin, encoding="utf-8") as f:
            perso = json.load(f)
        alertes = perso.pop("alertes", {})
        iclub = perso.pop("iclub", {})
        publication = perso.pop("publication", {})
        pilotage = perso.pop("pilotage", {})
        cfg.update(perso)
        cfg["alertes"].update(alertes)
        cfg["iclub"].update(iclub)
        cfg["publication"].update(publication)
        cfg["pilotage"].update(pilotage)
    return cfg


def hm_vers_min(texte):
    h, m = texte.split(":")[:2]
    return int(h) * 60 + int(m)


class ErreurSource(Exception):
    def __init__(self, message, code=None, format_change=False):
        super().__init__(message)
        self.code = code
        self.format_change = format_change


def http_json(methode, url, corps=None, entetes=None):
    donnees = json.dumps(corps).encode() if corps is not None else None
    req = urllib.request.Request(url, data=donnees, method=methode)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json")
    if donnees is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (entetes or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "null")
    except urllib.error.HTTPError as e:
        raise ErreurSource(f"HTTP {e.code} sur {url.split('?')[0]}", e.code)
    except urllib.error.URLError as e:
        raise ErreurSource(f"Réseau : {e.reason}")
    except json.JSONDecodeError:
        raise ErreurSource(f"Réponse non JSON sur {url.split('?')[0]}", format_change=True)


# ==========================================================================
# Source PUBLIQUE : créneaux libres
# ==========================================================================
URL_DISPO = "https://playtomic.com/api/clubs/availability"   # adresse utilisée par la page publique du club


class SourcePublique:
    def __init__(self, cfg):
        self.cfg = cfg
        self.variante = (URL_DISPO, ("date",))
        # Les terrains viennent de config.json (un terrain complet n'apparaît pas dans les dispos)
        self.terrains = dict(cfg["noms_terrains"])
        self.mode_heures = cfg["heures_slots"] if cfg["heures_slots"] != "auto" else None

    def charger_club(self):
        if not self.terrains:
            raise ErreurSource("Aucun terrain dans config.json (noms_terrains)", format_change=True)
        return {"tenant_name": "(depuis config.json)", "resources": self.terrains}

    def disponibilites(self, jour):
        params = {"tenant_id": self.cfg["tenant_id"], "date": jour.isoformat(), "sport_id": self.cfg["sport_id"]}
        rep = http_json("GET", f"{URL_DISPO}?{urllib.parse.urlencode(params)}")
        verifier_format_dispo(rep)
        for b in rep:                                   # terrain inconnu : on l'ajoute et on prévient
            if b["resource_id"] not in self.terrains:
                self.terrains[b["resource_id"]] = b["resource_id"][:8]
                print(f"Nouveau terrain inconnu : {b['resource_id']} (à nommer dans config.json)", flush=True)
        return rep


def verifier_format_dispo(rep):
    if not isinstance(rep, list):
        raise ErreurSource("Disponibilités : une liste était attendue", format_change=True)
    for bloc in rep:
        if not isinstance(bloc, dict) or "resource_id" not in bloc or not isinstance(bloc.get("slots"), list):
            raise ErreurSource("Disponibilités : champs resource_id/slots absents", format_change=True)
        for s in bloc["slots"]:
            if "start_time" not in s or "duration" not in s:
                raise ErreurSource("Disponibilités : champs start_time/duration absents", format_change=True)


def creneaux_libres(rep, tz, mode_heures, jour_demande):
    """-> {resource_id: [(debut_utc, fin_utc), ...]} intervalles libres."""
    libres = {}
    for bloc in rep:
        jour = bloc.get("start_date") or jour_demande.isoformat()
        for s in bloc["slots"]:
            d = datetime.strptime(f"{jour}T{s['start_time'][:8]}", "%Y-%m-%dT%H:%M:%S")
            d = d.replace(tzinfo=timezone.utc) if mode_heures == "utc" else d.replace(tzinfo=tz)
            d = d.astimezone(timezone.utc)
            libres.setdefault(bloc["resource_id"], []).append((d, d + timedelta(minutes=int(s["duration"]))))
    return libres


def detecter_mode_heures(rep, cfg, jour):
    """Compare le 1er créneau d'une journée complète à l'heure d'ouverture."""
    tz = ZoneInfo(cfg["fuseau"])
    heures = [hm_vers_min(s["start_time"]) for b in rep for s in b["slots"]]
    if not heures:
        return None
    premier = min(heures)
    ouverture = hm_vers_min(cfg["ouverture"])
    decalage = int(datetime.combine(jour, datetime.min.time(), tz).utcoffset().total_seconds() // 60)
    if premier == ouverture:
        return "local"
    if premier == ouverture - decalage:
        return "utc"
    return None


# ==========================================================================
# Mémoire des blocs (source publique)
# ==========================================================================
class Observations:
    """Pour chaque terrain et chaque bloc de 30 min : 'libre' ou 'occupe',
    tel que vu juste avant que le bloc commence (ensuite il est figé)."""

    def __init__(self):
        self.blocs = {}   # resource_id -> {"2026-12-07T19:00": "occupe"}
        self.charger()

    def charger(self):
        try:
            with open(FICHIER_CACHE, encoding="utf-8") as f:
                self.blocs = json.load(f)
        except (OSError, ValueError):
            self.blocs = {}

    def sauver(self):
        limite = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        for rid in self.blocs:
            self.blocs[rid] = {k: v for k, v in self.blocs[rid].items() if k >= limite}
        tmp = FICHIER_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.blocs, f)
        os.replace(tmp, FICHIER_CACHE)

    def mettre_a_jour(self, terrains, libres, jour, cfg, maintenant):
        tz = ZoneInfo(cfg["fuseau"])
        pas = timedelta(minutes=cfg["pas_minutes"])
        gel = timedelta(minutes=cfg["gel_avant_min"])
        debut = datetime.combine(jour, datetime.min.time(), tz) + timedelta(minutes=hm_vers_min(cfg["ouverture"]))
        fin = datetime.combine(jour, datetime.min.time(), tz) + timedelta(minutes=hm_vers_min(cfg["fermeture"]))
        grille = timedelta(minutes=cfg["duree_creneau"])
        for rid in terrains:
            intervalles = libres.get(rid, [])
            memo = self.blocs.setdefault(rid, {})
            b = debut
            while b < fin:
                bu = b.astimezone(timezone.utc)
                # Playtomic n'affiche plus un créneau dès qu'il a commencé : on ne juge un bloc
                # que si le créneau de la grille qui le contient n'a pas encore commencé.
                debut_creneau = debut + ((b - debut) // grille) * grille
                if debut_creneau.astimezone(timezone.utc) - gel > maintenant:
                    libre = any(d <= bu and bu + pas <= f for d, f in intervalles)
                    memo[bu.strftime("%Y-%m-%dT%H:%M")] = "libre" if libre else "occupe"
                b += pas

    def occupations(self, rid, cfg):
        """-> liste (debut_utc, fin_utc, statut) des blocs connus."""
        pas = timedelta(minutes=cfg["pas_minutes"])
        out = []
        for k, v in self.blocs.get(rid, {}).items():
            d = datetime.strptime(k, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
            out.append((d, d + pas, v))
        return sorted(out)


# ==========================================================================
# Source API OFFICIELLE (plan Champion / Master)
# ==========================================================================
class SourceAPI:
    BASE = "https://thirdparty.playtomic.io/api/v1"

    def __init__(self, cfg):
        self.cfg = cfg
        self.jeton, self.expire = None, 0
        self.terrains = {}

    def _jeton(self):
        if not self.jeton or time.time() > self.expire - 300:
            rep = http_json("POST", f"{self.BASE}/oauth/token",
                            {"client_id": self.cfg["client_id"], "secret": self.cfg["secret"]})
            self.jeton = rep.get("token")
            self.expire = time.time() + int(rep.get("expires_in", 3600))
        return self.jeton

    def reservations(self, debut, fin):
        params = {"tenant_id": self.cfg["tenant_id"], "page": 0, "size": 200,
                  "start_booking_date": debut.strftime("%Y-%m-%dT%H:%M:%S"),
                  "end_booking_date": fin.strftime("%Y-%m-%dT%H:%M:%S")}
        rep = http_json("GET", f"{self.BASE}/bookings?{urllib.parse.urlencode(params)}",
                        entetes={"Authorization": f"Bearer {self._jeton()}"})
        if isinstance(rep, dict):
            rep = rep.get("content") or rep.get("data") or []
        out = {}
        for r in rep or []:
            if r.get("is_canceled") or r.get("status") == "CANCELED":
                continue
            self.terrains.setdefault(r.get("resource_id"), r.get("resource_name") or r.get("resource_id"))
            d = datetime.strptime(r["booking_start_date"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            f = datetime.strptime(r["booking_end_date"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            out.setdefault(r.get("resource_id"), []).append((d, f, "occupe"))
        return out


# ==========================================================================
# Source FICHIER : relevé fait par Claude dans ton navigateur (releve_padel.json)
# ==========================================================================
FICHIER_RELEVE = os.path.join(ICI, "releve_padel.json")


class SourceFichier:
    """Lit releve_padel.json : les créneaux LIBRES vus sur la page publique du club,
    avec l'heure du relevé. Même logique que la source publique."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.terrains = dict(cfg["noms_terrains"])
        self.dernier_mtime = None

    def lire(self):
        try:
            with open(FICHIER_RELEVE, encoding="utf-8") as f:
                rel = json.load(f)
        except FileNotFoundError:
            raise ErreurSource("Pas encore de relevé (releve_padel.json absent)")
        except ValueError:
            raise ErreurSource("releve_padel.json illisible", format_change=True)
        try:
            capture = datetime.fromisoformat(rel["capture_utc"].replace("Z", "+00:00"))
            jour = date.fromisoformat(rel["jour"])
            libres = {}
            for rid, slots in rel["libres"].items():
                for hm, duree in slots:
                    d = datetime.strptime(f"{rel['jour']}T{hm}", "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
                    libres.setdefault(rid, []).append((d, d + timedelta(minutes=int(duree))))
        except (KeyError, ValueError, TypeError) as e:
            raise ErreurSource(f"releve_padel.json : format inattendu ({e})", format_change=True)
        return capture, jour, libres


# ==========================================================================
# Source I-CLUB : page publique « Réserver un terrain » (tennis)
# ==========================================================================
import re

RE_RESA = re.compile(r"\{\s*'Id'\s*:\s*(\d+)\s*,\s*'start'\s*:\s*new Date\(([^)]*)\)\s*,\s*"
                     r"'end'\s*:\s*new Date\(([^)]*)\)\s*,\s*'title'\s*:\s*'([^']*)'\s*,\s*userId\s*:\s*(\d+)")
RE_TERRAINS = re.compile(r"users\s*:\s*\[\s*(?://[^\n]*\n)?((?:\s*'[^']*'\s*,?)+)\s*\]")


class SourceIClub:
    URL = "https://www.iclub.be/register6_public.asp"

    def __init__(self, cfg):
        self.cfg = cfg
        self.terrains = {}

    def page(self, jour):
        c = self.cfg["iclub"]
        params = {"J": jour.day, "M": jour.month, "A": jour.year, "ClubID": c["club_id"],
                  "ActiviteID": c["activite_id"], "MembreID": 0, "LG2": "FR", "NbJoursaAfficher": 1}
        req = urllib.request.Request(f"{self.URL}?{urllib.parse.urlencode(params)}")
        req.add_header("User-Agent", UA)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("windows-1252", errors="replace")
        except urllib.error.HTTPError as e:
            raise ErreurSource(f"HTTP {e.code} sur i-Club", e.code)
        except urllib.error.URLError as e:
            raise ErreurSource(f"Réseau : {e.reason}")

    def reservations(self, jour, tz):
        html = self.page(jour)
        m = RE_TERRAINS.search(html)
        noms = re.findall(r"'([^']*)'", m.group(1)) if m else []
        noms = noms or list(self.cfg["iclub"]["noms_terrains"])
        if not noms:
            raise ErreurSource("i-Club : liste des terrains introuvable", format_change=True)
        if not re.search(r"events\s*:\s*\[", html):
            raise ErreurSource("i-Club : la liste des réservations n'est plus dans la page (page modifiée ?)",
                               format_change=True)
        attendus = self.cfg["iclub"].get("terrains_attendus")
        if attendus and len(noms) != int(attendus):
            raise ErreurSource(f"i-Club : {len(noms)} terrains trouvés au lieu de {attendus} (page modifiée ?)",
                               format_change=True)
        if "ClubID" not in html and str(self.cfg["iclub"]["club_id"]) not in html:
            raise ErreurSource("i-Club : la page reçue n'est pas le planning du club", format_change=True)
        self.terrains = {str(i): n.strip() for i, n in enumerate(noms)}
        garder = [re.sub(r"\s+", "", n).lower() for n in self.cfg["iclub"].get("terrains_eclaires") or []]
        if garder:
            self.terrains = {rid: n for rid, n in self.terrains.items()
                             if re.sub(r"\s+", "", n).lower() in garder}
            if len(self.terrains) != len(garder):
                raise ErreurSource("i-Club : terrains à éclairer introuvables "
                                   f"({', '.join(self.cfg['iclub']['terrains_eclaires'])})", format_change=True)
        out = {rid: [] for rid in self.terrains}
        for _id, debut, fin, titre, uid in RE_RESA.findall(html):
            if int(uid) >= len(noms) or uid not in out or re.search(r"ferm", titre, re.I):
                continue                      # colonnes fantômes / terrain fermé
            def conv(txt):
                v = [x.strip() for x in txt.split(",")]
                annee = jour.year if v[0] == "year" else int(v[0])
                # mois JavaScript : 0 = janvier
                return datetime(annee, int(v[1]) + 1, int(v[2]), int(v[3]), int(v[4]),
                                tzinfo=tz).astimezone(timezone.utc)
            out[uid].append((conv(debut), conv(fin), "occupe"))
        return out


# ==========================================================================
# Alertes
# ==========================================================================
class Alertes:
    def __init__(self, cfg):
        self.cfg = cfg["alertes"]
        self.probleme_actif = None

    def envoyer(self, titre, message):
        print(f"*** ALERTE : {titre} — {message}", file=sys.stderr, flush=True)
        c = self.cfg
        if c.get("telegram_bot_token") and c.get("telegram_chat_id"):
            try:
                url = f"https://api.telegram.org/bot{c['telegram_bot_token']}/sendMessage"
                http_json("POST", url, {"chat_id": c["telegram_chat_id"], "text": f"🎾 {titre}\n{message}"})
            except Exception as e:
                print(f"Telegram : échec ({e})", file=sys.stderr)
        if c.get("home_assistant_webhook"):
            try:
                http_json("POST", c["home_assistant_webhook"], {"title": titre, "message": message})
            except Exception as e:
                print(f"Home Assistant : échec ({e})", file=sys.stderr)

    def probleme(self, cle, titre, message):
        if self.probleme_actif != cle:          # une seule alerte par incident
            self.probleme_actif = cle
            self.envoyer(titre, message)

    def retabli(self):
        if self.probleme_actif:
            self.probleme_actif = None
            self.envoyer("Lumières padel : rétabli", "La lecture de Playtomic fonctionne à nouveau.")


# ==========================================================================
# État partagé + synchronisation
# ==========================================================================
class Etat:
    def __init__(self, cfg):
        self.verrou = threading.Lock()
        self.terrains = {}            # resource_id -> nom
        self.intervalles = {}         # resource_id -> [(debut, fin, statut)]
        self.derniere_sync = None
        self.erreur = None
        self.erreurs_suite = 0
        self.mode_heures = None
        self.signature = None         # identifiant du dernier relevé intégré (pour la publication)


def nom_terrain(cfg, rid, defaut):
    return cfg["noms_terrains"].get(rid) or defaut or rid


def boucle_sync(etat, cfg, demo):
    tz = ZoneInfo(cfg["fuseau"])
    alertes = Alertes(cfg)
    pause = max(60, int(cfg["intervalle_sync_s"]))
    obs = Observations()
    source = {"api": SourceAPI, "iclub": SourceIClub, "fichier": SourceFichier}.get(cfg["source"], SourcePublique)(cfg)

    while True:
        maintenant = datetime.now(timezone.utc)
        aujourdhui = maintenant.astimezone(tz).date()
        signature = None
        try:
            if demo:
                terrains, intervalles = donnees_demo(cfg, maintenant), None
                intervalles = terrains[1]
                terrains = terrains[0]
            elif cfg["source"] == "fichier":
                capture, jour_releve, libres = source.lire()
                signature = capture.isoformat()
                mtime = os.path.getmtime(FICHIER_RELEVE)
                if mtime != source.dernier_mtime:          # nouveau relevé : on l'intègre
                    obs.mettre_a_jour(source.terrains, libres, jour_releve, cfg, capture)
                    obs.sauver()
                    source.dernier_mtime = mtime
                terrains = dict(source.terrains)
                intervalles = {rid: obs.occupations(rid, cfg) for rid in terrains}
                if jour_releve != aujourdhui:
                    with etat.verrou:
                        etat.terrains = {rid: nom_terrain(cfg, rid, n) for rid, n in terrains.items()}
                        etat.intervalles = intervalles
                    raise ErreurSource(f"Pas de relevé pour aujourd'hui (dernier : {jour_releve:%d/%m})")
            elif cfg["source"] == "iclub":
                intervalles = {}
                for jour in (aujourdhui - timedelta(days=1), aujourdhui, aujourdhui + timedelta(days=1)):
                    for rid, l in source.reservations(jour, tz).items():
                        intervalles.setdefault(rid, []).extend(l)
                terrains = dict(source.terrains)
            elif cfg["source"] == "api":
                minuit = datetime.combine(aujourdhui, datetime.min.time(), tz)
                intervalles = source.reservations((minuit - timedelta(hours=3)).astimezone(timezone.utc),
                                                  (minuit + timedelta(hours=30)).astimezone(timezone.utc))
                terrains = dict(source.terrains)
            else:
                source.charger_club()
                demain = aujourdhui + timedelta(days=1)
                rep_demain = source.disponibilites(demain)
                if cfg["heures_slots"] == "auto":
                    detecte = detecter_mode_heures(rep_demain, cfg, demain)
                    if detecte:
                        source.mode_heures = detecte
                if not source.mode_heures:
                    raise ErreurSource("Impossible de savoir si les heures Playtomic sont en UTC ou en heure locale "
                                       "(vérifie ouverture/fermeture dans config.json, ou mets heures_slots)",
                                       format_change=True)
                rep = source.disponibilites(aujourdhui)
                for jour, r in ((aujourdhui, rep), (demain, rep_demain)):
                    obs.mettre_a_jour(source.terrains, creneaux_libres(r, tz, source.mode_heures, jour),
                                      jour, cfg, maintenant)
                obs.sauver()
                terrains = dict(source.terrains)
                intervalles = {rid: obs.occupations(rid, cfg) for rid in terrains}
                if not terrains:
                    raise ErreurSource("Aucun terrain trouvé pour ce club", format_change=True)

            with etat.verrou:
                etat.terrains = {rid: nom_terrain(cfg, rid, n) for rid, n in terrains.items()}
                etat.intervalles = intervalles
                etat.derniere_sync = maintenant
                etat.erreur = None
                etat.erreurs_suite = 0
                etat.mode_heures = getattr(source, "mode_heures", None)
                etat.signature = signature or maintenant.strftime("%Y-%m-%dT%H")
            alertes.retabli()
            print(f"[{maintenant.astimezone(tz):%H:%M:%S}] synchro OK ({len(terrains)} terrains)", flush=True)
            attente = pause

        except Exception as e:
            with etat.verrou:
                etat.erreur = str(e)
                etat.erreurs_suite += 1
                n = etat.erreurs_suite
            print(f"[{maintenant.astimezone(tz):%H:%M:%S}] ERREUR : {e}", file=sys.stderr, flush=True)
            if getattr(e, "format_change", False):
                alertes.probleme("format", "Lumières padel : Playtomic a changé",
                                 f"Le format des données ne correspond plus. Détail : {e}. "
                                 "Les voyants passent en « inconnu » : reprendre les télécommandes.")
            elif n >= int(cfg["alertes"]["erreurs_avant_alerte"]):
                alertes.probleme("erreurs", "Lumières padel : lecture impossible",
                                 f"{n} échecs de suite. Dernière erreur : {e}")
            code = getattr(e, "code", None)
            attente = pause * 3 if code in (403, 429) else pause   # bloqué : on ralentit
        time.sleep(attente)


def donnees_demo(cfg, maintenant):
    base = maintenant.replace(second=0, microsecond=0)
    base = base - timedelta(minutes=base.minute % 30)
    pas = timedelta(minutes=30)
    def blocs(debut, n, statut):
        return [(base + debut + i * pas, base + debut + (i + 1) * pas, statut) for i in range(n)]
    terrains = {"demo-beobank": "Beobank", "demo-vdv": "Van der Valk"}
    intervalles = {
        "demo-beobank": blocs(-pas, 3, "occupe") + blocs(2 * pas, 2, "libre"),
        "demo-vdv": blocs(-pas, 2, "libre") + blocs(pas, 3, "occupe"),
    }
    return terrains, intervalles


# ==========================================================================
# Calcul des voyants
# ==========================================================================
def calculer(etat, cfg):
    tz = ZoneInfo(cfg["fuseau"])
    maintenant = datetime.now(timezone.utc)
    avant = timedelta(minutes=cfg["minutes_avant"])
    apres = timedelta(minutes=cfg["minutes_apres"])
    perime = (etat.derniere_sync is None or
              maintenant - etat.derniere_sync > timedelta(seconds=3 * max(60, int(cfg["intervalle_sync_s"])) + 60))
    jour = maintenant.astimezone(tz).date()
    ouv = datetime.combine(jour, datetime.min.time(), tz) + timedelta(minutes=hm_vers_min(cfg["ouverture"]))
    ferm = datetime.combine(jour, datetime.min.time(), tz) + timedelta(minutes=hm_vers_min(cfg["fermeture"]))

    def hl(d):
        loc = d.astimezone(tz)
        if loc.date() == jour:
            return loc.strftime("%H:%M")
        if loc.date() == jour + timedelta(days=1):
            return "demain " + loc.strftime("%H:%M")
        return loc.strftime("%d/%m %H:%M")

    resultat = []
    for rid, nom in sorted(etat.terrains.items(), key=lambda x: (int(x[0]) if x[0].isdigit() else 999, x[1])):
        blocs = etat.intervalles.get(rid, [])
        occupes = [(d, f) for d, f, s in blocs if s == "occupe"]
        # fusion des blocs occupés consécutifs en réservations
        fusion = []
        for d, f in sorted(occupes):
            if fusion and d <= fusion[-1][1]:
                fusion[-1] = (fusion[-1][0], max(f, fusion[-1][1]))
            else:
                fusion.append((d, f))

        allume = any(d - avant <= maintenant < f + apres for d, f in fusion)
        hors_heures = not (ouv - avant <= maintenant < ferm + apres)
        if hors_heures and cfg["source"] in ("public", "fichier"):
            statut = False                    # club fermé : lumières éteintes, même sans relevé du jour
        elif perime:
            statut = None
        elif allume:
            statut = True
        elif cfg["source"] not in ("public", "fichier") or not (ouv <= maintenant < ferm):
            statut = False
        else:
            # source publique, pendant les heures d'ouverture : le bloc actuel est-il connu ?
            connu = any(d <= maintenant < f for d, f, _ in blocs)
            statut = False if connu else None

        en_cours = next(((d, f) for d, f in fusion if d - avant <= maintenant < f + apres), None)
        prochaine = next(((d, f) for d, f in fusion if d - avant > maintenant), None)
        resultat.append({
            "terrain": nom,
            "resource_id": rid,
            "allume": statut,
            "etat": {True: "allume", False: "eteint", None: "inconnu"}[statut],
            "reservation_en_cours": {"debut": hl(en_cours[0]), "fin": hl(en_cours[1])} if en_cours else None,
            "prochaine_reservation": {"debut": hl(prochaine[0]), "fin": hl(prochaine[1])} if prochaine else None,
        })
    return resultat, perime


# ==========================================================================
# Page web
# ==========================================================================
PAGE = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="30">
<title>Lumières padel</title>
<style>
 body{{margin:0;font-family:system-ui,sans-serif;background:#0f1419;color:#e6e6e6}}
 h1{{font-weight:600;margin:24px;font-size:1.6rem}}
 .grille{{display:flex;flex-wrap:wrap;gap:20px;padding:0 24px}}
 .carte{{flex:1 1 280px;border-radius:16px;padding:24px;background:#1c232b;border:2px solid #e5484d;text-align:center}}
 .carte.on{{border-color:#30c46c}} .carte.inconnu{{border-color:#f5a623}}
 .nom{{font-size:1.6rem;font-weight:600}}
 .voyant{{width:120px;height:120px;border-radius:50%;margin:20px auto;background:#e5484d;box-shadow:0 0 40px rgba(229,72,77,.6)}}
 .on .voyant{{background:#30c46c;box-shadow:0 0 50px rgba(48,196,108,.7)}}
 .inconnu .voyant{{background:#f5a623;box-shadow:0 0 40px rgba(245,166,35,.6)}}
 .statut{{font-size:1.4rem;font-weight:700;color:#e5484d}}
 .on .statut{{color:#30c46c}} .inconnu .statut{{color:#f5a623}}
 .detail{{margin-top:10px;color:#a9b4bf;line-height:1.5}}
 .pied{{margin:24px;color:#6b7782;font-size:.9rem}}
 .err{{margin:0 24px 16px;padding:12px;border-radius:8px;background:#4a1f1f;color:#ffb4b4}}
 .demo{{background:#3a3214;color:#f5c542;padding:4px 10px;border-radius:6px;font-size:.8rem;margin-left:8px}}
</style></head><body>
<h1>Éclairage des terrains {demo}</h1>
{erreur}
<div class="grille">{cartes}</div>
<div class="pied"><a href="/planning" style="color:#8ab4f8">Voir le planning de la journée</a> · Mis à jour {maj} · synchro Playtomic : {sync} · source : {source} · marge {avant} min avant / {apres} min après</div>
</body></html>"""


def rendre_page(terrains, etat, cfg, demo):
    tz = ZoneInfo(cfg["fuseau"])
    cartes = []
    for t in terrains:
        classe = {"allume": "on", "eteint": "", "inconnu": "inconnu"}[t["etat"]]
        texte = {"allume": "ALLUMÉ", "eteint": "ÉTEINT", "inconnu": "INCONNU"}[t["etat"]]
        lignes = []
        if t["reservation_en_cours"]:
            lignes.append(f"Occupé {t['reservation_en_cours']['debut']} – {t['reservation_en_cours']['fin']}")
        if t["prochaine_reservation"]:
            lignes.append(f"Prochaine : {t['prochaine_reservation']['debut']} – {t['prochaine_reservation']['fin']}")
        if t["etat"] == "inconnu":
            lignes.append("Pas de donnée fiable : utiliser la télécommande")
        if not lignes:
            lignes.append("Plus de réservation aujourd'hui")
        cartes.append(f'<div class="carte {classe}"><div class="nom">{escape(t["terrain"])}</div>'
                      f'<div class="voyant"></div><div class="statut">{texte}</div>'
                      f'<div class="detail">{"<br>".join(escape(l) for l in lignes)}</div></div>')
    sync = etat.derniere_sync.astimezone(tz).strftime("%H:%M:%S") if etat.derniere_sync else "jamais"
    return PAGE.format(
        demo='<span class="demo">DÉMO</span>' if demo else "",
        erreur=f'<div class="err">⚠ {escape(etat.erreur)}</div>' if etat.erreur else "",
        cartes="".join(cartes) or "<p>En attente de la première synchro…</p>",
        maj=datetime.now(tz).strftime("%H:%M:%S"), sync=sync,
        source="démo" if demo else cfg["source"], avant=cfg["minutes_avant"], apres=cfg["minutes_apres"])


PAGE_PLANNING = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="30">
<title>Planning padel</title>
<style>
 body{{margin:0;font-family:system-ui,sans-serif;background:#0f1419;color:#e6e6e6}}
 h1{{font-weight:600;margin:24px 24px 4px;font-size:1.6rem}}
 .sous{{margin:0 24px 20px;color:#8a96a3}}
 .sous a{{color:#8ab4f8}}
 .grille{{margin:0 24px;background:#1c232b;border-radius:16px;padding:16px 20px 20px}}
 .ligne{{display:flex;align-items:center;margin:10px 0}}
 .nom{{width:210px;flex:none;font-size:1.15rem;font-weight:600;display:flex;align-items:center;gap:12px}}
 .lampe{{width:30px;height:30px;border-radius:50%;flex:none;background:#e5484d;box-shadow:0 0 14px rgba(229,72,77,.6)}}
 .lampe.allume{{background:#30c46c;box-shadow:0 0 18px rgba(48,196,108,.8)}}
 .lampe.inconnu{{background:#f5a623;box-shadow:0 0 14px rgba(245,166,35,.6)}}
 .etat{{display:block;font-size:.8rem;font-weight:700;letter-spacing:.04em;color:#e5484d}}
 .etat.allume{{color:#30c46c}} .etat.inconnu{{color:#f5a623}}
 .piste{{position:relative;flex:1;height:64px;background:#262f39;border-radius:10px;overflow:hidden}}
 .heures{{position:relative;flex:1;height:22px;color:#8a96a3;font-size:.85rem}}
 .heures span{{position:absolute;transform:translateX(-50%)}}
 .bloc{{position:absolute;top:0;bottom:0;display:flex;align-items:center;justify-content:center;
        font-size:.95rem;font-weight:600;border-right:1px solid #0f1419;box-sizing:border-box;white-space:nowrap;overflow:hidden}}
 .reserve{{background:#30c46c;color:#06210f}}
 .libre{{background:#2d3743;color:#6b7782}}
 .inconnu{{background:repeating-linear-gradient(45deg,#f5a623 0 8px,#c98712 8px 16px);color:#2b1c00}}
 .passe{{opacity:.35}}
 .maintenant{{position:absolute;top:-4px;bottom:-4px;width:3px;background:#4f8cff;border-radius:2px;z-index:2}}
 .legende{{display:flex;gap:22px;margin:18px 24px;color:#a9b4bf;font-size:.9rem}}
 .legende i{{display:inline-block;width:14px;height:14px;border-radius:3px;margin-right:6px;vertical-align:-2px}}
 .err{{margin:0 24px 16px;padding:12px;border-radius:8px;background:#4a1f1f;color:#ffb4b4}}
</style></head><body>
<h1>Planning padel — {jour}</h1>
<div class="sous">Dernière lecture : {sync} · mis à jour {maj} · <a href="/">voir les voyants</a></div>
{erreur}
<div class="grille">
 <div class="ligne"><div class="nom"></div><div class="heures">{heures}</div></div>
 {lignes}
</div>
<div class="legende"><span><i class="reserve"></i>Réservé (lumière)</span><span><i class="libre"></i>Libre</span>
<span><i class="inconnu"></i>Inconnu</span><span><i style="background:#4f8cff"></i>Maintenant</span>
<span>· Voyant : <b style="color:#30c46c">vert</b> allumé, <b style="color:#e5484d">rouge</b> éteint, <b style="color:#f5a623">orange</b> inconnu</span></div>
</body></html>"""

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]


def rendre_planning(etat, cfg):
    tz = ZoneInfo(cfg["fuseau"])
    maintenant = datetime.now(timezone.utc)
    jour = maintenant.astimezone(tz).date()
    base = datetime.combine(jour, datetime.min.time(), tz)
    ouv = base + timedelta(minutes=hm_vers_min(cfg["ouverture"]))
    ferm = base + timedelta(minutes=hm_vers_min(cfg["fermeture"]))
    if cfg["source"] not in ("public", "fichier"):          # i-Club / API : journée plus large
        ouv, ferm = base + timedelta(hours=8), base + timedelta(hours=23)
    total = (ferm - ouv).total_seconds()
    pas = timedelta(minutes=cfg["pas_minutes"])

    def pct(d):
        return max(0.0, min(100.0, (d - ouv).total_seconds() / total * 100))

    def hl(d):
        return d.astimezone(tz).strftime("%H:%M")

    heures = []
    h = ouv.replace(minute=0) + (timedelta(hours=1) if ouv.minute else timedelta())
    while h <= ferm:
        heures.append(f'<span style="left:{pct(h):.2f}%">{h:%H}h</span>')
        h += timedelta(hours=1)

    voyants = {t["resource_id"]: t["etat"] for t in calculer(etat, cfg)[0]}
    lignes = []
    for rid, nom in sorted(etat.terrains.items(), key=lambda x: (int(x[0]) if x[0].isdigit() else 999, x[1])):
        blocs = etat.intervalles.get(rid, [])
        lum = voyants.get(rid, "inconnu")
        lum_txt = {"allume": "ALLUMÉ", "eteint": "ÉTEINT", "inconnu": "INCONNU"}[lum]
        statuts = []                                     # statut de chaque pas de 30 min
        b = ouv
        while b < ferm:
            bu, fu = b.astimezone(timezone.utc), (b + pas).astimezone(timezone.utc)
            occupe = any(d < fu and f > bu for d, f, st in blocs if st == "occupe")
            libre = any(d <= bu and fu <= f for d, f, st in blocs if st == "libre")
            if occupe:
                st = "reserve"
            elif libre or cfg["source"] not in ("public", "fichier"):
                st = "libre"
            else:
                st = "inconnu"
            statuts.append((b, b + pas, st))
            b += pas
        # fusion des pas consécutifs de même statut
        segments = []
        for d, f, st in statuts:
            if segments and segments[-1][2] == st:
                segments[-1] = (segments[-1][0], f, st)
            else:
                segments.append((d, f, st))
        html = []
        for d, f, st in segments:
            classe = st + (" passe" if f.astimezone(timezone.utc) <= maintenant else "")
            texte = {"reserve": f"{hl(d)} – {hl(f)}", "libre": "", "inconnu": "?"}[st]
            html.append(f'<div class="bloc {classe}" style="left:{pct(d):.2f}%;width:{pct(f) - pct(d):.2f}%" '
                        f'title="{hl(d)} – {hl(f)}">{texte}</div>')
        if ouv <= maintenant.astimezone(tz) <= ferm:
            html.append(f'<div class="maintenant" style="left:{pct(maintenant.astimezone(tz)):.2f}%"></div>')
        lignes.append(f'<div class="ligne"><div class="nom"><div class="lampe {lum}"></div>'
                      f'<div>{escape(nom)}<span class="etat {lum}">💡 {lum_txt}</span></div></div>'
                      f'<div class="piste">{"".join(html)}</div></div>')

    sync = etat.derniere_sync.astimezone(tz).strftime("%H:%M") if etat.derniere_sync else "aucun"
    return PAGE_PLANNING.format(
        jour=f"{JOURS[jour.weekday()]} {jour.day} {MOIS[jour.month - 1]}",
        sync=sync, maj=datetime.now(tz).strftime("%H:%M:%S"), heures="".join(heures), lignes="".join(lignes) or "<p>En attente du premier relevé…</p>",
        erreur=f'<div class="err">⚠ {escape(etat.erreur)}</div>' if etat.erreur else "")


# ==========================================================================
# Publication sur l'hébergement web (SFTP, ex. one.com)
# ==========================================================================
FICHIER_CLES_SFTP = os.path.join(ICI, "sftp_hote_connu.txt")


def donnees_jour(etat, cfg):
    """Réservations du jour par terrain, en millisecondes UTC, pour la page publique."""
    tz = ZoneInfo(cfg["fuseau"])
    maintenant = datetime.now(timezone.utc)
    jour = maintenant.astimezone(tz).date()
    base = datetime.combine(jour, datetime.min.time(), tz)
    ouv = base + timedelta(minutes=hm_vers_min(cfg["ouverture"]))
    ferm = base + timedelta(minutes=hm_vers_min(cfg["fermeture"]))
    pas = timedelta(minutes=cfg["pas_minutes"])
    ms = lambda d: int(d.timestamp() * 1000)
    terrains = []
    for rid, nom in sorted(etat.terrains.items(), key=lambda x: (int(x[0]) if x[0].isdigit() else 999, x[1])):
        blocs = etat.intervalles.get(rid, [])
        segments = []
        b = ouv
        while b < ferm:
            bu, fu = b.astimezone(timezone.utc), (b + pas).astimezone(timezone.utc)
            if any(d < fu and f > bu for d, f, st in blocs if st == "occupe"):
                st = "reserve"
            elif any(d <= bu and fu <= f for d, f, st in blocs if st == "libre") or cfg["source"] not in ("public", "fichier"):
                st = "libre"
            else:
                st = "inconnu"
            if segments and segments[-1][2] == st:
                segments[-1][1] = ms(b + pas)
            else:
                segments.append([ms(b), ms(b + pas), st])
            b += pas
        terrains.append({"nom": nom, "blocs": segments})
    return {
        "jour": jour.isoformat(),
        "jour_texte": f"{JOURS[jour.weekday()]} {jour.day} {MOIS[jour.month - 1]}",
        "releve": etat.signature,
        "publie": maintenant.astimezone(tz).strftime("%H:%M"),
        "ouverture": ms(ouv), "fermeture": ms(ferm),
        "ouv_min": hm_vers_min(cfg["ouverture"]), "ferm_min": hm_vers_min(cfg["fermeture"]),
        "avant": cfg["minutes_avant"] * 60000, "apres": cfg["minutes_apres"] * 60000,
        "fuseau": cfg["fuseau"], "terrains": terrains,
        "sport": cfg.get("sport", "padel"),
        "liens": cfg.get("liens_autres_pages", {}),
        "source_txt": "Lecture i-Club" if cfg["source"] == "iclub" else "Relevé Playtomic",
        "erreur": etat.erreur,
        "verifie": getattr(etat, "verifie", None),
    }


PAGE_PUBLIQUE = r"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITRE__</title>
<style>
 body{margin:0;font-family:system-ui,sans-serif;background:#0f1419;color:#e6e6e6}
 h1{font-weight:600;margin:24px 24px 4px;font-size:1.6rem}
 h2{font-weight:600;margin:28px 24px 4px;font-size:1.3rem}
 .sous{margin:0 24px 14px;color:#8a96a3} .sous a{color:#8ab4f8}
 .err{margin:0 24px 12px;padding:12px;border-radius:8px;background:#4a1f1f;color:#ffb4b4}
 .grille{margin:0 24px;background:#1c232b;border-radius:16px;padding:16px 20px 20px}
 .ligne{display:flex;align-items:center;margin:10px 0}
 .nom{width:210px;flex:none;font-size:1.1rem;font-weight:600;display:flex;align-items:center;gap:12px}
 .lampe{width:28px;height:28px;border-radius:50%;flex:none}
 .etat{display:block;font-size:.78rem;font-weight:700;letter-spacing:.04em}
 .piste{position:relative;flex:1;height:54px;background:#262f39;border-radius:10px;overflow:hidden}
 .heures{position:relative;flex:1;height:22px;color:#8a96a3;font-size:.85rem}
 .heures span{position:absolute;transform:translateX(-50%)}
 .bloc{position:absolute;top:0;bottom:0;display:flex;align-items:center;justify-content:center;font-size:.9rem;
       font-weight:600;border-right:1px solid #0f1419;box-sizing:border-box;white-space:nowrap;overflow:hidden}
 .reserve{background:#30c46c;color:#06210f} .libre{background:#2d3743;color:#6b7782}
 .inconnu{background:repeating-linear-gradient(45deg,#f5a623 0 8px,#c98712 8px 16px);color:#2b1c00}
 .passe{opacity:.35}
 .maintenant{position:absolute;top:-4px;bottom:-4px;width:3px;background:#4f8cff;border-radius:2px;z-index:2}
 .legende{display:flex;flex-wrap:wrap;gap:22px;margin:24px;color:#a9b4bf;font-size:.9rem}
 .legende i{display:inline-block;width:14px;height:14px;border-radius:3px;margin-right:6px;vertical-align:-2px}
 .cartes{display:flex;flex-wrap:wrap;gap:16px;padding:0 24px}
 .carte{flex:1 1 220px;border-radius:16px;padding:18px;background:#1c232b;border:2px solid;text-align:center}
 .carte .n{font-size:1.3rem;font-weight:600}
 .carte .v{width:90px;height:90px;border-radius:50%;margin:14px auto}
 .carte .s{font-size:1.2rem;font-weight:700} .carte .d{margin-top:8px;color:#a9b4bf;line-height:1.5;font-size:.95rem}
</style></head><body>
<h1 id="titre">Smashing</h1>
<div class="sous" id="sous"></div>
<div id="contenu">Chargement…</div>
<div class="legende" id="legende"></div>
<script>
const MODE = "__MODE__";
const SPORTS = ["padel", "tennis"];
const NOMS = {padel: "Padel", tennis: "Tennis"};
const COUL = {allume:"#30c46c", eteint:"#e5484d", inconnu:"#f5a623"};
const TXT = {allume:"ALLUMÉ", eteint:"ÉTEINT", inconnu:"INCONNU"};
const FUSEAU = "Europe/Brussels";
let DONNEES = {};
const hm = t => new Date(t).toLocaleTimeString("fr-BE",{hour:"2-digit",minute:"2-digit",timeZone:FUSEAU});
const jourIci = () => new Date().toLocaleDateString("sv-SE",{timeZone:FUSEAU});
function minutesIci(t){ const [h,m] = new Date(t).toLocaleTimeString("fr-BE",{hour:"2-digit",minute:"2-digit",hour12:false,timeZone:FUSEAU}).split(":").map(Number); return h*60+m; }
function horsHeures(D, now){ const m = minutesIci(now); return m < D.ouv_min - D.avant/60000 || m >= D.ferm_min + D.apres/60000; }
function etatTerrain(D, t, now, aJour){
  if(!aJour) return horsHeures(D, now) ? "eteint" : "inconnu";
  for(const [d,f,s] of t.blocs) if(s==="reserve" && d-D.avant<=now && now<f+D.apres) return "allume";
  if(now<D.ouverture || now>=D.fermeture) return "eteint";
  for(const [d,f,s] of t.blocs) if(d<=now && now<f) return s==="inconnu" ? "inconnu" : "eteint";
  return "inconnu";
}
const enCours = (D,t,now) => { for(const [d,f,s] of t.blocs) if(s==="reserve" && d-D.avant<=now && now<f+D.apres) return hm(d)+" – "+hm(f); return null; };
const prochaine = (D,t,now) => { for(const [d,f,s] of t.blocs) if(s==="reserve" && d-D.avant>now) return hm(d)+" – "+hm(f); return null; };

async function charger(){
  for(const s of SPORTS){
    try{ const r = await fetch(`donnees_${s}.json?t=${Date.now()}`, {cache:"no-store"}); if(r.ok) DONNEES[s] = await r.json(); }catch(e){}
  }
  rendre();
}
function section(D, now){
  const aJour = (jourIci()===D.jour);
  let info = `${D.source_txt||"Relevé"} : ${D.releve? hm(D.releve):"—"}`;
  if(D.verifie) info = `Planning i-Club inchangé depuis ${D.releve? hm(D.releve):"—"} · vérifié à ${hm(D.verifie)}`;
  let h = `<h2>${NOMS[D.sport]||D.sport}</h2><div class="sous">${info}</div>`;
  if(D.verifie && now - D.verifie > 75*60000 && !horsHeures(D, now))
    h += `<div class="err">⚠ Pas de vérification depuis ${hm(D.verifie)} : la tâche de lecture semble arrêtée (PC éteint ?).</div>`;
  if(D.erreur) return h + `<div class="err">⚠ ${D.erreur}<br>Données non fiables : utiliser les télécommandes.</div>`;
  if(!aJour && !horsHeures(D, now)) h += '<div class="err">⚠ Pas encore de relevé pour aujourd\'hui : voyants en « inconnu », utiliser les télécommandes.</div>';
  const pct = t => Math.max(0,Math.min(100,(t-D.ouverture)/(D.fermeture-D.ouverture)*100));
  if(MODE==="planning"){
    let heures = ""; for(let t=Math.ceil(D.ouverture/3600000)*3600000; t<=D.fermeture; t+=3600000) heures += `<span style="left:${pct(t).toFixed(2)}%">${hm(t).slice(0,2)}h</span>`;
    h += `<div class="grille"><div class="ligne"><div class="nom"></div><div class="heures">${heures}</div></div>`;
    for(const t of D.terrains){
      const e = etatTerrain(D, t, now, aJour);
      let blocs = "";
      if(aJour) for(const [d,f,s] of t.blocs){
        const large = pct(f)-pct(d);
        const txt = s==="reserve" ? (large >= 9 ? hm(d)+" – "+hm(f) : (large >= 5 ? hm(d) : "")) : (s==="inconnu" ? "?" : "");
        blocs += `<div class="bloc ${s}${f<=now?" passe":""}" style="left:${pct(d).toFixed(2)}%;width:${large.toFixed(2)}%" title="${hm(d)} – ${hm(f)}">${txt}</div>`;
      }
      if(aJour && now>=D.ouverture && now<=D.fermeture) blocs += `<div class="maintenant" style="left:${pct(now).toFixed(2)}%"></div>`;
      h += `<div class="ligne"><div class="nom"><div class="lampe" style="background:${COUL[e]};box-shadow:0 0 14px ${COUL[e]}"></div>
            <div>${t.nom}<span class="etat" style="color:${COUL[e]}">💡 ${TXT[e]}</span></div></div><div class="piste">${blocs}</div></div>`;
    }
    h += "</div>";
  } else {
    h += '<div class="cartes">';
    for(const t of D.terrains){
      const e = etatTerrain(D, t, now, aJour), c = aJour ? enCours(D,t,now) : null, p = aJour ? prochaine(D,t,now) : null;
      const l = []; if(c) l.push("Occupé "+c); if(p) l.push("Prochaine : "+p);
      if(e==="inconnu") l.push("Pas de donnée fiable : télécommande");
      if(!l.length) l.push(horsHeures(D, now) ? "Club fermé" : "Plus de réservation aujourd'hui");
      h += `<div class="carte" style="border-color:${COUL[e]}"><div class="n">${t.nom}</div>
            <div class="v" style="background:${COUL[e]};box-shadow:0 0 35px ${COUL[e]}"></div>
            <div class="s" style="color:${COUL[e]}">${TXT[e]}</div><div class="d">${l.join("<br>")}</div></div>`;
    }
    h += "</div>";
  }
  return h;
}
function rendre(){
  const now = Date.now();
  const jt = new Date().toLocaleDateString("fr-BE",{weekday:"long",day:"numeric",month:"long",timeZone:FUSEAU});
  document.getElementById("titre").textContent = (MODE==="planning" ? "Planning Smashing — " : "Éclairage Smashing — ") + jt;
  const lien = MODE==="planning" ? '<a href="voyants.html">voir les voyants</a>' : '<a href="index.html">voir le planning</a>';
  document.getElementById("sous").innerHTML = "Heure actuelle " + hm(now) + " · " + lien;
  let h = "";
  for(const s of SPORTS) if(DONNEES[s]) h += section(DONNEES[s], now);
  document.getElementById("contenu").innerHTML = h || "<p style='margin:24px'>Pas encore de données.</p>";
  document.getElementById("legende").innerHTML = MODE==="planning" ? '<span><i class="reserve"></i>Réservé (lumière)</span><span><i class="libre"></i>Libre</span><span><i class="inconnu"></i>Inconnu</span><span><i style="background:#4f8cff"></i>Maintenant</span>' : "";
}
charger(); setInterval(rendre, 20000); setInterval(charger, 300000);
</script>
</body></html>"""


def pages_publiques(etat, cfg, demo):
    """Page commune padel + tennis (index.html, voyants.html) et données du sport (donnees_<sport>.json).
    La page charge les données des deux sports et calcule elle-même l'heure et les voyants."""
    with etat.verrou:
        donnees = donnees_jour(etat, cfg)
    if donnees["releve"]:
        try:
            donnees["releve"] = int(datetime.fromisoformat(donnees["releve"]).timestamp() * 1000)
        except ValueError:
            donnees["releve"] = None
    sport = cfg.get("sport", "padel")
    page = lambda mode, titre: PAGE_PUBLIQUE.replace("__MODE__", mode).replace("__TITRE__", titre)
    return {f"donnees_{sport}.json": json.dumps(donnees, ensure_ascii=False),
            "index.html": page("planning", "Planning Smashing"),
            "voyants.html": page("voyants", "Lumières Smashing")}


FICHIER_DERNIERE_PUB = os.path.join(ICI, "derniere_publication.txt")
CFG_COURANTE = {}


def fichier_derniere_pub():
    """Un fichier de suivi par sport (padel et tennis publient dans le même dossier)."""
    sport = CFG_COURANTE.get("sport", "padel")
    if sport == "padel":
        return FICHIER_DERNIERE_PUB
    return os.path.join(ICI, f"derniere_publication_{sport}.txt")


def deja_publie(signature):
    try:
        with open(fichier_derniere_pub(), encoding="utf-8") as f:
            return f.read().strip() == f"{signature}|{datetime.now().date()}"
    except OSError:
        return False


def noter_publication(signature):
    with open(fichier_derniere_pub(), "w", encoding="utf-8") as f:
        f.write(f"{signature}|{datetime.now().date()}")


def connexion_sftp(cfg):
    try:
        import paramiko
    except ImportError:
        raise ErreurSource("Module paramiko manquant : lance  py -m pip install paramiko")
    pub = cfg["publication"]
    client = paramiko.SSHClient()
    if os.path.exists(FICHIER_CLES_SFTP):
        client.load_host_keys(FICHIER_CLES_SFTP)
    # 1re connexion : on mémorise la clé du serveur ; ensuite, une clé différente est refusée
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(pub["hote"], port=int(pub["port"]), username=pub["utilisateur"],
                       password=pub["mot_de_passe"], timeout=30, allow_agent=False, look_for_keys=False)
    except paramiko.BadHostKeyException:
        raise ErreurSource("La clé du serveur SFTP a changé : connexion refusée par sécurité "
                           f"(supprime {os.path.basename(FICHIER_CLES_SFTP)} si c'est normal)")
    except Exception as e:
        raise ErreurSource(f"Connexion SFTP impossible : {e}")
    client.save_host_keys(FICHIER_CLES_SFTP)
    return client, client.open_sftp()


def publier(etat, cfg, demo, seulement_donnees=False):
    pub = cfg["publication"]
    client, sftp = connexion_sftp(cfg)
    try:
        dossier = pub["dossier"].strip("/")
        if dossier:
            try:
                sftp.stat(dossier)
            except IOError:
                sftp.mkdir(dossier)
        for nom, html in pages_publiques(etat, cfg, demo).items():
            if seulement_donnees and not nom.endswith(".json"):
                continue
            cible = f"{dossier}/{nom}" if dossier else nom
            tmp = cible + ".tmp"
            with sftp.open(tmp, "w") as f:
                f.write(html.encode("utf-8"))
            try:
                sftp.posix_rename(tmp, cible)        # remplacement d'un coup, sans page à moitié écrite
            except IOError:
                try:
                    sftp.remove(cible)
                except IOError:
                    pass
                sftp.rename(tmp, cible)
    finally:
        sftp.close()
        client.close()


def boucle_publication(etat, cfg, demo):
    """Publie seulement après un nouveau relevé (ou au changement de jour)."""
    tz = ZoneInfo(cfg["fuseau"])
    alertes = Alertes(cfg)
    echecs = 0
    while True:
        time.sleep(30 if echecs == 0 else 300)
        with etat.verrou:
            signature, pret = etat.signature, etat.derniere_sync is not None
        if not pret or deja_publie(signature):
            continue
        try:
            publier(etat, cfg, demo)
            noter_publication(signature)
            echecs = 0
            alertes.retabli()
            print(f"[{datetime.now(tz):%H:%M:%S}] nouveau relevé publié sur {cfg['publication']['hote']}", flush=True)
        except Exception as e:
            echecs += 1
            print(f"[{datetime.now(tz):%H:%M:%S}] PUBLICATION : {e}", file=sys.stderr, flush=True)
            if echecs >= 3:
                alertes.probleme("publication", "Planning padel : publication en échec", str(e))


def publier_une_fois(cfg):
    """Mode ponctuel (Planificateur de tâches Windows) : lit le relevé, publie s'il est nouveau, s'arrête."""
    tz = ZoneInfo(cfg["fuseau"])
    if cfg["source"] == "iclub":
        return publier_une_fois_iclub(cfg)
    if cfg["source"] != "fichier":
        sys.exit("--publier fonctionne avec \"source\": \"fichier\" ou \"iclub\"")
    etat, obs, source = Etat(cfg), Observations(), SourceFichier(cfg)
    try:
        capture, jour_releve, libres = source.lire()
    except ErreurSource as e:
        if e.format_change:
            publier_erreur(cfg, str(e))
        print(f"[{datetime.now(tz):%H:%M:%S}] ERREUR : {e}", file=sys.stderr)
        return
    obs.mettre_a_jour(source.terrains, libres, jour_releve, cfg, capture)
    obs.sauver()
    etat.terrains = {rid: nom_terrain(cfg, rid, n) for rid, n in source.terrains.items()}
    etat.intervalles = {rid: obs.occupations(rid, cfg) for rid in source.terrains}
    etat.derniere_sync = datetime.now(timezone.utc)
    etat.signature = capture.isoformat()
    if deja_publie(etat.signature):
        print(f"[{datetime.now(tz):%H:%M:%S}] relevé déjà publié ({capture.astimezone(tz):%H:%M}) : rien à faire")
        return
    publier(etat, cfg, False)
    noter_publication(etat.signature)
    print(f"[{datetime.now(tz):%H:%M:%S}] relevé de {capture.astimezone(tz):%H:%M} publié")


FICHIER_ERREURS = os.path.join(ICI, "erreurs.log")


def publier_erreur(cfg, message):
    """La source n'est plus lisible : on publie un état « erreur » pour ce sport
    (bandeau rouge + voyants orange sur la page) et on le note dans erreurs.log."""
    tz = ZoneInfo(cfg["fuseau"])
    try:
        with open(FICHIER_ERREURS, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(tz):%Y-%m-%d %H:%M:%S}  [{cfg.get('sport', '?')}]  {message}\n")
    except OSError:
        pass
    Alertes(cfg).envoyer(f"Planning {cfg.get('sport', '')} : problème de lecture", message)
    signature = "erreur|" + message
    if deja_publie(signature):
        return
    etat = Etat(cfg)
    etat.derniere_sync = datetime.now(timezone.utc)
    etat.erreur = message
    publier(etat, cfg, False)
    noter_publication(signature)


def publier_une_fois_iclub(cfg):
    """Tennis : lit le planning public i-Club du jour, publie s'il a changé, puis s'arrête."""
    import hashlib
    tz = ZoneInfo(cfg["fuseau"])
    source = SourceIClub(cfg)
    aujourdhui = datetime.now(tz).date()
    try:
        intervalles = source.reservations(aujourdhui, tz)
    except ErreurSource as e:
        if e.format_change:
            publier_erreur(cfg, str(e))
        print(f"[{datetime.now(tz):%H:%M:%S}] ERREUR : {e}", file=sys.stderr)
        return
    etat = Etat(cfg)
    etat.terrains = dict(source.terrains)
    etat.intervalles = intervalles
    etat.derniere_sync = datetime.now(timezone.utc)
    contenu = json.dumps({r: [(d.isoformat(), f.isoformat()) for d, f, _ in sorted(l)]
                          for r, l in intervalles.items()}, sort_keys=True)
    signature = hashlib.sha1(contenu.encode()).hexdigest()[:16]
    maintenant = datetime.now(timezone.utc)
    suivi_f = os.path.join(ICI, f"suivi_{cfg.get('sport', 'tennis')}.json")
    try:
        with open(suivi_f, encoding="utf-8") as f:
            suivi = json.load(f)
    except (OSError, ValueError):
        suivi = {}
    change = not (suivi.get("signature") == signature and suivi.get("jour") == str(aujourdhui))
    if change:
        suivi = {"signature": signature, "jour": str(aujourdhui), "depuis": maintenant.isoformat()}
    etat.signature = suivi["depuis"]                         # planning inchangé depuis…
    etat.verifie = int(maintenant.timestamp() * 1000)        # …vérifié à
    publier(etat, cfg, False, seulement_donnees=not change)
    suivi["verifie"] = maintenant.isoformat()
    with open(suivi_f, "w", encoding="utf-8") as f:
        json.dump(suivi, f)
    nb = sum(len(l) for l in intervalles.values())
    print(f"[{datetime.now(tz):%H:%M:%S}] planning tennis {'publié' if change else 'inchangé, heure de vérification publiée'}"
          f" ({nb} réservation(s))")


def test_publication(cfg):
    pub = cfg["publication"]
    print(f"Connexion à {pub['hote']}:{pub['port']} avec l'utilisateur {pub['utilisateur']} …")
    try:
        client, sftp = connexion_sftp(cfg)
    except Exception as e:
        print(f"   ÉCHEC : {e}")
        return
    try:
        print(f"   OK. Dossier d'arrivée : {sftp.normalize('.')}")
        import stat as _stat

        def arbre(chemin, niveau):
            try:
                entrees = sorted(sftp.listdir_attr(chemin), key=lambda a: a.filename)
            except IOError:
                return
            def est_dossier(a):
                mode = a.st_mode or 0
                if _stat.S_ISLNK(mode):                 # raccourci : on regarde sa cible
                    try:
                        mode = sftp.stat(f"{chemin}/{a.filename}").st_mode or 0
                    except IOError:
                        return False
                return _stat.S_ISDIR(mode)
            dossiers = [a for a in entrees if est_dossier(a)]
            fichiers = [a.filename for a in entrees if not est_dossier(a)]
            if fichiers:
                print("   " + "   " * niveau + "fichiers : " + ", ".join(fichiers[:8])
                      + (" …" if len(fichiers) > 8 else ""))
            for d in dossiers[:15]:
                print("   " + "   " * niveau + f"[{d.filename}]")
                if niveau < 3:
                    arbre(f"{chemin}/{d.filename}", niveau + 1)

        arbre(".", 0)
    finally:
        sftp.close()
        client.close()
    print("\nEnvoie-moi ce résultat : je te dirai si le dossier est le bon pour le site.")


# ==========================================================================
# Commande des lumières (relais Shelly ou adresse web)
# ==========================================================================
FICHIER_JOURNAL = os.path.join(ICI, "journal_lumieres.log")


def journal(message):
    ligne = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
    print(ligne, flush=True)
    try:
        with open(FICHIER_JOURNAL, "a", encoding="utf-8") as f:
            f.write(ligne + "\n")
    except OSError:
        pass


def commander(appareil, allumer):
    """Envoie l'ordre à l'appareil. Retourne un texte de confirmation, ou lève une exception."""
    type_ = appareil.get("type")
    if type_ == "shelly":                         # Shelly Gen2/Gen3 (Plus, Pro) : API RPC locale
        url = (f"http://{appareil['adresse']}/rpc/Switch.Set?id={int(appareil.get('canal', 0))}"
               f"&on={'true' if allumer else 'false'}")
    elif type_ == "http":                         # n'importe quel appareil commandable par une adresse web
        url = appareil["url_allumer" if allumer else "url_eteindre"]
    else:
        raise ValueError(f"type d'appareil inconnu : {type_}")
    req = urllib.request.Request(url, method=appareil.get("methode", "GET"))
    with urllib.request.urlopen(req, timeout=10) as r:
        return f"HTTP {r.status}"


def boucle_pilotage(etat, cfg):
    """Règles :
    - on n'agit qu'aux CHANGEMENTS (éteint -> allumé, allumé -> éteint) : une lumière allumée
      à la main n'est pas éteinte en pleine partie ;
    - « inconnu » : on ne fait RIEN (télécommandes) ;
    - au démarrage, on peut ALLUMER si une réservation est en cours, jamais éteindre ;
    - en cas d'échec, on réessaie au passage suivant (3 fois au maximum), puis alerte."""
    pil = cfg["pilotage"]
    simulation = pil.get("simulation", True)
    alertes = Alertes(cfg)
    precedent = {}          # resource_id -> dernier état connu ("allume" / "eteint")
    a_faire = {}            # resource_id -> (allumer, essais)
    journal(f"Pilotage démarré ({'SIMULATION, aucun ordre envoyé' if simulation else 'RÉEL'})")
    while True:
        with etat.verrou:
            terrains, _ = calculer(etat, cfg)
        for t in terrains:
            rid, e = t["resource_id"], t["etat"]
            appareil = pil["terrains"].get(rid)
            if not appareil or e == "inconnu":
                continue
            avant = precedent.get(rid)
            if avant is None:                       # démarrage
                if e == "allume":
                    a_faire[rid] = (True, 0)
            elif avant != e:                        # changement
                a_faire[rid] = (e == "allume", 0)
            precedent[rid] = e
        for rid, (allumer, essais) in list(a_faire.items()):
            nom = etat.terrains.get(rid, rid)
            action = "ALLUMER" if allumer else "ÉTEINDRE"
            if simulation:
                journal(f"[simulation] {nom} : {action}")
                del a_faire[rid]
                continue
            try:
                rep = commander(pil["terrains"][rid], allumer)
                journal(f"{nom} : {action} -> {rep}")
                del a_faire[rid]
            except Exception as ex:
                essais += 1
                journal(f"{nom} : {action} ÉCHEC ({ex}) essai {essais}/3")
                if essais >= 3:
                    del a_faire[rid]
                    alertes.probleme(f"pilotage-{rid}", "Lumières padel : commande en échec",
                                     f"{nom} : impossible {'d’allumer' if allumer else 'd’éteindre'} ({ex}). Utiliser la télécommande.")
                else:
                    a_faire[rid] = (allumer, essais)
        time.sleep(max(10, int(pil.get("intervalle_s", 30))))


def test_pilotage(cfg, rid_ou_nom, allumer):
    pil = cfg["pilotage"]
    cible = None
    for rid, app in pil["terrains"].items():
        if rid == rid_ou_nom or cfg["noms_terrains"].get(rid, "").lower() == rid_ou_nom.lower():
            cible = (rid, app)
    if not cible:
        sys.exit(f"Terrain « {rid_ou_nom} » absent de pilotage.terrains dans config.json")
    nom = cfg["noms_terrains"].get(cible[0], cible[0])
    print(f"{nom} : {'ALLUMER' if allumer else 'ÉTEINDRE'} …")
    try:
        print("   OK :", commander(cible[1], allumer))
    except Exception as e:
        print("   ÉCHEC :", e)


def creer_handler(etat, cfg, demo):
    tz = ZoneInfo(cfg["fuseau"])

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            with etat.verrou:
                terrains, perime = calculer(etat, cfg)
                info = {
                    "maintenant": datetime.now(tz).isoformat(timespec="seconds"),
                    "derniere_sync": etat.derniere_sync.astimezone(tz).isoformat(timespec="seconds")
                                     if etat.derniere_sync else None,
                    "donnees_fiables": not perime and etat.erreur is None,
                    "erreur": etat.erreur,
        "verifie": getattr(etat, "verifie", None), "source": "demo" if demo else cfg["source"],
                    "heures_playtomic": etat.mode_heures, "terrains": terrains,
                }
            if self.path.startswith("/api/etat"):
                corps = json.dumps(info, ensure_ascii=False, indent=2).encode()
                type_ = "application/json; charset=utf-8"
            elif self.path.startswith("/planning"):
                with etat.verrou:
                    corps = rendre_planning(etat, cfg).encode()
                type_ = "text/html; charset=utf-8"
            elif self.path in ("/", "/index.html"):
                corps = rendre_page(terrains, etat, cfg, demo).encode()
                type_ = "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", type_)
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)

        def log_message(self, *args):
            pass

    return Handler


# ==========================================================================
# Diagnostic
# ==========================================================================
def diagnostic_iclub(cfg):
    tz = ZoneInfo(cfg["fuseau"])
    src = SourceIClub(cfg)
    aujourdhui = datetime.now(tz).date()
    rapport = {"date": datetime.now(tz).isoformat(timespec="seconds"), "source": "iclub"}
    for jour in (aujourdhui, aujourdhui + timedelta(days=1)):
        print(f"i-Club, {jour:%d/%m} …")
        try:
            resas = src.reservations(jour, tz)
            rapport[str(jour)] = {src.terrains[r]: [(d.astimezone(tz).strftime("%H:%M"), f.astimezone(tz).strftime("%H:%M"))
                                                    for d, f, _ in sorted(l)] for r, l in resas.items()}
            for r, l in resas.items():
                plages = ", ".join(f"{d.astimezone(tz):%H:%M}-{f.astimezone(tz):%H:%M}" for d, f, _ in sorted(l)) or "libre"
                print(f"   {src.terrains[r]:<14} {plages}")
        except Exception as e:
            rapport[str(jour)] = f"ERREUR : {e}"
            print(f"   ÉCHEC : {e}")
    with open(os.path.join(ICI, "diagnostic.json"), "w", encoding="utf-8") as f:
        json.dump(rapport, f, ensure_ascii=False, indent=2)
    print("\nRésultat écrit dans diagnostic.json")


def diagnostic(cfg):
    if cfg["source"] == "iclub":
        return diagnostic_iclub(cfg)
    tz = ZoneInfo(cfg["fuseau"])
    src = SourcePublique(cfg)
    rapport = {"date": datetime.now(tz).isoformat(timespec="seconds")}
    print("1) Fiche du club…")
    try:
        club = src.charger_club()
        rapport["club"] = {k: club.get(k) for k in ("tenant_name", "opening_hours", "address", "resources")}
        print(f"   OK : {club.get('tenant_name')} — terrains : {list(src.terrains.values())}")
    except Exception as e:
        rapport["club_erreur"] = str(e)
        print(f"   ÉCHEC : {e}")
    print("2) Créneaux libres de demain…")
    demain = datetime.now(tz).date() + timedelta(days=1)
    try:
        rep = src.disponibilites(demain)
        rapport["variante"] = src.variante
        rapport["dispo_demain"] = rep
        print(f"   OK via {URL_DISPO}")
        for b in rep:
            heures = sorted(s["start_time"][:5] for s in b["slots"])
            print(f"   {src.terrains.get(b['resource_id'], b['resource_id'])} : "
                  f"{len(heures)} créneaux, premier {heures[0] if heures else '-'}, dernier {heures[-1] if heures else '-'}")
        mode = detecter_mode_heures(rep, cfg, demain)
        rapport["mode_heures_detecte"] = mode
        print(f"3) Heures Playtomic : {mode or 'NON DÉTERMINÉ'} "
              f"(ouverture attendue {cfg['ouverture']} heure belge)")
    except Exception as e:
        rapport["dispo_erreur"] = str(e)
        print(f"   ÉCHEC : {e}")
    with open(os.path.join(ICI, "diagnostic.json"), "w", encoding="utf-8") as f:
        json.dump(rapport, f, ensure_ascii=False, indent=2, default=str)
    print("\nRésultat complet écrit dans diagnostic.json (envoie-le à Claude).")


def main():
    p = argparse.ArgumentParser(description="Voyants des lumières padel depuis Playtomic")
    p.add_argument("--demo", action="store_true", help="fausses données, sans Internet")
    p.add_argument("--diagnostic", action="store_true", help="vérifie l'accès à Playtomic et le format")
    p.add_argument("--test-alerte", action="store_true", help="envoie une alerte de test")
    p.add_argument("--port", type=int)
    p.add_argument("--config", help="autre fichier de configuration (ex. config_tennis.json)")
    p.add_argument("--test-publication", action="store_true", help="teste la connexion SFTP à l'hébergement")
    p.add_argument("--publier", action="store_true", help="publie le dernier relevé s'il est nouveau, puis s'arrête")
    p.add_argument("--test-lumiere", nargs=2, metavar=("TERRAIN", "on|off"),
                   help="envoie un ordre manuel à un terrain (ex. --test-lumiere Beobank on)")
    args = p.parse_args()

    cfg = charger_config(os.path.abspath(args.config) if args.config else None)
    CFG_COURANTE.update(cfg)
    if args.port:
        cfg["port"] = args.port
    if args.diagnostic:
        return diagnostic(cfg)
    if args.test_publication:
        return test_publication(cfg)
    if args.publier:
        return publier_une_fois(cfg)
    if args.test_lumiere:
        return test_pilotage(cfg, args.test_lumiere[0], args.test_lumiere[1].lower() in ("on", "1", "allumer"))
    if args.test_alerte:
        return Alertes(cfg).envoyer("Lumières padel : test", "Si tu lis ceci, les alertes fonctionnent.")
    if cfg["source"] == "api" and not args.demo and not (cfg["client_id"] and cfg["secret"]):
        sys.exit("source = api : client_id et secret manquants dans config.json")

    etat = Etat(cfg)
    threading.Thread(target=boucle_sync, args=(etat, cfg, args.demo), daemon=True).start()
    if cfg["pilotage"]["actif"]:
        threading.Thread(target=boucle_pilotage, args=(etat, cfg), daemon=True).start()
    if cfg["publication"]["active"]:
        if not cfg["publication"]["mot_de_passe"]:
            sys.exit("publication active mais mot_de_passe SFTP vide dans config.json")
        threading.Thread(target=boucle_publication, args=(etat, cfg, args.demo), daemon=True).start()
        print(f"Publication après chaque nouveau relevé vers {cfg['publication']['hote']}", flush=True)
    serveur = ThreadingHTTPServer(("0.0.0.0", cfg["port"]), creer_handler(etat, cfg, args.demo))
    print(f"Page : http://localhost:{cfg['port']}/   JSON : /api/etat" + ("   [DÉMO]" if args.demo else ""),
          flush=True)
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
