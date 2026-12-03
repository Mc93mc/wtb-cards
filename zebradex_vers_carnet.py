#!/usr/bin/env python3
"""
Zebradex -> Carnet de cartes Pokémon

Lit des liens de fiches zebradex.fr, relève le prix moyen de chaque carte et écrit
un fichier JSON à restaurer dans l'appli (bouton « Restaurer une sauvegarde »).
La restauration FUSIONNE : elle n'efface ni vos photos ni vos achats, et si le prix
change, l'ancien prix est gardé dans l'historique de la carte.

Utilisation (Python 3.8+, aucune installation nécessaire) :
    python zebradex_vers_carnet.py liens.txt
    python zebradex_vers_carnet.py "https://zebradex.fr/ja/tcg/pokemon/…/22154" "https://…"
    python zebradex_vers_carnet.py liens.txt -o mes-cartes.json
    python zebradex_vers_carnet.py liens.txt --debug      # garde le texte lu de chaque page

liens.txt : un lien par ligne (les lignes vides et celles qui commencent par # sont ignorées).
"""
import argparse, base64, html, json, re, sys, time, urllib.error, urllib.request
from datetime import date

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
PRICE = r"(\d{1,3}(?:[   .]\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*€"
URL_RE = re.compile(r"https?://(?:www\.)?zebradex\.fr/(?P<lang>[a-z]{2})/tcg/pokemon/(?P<path>[^\s\"'<>]+)", re.I)
RARITY_CATS = {"SAR", "SR", "AR", "RR", "HR", "UR", "MA", "MUR", "FA", "FUR"}


