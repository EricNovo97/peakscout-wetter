"""Wetter und Schnee pro Skigebiet für «Wohin morgen?».

Quellen (beide CC BY 4.0, ohne Schlüssel, Quelle nennen):
- MeteoSchweiz, Lokalprognosen: ca. 6000 Punkte, stündlich, 9 Tage (data.geo.admin.ch)
- SLF, Schneehöhen: automatische Stationen (IMIS) und Beobachter (measurement-api.slf.ch)

Pro Gebiet:
- Wetter 9 bis 16 Uhr: Median der drei Prognosepunkte, die am besten zu Lage und mittlerer Höhe passen
  (ein einzelner Punkt kann stark vom Nachbarn abweichen)
- Schneehöhe auf mittlerer Höhe, geschätzt aus den Stationen im Umkreis (Gerade Höhe zu Schneehöhe,
  nahe Stationen zählen mehr). Zu wenige Stationen: keine Angabe.

Aufruf: python3 wetter.py --gebiete https://peakscout.ch/daten/gebiete.json --out morgen.json
        Ist die Adresse nicht erreichbar, gilt die letzte Kopie in gebiete.json.
        --pruefen zeigt zusätzlich, wie gut die Schätzung der Schneehöhe an den Stationen selbst trifft.
"""
import argparse, csv, datetime as dt, io, json, math, os, statistics, urllib.request
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

STAC = 'https://data.geo.admin.ch/api/stac/v1/collections/ch.meteoschweiz.ogd-local-forecasting/items?limit=20'
PUNKTE = 'https://data.geo.admin.ch/ch.meteoschweiz.ogd-local-forecasting/ogd-local-forecasting_meta_point.csv'
SLF = 'https://measurement-api.slf.ch/public/api'
ZH = ZoneInfo('Europe/Zurich')
UTC = dt.timezone.utc
WERTE = {'sonne': 'sre000h0', 'nass': 'rre150h0', 'boe': 'fu3010h1', 'temp': 'tre200h0'}
TAGE = 4  # heute und die nächsten drei
PUNKTE_PRO_GEBIET = 3
PUNKT_MAX_KM = 25
UMKREIS_KM = 25
MIN_STATIONEN = 4


def hole(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'peakscout-wetter'})
    return urllib.request.urlopen(req, timeout=120)


def hole_json(url):
    with hole(url) as r:
        return json.load(r)


def km(lat1, lon1, lat2, lon2):
    return math.hypot((lat1 - lat2) * 111.2, (lon1 - lon2) * 111.2 * math.cos(math.radians(lat1)))


def mitte(g):
    return g['alt'][0] + 0.6 * (g['alt'][1] - g['alt'][0])


# --- Wetter -----------------------------------------------------------------

def neuster_lauf():
    """Adressen der neusten Prognose, in der alle Werte vorhanden sind."""
    laeufe = {}
    for item in hole_json(STAC)['features']:
        for name, a in item['assets'].items():
            _, _, lauf, wert, _ = name.split('.')
            laeufe.setdefault(lauf, {})[wert] = a['href']
    lauf = max(k for k, v in laeufe.items() if all(w in v for w in WERTE.values()))
    return lauf, {k: laeufe[lauf][w] for k, w in WERTE.items()}


def punkte():
    with hole(PUNKTE) as r:
        zeilen = csv.DictReader(io.TextIOWrapper(r, 'latin1'), delimiter=';')
        # Typ 2 sind Postleitzahlen: Talboden, oft im Nebel. Für Skigebiete nur Stationen (1) und Berge (3).
        return [((z['point_id'], z['point_type_id']), z['point_name'], float(z['point_height_masl']),
                 float(z['point_coordinates_wgs84_lat']), float(z['point_coordinates_wgs84_lon']))
                for z in zeilen if z['point_type_id'] in ('1', '3') and z['point_height_masl']]


def lade_wert(url, ids):
    out = {i: {} for i in ids}
    with hole(url) as r:
        text = io.TextIOWrapper(r, 'latin1')
        next(text)
        for zeile in text:
            pid, typ, zeit, wert = zeile.rstrip().split(';')
            if (pid, typ) in out and wert:
                out[pid, typ][zeit] = float(wert)
    return out


