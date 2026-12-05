#!/usr/bin/env python3
"""
Radar Snooker
=============
Scanne une grille EPG Pickx (format XMLTV) et identifie les programmes
de snooker, via les mots-clés listés dans watchlist.json (titre / sous-titre
/ catégorie). Philosophie : filet large, faux positifs acceptés.

Usage :
    python3 radar.py --source /tmp/pickx_guide.xml
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


from xml.etree import ElementTree as ET


# Mapping des codes xmltv_id Pickx vers des noms de chaînes lisibles
CHANNEL_NAMES = {
    "Eurosport1NL.be@HD": "Eurosport 1",
    "Eurosport2NL.be@HD": "Eurosport 2",
    "BBCOne.uk@HD": "BBC One",
    "BBCTwo.uk@HD": "BBC Two",
}


def load_watchlist(path="watchlist.json"):
    """Charge les mots-clés snooker et la table des compétitions."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    motscles = data.get("motscles", [])
    # Pré-normalisation : minuscules, sans espaces superflus
    motscles = [m.strip().lower() for m in motscles if m.strip()]
    competitions = data.get("competitions", {})
    competitions = {k.strip().lower(): v for k, v in competitions.items()}
    asie = set(data.get("asie", []))
    return motscles, competitions, asie


# ------------------------------------------------------------
# Rediffusions probables
# ------------------------------------------------------------
# Pickx ne distingue pas le direct de la reprise : même titre, même
# sous-titre. On devine avec deux règles, en heure belge :
#   1. Heure de début hors de la plage où le tournoi se joue en direct
#      (Europe : 10 h–24 h ; tournois en Asie : 4 h–16 h).
#   2. Même titre + sous-titre déjà diffusé un jour précédent.
#   3. Une fois un intitulé repéré comme rediffusion, la suite l'est aussi.
# Les sessions d'après-midi et du soir d'un même jour restent « direct ».
TZ_BRUXELLES = ZoneInfo("Europe/Brussels")
PLAGE_DIRECT = {"europe": (10, 24), "asie": (4, 16)}


def marquer_rediffusions(programmes, asie):
    premier_jour = {}
    deja_redif = set()
    for p in programmes:  # déjà triés par date de début
        if not p["start"]:
            p["rediffusion"] = False
            continue
        local = datetime.fromisoformat(p["start"]).astimezone(TZ_BRUXELLES)
        debut, fin = PLAGE_DIRECT["asie" if p["competition"] in asie else "europe"]
        hors_plage = not (debut <= local.hour < fin)

        cle = (p["title"].lower(), p["subtitle"].lower())
        jour = local.date()
        deja_vu = cle in premier_jour and premier_jour[cle] < jour
        premier_jour.setdefault(cle, jour)

        p["rediffusion"] = hors_plage or deja_vu or cle in deja_redif
        if p["rediffusion"]:
            deja_redif.add(cle)


def parse_datetime(dt_string):
    """Parse une date XMLTV (format '20260613210000 +0000') en ISO."""
    if not dt_string:
        return None
    try:
        # Garde uniquement la partie avant le fuseau si présent
        parts = dt_string.split()
        date_part = parts[0]
        # Format YYYYMMDDHHMMSS
        dt = datetime.strptime(date_part[:14], "%Y%m%d%H%M%S")
        # Si fuseau présent, l'appliquer
        if len(parts) > 1:
            tz = parts[1]
            sign = 1 if tz[0] == "+" else -1
            hours = int(tz[1:3])
            minutes = int(tz[3:5])
            offset = sign * (hours * 60 + minutes)
            from datetime import timedelta
            dt = dt.replace(tzinfo=timezone(timedelta(minutes=offset)))
        else:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except (ValueError, IndexError):
        return None


def detect_competition(haystack, competitions):
    """Renvoie le libellé de compétition le plus pertinent trouvé dans le texte.

    On parcourt la table dans l'ordre de déclaration (du plus spécifique au
    plus générique). Défaut : 'Snooker'.
    """
    for cle, libelle in competitions.items():
        if cle in haystack:
            return libelle
    return "Snooker"