def to_float(txt):
    t = txt.replace(" ", "").replace(" ", "").replace(" ", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    return float(t)


def fmt(v):
    return ("%.2f" % v).replace(".", ",") + " €"


def parse_url(url):
    """Extension, code, numéro et nom déduits du lien lui-même (sert de secours)."""
    m = URL_RE.match(url)
    if not m:
        return None
    parts = m.group("path").strip("/").split("/")
    # …/<ère>/<code>/<extension>/<code-numéro>/<nom>/<id>
    info = {"lang": m.group("lang").lower(), "code": "", "set_slug": "", "numero": "", "name_slug": ""}
    for i, p in enumerate(parts):
        mm = re.fullmatch(r"(.+)-(\d{1,3})", p)
        if mm and i >= 2 and parts[i - 2].lower() == mm.group(1).lower():
            info.update(code=mm.group(1), numero=mm.group(2).zfill(3), set_slug=parts[i - 1],
                        name_slug=parts[i + 1] if i + 1 < len(parts) else "")
            break
    info["name_slug"] = re.sub(r"-%s-\d{1,3}$" % re.escape(info["code"]), "", info["name_slug"], flags=re.I) if info["code"] else info["name_slug"]
    return info


def slug_title(s):
    return " ".join(w.capitalize() for w in re.split(r"[-_]+", s) if w)


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr-FR,fr;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        enc = r.headers.get_content_charset() or "utf-8"
    return raw.decode(enc, errors="replace")


def find_image(raw, item_id):
    """Adresse de la photo de la carte : l'image « item/<id>.webp » du service média de Zebradex."""
    raw = raw.replace("\\/", "/").replace("&amp;", "&")
    if item_id:
        m = re.search(r"https?://media-service\.zebradex\.fr/[^\"'\s<>)\\]*?/item/%s\.(?:webp|jpe?g|png)[^\"'\s<>)\\]*" % re.escape(item_id), raw, re.I)
        if m:
            return m.group(0)
    m = re.search(r"(?is)<meta[^>]+property=[\"']og:image[\"'][^>]+content=[\"']([^\"']+)", raw)
    if m and "zebradex" in m.group(1):
        return m.group(1)
    return None


def find_links(raw):
    """Liens eBay (ventes réussies) et Cardmarket présents sur la page Zebradex, tels quels."""
    raw = raw.replace("\\/", "/").replace("&amp;", "&")
    ebays = re.findall(r"https://www\.ebay\.[a-z.]+/sch/[^\"'\s<>)\\]+", raw, re.I)
    ebay = next((u for u in ebays if "LH_Sold=1" in u), ebays[0] if ebays else None)
    cms = re.findall(r"https://www\.cardmarket\.com/[^\"'\s<>)\\]+", raw, re.I)
    cm = next((u for u in cms if "/Products/Singles/" in u), cms[0] if cms else None)
    return ebay, cm


def ebay_fallback(nom, numero):
    from urllib.parse import quote
    num = re.sub(r"^0+(?=\d)", "", numero or "")
    return "https://www.ebay.fr/sch/i.html?_nkw=%s&siteid=71&LH_Sold=1&LH_Complete=1" % quote(("%s %s" % (nom, num)).strip())


def cardmarket_fallback(nom, numero):
    from urllib.parse import quote_plus
    num = re.sub(r"^0+(?=\d)", "", numero or "")
    return "https://www.cardmarket.com/fr/Pokemon/Products/Search?searchString=" + quote_plus(("%s %s" % (nom, num)).strip())


def download_photo(img_url, referer, max_bytes=1_500_000):
    req = urllib.request.Request(img_url, headers={"User-Agent": UA, "Referer": referer, "Accept": "image/webp,image/png,image/jpeg,*/*"})
    with urllib.request.urlopen(req, timeout=25) as r:
        ctype = (r.headers.get_content_type() or "").lower()
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("image trop lourde")
    if ctype not in ("image/webp", "image/png", "image/jpeg", "image/gif"):
        ext = img_url.split("?")[0].rsplit(".", 1)[-1].lower()
        ctype = {"webp": "image/webp", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif"}.get(ext)
        if not ctype:
            raise ValueError("format d'image inconnu")
    return "data:%s;base64,%s" % (ctype, base64.b64encode(data).decode("ascii"))


def page_text(raw):
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def after(text, label_re, window=120):
    m = re.search(label_re, text, re.I)
    if not m:
        return None
    p = re.search(PRICE, text[m.end(): m.end() + window])
    return to_float(p.group(1)) if p else None


def extract(raw, item_id=None):
    text = page_text(raw)
    out = {"image": find_image(raw, item_id), "ebay": None, "cardmarket": None, "text": text, "nom": None, "serie": None, "rarete": None, "prix": None, "min": None, "max": None, "login": False}
    m = re.search(r"(?is)<h1[^>]*>(.*?)</h1>", raw)
    if m:
        out["nom"] = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip() or None
    m = re.search(r"Raret[ée]\s*:?\s*([A-Za-zÀ-ÿ0-9 ()+\-]{2,40}?)(?=\s{2,}|\s(?:Prix|Num|Ext|Ill|Série|$)|$)", text)
    if m:
        out["rarete"] = m.group(1).strip()
    for k, label in (("prix", r"prix\s+moyen"), ("min", r"\bmin(?:imum)?\b"), ("max", r"\bmax(?:imum)?\b")):
        out[k] = after(text, label)
    # secours : données structurées éventuelles
    if out["prix"] is None:
        for blk in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', raw):
            try:
                d = json.loads(blk)
            except ValueError:
                continue
            for o in (d if isinstance(d, list) else [d]):
                offers = o.get("offers") if isinstance(o, dict) else None
                price = offers.get("price") if isinstance(offers, dict) else None
                if price not in (None, ""):
                    try:
                        out["prix"] = float(str(price).replace(",", "."))
                    except ValueError:
                        pass
    out["ebay"], out["cardmarket"] = find_links(raw)
    out["login"] = bool(re.search(r"connexion requise", text, re.I)) and out["prix"] is None
    return out


def rarity_code(rar):
    if not rar:
        return None
    m = re.search(r"\(([A-Z]{1,4})\)", rar)
    if m:
        return m.group(1)
    return rar.strip().upper() if re.fullmatch(r"[A-Za-z]{1,4}", rar.strip()) else None


def build_card(url, info, data, k, now, photo=None):
    code = info["code"] or "zbx"
    nom = data["nom"] or slug_title(info["name_slug"]) or "Carte sans nom"
    nom = re.sub(r"\s*[-–|]\s*Zebradex.*$", "", nom, flags=re.I).strip()
    serie = slug_title(info["set_slug"])
    serie = "%s (%s)" % (serie, code) if serie else code
    rcode = rarity_code(data["rarete"])
    cats = [rcode] if rcode in RARITY_CATS else []
    if re.search(r"\bVMAX\b", nom):
        cats.append("VMAX")
    elif re.search(r"\sV$", nom):
        cats.append("V")
    parts = []
    if data["rarete"]:
        parts.append("Rareté : %s" % data["rarete"])
    if data["prix"] is not None:
        extra = []
        if data["min"] is not None:
            extra.append("min " + fmt(data["min"]))
        if data["max"] is not None:
            extra.append("max " + fmt(data["max"]))
        parts.append("Prix moyen Zebradex" + (" (%s sur 180 jours)" % " · ".join(extra) if extra else ""))
    elif data["login"]:
        parts.append("Prix masqué par Zebradex (connexion requise) au %s" % date.today().strftime("%d/%m/%Y"))
    else:
        parts.append("Aucun prix trouvé sur Zebradex au %s" % date.today().strftime("%d/%m/%Y"))
    cid = "imp-%s-%s" % (re.sub(r"[^a-z0-9]", "", code.lower()), info["numero"] or "000")
    return {
        "id": cid, "nom": nom, "serie": serie, "numero": info["numero"], "prix": data["prix"],
        "prixDate": now if data["prix"] is not None else None,
        "prixSource": "zebradex" if data["prix"] is not None else None,
        "zebradex": url, "ebay": data.get("ebay") or ebay_fallback(nom, info["numero"]),
        "cardmarket": data.get("cardmarket") or cardmarket_fallback(nom, info["numero"]), "lieu": "", "notes": " · ".join(parts), "categories": cats,
        "statut": "a-acheter", "photo": photo, "createdAt": now - k * 1000, "updatedAt": now,
    }


def read_links(args):
    links = []
    for a in args:
        if a.lower().startswith("http"):
            links.append(a.strip())
            continue
        with open(a, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    # accepte « 12<tab>https://… » ou une ligne numérotée
                    m = URL_RE.search(line)
                    if m:
                        links.append(m.group(0))
    seen, out = set(), []
    for u in links:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def main():
    ap = argparse.ArgumentParser(description="Crée un fichier à restaurer dans le Carnet à partir de liens Zebradex.")
    ap.add_argument("sources", nargs="+", help="fichier de liens (un par ligne) et/ou liens zebradex.fr")
    ap.add_argument("-o", "--sortie", default="carnet-pokemon-zebradex-%s.json" % date.today().isoformat())
    ap.add_argument("--pause", type=float, default=1.5, help="secondes entre deux pages (défaut 1,5)")
    ap.add_argument("--sans-photo", action="store_true", help="ne pas télécharger les photos")
    ap.add_argument("--debug", action="store_true", help="enregistre le texte lu de chaque page dans debug-zebradex/")
    args = ap.parse_args()

    links = read_links(args.sources)
    if not links:
        sys.exit("Aucun lien zebradex.fr trouvé.")
    now = int(time.time() * 1000)
    cards, ids, problems = [], {}, []
    if args.debug:
        import os
        os.makedirs("debug-zebradex", exist_ok=True)
    print("%d lien(s) à lire…" % len(links))
    for k, url in enumerate(links):
        info = parse_url(url)
        if not info or not info["numero"]:
            problems.append((url, "lien non reconnu"))
            print("[%d/%d] ✗ lien non reconnu : %s" % (k + 1, len(links), url))
            continue
        data, err = None, None
        # le lien tel quel, puis la version française de la même page
        for u in (url, re.sub(r"/(ja|en)/tcg/", "/fr/tcg/", url)):
            try:
                data = extract(fetch(u), url.rstrip("/").rsplit("/", 1)[-1])
                if data["prix"] is not None or u != url or data["nom"]:
                    break
            except (urllib.error.URLError, OSError) as e:
                err = str(e)
            if u == url and re.sub(r"/(ja|en)/tcg/", "/fr/tcg/", url) == url:
                break
        if data is None:
            problems.append((url, "page illisible : %s" % err))
            print("[%d/%d] ✗ page illisible (%s) : %s" % (k + 1, len(links), err, url))
            time.sleep(args.pause)
            continue
        if args.debug:
            with open("debug-zebradex/%s-%s.txt" % (info["code"], info["numero"]), "w", encoding="utf-8") as f:
                f.write(data["text"])
        photo, photo_msg = None, ""
        if not args.sans_photo:
            if data["image"]:
                try:
                    photo = download_photo(data["image"], url)
                except (urllib.error.URLError, OSError, ValueError) as e:
                    photo_msg = " (photo non téléchargée : %s)" % e
            else:
                photo_msg = " (photo introuvable sur la page)"
        c = build_card(url, info, data, k, now, photo)
        if c["id"] in ids:
            problems.append((url, "doublon de %s" % ids[c["id"]]))
            print("[%d/%d] = doublon ignoré : %s" % (k + 1, len(links), c["nom"]))
        else:
            ids[c["id"]] = url
            cards.append(c)
            print("[%d/%d] %s %s %s → %s" % (k + 1, len(links), "✓" if c["prix"] is not None else "?", c["nom"], c["serie"],
                                              fmt(c["prix"]) if c["prix"] is not None else "pas de prix") + (" + photo" if photo else photo_msg))
        if k < len(links) - 1:
            time.sleep(args.pause)

    with open(args.sortie, "w", encoding="utf-8") as f:
        json.dump({"app": "carnet-cartes-pokemon", "version": 1, "exportedAt": now, "cards": cards}, f, ensure_ascii=False, indent=1)
    sans = [c["nom"] for c in cards if c["prix"] is None]
    print("\n%d carte(s) écrites dans %s" % (len(cards), args.sortie))
    if sans:
        print("Sans prix (%d) : %s" % (len(sans), ", ".join(sans)))
        print("Si TOUTES les cartes sont sans prix, relancez avec --debug et regardez le dossier debug-zebradex/.")
    for u, why in problems:
        print("À revoir : %s (%s)" % (why, u))
    print("Dans l'appli : Rechercher > Restaurer une sauvegarde > choisissez ce fichier.")


if __name__ == "__main__":
    main()