def tagwerte(reihen, tag):
    """Werte sind Mittel oder Summe der Stunde, die beim Zeitstempel endet (UTC)."""
    mitternacht = dt.datetime.combine(tag, dt.time(), ZH).astimezone(UTC)

    def stunden(name, von, bis):
        return [reihen[name].get((mitternacht + dt.timedelta(hours=h)).strftime('%Y%m%d%H%M')) for h in range(von + 1, bis + 1)]

    sonne, nass, boe, temp = (stunden(n, 9, 16) for n in WERTE)
    if None in sonne + nass + boe + temp:
        return None
    # Neuschnee vom Vorabend 16 Uhr bis 9 Uhr: 1 mm Niederschlag bei höchstens 1 Grad zählt als 1 cm
    nacht = zip(stunden('nass', -8, 9), stunden('temp', -8, 9))
    neu = sum(n for n, t in nacht if n is not None and t is not None and t <= 1)
    return {'sonne': sum(sonne) / 60, 'nass': sum(nass), 'boe': max(boe), 'temp': statistics.mean(temp), 'neu': neu}


def median_tag(punktwerte):
    """Median über die Prognosepunkte eines Gebiets."""
    da = [w for w in punktwerte if w]
    if not da:
        return None
    stellen = {'sonne': 1, 'nass': 1, 'boe': None, 'temp': None, 'neu': None}
    return {k: round(statistics.median(w[k] for w in da), n) for k, n in stellen.items()}


# --- Schnee -----------------------------------------------------------------

def schneestationen():
    """(Höhe, lat, lon, Schneehöhe cm) aus beiden SLF-Netzen, höchstens 36 Stunden alt."""
    jetzt = dt.datetime.now(UTC)
    out = []
    for netz in ('imis', 'study-plot'):
        orte = {s['code']: s for s in hole_json(f'{SLF}/{netz}/stations')}
        neu = {}
        for m in hole_json(f'{SLF}/{netz}/measurements'):
            if m.get('HS') is None or m['station_code'] not in orte:
                continue
            zeit = dt.datetime.fromisoformat(m['measure_date'])
            if jetzt - zeit <= dt.timedelta(hours=36):
                neu.setdefault(m['station_code'], []).append((zeit, m['HS']))
        for code, werte in neu.items():
            s = orte[code]
            # Median der letzten 6 Werte (3 Stunden): einzelne Ausreisser des Sensors zählen nicht
            hs = statistics.median(v for _, v in sorted(werte)[-6:])
            if 0 <= hs < 800:
                out.append((s['elevation'], s['lat'], s['lon'], hs))
    return out


def schneehoehe(stationen, lat, lon, hoehe):
    """Gewichtete Gerade durch die Stationen im Umkreis, abgelesen auf der gesuchten Höhe."""
    nah = [(1 / (1 + (d / 8) ** 2), h, hs) for h, a, o, hs in stationen if (d := km(lat, lon, a, o)) <= UMKREIS_KM]
    if len(nah) < MIN_STATIONEN:
        return None
    if not min(h for _, h, _ in nah) - 300 <= hoehe <= max(h for _, h, _ in nah) + 300:
        return None
    w = sum(g for g, _, _ in nah)
    mh = sum(g * h for g, h, _ in nah) / w
    ms = sum(g * s for g, _, s in nah) / w
    streu = sum(g * (h - mh) ** 2 for g, h, _ in nah)
    # Etwas Dämpfung, damit wenige Stationen auf gleicher Höhe keine steile Gerade ergeben
    steigung = sum(g * (h - mh) * (s - ms) for g, h, s in nah) / (streu + w * 150 ** 2)
    return max(0, ms + max(0, steigung) * (hoehe - mh))