def extract_programmes(xml_path, motscles, competitions):
    """Parse le XML et retourne les programmes contenant un mot-clé snooker."""
    tree = ET.parse(xml_path)
    root = tree.getroot()

    matches = []
    total_programmes = 0

    for prog in root.findall("programme"):
        total_programmes += 1

        title_el = prog.find("title")
        title = (title_el.text or "").strip() if title_el is not None else ""

        sub_el = prog.find("sub-title")
        subtitle = (sub_el.text or "").strip() if sub_el is not None else ""

        desc_el = prog.find("desc")
        description = (desc_el.text or "").strip() if desc_el is not None else ""

        # Catégorie : Pickx peut en lister plusieurs
        categories = []
        for c in prog.findall("category"):
            if c.text:
                categories.append(c.text.strip())
        category = " / ".join(categories)

        # Texte de recherche : titre + sous-titre + catégorie (en minuscules).
        # Contrairement au rugby, on laisse la description de côté : sinon les
        # journaux sportifs qui citent un résultat de snooker remonteraient.
        haystack = " ".join([title, subtitle, category]).lower()

        # Cherche le premier mot-clé présent
        matched_keyword = None
        for mot in motscles:
            if mot in haystack:
                matched_keyword = mot
                break

        if not matched_keyword:
            continue

        competition = detect_competition(haystack, competitions)

        # Chaîne lisible
        channel_id = prog.get("channel", "")
        channel_name = CHANNEL_NAMES.get(channel_id, channel_id)

        matches.append({
            "start": parse_datetime(prog.get("start", "")),
            "stop": parse_datetime(prog.get("stop", "")),
            "channel": channel_name,
            "title": title,
            "subtitle": subtitle,
            "competition": competition,
            "matched_keyword": matched_keyword,
            "description": description,
            "category": category,
        })

    print(f"Total programmes analyses : {total_programmes}", file=sys.stderr)
    print(f"Matches snooker : {len(matches)}", file=sys.stderr)

    # Déduplication par (title, start, channel) : Pickx diffuse des variantes HD/SD/+1
    seen = set()
    deduped = []
    for m in matches:
        key = (m["title"], m["start"], m["channel"])
        if key not in seen:
            seen.add(key)
            deduped.append(m)

    # Tri par date de début
    deduped.sort(key=lambda m: m["start"] or "")

    return deduped


def main():
    parser = argparse.ArgumentParser(description="Radar Snooker - filtre EPG Pickx par mots-cles snooker")
    parser.add_argument("--source", default="/tmp/pickx_guide.xml", help="Chemin du XML Pickx")
    parser.add_argument("--watchlist", default="watchlist.json", help="Chemin de la watchlist")
    parser.add_argument("--output", default="radar.json", help="Fichier JSON de sortie")
    args = parser.parse_args()

    motscles, competitions, asie = load_watchlist(args.watchlist)
    print(f"Mots-cles : {len(motscles)}", file=sys.stderr)

    matches = extract_programmes(args.source, motscles, competitions)
    marquer_rediffusions(matches, asie)
    n_redif = sum(1 for m in matches if m.get("rediffusion"))
    print(f"Rediffusions probables : {n_redif} / {len(matches)}", file=sys.stderr)

    # Calcul de la fenêtre temporelle observée
    if matches:
        dates = [m["start"][:10] for m in matches if m["start"]]
        window_start = min(dates) if dates else ""
        window_end = max(dates) if dates else ""
    else:
        today = datetime.now(timezone.utc).date().isoformat()
        window_start = today
        window_end = today

    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_start": window_start,
        "window_end": window_end,
        "source": "Pickx via iptv-org/epg",
        "keywords_size": len(motscles),
        "keywords": motscles,
        "count": len(matches),
        "programmes": matches,
    }

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"radar.json ecrit : {len(matches)} programmes", file=sys.stderr)


if __name__ == "__main__":
    main()