def pruefen(stationen):
    fehler = []
    for i, (h, a, o, hs) in enumerate(stationen):
        s = schneehoehe(stationen[:i] + stationen[i + 1:], a, o, h)
        if s is not None and h <= 2600:
            fehler.append((s, hs))
    ab = sorted(abs(s - hs) for s, hs in fehler)
    print(f'Schneehöhe an {len(ab)} Stationen geprüft: Abweichung im Median {ab[len(ab) // 2]:.0f} cm, 80 % unter {ab[int(len(ab) * .8)]:.0f} cm')
    # Entscheidend für die Empfehlung: Wie oft sagen wir «genug Schnee», obwohl keiner liegt?
    genug = [hs for s, hs in fehler if s >= 40]
    print(f'Geschätzt ab 40 cm: {len(genug)} Stationen, davon gemessen unter 20 cm: {sum(hs < 20 for hs in genug)}')


# --- Zusammen ---------------------------------------------------------------

KOPIE = 'gebiete.json'


def lade_gebiete(quelle):
    if quelle.startswith('https://'):
        try:
            daten = hole_json(quelle)
            if len(daten['resorts']) < 20:
                raise ValueError('zu wenige Gebiete')
            with open(KOPIE, 'w', encoding='utf8') as f:
                json.dump(daten, f, ensure_ascii=False, separators=(',', ':'))
            return daten['resorts']
        except (OSError, ValueError, KeyError) as e:
            print(f'{quelle} nicht lesbar ({e}), nehme {KOPIE}')
            quelle = KOPIE
    with open(quelle, encoding='utf8') as f:
        return json.load(f)['resorts']

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--gebiete', required=True, help='Datei oder Adresse mit den Gebieten')
    p.add_argument('--out', required=True)
    p.add_argument('--pruefen', action='store_true')
    a = p.parse_args()

    gebiete = lade_gebiete(a.gebiete)
    lauf, adressen = neuster_lauf()
    alle = punkte()
    punkt = {g['slug']: sorted(alle, key=lambda q: km(g['lat'], g['lon'], q[3], q[4]) + abs(q[2] - mitte(g)) / 60)[:PUNKTE_PRO_GEBIET] for g in gebiete}
    # Zu weit weg von jedem Prognosepunkt (Österreich): weglassen statt mit fremdem Wetter rechnen
    gebiete = [g for g in gebiete if all(km(g['lat'], g['lon'], q[3], q[4]) <= PUNKT_MAX_KM for q in punkt[g['slug']])]
    punkt = {g['slug']: punkt[g['slug']] for g in gebiete}
    ids = {q[0] for liste in punkt.values() for q in liste}
    with ThreadPoolExecutor(4) as pool:
        daten = dict(zip(adressen, pool.map(lambda u: lade_wert(u, ids), adressen.values())))
    stationen = schneestationen()
    if a.pruefen:
        pruefen(stationen)

    stand = dt.datetime.strptime(lauf, '%Y%m%d%H%M').replace(tzinfo=UTC)
    heute = stand.astimezone(ZH).date()
    out = {'stand': stand.strftime('%Y-%m-%dT%H:%MZ'), 'gebiete': {}}
    for g in gebiete:
        tage = {}
        for n in range(TAGE):
            tag = heute + dt.timedelta(days=n)
            if w := median_tag([tagwerte({k: v[q[0]] for k, v in daten.items()}, tag) for q in punkt[g['slug']]]):
                tage[tag.isoformat()] = w
        hs = schneehoehe(stationen, g['lat'], g['lon'], mitte(g))
        schnee = None if hs is None else round(hs / 5) * 5
        out['gebiete'][g['slug']] = {'schnee': schnee, 'hoehe': round(mitte(g) / 50) * 50, 'tage': tage}
        if a.pruefen:
            orte = ', '.join(f'{q[1]} {q[2]:.0f} m' for q in punkt[g['slug']])
            print(f"{g['short'][:20]:20} {mitte(g):4.0f} m  Schnee {schnee}  {tage.get((heute + dt.timedelta(days=1)).isoformat())}  ({orte})")
    if sum(bool(g['tage']) for g in out['gebiete'].values()) < len(gebiete) / 2 or len(stationen) < 50:
        raise SystemExit('Zu wenige Daten, alte Datei bleibt')
    os.makedirs(os.path.dirname(a.out) or '.', exist_ok=True)
    with open(a.out, 'w', encoding='utf8') as f:
        json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
    print(f'{a.out}: {len(gebiete)} Gebiete, Stand {out["stand"]}')


if __name__ == '__main__':
    main()
